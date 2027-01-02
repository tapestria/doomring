"""The refusals about whom or what an act aims at, and how far off it is."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from dnd5e_srd_data.schema.common import AttackActivity
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.attack import is_melee_attack
from dnd5e_engine.activities.conjuration import CONJURATION_ALLOWLIST, CONSTRUCTS
from dnd5e_engine.activities.teleport import TELEPORT_SPELLS
from dnd5e_engine.areas import is_choice
from dnd5e_engine.combat.aiming import (
    _attacks_of_cast,
    _cast_or_item_activities,
    _companion_cell,
    _counted_cast,
    _help_stabilizes,
    _is_dying,
    _item_activities,
    _item_reach_ft,
    _literal_int,
    _named_ids,
    _repels,
    _resolve_intent_activities,
    _spell_cast_by,
    _spell_from_item,
    _stabilizes,
    _teleport_of,
    _whose_text,
)
from dnd5e_engine.combat.area_aiming import (
    _AREA_INTENTS,
    _area_origin,
    _area_plan,
    _area_unaimed,
    _names_outside,
    _sculpts_around,
)
from dnd5e_engine.combat.conjurations import _is_free_cell, _sees_cell
from dnd5e_engine.combat.economy import _UNARMED_OPTIONS
from dnd5e_engine.combat.effects import _way_out_for_another
from dnd5e_engine.combat.features import (
    _BARDIC_INSPIRATION,
    _LAY_ON_HANDS_REMOVE_POISON,
    _inspiration_effect,
)
from dnd5e_engine.combat.intents import IntentRejectedError, PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_planning import _spell_reach_ft
from dnd5e_engine.combat.names import _ADDLE, _PUSH, _STUNNING_STRIKE, _TOPPLE, _FeatureInvocation
from dnd5e_engine.combat.roster import _current_actor, _current_stat_block_slug, _find_combatant
from dnd5e_engine.combat.targeting import (
    _condition_source_entity,
    _id_reaches,
    _in_range_with_los,
    _is_enemy,
    _monster_attack_range_ft,
    _target_distance_map,
    _weapon_attack_range_ft,
    _within_5_ft,
)
from dnd5e_engine.combat.turn_log import _goes_with, _last_hits
from dnd5e_engine.events import AttackFailed, CastFailed, CastFailedReason, CombatEvent
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import Condition, active_condition_names, is_condition_active
from dnd5e_engine.spell_clauses import (
    ITEMS_THAT_BIND,
    NOT_ON_THE_UNWILLING,
    can_affect,
    can_be_bound,
)
from dnd5e_engine.spellcasting import LEAPS_FT, follows_a_hit, only_on_its_caster
from dnd5e_engine.types.combat import Combatant


def _pc_attack_out_of_range(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True iff the PC attack would be rejected by the weapon-reach gate.

    Returns ``False`` when the gate doesn't apply (no target, no weapon
    id, unknown weapon, no extractable reach/range, or no tracked cell
    for one of the participants) — those cases fall through to the
    resolver, which then either synthesizes IR or returns empty.
    """
    if intent.target_id is None or not intent.weapon_id:
        return False
    weapon = get_lib_loader().get_weapon(intent.weapon_id)
    weapon_bands = _weapon_attack_range_ft(weapon)
    if weapon_bands is None:
        return False
    # SRD 5.2 §Range — the reject gate reads the MAX (long) band only; the
    # narrower normal/long distinction lives in ``_target_beyond_normal_range_map``
    # and is folded into a Disadvantage source (``attack.py``), never a reject.
    _normal_band, max_band = weapon_bands
    return not _id_reaches(live, actor_id, intent.target_id, max_band)


def _attack_out_of_range_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``AttackFailed(reason="out_of_range")`` when ``intent`` is a
    weapon-reach-gated attack; ``None`` otherwise. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``_resolve_player_intent``."""
    if intent.intent_type != "attack" or not _pc_attack_out_of_range(live, actor_id, intent):
        return None
    return AttackFailed(actor_id=actor_id, target_id=intent.target_id, reason="out_of_range")


_HARMFUL_ACTIVITY_KINDS: frozenset[str] = frozenset({"attack", "damage", "save"})


def _spell_is_harmful(spell: Spell) -> bool:
    """SRD 5.2 Charmed's "damaging abilities or magical effects" — a spell with
    any attack / damage / save activity. Heal- and utility-only spells are
    not restricted."""
    return any(a.kind in _HARMFUL_ACTIVITY_KINDS for a in spell.activities)


def _charmed_target_violation(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> str | None:
    """The charmer's id when ``intent`` would attack / harmfully target the
    creature that charmed ``current``; ``None`` otherwise (not charmed, unknown
    charmer, other target, beneficial spell, non-targeting intent)."""
    if intent.target_id is None or not is_condition_active(
        Condition.CHARMED, active_condition_names(current.conditions)
    ):
        return None
    charmer = _condition_source_entity(live, current, "charmed")
    if charmer is None or charmer != intent.target_id:
        return None
    if intent.intent_type == "attack":
        return charmer
    spell = _spell_cast_by(intent)
    if spell is not None and _spell_is_harmful(spell):
        return charmer
    return None


def _charmed_target_failure(
    live: _LiveCombat, actor_id: str, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The typed Charmed-target rejection (``AttackFailed`` / ``CastFailed``,
    reason ``target_is_charmer``) when ``intent`` would attack or harmfully
    target the charmer; ``None`` when the gate doesn't apply. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``_resolve_player_intent``."""
    charmer = _charmed_target_violation(live, current, intent)
    if charmer is None:
        return None
    if intent.intent_type == "attack":
        return AttackFailed(actor_id=actor_id, target_id=charmer, reason="target_is_charmer")
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="target_is_charmer")


def _help_target_invalid(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll: *"an enemy
    within 5 feet of you"*. True (reject) unless ``intent.target_id`` names a
    living combatant within 5 ft of ``actor_id``, using the same
    ``SpatialTopology.distance_ft`` measure ``_target_distance_map`` threads
    into attack resolution (Chebyshev on the grid backend)."""
    target_id = intent.target_id
    if not target_id:
        return True
    target = _find_combatant(live, target_id)
    if target is None or not target.is_alive or target.hp_current <= 0:
        return True
    return not _within_5_ft(live, actor_id, target_id)


def _reject_invalid_help_target(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Raise ``IntentRejectedError("target_invalid")`` for an out-of-range /
    dead / missing Help target; a no-op for every other intent type. Unlike
    a cast or attack, ``help`` has no dedicated ``...Failed`` event to emit,
    so an invalid target raises directly — mirrors the generic
    ``no_action_economy`` raise ``_action_economy_gate_failure`` uses for
    intents without a typed failure event of their own. Split out of
    ``_resolve_player_intent`` purely to keep that dispatcher's cyclomatic
    complexity under the lint ceiling."""
    if intent.intent_type != "help":
        return
    frees = _way_out_for_another(live, actor_id, intent) is not None
    if intent.spell_id is not None and not frees:
        raise IntentRejectedError(
            "target_invalid",
            f"help from actor_id={actor_id!r} ends no {intent.spell_id!r} on {intent.target_id!r}",
        )
    if (
        _help_target_invalid(live, actor_id, intent)
        and not _help_stabilizes(live, actor_id, intent)
        and not (frees and _within_5_ft(live, actor_id, intent.target_id))
    ):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} help target {intent.target_id!r} is not a living "
            "combatant within 5 ft",
        )


def _reject_invalid_unarmed_option_target(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> None:
    """Raise ``IntentRejectedError`` for a Grapple or a Shove of the actor itself
    (``"target_invalid"``) or of a missing or dead creature or one out of reach
    (``"out_of_range"`` for a Grapple, ``"target_invalid"`` for a Shove); a no-op for
    every other intent type.

    SRD 5.2 Unarmed Strike has the same 5-ft reach shape as Help's "an enemy
    within 5 feet of you", so this reuses ``_help_target_invalid``'s
    liveness/distance predicate; like Help, neither has a ``...Failed`` event of
    its own to emit."""
    option = intent.intent_type
    if option not in _UNARMED_OPTIONS:
        return
    at_itself = intent.target_id == actor_id
    if at_itself or _help_target_invalid(live, actor_id, intent):
        raise IntentRejectedError(
            "out_of_range" if option == "grapple" and not at_itself else "target_invalid",
            f"actor_id={actor_id!r} {option} target {intent.target_id!r} is not another "
            "living combatant within reach (5 ft)",
        )


def _area_target_failure(
    live: _LiveCombat,
    current: Combatant,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``target_invalid`` for an area the intent can't resolve, ``out_of_range``
    for one whose point of origin is out of its range or has no clear path to it,
    before anything is spent; ``None`` otherwise. One of the
    ``pre_resolution_gates``.

    - A Cone, Cube or Line with no aim: no ``direction``, no cell and no other
      named creature (SRD 5.2: it extends "in a direction its creator chooses").
    - A named cell that isn't on the map, or is blocked.
    - ``excluded_target_ids`` naming a creature not in the combat, or sent with
      an intent that resolves no area of your choice and none that the actor can
      sculpt (``_sculpts_around``), and is no Repelling Blast.
    - A counted area naming more creatures than it affects, one creature
      twice, a creature not in the combat, or one outside the area around a
      named cell.
    """
    if intent.intent_type not in _AREA_INTENTS:
        return None
    if intent.intent_type == "attack":
        if intent.excluded_target_ids is None:
            return None
        return AttackFailed(actor_id=actor_id, target_id=intent.target_id, reason="target_invalid")
    activities = _resolve_intent_activities(
        intent,
        feature_invocation,
        current,
        stat_block_slug=_current_stat_block_slug(live, actor_id),
    ).activities
    plan = _area_plan(intent, activities)
    in_combat = {c.entity_id for c in live.initiative}
    placed = (
        plan.template
        if plan is not None
        and (plan.places_template or (plan.placed_at_a_point and intent.target_zone_id is not None))
        else None
    )
    invalid = (
        (placed is not None and _area_unaimed(live, actor_id, intent, placed))
        or (
            intent.excluded_target_ids is not None
            and (
                not set(intent.excluded_target_ids) <= in_combat
                or not (
                    _repels(live, current, intent)
                    or (
                        plan is not None
                        and (
                            is_choice(plan.activity) or _sculpts_around(live, current, intent, plan)
                        )
                    )
                )
            )
        )
        or (
            plan is not None
            and plan.count is not None
            and (
                len(plan.named_ids) > plan.count
                or len(set(plan.named_ids)) != len(plan.named_ids)
                or not set(plan.named_ids) <= in_combat
                or (placed is not None and _names_outside(live, intent, plan, placed))
            )
        )
    )
    if invalid:
        reason: CastFailedReason = "target_invalid"
    elif (
        plan is not None
        and placed is not None
        and placed.anchor == "target"
        and plan.range_ft is not None
        and not _in_range_with_los(
            live.topology,
            live.actor_zone[actor_id],
            _area_origin(live, actor_id, intent, placed),
            plan.range_ft,
        )
    ):
        reason = "out_of_range"
    else:
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason=reason)


def _teleport_failure(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """Why a teleport can't lead to ``target_zone_id``, before anything is spent:
    ``target_invalid`` for a space off the map, blocked or occupied, or a companion
    who can't come along; ``out_of_range`` for one too far away or, where the text
    asks for it, out of sight. ``None`` otherwise.

    Dimension Door names what happens in an occupied space ("each take 4d6 Force
    damage, and the teleportation fails"). The map shows which spaces are, so the
    cast is refused instead. A spell that names no cell moves nobody."""
    if intent.intent_type not in ("cast_spell", "use_item", "use_feature"):
        return None
    activities = _resolve_intent_activities(intent, feature_invocation, current).activities
    teleport = _teleport_of(intent, activities)
    cell = intent.target_zone_id
    if teleport is None or (cell is None and intent.intent_type != "use_feature"):
        return None
    reason: CastFailedReason | None = None
    here = live.actor_zone[current.entity_id]
    if cell is None or not _is_free_cell(live, cell):
        reason = "target_invalid"
    elif not (
        _sees_cell(live, current, cell, teleport.range_ft)
        if teleport.seen
        else live.topology.within_range(here, cell, teleport.range_ft)
    ):
        reason = "out_of_range"
    elif teleport.takes_a_companion and intent.target_id not in (None, current.entity_id):
        companion = _find_combatant(live, intent.target_id or "")
        if (
            companion is None
            or not companion.is_alive
            or _is_enemy(live, current.entity_id, companion.entity_id)
            or not live.topology.within_range(here, live.actor_zone[companion.entity_id], 5)
            or _companion_cell(live, (current.entity_id, companion.entity_id), cell) is None
        ):
            reason = "target_invalid"
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=intent.spell_id or "", reason=reason)


def _bardic_inspiration_target_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a Bardic Inspiration on a
    creature already holding a die — SRD 5.2: "A creature can have only one
    Bardic Inspiration die at a time." ``_feature_target_failure`` refuses a
    missing, absent, dead or self target first. ``None`` otherwise."""
    if intent.feature_id != _BARDIC_INSPIRATION or intent.target_id is None:
        return None
    if _inspiration_effect(live, intent.target_id) is None:
        return None
    return CastFailed(actor_id=actor_id, spell_id="", reason="target_invalid")


def _reject_knock_out_not_melee(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> None:
    """SRD 5.2 Knocking Out a Creature works only "with a melee attack". An
    ``attack`` asking for it must resolve only melee attack activities at a
    distance where its weapon is not a ranged weapon nor a Thrown weapon
    beyond its reach (``activities.attack.is_melee_attack``, the rule the
    resolver applies to the damage), so no attack of it deals unpulled
    damage; a save-based rider after the hit is not an attack and is not
    pulled. A
    spell's own attack (a construct's repeat) is not a weapon swing and is
    refused too. Raises before anything is spent."""
    if intent.intent_type != "attack" or not intent.knock_out:
        return
    resolved = _resolve_intent_activities(
        intent,
        None,
        current,
        stat_block_slug=_current_stat_block_slug(live, current.entity_id),
    )
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    distance_ft = (
        _target_distance_map(live, current.entity_id, [target]).get(target.entity_id)
        if target is not None
        else None
    )
    # Every attack the intent resolves (a multiattack's Pistol as much as its
    # Scimitar) must be a melee attack: one that is not would deal its damage
    # unpulled.
    attacks = [a for a in resolved.activities if isinstance(a, AttackActivity)]
    melee = (
        intent.spell_id is None
        and bool(attacks)
        and all(is_melee_attack(a, resolved.fetched_weapon, distance_ft) for a in attacks)
    )
    if not melee:
        raise IntentRejectedError(
            "knock_out_not_melee",
            f"actor_id={current.entity_id!r}: only a melee attack can knock a creature out",
        )


def _stat_block_target_out_of_range(
    live: _LiveCombat, current: Combatant, target_id: str | None, activities: Sequence[Any]
) -> bool:
    """True iff ``target_id`` is beyond the stat-block attack's reach or range
    from ``current``, out of its line of sight or behind total cover — the
    monster path's reading of the action (``_monster_attack_range_ft``: an
    explicit ``ft`` range, else the attacker's melee reach). ``False`` with no
    target or an untracked position, as the weapon-reach gate does."""
    range_ft = _monster_attack_range_ft(activities, current.melee_reach_ft)
    if range_ft is None or target_id is None:
        return False
    return not _id_reaches(live, current.entity_id, target_id, range_ft)


def _item_out_of_range_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` when a ``use_item`` names someone, or a point,
    beyond the item's range or out of sight: the range of the spell it casts, else its
    activity's (``_item_reach_ft``). SRD 5.2 Acid: "Target one creature or object you can
    see within 20 feet of yourself". One of the ``pre_resolution_gates``."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    here = live.actor_zone.get(actor_id)
    if item is None or here is None:
        return None
    activities = _item_activities(item, intent.activity_id)
    spell = _spell_from_item(intent)
    if spell is not None and not activities[0].range.override:
        far = _spell_out_of_range(live, actor_id, intent, spell)
    else:
        reaches = [_item_reach_ft(item, activity) for activity in activities]
        if not reaches or None in reaches:
            return None
        named = [i for i in _named_ids(intent) if i != actor_id]
        aimed_at = [live.actor_zone[i] for i in named if i in live.actor_zone]
        if intent.target_zone_id is not None:
            aimed_at = [intent.target_zone_id]
        reach = max(ft for ft in reaches if ft is not None)
        far = any(not _in_range_with_los(live.topology, here, cell, reach) for cell in aimed_at)
    if not far:
        return None
    return CastFailed(actor_id=actor_id, spell_id="", reason="out_of_range")


def _spell_out_of_range(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    cast_spell_for_timing: Spell | None,
) -> bool:
    """SRD §Spell Range — return ``True`` if this is a targeted cast one of whose
    targets, or the point it names, lies beyond the spell's metric range.
    ``self``/``special`` ranges carry no metric distance and never gate, and an
    area's is to its point of origin alone, the first creature named. A
    conjuration and a teleport check the space they name themselves
    (``_construct_cast_failure``, ``_summon_placement``, ``_teleport_failure``),
    and a construct placed so has no range to its target: SRD 5.2 Spiritual
    Weapon's force "appears within range", and its target need only be "within 5
    feet of the force". Nor has an area at a named point to the creatures in it."""
    spell = cast_spell_for_timing
    if spell is None:
        return False
    range_ft = _spell_reach_ft(spell, _current_actor(live))
    caster_zone = live.actor_zone.get(actor_id)
    if range_ft is None or caster_zone is None:
        return False
    plan = _area_plan(intent, _cast_or_item_activities(intent, spell))
    placed = intent.target_zone_id is not None and (
        spell.slug in CONSTRUCTS or (plan is not None and plan.placed_at_a_point)
    )
    aimed_at = [
        live.actor_zone[i] for i in ([] if placed else _named_ids(intent)) if i in live.actor_zone
    ]
    if plan is not None:
        aimed_at = aimed_at[:1]
    if spell.slug in LEAPS_FT and aimed_at:
        first, *others = aimed_at
        return not _in_range_with_los(live.topology, caster_zone, first, range_ft) or any(
            not _in_range_with_los(live.topology, first, zone, LEAPS_FT[spell.slug])
            for zone in others
        )
    if (
        intent.target_zone_id is not None
        and spell.slug not in CONJURATION_ALLOWLIST
        and spell.slug not in TELEPORT_SPELLS
    ):
        aimed_at.append(intent.target_zone_id)
    return any(
        not _in_range_with_los(live.topology, caster_zone, zone, range_ft) for zone in aimed_at
    )


def _spell_out_of_range_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    cast_spell_for_timing: Spell | None,
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` when ``intent`` is a spell-range-
    gated cast; ``None`` otherwise. One of the ``pre_resolution_gates``
    failure-builders consumed by ``_resolve_player_intent``."""
    if intent.intent_type != "cast_spell" or not _spell_out_of_range(
        live, actor_id, intent, cast_spell_for_timing
    ):
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="out_of_range")


def _hellish_rebuke_target_invalid(current: Combatant, intent: PlayerIntent) -> bool:
    """SRD §Hellish Rebuke — return ``True`` if this is a Hellish Rebuke cast
    whose target is not the most-recent damager tracked on the caster."""
    return (
        intent.intent_type == "cast_spell"
        and intent.spell_id == "hellish-rebuke"
        and (current.last_damaged_by is None or intent.target_id != current.last_damaged_by)
    )


def _lacks_its_hit(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """Whether this is a spell that goes with a hit and its target was not just hit so
    by its caster."""
    spell = _spell_cast_by(intent)
    if spell is None or follows_a_hit(spell) is None:
        return False
    return not any(
        _named_ids(intent) == [hit.target_id] and _goes_with(spell, hit)
        for hit in _last_hits(live, actor_id)
    )


def _stabilizing_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed`` for a spell or kit that would make somebody Stable who isn't
    dying, or for a kit used on somebody out of reach."""
    if not _stabilizes(intent):
        return None
    reason: CastFailedReason = "target_invalid"
    if _is_dying(live, intent.target_id):
        if intent.intent_type == "cast_spell" or _within_5_ft(live, actor_id, intent.target_id):
            return None
        reason = "out_of_range"
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason=reason)


def _cast_target_invalid_failure(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for every pre-slot illegal
    cast target (Hellish Rebuke's fixed target, a smite without its hit, another
    creature for a spell that is on its caster only); ``None`` otherwise. An
    area's own refusals (an unaimed Cone/Line/Cube, exclusions) are
    ``_area_target_failure``'s, which covers every intent kind. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``_resolve_player_intent``."""
    spell = get_lib_loader().get_spell(intent.spell_id) if intent.spell_id else None
    others = (
        intent.intent_type == "cast_spell"
        and spell is not None
        and only_on_its_caster(spell)
        and any(i != actor_id for i in _named_ids(intent))
    )
    if not (
        others
        or _hellish_rebuke_target_invalid(current, intent)
        or _lacks_its_hit(live, actor_id, intent)
    ):
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="target_invalid")


# SRD 5.2 Lay on Hands: "you can touch a creature". Its corpus activities give
# a Self range with a creature target, so the touch is read from the feature.
_TOUCH_FEATURES: Final[frozenset[str]] = frozenset({"lay-on-hands"})

# The resolved feature activities that act on one creature the intent names,
# mapped to whether that creature may be the user. SRD 5.2 Divine Spark: "you
# point your Holy Symbol at another creature"; Bardic Inspiration: "you can
# inspire another creature"; Lay on Hands: "you can touch a creature (which
# could be yourself)". Flurry of Blows names its creatures with each strike.
_CREATURE_TARGET_ACTIVITIES: Final[Mapping[tuple[str, str], bool]] = {
    ("bardic-inspiration", "dnd5eactivity000"): False,
    ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"): False,
    ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"): False,
    _STUNNING_STRIKE: False,
    _ADDLE: False,
    _PUSH: False,
    _TOPPLE: False,
    ("lay-on-hands", "gXZh9aGHcywV9huC"): True,
    _LAY_ON_HANDS_REMOVE_POISON: True,
}
# SRD 5.2 Bardic Inspiration: "another creature within 60 feet of yourself who
# can see or hear you": a creature that hears the bard needs no line of sight.
_HEARD_FEATURES: Final[frozenset[str]] = frozenset({_BARDIC_INSPIRATION})


def _feature_target_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` when a resolved feature activity
    that acts on one named creature (``_CREATURE_TARGET_ACTIVITIES``) names
    none, one not in this combat, a dead one, or its user where the SRD says
    "another creature". ``None`` otherwise."""
    if feature_invocation is None or intent.feature_id is None:
        return None
    allows_self = _CREATURE_TARGET_ACTIVITIES.get(
        (intent.feature_id, feature_invocation.activities[0].id)
    )
    if allows_self is None:
        return None
    target_id = intent.target_id
    if (
        target_id is None
        or _find_combatant(live, target_id) is None
        or target_id in live.dead_ids
        or (target_id == actor_id and not allows_self)
    ):
        return CastFailed(actor_id=actor_id, spell_id="", reason="target_invalid")
    return None


def _feature_out_of_range_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` when a feature activity's named
    target, another creature, lies beyond the activity's range: its feet, or 5
    feet for Touch (SRD 5.2 Lay on Hands: "you can touch a creature"; Divine
    Spark: "another creature you can see within 30 feet of yourself"), in line
    of sight, except for a creature that need only hear the user
    (``_HEARD_FEATURES``). Self and area activities carry no such range.
    ``None`` otherwise."""
    if feature_invocation is None or intent.target_id is None or intent.target_id == actor_id:
        return None
    activity_range = feature_invocation.activities[0].range
    if activity_range.units == "touch" or intent.feature_id in _TOUCH_FEATURES:
        range_ft = 5
    elif activity_range.units == "ft" and _literal_int(activity_range.value or "") is not None:
        range_ft = int(activity_range.value or 0)
    else:
        return None
    origin = live.actor_zone.get(actor_id)
    target = live.actor_zone.get(intent.target_id)
    if origin is None or target is None:
        return None
    if intent.feature_id in _HEARD_FEATURES:
        if live.topology.within_range(origin, target, range_ft):
            return None
    elif _in_range_with_los(live.topology, origin, target, range_ft):
        return None
    return CastFailed(actor_id=actor_id, spell_id="", reason="out_of_range")


def _over_count_targets_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a cast whose resolving
    activity carries ``target.affects.count`` (Magic Missile darts, Hold
    Person's extra Humanoids) and that names more creatures than it affects or
    one not in the combat, or one of them twice where each is affected once, else
    ``None``. An item that casts a count-bearing
    spell (a Wand of Magic Missiles) is checked the same way, against the spell
    its one activity casts at the level its charges buy. One of
    ``_resolve_player_intent``'s ``pre_resolution_gates``: nothing is spent, and
    ``_count_scaled_targets`` later assumes the names are good."""
    if intent.intent_type == "cast_spell" and intent.spell_id:
        spell = get_lib_loader().get_spell(intent.spell_id)
        activities = list(spell.activities) if spell is not None else []
    elif intent.intent_type == "use_item":
        spell = None
        activities = _resolve_intent_activities(intent, None, current).activities
    else:
        return None
    n = _attacks_of_cast(current, intent, activities, spell)
    counted = _counted_cast(intent, activities, spell)
    ids = _named_ids(intent)
    if n is None and counted is not None:
        n = counted[1]
        if counted[0].kind != "damage" and len(set(ids)) < len(ids):
            n = 0  # A dart may strike again who was struck; a blessing comes once.
    if n is None:
        return None
    live_ids = {c.entity_id for c in live.initiative}
    if len(ids) <= n and all(i in live_ids for i in ids):
        return None
    return CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="target_invalid"
    )


def _binding_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for Manacles or a Chain on nobody, or on a
    creature that nothing holds yet. One of the ``pre_resolution_gates``."""
    if (
        intent.intent_type != "use_item"
        or (intent.item_id, intent.activity_id) not in ITEMS_THAT_BIND
    ):
        return None
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    if target is not None and can_be_bound(target):
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason="target_invalid")


def _wrong_creature_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a creature that the spell or item can do
    nothing to (``spell_clauses.ONLY_ON``), and for an enemy where the spell affects only the
    willing (SRD 5.2 Sequester). One of the ``pre_resolution_gates``."""
    if intent.intent_type not in ("cast_spell", "use_item"):
        return None
    texts = (
        _whose_text(intent),
        intent.item_id or "",
        f"{intent.item_id}:{intent.activity_id}",
    )
    named = [c for c in live.initiative if c.entity_id in _named_ids(intent)]
    for creature in named:
        unwilling = NOT_ON_THE_UNWILLING.intersection(texts) and _is_enemy(
            live, current.entity_id, creature.entity_id
        )
        if unwilling or not all(can_affect(slug, creature) for slug in texts):
            return CastFailed(
                actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="target_invalid"
            )
    return None
