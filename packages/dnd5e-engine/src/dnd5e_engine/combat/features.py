"""What a class feature does when it is used."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final, Literal

from dnd5e_srd_data.schema.common import SaveActivity
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.activities.scale import feature_owners
from dnd5e_engine.combat.conjurations import _end_wild_shape
from dnd5e_engine.combat.economy import _ATTACK_REPLACING_ACTIVITIES, _DAMAGE_RESISTANCE_TRAIT
from dnd5e_engine.combat.effects import _drop_concentration, _expire_effect, _remove_condition
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.names import (
    _ADDLE,
    _HEIGHTENED_FOCUS,
    _OPEN_HAND,
    _PATIENT_DEFENSE_POINT,
    _POOL_OF,
    _PUSH,
    _RAGE_FEATURE,
    _SACRED_WEAPON,
    _SEAR_UNDEAD,
    _STEADY_AIM,
    _STEP_OF_THE_WIND_POINT,
    _STUNNED_EFFECT_REF,
    _STUNNING_STRIKE,
    _TOPPLE,
    _TURN_UNDEAD,
    _WILD_SHAPE_FEATURE,
    _FeatureInvocation,
)
from dnd5e_engine.combat.resources import (
    _feature_activity_cost,
    _scales_by_amount,
    _take_spell_slot,
)
from dnd5e_engine.combat.roster import (
    _SACRED_WEAPON_EFFECT_ID,
    _SACRED_WEAPON_FLAG,
    _class_levels,
    _current_actor,
    _dashed_movement,
    _feature_use_cap,
    _feature_use_spent,
    _find_combatant,
    _granted_feature_slugs,
    _increment_feature_use,
    _is_wild_shaped,
    _live_effect,
    _rage_effect,
    _scale_values_of,
    _update_combatant,
    _uses_roll_data,
)
from dnd5e_engine.events import CastFailedReason, DashTaken, EffectApplied, TempHpApplied
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.character import leveled_feature_slugs
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectDuration, EffectSource

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


_SUPREME_HEALING: Final = "supreme-healing"
_CHANNEL_DIVINITY_CLERIC: Final = "channel-divinity-cleric"


def _heals_at_most(
    caster: Combatant, spell: Spell | None, slot_spent: int | None, feature_id: str | None
) -> bool:
    """Whether the dice of this healing or these Temporary Hit Points all show their highest
    number: SRD 5.2 Supreme Healing, "with a spell or Channel Divinity", and Fiendish Vigor
    for the False Life it lets a Warlock cast without a slot."""
    if spell is None and feature_id != _CHANNEL_DIVINITY_CLERIC:
        return False
    vigor = (
        spell is not None
        and spell.slug == "false-life"
        and spell.slug in caster.at_will_casts
        and not slot_spent
    )
    return vigor or _SUPREME_HEALING in _granted_feature_slugs(caster)


_POTENT_CANTRIP: Final = "potent-cantrip"

_DISCIPLE_OF_LIFE: Final = "disciple-of-life"
_BLESSED_HEALER: Final = "blessed-healer"

# The kinds of a ``special``-activation activity that costs nothing: it only
# marks or grants (Action Surge's extra action, Sacred Weapon's enchantment).
# Brutal Strike's ``special`` damage rides a Reckless Attack hit; invoked on its
# own it has no attack to ride, so it keeps the Action a feature use costs
# rather than dealing its 1d10 for free, again and again.
_FREE_SPECIAL_ACTIVITY_KINDS: Final[frozenset[str]] = frozenset({"utility", "enchant"})


def _record_rage_extension(
    live: _LiveCombat, actor_id: str, feature_invocation: _FeatureInvocation | None
) -> None:
    """Mark a committed Bonus-Action Rage extension for this turn's
    ``engine:rage-extension`` hook; a no-op for every other intent."""
    if feature_invocation is not None and feature_invocation.extends_rage:
        live.rage_bonus_extensions.add(actor_id)


def _end_concentration_on_rage(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> None:
    """SRD 5.2 Rage: "No Concentration or Spells. You can't maintain
    Concentration, and you can't cast spells." A committed Rage that starts
    (not one that extends a Rage already running) ends the barbarian's
    Concentration, and with it any spell it readied: Concentration holds a
    readied spell, and every armed reaction releases a spell, which a raging
    creature can't cast. A no-op for every other intent."""
    if (
        intent.feature_id == _RAGE_FEATURE
        and feature_invocation is not None
        and not feature_invocation.extends_rage
    ):
        _drop_concentration(live, actor_id)
        live.pending_reactions[:] = [r for r in live.pending_reactions if r.owner_id != actor_id]


def _leave_wild_shape(
    live: _LiveCombat, actor_id: str, feature_invocation: _FeatureInvocation | None
) -> None:
    """End the form of a committed Bonus-Action Wild Shape leave; a no-op for
    every other intent."""
    if feature_invocation is not None and feature_invocation.leaves_form:
        _end_wild_shape(live, actor_id, "remove_ieffect")


# Activations that take a minute or longer, or happen at a rest: SRD 5.2
# Magical Cunning's "esoteric rite for 1 minute", Arcane Recovery's "When you
# finish a Short Rest". No combat round holds them.
_OUT_OF_COMBAT_ACTIVATIONS: Final[frozenset[str]] = frozenset(
    {"minute", "hour", "day", "shortRest", "longRest"}
)

# The feature activities ``use_feature`` resolves, as (feature, Foundry
# activity id): each one does what its SRD 5.2 text says, which
# ``tests/test_feature_activity_conformance.py`` proves against SRD values.
# Every other feature activity is refused, with ``unsupported_activity``,
# before anything is spent; ``BACKLOG.md`` records why for each group.
# ``resolved_feature_activities`` publishes it, with Cunning Action's activities
# (``_CUNNING_ACTION_ACTIVITIES``), which run as their standard actions.
_RESOLVED_FEATURE_ACTIVITIES: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("action-surge", "jtpVG47zPBUI0CZ5"),
        ("bardic-inspiration", "dnd5eactivity000"),  # Inspire
        ("breath-weapon", "dxCRYmNSSGp6L2yh"),  # Cone
        ("breath-weapon", "iyK44COq6gbdbkc2"),  # Line
        ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"),  # Divine Spark: Heal
        ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"),  # Divine Spark: Save
        ("clouds-jaunt", "t4npBWLqABsnPZwL"),
        ("font-of-magic", "rYDgagyWjp6f3jtO"),  # Regain Spell Slot
        ("font-of-magic", "qAphJay1yKd7VWxH"),  # Regain Sorcery Points
        ("fast-hands", "G2QVu7o56FSQvuhy"),  # Sleight of Hand
        ("lay-on-hands", "gXZh9aGHcywV9huC"),  # Heal
        ("lay-on-hands", "K6UeXQwTyDHWvis8"),  # Remove Poison
        ("monks-focus", "2ghJTBhilLrFn9xT"),  # Flurry of Blows
        _PATIENT_DEFENSE_POINT,
        _STEP_OF_THE_WIND_POINT,
        _STEADY_AIM,
        _SACRED_WEAPON,
        _STUNNING_STRIKE,
        _TURN_UNDEAD,
        _ADDLE,
        _PUSH,
        _TOPPLE,
        ("rage", "dnd5eactivity000"),
        ("second-wind", "zumaUC11cpntqme1"),
        ("wholeness-of-body", "CoatPmjognJHbfZ6"),
        ("wild-shape", "FsDnynyqno8XNHgf"),
    }
)


def _feature_spellcasting_ability(caster: Combatant, feature_id: str) -> str | None:
    """The spellcasting ability of the class that grants ``feature_id``: SRD 5.2
    Channel Divinity, "If a Channel Divinity effect requires a saving throw, the
    DC equals the spell save DC from this class's Spellcasting feature". A
    subclass feature reads its class's. ``None`` for a species feature or a
    class without Spellcasting."""
    loader = get_lib_loader()
    owners = feature_owners(
        classes=_class_levels(caster),
        subclass_slug=caster.subclass_slug,
        species_slug=caster.species_slug,
        level=caster.character_level,
        loader=loader,
    )
    for slug, doc, level in owners:
        if feature_id not in leveled_feature_slugs([(doc, level)]):
            continue
        cls = loader.get_class(getattr(doc, "class_identifier", None) or slug)
        if cls is not None and cls.spellcasting.ability:
            return cls.spellcasting.ability
    return None


def _resolve_feature_invocation(
    caster: Combatant,
    feature_id: str,
    activity_id: str | None,
    *,
    pool_points: int | None,
    slot_level: int | None,
    raging: bool,
    leaving_form: bool,
) -> _FeatureInvocation | CastFailedReason:
    """Resolve a USE_FEATURE intent to its single concrete activity, or to the
    reason it is refused.

    Applies the REPERTOIRE GATE (class / subclass / species ``granted_features``
    at/below the caster's level) and the SINGLE-ACTIVITY contract. Refuses —
    after a loud, tracked warning — a feature out of repertoire or absent from
    the lib (``feature_not_granted``) and one with no typed activities
    (``no_feature_activity``); the caller emits the ``CastFailed`` before any
    action-economy budget is consumed.

    A multi-activity feature is a repertoire of ALTERNATIVES (Channel Divinity:
    Divine Spark Heal vs Save vs Turn Undead). When ``activity_id`` names one of
    them, resolve EXACTLY that activity; when it is absent or names none of them,
    refuse (``activity_not_selected``; never guess).

    An activity no combat round holds (``_OUT_OF_COMBAT_ACTIVATIONS``) refuses
    ``not_in_combat``; any other activity outside ``_RESOLVED_FEATURE_ACTIVITIES``
    refuses ``unsupported_activity``.

    Rage / Second Wind activate as a Bonus Action (``activation.type ==
    "bonus"``); that does NOT end the turn, so the actor may rage then swing on
    the same turn. ``raging``: the caster already has a live Rage (see
    ``_FeatureInvocation.extends_rage``). ``leaving_form``: the caster is in a
    Wild Shape form and names none (see ``_FeatureInvocation.leaves_form``).
    """
    if feature_id not in _granted_feature_slugs(caster):
        _LOGGER.warning(
            "feature_not_in_repertoire feature_id=%s class_slug=%s subclass_slug=%s "
            "species_slug=%s level=%d",
            feature_id,
            caster.class_slug,
            caster.subclass_slug,
            caster.species_slug,
            caster.character_level,
        )
        return "feature_not_granted"
    feature = get_lib_loader().get_feature(feature_id)
    if feature is None:
        _LOGGER.warning("feature_not_in_lib feature_id=%s", feature_id)
        return "feature_not_granted"
    all_activities = list(feature.activities)
    if not all_activities:
        _LOGGER.warning("class_feature_no_typed_activities feature_id=%s", feature_id)
        return "no_feature_activity"
    selected = all_activities[0]
    if len(all_activities) > 1:
        # Repertoire of ALTERNATIVES — resolve the caller-selected activity, or
        # refuse with a loud, tracked warning when no valid selection is supplied
        # (firing all of them is wrong; guessing one is worse).
        chosen = next((a for a in all_activities if a.id == activity_id), None)
        if chosen is None:
            _LOGGER.warning(
                "feature_multi_activity_selection_deferred feature_id=%s count=%d activity_id=%s",
                feature_id,
                len(all_activities),
                activity_id,
            )
            return "activity_not_selected"
        selected = chosen
    activation = getattr(selected.activation, "type", None)
    if activation in _OUT_OF_COMBAT_ACTIVATIONS:
        return "not_in_combat"
    if (feature_id, selected.id) not in _RESOLVED_FEATURE_ACTIVITIES:
        _LOGGER.warning(
            "feature_activity_unsupported feature_id=%s activity_id=%s", feature_id, selected.id
        )
        return "unsupported_activity"
    scaling_value = (pool_points or 1) if _scales_by_amount(selected) else None
    # The per-rest cap resolves against the caster's real ScaleValue map, so a
    # ``@scale.*`` maximum (Second Wind's ``@scale.fighter.second-wind``, 3 at
    # Fighter 5) gives its level-scaled cap rather than a conservative floor.
    scale_values = _scale_values_of(caster)
    pool = next(
        (_POOL_OF[t.target] for t in selected.consumption.targets if t.target in _POOL_OF), None
    )
    capped = get_lib_loader().get_feature(pool) if pool else feature
    invocation = _FeatureInvocation(
        activities=[selected],
        # Rage's melee damage bonus and resistances ride a PassiveEffect on the
        # feature; threading it lets the UtilityActivity's effect rider resolve
        # to a runtime ActiveEffect.
        passive_effects=list(feature.passive_effects),
        effect_source=EffectSource(kind="feature", id=feature.slug, name=feature.name),
        is_bonus_action=activation == "bonus",
        is_free_action=(activation == "special" and selected.kind in _FREE_SPECIAL_ACTIVITY_KINDS)
        or (feature_id, selected.id) == _FONT_OF_MAGIC_CONVERT
        # Part of the hit it follows.
        or feature_id in (_STUNNING_STRIKE[0], _OPEN_HAND),
        use_cap=_feature_use_cap(capped, _uses_roll_data(caster, scale_values)),
        pool=pool,
        use_cost=_feature_activity_cost(all_activities, selected, scaling_value=scaling_value),
        scaling_value=scaling_value,
        spellcasting_ability=_feature_spellcasting_ability(caster, feature_id),
    )
    if (feature_id, selected.id) == _STUNNING_STRIKE:
        assert isinstance(selected, SaveActivity)
        stunned = [e for e in selected.effects if e.id == _STUNNED_EFFECT_REF]
        invocation = replace(
            invocation,
            activities=[selected.model_copy(update={"effects": stunned})],
            passive_effects=[e for e in feature.passive_effects if e.id == _STUNNED_EFFECT_REF],
        )
    if (feature_id, selected.id) == _TURN_UNDEAD:
        assert isinstance(selected, SaveActivity)
        invocation = replace(invocation, activities=[_turn_undead(caster, selected)])
    if (feature_id, selected.id) == _FONT_OF_MAGIC_CREATE:
        # A slot the table refuses costs nothing here: ``_feature_activity_failure``
        # refuses it, as ``invalid_slot_level``, before anything is spent.
        invocation = replace(invocation, use_cost=_font_of_magic_slot_cost(caster, slot_level) or 0)
    elif (feature_id, selected.id) == _FONT_OF_MAGIC_CONVERT:
        # The conversion regains points (``_apply_feature_resources``); it spends none.
        invocation = replace(invocation, use_cost=0)
    if raging and feature_id == _RAGE_FEATURE:
        # SRD 5.2 Rage: "Take a Bonus Action to extend your Rage." Already
        # raging, the invocation extends it: the Bonus Action, no use, nothing
        # applied.
        return replace(invocation, use_cost=0, extends_rage=True)
    if leaving_form and feature_id == _WILD_SHAPE_FEATURE:
        return replace(invocation, use_cost=0, leaves_form=True)
    return invocation


def _turn_undead(cleric: Combatant, activity: SaveActivity) -> SaveActivity:
    """SRD 5.2 Turn Undead: "Each Undead of your choice within 30 feet of you". Only
    Sear Undead's activity carries that area in the dataset, so it is read from there,
    and for a cleric who has Sear Undead its damage too: "a number of d8s equal to your
    Wisdom modifier (minimum of 1d8)", in full to each Undead that fails."""
    sear = get_lib_loader().get_feature(_SEAR_UNDEAD)
    assert sear is not None
    area = sear.activities[0]
    assert isinstance(area, SaveActivity)
    update: dict[str, Any] = {"target": area.target, "range": area.range}
    if _SEAR_UNDEAD in _granted_feature_slugs(cleric):
        dice = f"{max(1, ability_modifier_of(cleric, 'wis'))}d8"
        [part] = area.damage.parts
        custom = part.custom.model_copy(update={"formula": dice})
        parts = [part.model_copy(update={"custom": custom})]
        update["damage"] = area.damage.model_copy(update={"parts": parts})
    return activity.model_copy(update=update)


def _intent_feature_invocation(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent
) -> _FeatureInvocation | CastFailedReason:
    """``_resolve_feature_invocation`` for the feature ``intent`` names, with
    what ``caster``'s live state says of its Rage and its form. A Stunning
    Strike on a creature immune to Stunned keeps its save and carries no effect:
    SRD 5.2 Immunity, "it doesn't affect you in any way"."""
    invocation = _resolve_feature_invocation(
        caster,
        intent.feature_id or "",
        intent.activity_id,
        pool_points=intent.pool_points,
        slot_level=intent.slot_level,
        raging=_rage_effect(live, caster.entity_id) is not None,
        leaving_form=intent.form_id is None and _is_wild_shaped(live, caster.entity_id),
    )
    if intent.feature_id == _STUNNING_STRIKE[0] and intent.target_id:
        target = _find_combatant(live, intent.target_id)
        if (
            not isinstance(invocation, str)
            and target is not None
            and is_condition_immune(target, "stunned")
        ):
            bare = [a.model_copy(update={"effects": []}) for a in invocation.activities]
            return replace(invocation, activities=bare)
    return invocation


# SRD 5.2 Bardic Inspiration. The die a creature holds is the "Inspired" effect
# the Inspire activity applies to it (id from its name, origin
# ``cast:inspired:<bard>``).
_BARDIC_INSPIRATION: Final = "bardic-inspiration"
_INSPIRED_EFFECT_ID: Final = "effect:inspired"
_INSPIRED_ORIGIN_PREFIX: Final = "cast:inspired:"


def _inspiration_effect(live: _LiveCombat, entity_id: str) -> ActiveEffect | None:
    """The Bardic Inspiration die ``entity_id`` holds — SRD 5.2: "A creature can
    have only one Bardic Inspiration die at a time."""
    return _live_effect(live, entity_id, _INSPIRED_EFFECT_ID)


def _granted_die(live: _LiveCombat, holder: Combatant) -> str | None:
    """The Bardic Inspiration die ``holder`` can roll, as ``"1d6"`` … ``"1d12"``.

    It is "one of your Bardic Inspiration dice": the granting bard's
    ``@scale.bard.inspiration`` at its Bard level, read now. A die whose bard is
    not in this combat cannot be sized, so it is not redeemable (``None``, like
    no die at all).
    """
    effect = _inspiration_effect(live, holder.entity_id)
    if effect is None:
        return None
    bard = _find_combatant(live, effect.origin.removeprefix(_INSPIRED_ORIGIN_PREFIX))
    if bard is None:
        return None
    die = _scale_values_of(bard).get("bard.inspiration.die")
    return f"1{die}" if isinstance(die, str) else None


def _redeemed_die(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> str | None:
    """The die this ``attack`` asks to roll on a miss (``redeem_granted_die``);
    ``None`` when it asks for none, and for every other intent type."""
    if intent.intent_type != "attack" or intent.redeem_granted_die is None:
        return None
    return _granted_die(live, attacker)


# SRD 5.2 Font of Magic, as (feature, activity id): "Creating Spell Slots. As a
# Bonus Action, you can transform unexpended Sorcery Points into one spell
# slot" and "Converting Spell Slots to Sorcery Points. You can expend a spell
# slot to gain a number of Sorcery Points equal to the slot's level (no action
# required)."
_FONT_OF_MAGIC: Final = "font-of-magic"
_FONT_OF_MAGIC_CREATE: Final = (_FONT_OF_MAGIC, "rYDgagyWjp6f3jtO")
_FONT_OF_MAGIC_CONVERT: Final = (_FONT_OF_MAGIC, "qAphJay1yKd7VWxH")
# The Creating Spell Slots table: slot level -> (Sorcery Point cost, minimum
# Sorcerer level). "You can create a spell slot no higher than level 5."
_FONT_OF_MAGIC_SLOTS: Final[Mapping[int, tuple[int, int]]] = {
    1: (2, 2),
    2: (3, 3),
    3: (5, 5),
    4: (6, 7),
    5: (7, 9),
}
# SRD 5.2 Lay on Hands: "You can also expend 5 Hit Points from the pool of
# healing power to remove the Poisoned condition from the creature".
_LAY_ON_HANDS_REMOVE_POISON: Final = ("lay-on-hands", "K6UeXQwTyDHWvis8")


def _font_of_magic_slot_cost(caster: Combatant, slot_level: int | None) -> int | None:
    """Sorcery Points a slot of ``slot_level`` costs ``caster``, or ``None``
    when the Creating Spell Slots table lacks the level or ``caster``'s
    Sorcerer level is below its minimum."""
    cost, min_level = _FONT_OF_MAGIC_SLOTS.get(slot_level or 0, (0, 0))
    if not cost or _class_levels(caster).get("sorcerer", 0) < min_level:
        return None
    return cost


def _imbue_weapon(live: _LiveCombat, actor_id: str, weapon_id: str) -> None:
    """SRD 5.2 Sacred Weapon, "For 10 minutes or until you use this feature
    again". The weapon's light and ending it early are not modelled."""
    older = _live_effect(live, actor_id, _SACRED_WEAPON_EFFECT_ID)
    if older is not None:
        _expire_effect(live, older, "remove_ieffect")
    _emit(
        live,
        EffectApplied(
            effect=ActiveEffect(
                id=_SACRED_WEAPON_EFFECT_ID,
                name="Sacred Weapon",
                origin=f"cast:sacred_weapon:{actor_id}",
                target_id=actor_id,
                duration=ActiveEffectDuration(rounds=100),
                flags={_SACRED_WEAPON_FLAG: weapon_id},
                source=EffectSource(kind="feature", id=_SACRED_WEAPON[0], name="Sacred Weapon"),
            )
        ),
    )


def _offered_damage_types(activity: Any) -> tuple[str, ...]:
    """The types a feature activity's damage offers a choice between (Divine
    Spark's Necrotic or Radiant, Breath Weapon's five); empty when it deals one
    type or none."""
    damage = getattr(activity, "damage", None)
    for part in getattr(damage, "parts", None) or ():
        if len(part.types) > 1:
            return tuple(part.types)
    return ()


def _feature_damage_type(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> str | None | Literal[False]:
    """The damage type a feature activity deals when its damage offers a choice:
    the Draconic Ancestry in ``current.chosen_traits`` for Breath Weapon ("the
    type determined by your Draconic Ancestry trait"), else
    ``intent.damage_type``; ``None`` for the data's first type. ``False`` when
    the intent names a type the activity does not offer or one other than the
    ancestry."""
    if feature_invocation is None:
        return None
    offered = _offered_damage_types(feature_invocation.activities[0])
    if not offered:
        return None if intent.damage_type is None else False
    ancestry = None
    if (intent.feature_id, intent.activity_id) in _ATTACK_REPLACING_ACTIVITIES:
        ancestry = next(
            (t for t in offered if f"{_DAMAGE_RESISTANCE_TRAIT}{t}" in current.chosen_traits),
            None,
        )
    if intent.damage_type is not None and (
        intent.damage_type not in offered or ancestry not in (None, intent.damage_type)
    ):
        return False
    return ancestry or intent.damage_type


def _feature_damage_type_choices(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> dict[str, str]:
    """``ActivityResolutionContext.damage_type_choices`` for a feature activity:
    its id to ``_feature_damage_type``'s type; empty otherwise."""
    chosen = _feature_damage_type(current, intent, feature_invocation)
    if feature_invocation is None or not isinstance(chosen, str):
        return {}
    return {feature_invocation.activities[0].id: chosen}


# Feature heals with a floor in their SRD 5.2 text, as (feature, activity id)
# -> the fewest Hit Points regained. Wholeness of Body: "(minimum of 1 Hit
# Point regained)".
_FEATURE_HEALING_MINIMUMS: Final[Mapping[tuple[str, str], int]] = {
    ("wholeness-of-body", "CoatPmjognJHbfZ6"): 1,
}


def _feature_healing_minimums(
    intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> dict[str, int]:
    """``ActivityResolutionContext.healing_minimums`` for a feature activity
    with a floor in ``_FEATURE_HEALING_MINIMUMS``; empty otherwise."""
    if feature_invocation is None or intent.feature_id is None:
        return {}
    activity_id = feature_invocation.activities[0].id
    minimum = _FEATURE_HEALING_MINIMUMS.get((intent.feature_id, activity_id))
    return {} if minimum is None else {activity_id: minimum}


def _apply_feature_resources(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """Commit what a feature activity does to slots, pools and conditions,
    which no activity kind resolves; a no-op for every other intent.

    * Font of Magic: a created slot joins the Spellcasting pool (its points were
      the invocation's ``use_cost``); a converted slot is expended, and its
      level in Sorcery Points is regained, no more than were expended.
    * Lay on Hands, Remove Poison: the target's Poisoned condition ends.
    * Patient Defense and Step of the Wind with a Focus Point
      (``_take_monks_focus``).
    * Steady Aim: Advantage on the next attack roll of the turn, and Speed 0.
    """
    actor_id = current.entity_id
    selected = (intent.feature_id, intent.activity_id)
    if selected in (_PATIENT_DEFENSE_POINT, _STEP_OF_THE_WIND_POINT):
        _take_monks_focus(live, actor_id, patient=selected == _PATIENT_DEFENSE_POINT)
        return
    if intent.feature_id == _STUNNING_STRIKE[0]:
        _update_combatant(live, actor_id, stunning_strike_used_this_turn=True)
        return
    if intent.feature_id == _OPEN_HAND:
        _update_combatant(live, actor_id, open_hand_on=None)
        return
    if intent.feature_id == _SACRED_WEAPON[0]:
        _imbue_weapon(live, actor_id, intent.weapon_id or "")
        return
    if intent.feature_id == _STEADY_AIM[0]:
        _update_combatant(live, actor_id, steady_aim=True, speed_held=True, movement_remaining=0)
        return
    if selected == _FONT_OF_MAGIC_CREATE and intent.slot_level is not None:
        pool = live.spell_slots_by_entity.setdefault(actor_id, {})
        pool[intent.slot_level] = int(pool.get(intent.slot_level, 0)) + 1
    elif selected == _FONT_OF_MAGIC_CONVERT and intent.slot_level is not None:
        _take_spell_slot(live, actor_id, intent.slot_level)
        spent = _feature_use_spent(live, actor_id, _FONT_OF_MAGIC)
        _increment_feature_use(live, actor_id, _FONT_OF_MAGIC, -min(spent, intent.slot_level))
    elif selected == _LAY_ON_HANDS_REMOVE_POISON and intent.target_id:
        _remove_condition(live, intent.target_id, "poisoned")


def _take_monks_focus(live: _LiveCombat, actor_id: str, *, patient: bool) -> None:
    """SRD 5.2 Monk's Focus, with a Focus Point, as one Bonus Action. Patient
    Defense: "both the Disengage and the Dodge actions". Step of the Wind: "both
    the Disengage and Dash actions". Heightened Focus adds to Patient Defense
    "Temporary Hit Points equal to two rolls of your Martial Arts die"; taking a
    creature along with Step of the Wind, and the doubled jump, are not
    modelled."""
    _update_combatant(live, actor_id, disengaging_this_turn=True)
    monk = _current_actor(live)
    if patient:
        _update_combatant(live, actor_id, dodging=True)
        die = _scale_values_of(monk).get("monk.die")
        if isinstance(die, str) and _HEIGHTENED_FOCUS in _granted_feature_slugs(monk):
            two = roll_expr(f"2{die}" if die.startswith("d") else die, live.rng)
            _emit(live, TempHpApplied(target_id=actor_id, amount=two))
        return
    movement = _dashed_movement(live, monk)
    _update_combatant(live, actor_id, movement_remaining=movement)
    live.dashes_this_turn += 1
    _emit(
        live,
        DashTaken(
            actor_id=actor_id,
            doubled_movement_remaining=movement,
            budget_consumed="bonus_action",
        ),
    )
