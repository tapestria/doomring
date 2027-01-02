"""Reactions: offered, readied, and taken."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from dnd5e_srd_data.schema.common import HealActivity, SaveActivity

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import (
    ActivityResolutionContext,
    AttackKind,
    DamageReaction,
    DamageReduction,
)
from dnd5e_engine.activities.dice import rolled_damage_part
from dnd5e_engine.activities.effects import passive_effect_to_active_effect
from dnd5e_engine.activities.formula import resolve_damage_block
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.combat.context import _NO_SPELL, _monster_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter
from dnd5e_engine.combat.intents import ReactionOffer
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.names import _MONKS_FOCUS
from dnd5e_engine.combat.roster import (
    _can_take_a_reaction,
    _class_levels,
    _feature_uses_left,
    _find_combatant,
    _granted_feature_slugs,
    _increment_feature_use,
    _scale_values_of,
    _update_combatant,
)
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.targeting import _combatant_can_see, _may_be_thrown_at
from dnd5e_engine.events import DamageReduced, EffectApplied, ReactionTriggered
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import UNTIL_END_OF_TURN, ActiveEffectDuration, EffectSource

# SRD 5.2 the features that take a Reaction to damage, in the order they are asked about.
# Deflect Energy (Monk 13) is Deflect Attacks "against attacks that deal any damage type".
_DEFLECT_ATTACKS: Final = "deflect-attacks"
_DEFLECT_ENERGY: Final = "deflect-energy"
_UNCANNY_DODGE: Final = "uncanny-dodge"
_STONES_ENDURANCE: Final = "stones-endurance"
_SUPERIOR_HUNTERS_DEFENSE: Final = "superior-hunters-defense"
#: The features whose Reaction ``choose_reaction`` is asked about. ``use_feature``
#: resolves none of them: they are taken as the damage lands, or not at all.
REACTION_FEATURES: Final = frozenset(
    {
        _DEFLECT_ATTACKS,
        _DEFLECT_ENERGY,
        _STONES_ENDURANCE,
        _SUPERIOR_HUNTERS_DEFENSE,
        _UNCANNY_DODGE,
    }
)
_PHYSICAL: Final = frozenset({"bludgeoning", "piercing", "slashing"})
# "a creature you can see within 5 feet of yourself if the attack was a melee attack or
# ... within 60 feet of yourself ... if the attack was a ranged attack"
_THROWN_BACK_FT: Final[Mapping[AttackKind, int]] = {"melee": 5, "ranged": 60}


def _damage_reaction(live: _LiveCombat, dealer: Combatant) -> DamageReaction | None:
    """``ActivityResolutionContext.damage_reaction`` for what ``dealer`` deals: the
    ``REACTION_FEATURES``, offered to whom ``choose_reaction`` answers for."""
    if live.choose_reaction is None:
        return None

    def react(
        target: Combatant,
        damage: Mapping[str, int],
        resisted: frozenset[str],
        attack: AttackKind | None,
    ) -> DamageReduction | None:
        reactor = _find_combatant(live, target.entity_id)
        if reactor is None or not _can_take_a_reaction(reactor):
            return None
        granted = _granted_feature_slugs(reactor)
        deflects = attack is not None and (
            _DEFLECT_ENERGY in granted
            or (_DEFLECT_ATTACKS in granted and any(damage.get(kind) for kind in _PHYSICAL))
        )
        if deflects and _agreed(live, reactor, dealer, _DEFLECT_ATTACKS, damage):
            assert attack is not None
            return DamageReduction(
                _reduce(live, reactor, _DEFLECT_ATTACKS, damage),
                none_left=lambda: _throw_back(
                    live, reactor.entity_id, dealer.entity_id, damage, attack
                ),
            )
        if (
            _UNCANNY_DODGE in granted
            and attack is not None
            and _combatant_can_see(live, reactor, dealer)
            and _agreed(live, reactor, dealer, _UNCANNY_DODGE, damage)
        ):
            return DamageReduction(_halve(live, reactor, damage))
        if (
            _STONES_ENDURANCE in granted
            and _feature_uses_left(live, reactor, _STONES_ENDURANCE)
            and _agreed(live, reactor, dealer, _STONES_ENDURANCE, damage)
        ):
            _increment_feature_use(live, reactor.entity_id, _STONES_ENDURANCE)
            return DamageReduction(_reduce(live, reactor, _STONES_ENDURANCE, damage))
        # Of several types the player would choose the one that deals the most.
        resists = max(damage.keys() - resisted, key=lambda kind: (damage[kind], kind), default=None)
        if (
            _SUPERIOR_HUNTERS_DEFENSE in granted
            and resists is not None
            and _agreed(
                live, reactor, dealer, _SUPERIOR_HUNTERS_DEFENSE, {resists: damage[resists]}
            )
        ):
            _take_resistance(live, reactor, resists)
            return DamageReduction({}, resists=resists)
        return None

    return react


def _agreed(
    live: _LiveCombat,
    reactor: Combatant,
    dealer: Combatant,
    feature_id: str,
    damage: Mapping[str, int],
) -> bool:
    assert live.choose_reaction is not None
    return bool(
        live.choose_reaction(
            ReactionOffer(
                reactor_id=reactor.entity_id,
                spell_id=None,
                slot_level=None,
                trigger="damaged_by_attack"
                if feature_id in (_DEFLECT_ATTACKS, _UNCANNY_DODGE)
                else "damaged",
                triggering_actor_id=dealer.entity_id,
                feature_id=feature_id,
                damage=dict(damage),
                uses_left=_feature_uses_left(live, reactor, _STONES_ENDURANCE)
                if feature_id == _STONES_ENDURANCE
                else None,
            )
        )
    )


def _react(live: _LiveCombat, reactor: Combatant, feature_id: str) -> None:
    _update_combatant(live, reactor.entity_id, reaction_available=False)
    _emit(
        live,
        ReactionTriggered(
            actor_id=reactor.entity_id, reaction_name=feature_id, trigger_event_uuid=""
        ),
    )


def _halve(live: _LiveCombat, reactor: Combatant, damage: Mapping[str, int]) -> dict[str, int]:
    """SRD 5.2 Uncanny Dodge: "you can take a Reaction to halve the attack's damage against
    you (round down)". The whole is rounded and not each type, so of two odd types the first
    keeps its odd point."""
    _react(live, reactor, _UNCANNY_DODGE)
    before = sum(damage.values())
    over = before // 2 - sum(amount // 2 for amount in damage.values())
    left = {}
    for kind, amount in damage.items():
        extra = min(over, amount % 2)
        left[kind] = amount // 2 + extra
        over -= extra
    _emit(
        live,
        DamageReduced(
            target_id=reactor.entity_id,
            source_id=_UNCANNY_DODGE,
            amount=before - before // 2,
            damage_before=before,
            damage_left=before // 2,
        ),
    )
    return left


def _take_resistance(live: _LiveCombat, reactor: Combatant, damage_type: str) -> None:
    """SRD 5.2 Superior Hunter's Defense: "give yourself Resistance to that damage and any
    other damage of the same type until the end of the current turn"."""
    _react(live, reactor, _SUPERIOR_HUNTERS_DEFENSE)
    feature = get_lib_loader().get_feature(_SUPERIOR_HUNTERS_DEFENSE)
    [resistance] = [
        effect
        for effect in (feature.passive_effects if feature is not None else ())
        if any(change.value == damage_type for change in effect.changes)
    ]
    effect = passive_effect_to_active_effect(
        resistance,
        target_id=reactor.entity_id,
        caster_id=reactor.entity_id,
        ctx=_own_feature_context(live, reactor, reactor, _SUPERIOR_HUNTERS_DEFENSE),
        extra_flags={UNTIL_END_OF_TURN: True},
    )
    # The data counts one turn of the bearer, which would hold until the end of its next.
    _emit(
        live,
        EffectApplied(effect=effect.model_copy(update={"duration": ActiveEffectDuration()})),
    )


def _reduce(
    live: _LiveCombat, reactor: Combatant, feature_id: str, damage: Mapping[str, int]
) -> dict[str, int]:
    """Take ``reactor``'s Reaction, roll what ``feature_id`` takes off ``damage``, the
    amount its data has as a heal of its user, and return what is left of each type."""
    _react(live, reactor, feature_id)
    ctx = _own_feature_context(live, reactor, reactor, feature_id)
    [heal] = [a for a in _feature_activities(feature_id) if isinstance(a, HealActivity)]
    rolled = rolled_damage_part(resolve_damage_block(heal.healing, ctx), live.rng)
    less = max(0, rolled.total)
    before = sum(damage.values())
    _emit(
        live,
        DamageReduced(
            target_id=reactor.entity_id,
            source_id=feature_id,
            amount=less,
            roll=rolled.as_damage_roll(),
            damage_before=before,
            damage_left=max(0, before - less),
        ),
    )
    left = {}
    for kind, amount in damage.items():
        left[kind] = max(0, amount - less)
        less = max(0, less - amount)
    return left


def _throw_back(
    live: _LiveCombat,
    monk_id: str,
    attacker_id: str,
    damage: Mapping[str, int],
    attack: AttackKind,
) -> None:
    """SRD 5.2 Deflect Attacks: "If you reduce the damage to 0, you can expend 1 Focus
    Point to redirect some of the attack's force. ... That creature must succeed on a
    Dexterity saving throw or take damage equal to two rolls of your Martial Arts die
    plus your Dexterity modifier. The damage is the same type dealt by the attack": of
    an attack with several, the one that dealt the most."""
    monk = _find_combatant(live, monk_id)
    if monk is None or not (points := _feature_uses_left(live, monk, _MONKS_FOCUS)):
        return
    targets = _may_be_thrown_at(live, monk, attacker_id, _THROWN_BACK_FT[attack])
    if live.choose_reaction is None or not targets:
        return
    answer = live.choose_reaction(
        ReactionOffer(
            reactor_id=monk_id,
            spell_id=None,
            slot_level=None,
            trigger="attack_deflected",
            triggering_actor_id=attacker_id,
            feature_id=_DEFLECT_ATTACKS,
            target_ids=targets,
            uses_left=points,
        )
    )
    if answer is False:
        return
    chosen = targets[0] if answer is True else answer
    if chosen not in targets:
        raise ValueError(f"choose_reaction: {chosen!r} is not one of {targets}")
    target = _find_combatant(live, chosen)
    assert target is not None
    _increment_feature_use(live, monk_id, _MONKS_FOCUS)
    [save] = [a for a in _feature_activities(_DEFLECT_ATTACKS) if isinstance(a, SaveActivity)]
    [force] = save.damage.parts
    force = force.model_copy(update={"types": [max(damage, key=lambda kind: damage[kind])]})
    redirected = save.model_copy(
        update={"damage": save.damage.model_copy(update={"parts": [force]})}
    )
    pre_event_count = len(live.event_log)
    resolve_activity(redirected, _own_feature_context(live, monk, target, _DEFLECT_ATTACKS))
    _sync_legendary_resistance(live, pre_event_count)


def _feature_activities(feature_id: str) -> Sequence[Any]:
    feature = get_lib_loader().get_feature(feature_id)
    return feature.activities if feature is not None else ()


def _own_feature_context(
    live: _LiveCombat, owner: Combatant, target: Combatant, feature_id: str
) -> ActivityResolutionContext:
    """A context for what ``owner``'s feature does to ``target`` off its turn."""
    feature = get_lib_loader().get_feature(feature_id)
    payload = _build_hydration_payload(live)
    return build_activity_context(
        owner,
        [target],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        **_NO_SPELL,
        effect_source=EffectSource(
            kind="feature", id=feature_id, name=feature.name if feature is not None else feature_id
        ),
        scale_values=_scale_values_of(owner),
        class_levels=_class_levels(owner),
        activities_state_own_dc=True,
        **_monster_context_kwargs(live, owner, [target], payload),
    )
