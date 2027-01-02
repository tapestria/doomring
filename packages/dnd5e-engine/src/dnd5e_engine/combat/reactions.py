"""Reactions: offered, readied, and taken."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from dnd5e_srd_data.schema.common import HealActivity, SaveActivity
from dnd5e_srd_data.schema.spell import Spell, SpellComponent

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.conjuration import CONJURATION_ALLOWLIST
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
from dnd5e_engine.combat.aiming import _asked_level, _spellcasting_ability_for
from dnd5e_engine.combat.context import _NO_SPELL, _monster_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import _concentration_max_rounds
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter
from dnd5e_engine.combat.gates import _has_prepared
from dnd5e_engine.combat.intents import PlayerIntent, ReactionOffer, ReactionTrigger
from dnd5e_engine.combat.live_state import _LiveCombat, _PendingReaction
from dnd5e_engine.combat.names import _MONKS_FOCUS
from dnd5e_engine.combat.resources import (
    _MAX_SPELL_LEVEL,
    _cast_payable,
    _pay_for_cast,
    _slotless_cast_available,
)
from dnd5e_engine.combat.riders import _break_hide
from dnd5e_engine.combat.roster import (
    _can_take_a_reaction,
    _class_levels,
    _feature_uses_left,
    _find_combatant,
    _granted_feature_slugs,
    _increment_feature_use,
    _rage_effect,
    _scale_values_of,
    _update_combatant,
)
from dnd5e_engine.combat.run import _emit_spell_cast, _fold_resolution_outcome
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.targeting import (
    _combatant_can_see,
    _condition_source_entity,
    _id_reaches,
    _is_enemy,
    _may_be_thrown_at,
    _range_ft,
    _target_distance_map,
)
from dnd5e_engine.events import (
    CastFailed,
    DamageReduced,
    EffectApplied,
    ReactionTriggered,
    SaveRolled,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.spellcasting import cast_activities, lasting_emanation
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


# ── pre-armed reaction queue ─────────────────────────────────────
#
# See docs/dev/reaction-queue.md for the full design. This section holds the
# shared drain/fire machinery.


def _register_pending_reaction(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD §Ready — register a ``"ready"`` intent's pre-armed reaction.

    Replaces any prior pending entry for the same owner (a combatant has one
    Action per turn, so at most one freshly-armed reaction at a time — see
    docs/dev/reaction-queue.md, "Queue data structure"). No-op for any other
    intent type or a ``"ready"`` without a ``reaction_trigger``.
    """
    if intent.intent_type != "ready" or intent.reaction_trigger is None:
        return
    live.pending_reactions = [pr for pr in live.pending_reactions if pr.owner_id != actor_id]
    live.pending_reactions.append(
        _PendingReaction(
            owner_id=actor_id,
            trigger=intent.reaction_trigger,
            spell_id=intent.spell_id,
            slot_level=intent.slot_level,
        )
    )


def _drain_pre_resolution_reactions(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    targets: Sequence[Combatant],
) -> set[str]:
    """Drain target-owned pending reactions for a resolving PC intent and a
    construct cast (Spiritual Weapon's immediate attack).

    ``"attack"`` intents fire ``hit_by_attack`` reactions (Shield's +5 AC
    lands before the hit/miss comparison); a ``magic-missile`` cast fires
    ``targeted_by_magic_missile`` reactions, returning the target ids whose
    reaction fired so the caller can inject the force carve-out. Every
    other intent drains nothing (the overwhelmingly common case).
    """
    if intent.intent_type == "attack" or (
        intent.intent_type == "cast_spell"
        and CONJURATION_ALLOWLIST.get(intent.spell_id or "") == "construct"
    ):
        _drain_targeted_reactions(
            live,
            trigger="hit_by_attack",
            triggering_actor_id=current.entity_id,
            targets=targets,
        )
        return set()
    if intent.intent_type == "cast_spell" and intent.spell_id == "magic-missile":
        return _drain_targeted_reactions(
            live,
            trigger="targeted_by_magic_missile",
            triggering_actor_id=current.entity_id,
            targets=targets,
        )
    return set()


def _apply_magic_missile_shield_carveout(
    payload: dict[str, Any], shielded_target_ids: set[str]
) -> None:
    """SRD Shield — *"...and you take no damage from Magic Missile."*

    Inject a transient ``"force"`` immunity entry into the (per-resolution,
    never persisted) hydration payload for each target whose Shield reaction
    just fired against a Magic Missile trigger.
    ``activities/apply.py::apply_damage`` already merges the sidecar's
    ``immunities`` list unconditionally, flooring the rolled force damage to
    ``0`` (still emitting ``DamageApplied(amount=0)`` per that module's
    "never a suppressed event" contract). Deliberately spell-slug-scoped —
    NOT a general force-immunity mechanic (docs/dev/reaction-queue.md,
    "Magic Missile carve-out").
    """
    for target_id in shielded_target_ids:
        entry = payload["passive_damage_modifiers"].setdefault(target_id, {})
        immunities = list(entry.get("immunities", ()))
        if "force" not in immunities:
            immunities.append("force")
        entry["immunities"] = immunities


def _can_cast_as_reaction(live: _LiveCombat, reactor: Combatant) -> bool:
    """Whether ``reactor`` can release or cast a spell with its Reaction now: up,
    not Incapacitated (SRD 5.2: no Reaction), its Reaction unspent, and neither
    shape-shifted nor raging ("can't cast spells", SRD 5.2 Wild Shape, Polymorph,
    Rage)."""
    return (
        reactor.is_alive
        and reactor.hp_current > 0
        and reactor.reaction_available
        # Every spell a Reaction releases is level 1+ (Quickened Spell).
        and not reactor.quickened_this_turn
        and reactor.entity_id not in live.transforms
        and _rage_effect(live, reactor.entity_id) is None
        and not conditions_block_actions(active_condition_names(reactor.conditions))
    )


def _chosen_reaction(
    live: _LiveCombat, reactor_id: str, spell_id: str, **offer: Any
) -> _PendingReaction | None:
    """``reactor_id``'s cast of ``spell_id`` as a Reaction, if it can cast it now and
    the host's ``choose_reaction`` says so; ``offer`` is the rest of the
    ``ReactionOffer``."""
    if live.choose_reaction is None:
        return None
    reactor = _find_combatant(live, reactor_id)
    spell = get_lib_loader().get_spell(spell_id)
    if reactor is None or spell is None or not _can_cast_as_reaction(live, reactor):
        return None
    # A caster with a prepared list is offered from it; ``spells_known`` is then
    # no list to cast from.
    listed = live.spells_prepared_by_entity.get(reactor_id)
    prepared = (
        *(live.spells_known_by_entity.get(reactor_id, ()) if listed is None else listed),
        *reactor.slotless_casts,
        *reactor.at_will_casts,
    )
    slot_level = next(
        (
            level
            for level in range(spell.level, _MAX_SPELL_LEVEL + 1)
            if _cast_payable(live, reactor, spell, level)
        ),
        None,
    )
    if spell.slug not in prepared or slot_level is None:
        return None
    if not _has_prepared(live, reactor, spell, slot_level):
        return None
    slotless = _slotless_cast_available(live, reactor, spell, slot_level)
    taken = live.choose_reaction(
        ReactionOffer(
            reactor_id=reactor_id,
            spell_id=spell.slug,
            slot_level=None if slotless else slot_level,
            **offer,
        )
    )
    if not taken:
        return None
    return _PendingReaction(
        owner_id=reactor_id, trigger=offer["trigger"], spell_id=spell.slug, slot_level=slot_level
    )


def _shield_reaction(
    live: _LiveCombat, attacker: Combatant
) -> Callable[[Combatant, int, int, Callable[[int], bool]], int] | None:
    """``ActivityResolutionContext.hit_reaction`` for ``attacker``'s rolls: Shield,
    offered when its bonus to AC turns the hit into a miss."""
    shield = get_lib_loader().get_spell("shield")
    if live.choose_reaction is None or shield is None:
        return None
    bonus = sum(
        int(change.value)
        for effect in shield.passive_effects
        for change in effect.changes
        if change.key == "system.attributes.ac.bonus"
    )

    def react(target: Combatant, total: int, ac: int, hits: Callable[[int], bool]) -> int:
        if hits(ac + bonus):
            return 0
        chosen = _chosen_reaction(
            live,
            target.entity_id,
            "shield",
            trigger="hit_by_attack",
            triggering_actor_id=attacker.entity_id,
            attack_total=total,
            armor_class=ac,
        )
        reactor = _find_combatant(live, target.entity_id)
        if chosen is None or reactor is None:
            return 0
        _resolve_readied_spell_cast(live, reactor, chosen)
        return bonus

    return react


def _pop_pending_reaction(
    live: _LiveCombat,
    trigger: ReactionTrigger,
    *,
    triggering_actor_id: str,
    only_owner_id: str | None = None,
    eligible: Callable[[Combatant, _PendingReaction], bool] | None = None,
) -> _PendingReaction | None:
    """SRD §Reactions — pop the first pending reaction matching ``trigger``,
    scanning ``live.initiative`` in INITIATIVE ORDER (the documented firing
    order when multiple reactions could match one trigger). A candidate
    reactor must not be the triggering actor themselves, must match
    ``only_owner_id`` when given (the ``hit_by_attack`` /
    ``targeted_by_magic_missile`` triggers are owned by the creature actually
    under attack/targeted, not any bystander), must be alive, must be neither
    Incapacitated nor shape-shifted, and must have ``reaction_available``.
    Removes + returns the match (a reaction fires — and is spent — at most
    once); ``None`` when nothing qualifies.

    An armed reaction whose owner fails ``eligible`` is SKIPPED (left queued,
    no Reaction spent). The scan continues in initiative order to the
    next candidate rather than stopping.
    """
    for reactor in live.initiative:
        if reactor.entity_id == triggering_actor_id:
            continue
        if only_owner_id is not None and reactor.entity_id != only_owner_id:
            continue
        # The spell stays armed: shapeshifting "doesn't break your Concentration",
        # which holds a readied spell (SRD 5.2 Ready).
        if not _can_cast_as_reaction(live, reactor):
            continue
        match = next(
            (
                pr
                for pr in live.pending_reactions
                if pr.owner_id == reactor.entity_id and pr.trigger == trigger
            ),
            None,
        )
        if match is not None:
            if eligible is not None and not eligible(reactor, match):
                continue
            live.pending_reactions.remove(match)
            return match
    return None


def _cast_as_reaction(
    live: _LiveCombat,
    reactor: Combatant,
    spell: Spell,
    popped: _PendingReaction,
    targets: list[Combatant],
) -> ActivityResolutionContext:
    """Take ``reactor``'s Reaction, pay for ``spell`` (``_pay_for_cast``: its
    slotless cast, else a slot) and report both; the context its activities
    resolve in against ``targets``."""
    _update_combatant(live, reactor.entity_id, reaction_available=False)
    slot_level = _asked_level(popped, spell)
    if spell.level > 0:
        _pay_for_cast(live, reactor, spell, slot_level)
    _emit(
        live,
        ReactionTriggered(
            actor_id=reactor.entity_id, reaction_name=spell.slug, trigger_event_uuid=""
        ),
    )
    _emit_spell_cast(live, reactor.entity_id, spell, slot_level)
    if SpellComponent.VOCAL in spell.components:
        _break_hide(live, reactor.entity_id)
    payload = _build_hydration_payload(live)
    return build_activity_context(
        reactor,
        targets,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, reactor),
        slot_level=slot_level,
        base_spell_level=spell.level,
        spellcasting_ability=_spellcasting_ability_for(reactor, spell.slug),
        concentration=spell.concentration,
        source_passive_effects=list(spell.passive_effects),
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        spell_book={},
        passive_damage_modifiers=payload["passive_damage_modifiers"],
        save_modifiers=payload["save_modifiers"],
        check_modifiers=payload["check_modifiers"],
        d20_test_penalty=payload["d20_test_penalty"],
        # C15: is_proficient_attack left on default (True): neither Shield nor
        # Counterspell swings a weapon.
        target_distance_ft=_target_distance_map(live, reactor.entity_id, targets),
        attacker_grappler_id=_condition_source_entity(live, reactor, "grappled"),
        legendary_resistance_armed=payload["legendary_resistance_armed"],
        legendary_resistances_remaining_by_entity=payload[
            "legendary_resistances_remaining_by_entity"
        ],
        undead_fortitude_holds=live.undead_fortitude_holds,
    )


def _resolve_readied_spell_cast(
    live: _LiveCombat, reactor: Combatant, popped: _PendingReaction
) -> None:
    """Auto-fire a reaction spell (Shield), pre-armed or chosen, as a full self-cast.

    ``_cast_as_reaction``, then the spell's own activities against the reactor as
    sole target through the SAME typed resolver every on-turn cast uses: no
    bespoke Shield-only mechanics. Any ``EffectApplied`` this produces on the
    reactor with a round-scoped duration is registered for the off-turn
    expiry fix (``reaction_effects_pending_expiry`` — see
    ``docs/dev/reaction-queue.md``), since the reactor is by construction NOT
    the active turn-actor when a reaction fires.
    """
    spell = get_lib_loader().get_spell(popped.spell_id or "")
    if spell is None:
        return

    actx = _cast_as_reaction(live, reactor, spell, popped, [reactor])
    pre_event_count = len(live.event_log)
    if lasting_emanation(spell) is None:  # not on its caster: ``_raise_emanation``
        for activity in cast_activities(spell):
            resolve_activity(activity, actx, weapon=None)

    # A readied concentration spell concentrates like an on-turn cast.
    _fold_resolution_outcome(
        live,
        reactor,
        spell=spell,
        actx=actx,
        pre_event_count=pre_event_count,
        concentration_max_rounds=_concentration_max_rounds(spell),
    )
    _sync_legendary_resistance(live, pre_event_count)

    for ev in live.event_log[pre_event_count:]:
        if (
            isinstance(ev, EffectApplied)
            and ev.effect.target_id == reactor.entity_id
            and ev.effect.duration.rounds is not None
        ):
            live.reaction_effects_pending_expiry.setdefault(reactor.entity_id, []).append(
                (ev.effect.target_id, ev.effect.id, ev.effect.origin)
            )


def _readied_cast_eligible(
    live: _LiveCombat, reactor: Combatant, pending: _PendingReaction
) -> bool:
    """A readied leveled spell (Shield) needs an unexpended slot at its
    readied level, or — readied at its own level — its unspent slotless
    cast (``_cast_payable``). SRD §Spell Slots: "When you cast a spell,
    you expend a slot of that spell's level or higher"; a cantrip (level
    0) has no slot to expend and is always eligible."""
    spell = get_lib_loader().get_spell(pending.spell_id or "")
    if spell is None or spell.level == 0:
        return True
    level = _asked_level(pending, spell)
    return _cast_payable(live, reactor, spell, level)


def _drain_targeted_reactions(
    live: _LiveCombat,
    *,
    trigger: ReactionTrigger,
    triggering_actor_id: str,
    targets: Sequence[Combatant],
) -> set[str]:
    """Pop + fully resolve one matching reaction per creature in ``targets``
    (each can own at most one match); against Magic Missile, one that armed none
    may choose Shield now (``_chosen_reaction``). Returns the set of target
    entity_ids whose reaction fired — Shield vs. Magic Missile's force
    carve-out needs to know which targets just got shielded."""
    fired: set[str] = set()
    for target_id in dict.fromkeys(target.entity_id for target in targets):
        popped = _pop_pending_reaction(
            live,
            trigger,
            triggering_actor_id=triggering_actor_id,
            only_owner_id=target_id,
            eligible=lambda reactor, pending: _readied_cast_eligible(live, reactor, pending),
        )
        if popped is None and trigger == "targeted_by_magic_missile":
            popped = _chosen_reaction(
                live,
                target_id,
                "shield",
                trigger=trigger,
                triggering_actor_id=triggering_actor_id,
                triggering_spell_id="magic-missile",
            )
        if popped is None:
            continue
        reactor = _find_combatant(live, popped.owner_id)
        if reactor is None:
            continue
        _resolve_readied_spell_cast(live, reactor, popped)
        fired.add(target_id)
    return fired


def _counterspelled(live: _LiveCombat, current: Combatant, spell_id: str) -> bool:
    """SRD 5.2 Counterspell — pop a Counterspell readied for ``"cast_spell"``,
    or ask ``current``'s enemies in initiative order whether they cast it now
    (``_chosen_reaction``), and resolve it against ``current``, who is casting
    ``spell_id``, via its OWN canonical ``save``-kind activity,
    through the existing, unmodified ``activities/save.py`` resolver.

    ``True`` iff the cast was countered, reported by a ``CastFailed``. ``False``
    means no reaction fired OR the save succeeded; either way the triggering
    cast proceeds exactly as if this function had never been called.

    Gates: the reactor must be able to pay for Counterspell at the readied
    level (``_cast_payable``) and be within its own ``range.value`` with
    line of sight. Another reactor's armed reaction is skipped, not
    consumed. One that is asked must also see the caster ("when you see a
    creature").
    """
    counterspell = get_lib_loader().get_spell("counterspell")
    if counterspell is None:
        return False
    actor_id = current.entity_id
    # A host's own content may give Counterspell no range in feet: then any distance will do.
    range_ft = _range_ft(counterspell.range)

    def _in_range(reactor: Combatant) -> bool:
        return range_ft is None or _id_reaches(live, reactor.entity_id, current.entity_id, range_ft)

    def _eligible(reactor: Combatant, pending: _PendingReaction) -> bool:
        return _readied_cast_eligible(live, reactor, pending) and _in_range(reactor)

    popped = _pop_pending_reaction(
        live, "cast_spell", triggering_actor_id=actor_id, eligible=_eligible
    )
    if popped is None:
        popped = next(
            (
                chosen
                for c in list(live.initiative)
                if _is_enemy(live, c.entity_id, actor_id)
                and _in_range(c)
                and _combatant_can_see(live, c, current)
                and (
                    chosen := _chosen_reaction(
                        live,
                        c.entity_id,
                        counterspell.slug,
                        trigger="cast_spell",
                        triggering_actor_id=actor_id,
                        triggering_spell_id=spell_id,
                    )
                )
            ),
            None,
        )
    if popped is None:
        return False
    reactor = _find_combatant(live, popped.owner_id)
    if reactor is None:
        return False
    save_activity = next((a for a in counterspell.activities if isinstance(a, SaveActivity)), None)
    if save_activity is None:
        return False

    # Counterspell is paid for whether or not it succeeds, only the
    # INTERRUPTED spell's slot is preserved, below.
    actx = _cast_as_reaction(live, reactor, counterspell, popped, [current])
    pre_event_count = len(live.event_log)
    resolve_activity(save_activity, actx, weapon=None)
    _sync_legendary_resistance(live, pre_event_count)
    save_events = [
        ev
        for ev in live.event_log[pre_event_count:]
        if isinstance(ev, SaveRolled) and ev.target_id == current.entity_id
    ]
    succeeded = save_events[-1].succeeded if save_events else True
    if succeeded:
        return False

    _emit(live, CastFailed(actor_id=actor_id, spell_id=spell_id, reason="countered"))
    return True
