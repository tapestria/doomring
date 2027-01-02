"""What the live fight gives to the context an Activity resolves in."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from dnd5e_srd_data.schema.item import Weapon

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.activities.conjuration import UNSUMMONED_ROLL_DATA, enchant_weapon
from dnd5e_engine.combat.aiming import _martial_arts_active
from dnd5e_engine.combat.effect_projection import _on_hit_extra_damage, _shown_up_by, _what_wards
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.names import _HUNTERS_MARK
from dnd5e_engine.combat.roster import (
    _class_levels,
    _current_stat_block_slug,
    _dodge_benefit_active,
    _imbued_with,
    _is_proficient_with_weapon,
    _scale_values_of,
    _stat_block_magnitudes_of,
)
from dnd5e_engine.combat.targeting import (
    _attacker_vex_advantage_map,
    _combatant_can_see,
    _condition_source_entity,
    _fear_source_in_sight,
    _grappled_by_map,
    _hostile_adjacent_to_attacker,
    _invisibility_pierced_maps,
    _marked_by,
    _pack_tactics_map,
    _sneak_ally_adjacent_map,
    _target_beyond_normal_range_map,
    _target_cover_map,
    _target_distance_map,
    _target_help_advantage_map,
    _target_visibility_maps,
)
from dnd5e_engine.types.combat import Combatant


def _attacker_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    origin_cell: str | None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block that every creature's
    resolution shares, a character's or a monster's: what depends only on the
    actor, its targets and the hydration ``payload``, never on the activity,
    spell or weapon. ``origin_cell`` is an area's point of origin, which cover
    is measured from (``_target_cover_map``)."""
    from dnd5e_engine.combat.reactions import _damage_reaction  # cycle

    target_unseen, attacker_unseen_by = _target_visibility_maps(live, current, target_list)
    attacker_invisibility_pierced_by, target_invisibility_pierced = _invisibility_pierced_maps(
        live, current, target_list
    )
    return {
        "on_hit_extra_damage": _on_hit_extra_damage(live, current),
        "hunted_ids": _marked_by(live, current.entity_id, _HUNTERS_MARK),
        "shown_up_by": _shown_up_by(live, current, target_list),
        **_what_wards(live, current, target_list),
        "passive_damage_modifiers": payload["passive_damage_modifiers"],
        "save_modifiers": payload["save_modifiers"],
        "check_modifiers": payload["check_modifiers"],
        "d20_test_penalty": payload["d20_test_penalty"],
        "target_cover": _target_cover_map(
            live, current.entity_id, target_list, origin_cell=origin_cell
        ),
        "target_distance_ft": _target_distance_map(live, current.entity_id, target_list),
        # SRD 5.2 §Actions in Combat, Dodge (C16b): *"any attack roll made
        # against you has Disadvantage if you can see the attacker"*: the
        # dodging target must also see THIS attacker (``current``).
        "target_dodging": {
            t.entity_id: _dodge_benefit_active(live, t) and _combatant_can_see(live, t, current)
            for t in target_list
        },
        # SRD 5.2 §Actions in Combat, Help, Assist an Attack Roll: from an
        # ally of the attacker, a monster's or a character's. The one-use pop
        # fires after resolution.
        "target_help_advantage": _target_help_advantage_map(live, current.entity_id, target_list),
        "attacker_grappler_id": _condition_source_entity(live, current, "grappled"),
        "target_unseen": target_unseen,
        "attacker_unseen_by": attacker_unseen_by,
        "attacker_invisibility_pierced_by": attacker_invisibility_pierced_by,
        "target_invisibility_pierced": target_invisibility_pierced,
        # SRD 5.2 Frightened line-of-sight gate (C16b): PRE-RESOLVED
        # attacker-own-perception flag.
        "attacker_fear_source_in_sight": _fear_source_in_sight(live, current),
        # SRD 5.2 "Ranged Attacks in Close Combat": per-ATTACKER flag folded
        # into attack disadvantage (attack.py, "ranged_in_melee") for an
        # effectively-ranged attack.
        "attacker_ranged_in_melee": _hostile_adjacent_to_attacker(live, current),
        # SRD 5.2 §Weapon Mastery, Vex / Sap: PRE-RESOLVED per-target
        # vex-grant / per-attacker sap-mark flags. A monster's attack makes
        # neither (no ``Weapon``), but can use up what a weapon hit left.
        "attacker_vex_advantage": _attacker_vex_advantage_map(live, current.entity_id, target_list),
        "attacker_sapped": current.entity_id in live.sap_marks,
        # C18 §Monster action economy, Legendary Resistance sidecars: any
        # resolution can force a save on a creature holding a pre-armed
        # conversion.
        "legendary_resistance_armed": payload["legendary_resistance_armed"],
        "legendary_resistances_remaining_by_entity": payload[
            "legendary_resistances_remaining_by_entity"
        ],
        # C18 §Monster action economy, Pack Tactics holds whichever entry
        # point drives its bearer: a monster's turn, a form's (C21) or a
        # host-driven monster's. ``attack.py`` applies it only to an attacker
        # carrying the trait.
        "pack_tactics_ally_adjacent": _pack_tactics_map(live, current, target_list),
        # C18 §Monster action economy, Undead Fortitude is a TARGET-side
        # trait, so this handshake dict is threaded at every
        # ``build_activity_context`` call site. See ``_LiveCombat.
        # undead_fortitude_holds`` / the ``ActivityResolutionContext``
        # field docstring for the full contract — this MUST be the live
        # object itself, never a copy.
        "undead_fortitude_holds": live.undead_fortitude_holds,
        "damage_reaction": _damage_reaction(live, current),
    }


def _monster_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    origin_cell: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block shared by every monster
    resolution path (its attacks, its stat-block spells):
    ``_attacker_context_kwargs`` and what only a stat block has. What depends
    on the activity or spell stays per call (``slot_level``,
    ``spellcasting_ability``, ``source_passive_effects``, ...)."""
    return _attacker_context_kwargs(
        live, current, target_list, payload, origin_cell=origin_cell
    ) | {
        # C18 §Monster action economy, Sunlight Sensitivity: a monster
        # attack/cast is the only path its bearer resolves through today.
        "attacker_in_sunlight": live.scene_sunlight,
        # C21: a transformed monster's turn rolls at its form's real
        # scores and Proficiency Bonus. A template monster's own actions take
        # its stat block's instead (``_monster_attack_context``); its spells
        # keep the spellcasting model (``build_context._casts_from_stat_block``).
        "stat_block_magnitudes": _stat_block_magnitudes_of(live, current),
        # A summon stat block seated with no summoner (an Animated Object
        # fought as a foe) reads the level its spell prints it at.
        "summon_roll_data": UNSUMMONED_ROLL_DATA.get(
            _current_stat_block_slug(live, current.entity_id) or ""
        ),
    }


#: What a context has to say of its spell when no spell is cast.
_NO_SPELL: Final[Mapping[str, Any]] = {
    "slot_level": None,
    "base_spell_level": None,
    "spellcasting_ability": None,
    "concentration": False,
    "source_passive_effects": [],
    "spell_book": {},
}


def _enchanted_weapon(
    live: _LiveCombat, attacker: Combatant, weapon: Weapon | None
) -> Weapon | None:
    """``weapon`` with the attacker's live enchantments applied (the weapon
    itself when none names it); ``None`` for a weapon-less intent."""
    if weapon is None:
        return None
    return enchant_weapon(weapon, live.active_effects.get(attacker.entity_id, ()))


def _weapon_enchantment_to_hit(
    attacker: Combatant, base: Weapon | None, enchanted: Weapon | None
) -> int:
    """The enchantment's to-hit a host-pinned ``attack_bonus`` would drop:
    ``_attack_bonus`` returns a pinned value verbatim, before the weapon's
    ``magical_bonus``, so the delta rides on top of the pin (as Archery does).
    0 for an unpinned attacker, whose ``magical_bonus`` already counts."""
    if attacker.attack_bonus is None or base is None or enchanted is None:
        return 0
    return enchanted.magical_bonus - base.magical_bonus


def _sacred_to_hit(live: _LiveCombat, attacker: Combatant, weapon: Weapon | None) -> int:
    """ "You add your Charisma modifier to attack rolls you make with that weapon
    (minimum bonus of +1)"."""
    if not _imbued_with(live, attacker.entity_id, weapon):
        return 0
    return max(1, ability_modifier_of(attacker, "cha"))


def _pc_attack_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    geometry_targets: list[Combatant],
    *,
    base_weapon: Weapon | None,
    weapon: Weapon | None,
    payload: dict[str, Any],
    cover_origin: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block a character's resolution
    shares between its on-turn intent (``_resolve_player_intent``) and its
    opportunity attack (``_resolve_opportunity_attack``):
    ``_attacker_context_kwargs`` and every argument that depends on what only a
    character has or on the weapon it swings (``base_weapon`` as fetched,
    ``weapon`` with its enchantments), never on the intent. ``cover_origin`` is an
    area's point of origin, ``None`` for the attacker's own cell."""
    return _attacker_context_kwargs(
        live, current, geometry_targets, payload, origin_cell=cover_origin
    ) | {
        # The caster's ScaleValue magnitudes + class levels, pre-resolved at
        # the seam (loader access here): ``@scale.*`` /
        # ``@classes.<class>.levels`` formula tokens read these carriers.
        "scale_values": _scale_values_of(current),
        "class_levels": _class_levels(current),
        # SRD 5.2 Martial Arts: PRE-RESOLVED (armor/Shield + the granted
        # feature) — ``attack.py`` still gates per swing on the weapon being
        # unarmed or a Monk weapon.
        "martial_arts": _martial_arts_active(current),
        # SRD §Advantage / §Sneak Attack — the caster's own active effects
        # (attacker-side advantage flags) plus the two Sneak Attack sidecars:
        # the per-turn "spent" gate rebuilt from the live Combatant flag, and
        # the per-target ally-adjacent predicate (a spatial read owned here,
        # not in the pure resolver).
        "active_effects": tuple(live.active_effects.get(current.entity_id, [])),
        "sneak_attack_spent": {current.entity_id: current.sneak_attack_spent_this_turn},
        "sneak_attack_ally_adjacent": _sneak_ally_adjacent_map(live, current, geometry_targets),
        # SRD 5.2 Savage Attacker: the per-turn use, rebuilt from the live
        # Combatant flag (``_record_savage_attacker_spent`` writes it back).
        "savage_attacker_spent": {current.entity_id: current.savage_attacker_spent_this_turn},
        # SRD 5.2 Grappler: which targets this attacker grapples.
        "target_grappled_by_attacker": _grappled_by_map(live, current, geometry_targets),
        # SRD 5.2 §Weapon Proficiency (C15) — real gate: proficient iff
        # ``current.weapon_proficiencies`` is the unset sentinel (host never
        # opted in) or the weapon's category/slug is listed; ``True`` for a
        # ``None`` weapon.
        "is_proficient_attack": _is_proficient_with_weapon(current, weapon),
        # SRD 5.2 §Range — per-target "beyond normal range" flag
        # folded into attack disadvantage (attack.py, "range:long").
        "target_beyond_normal_range": _target_beyond_normal_range_map(
            live, current.entity_id, weapon, geometry_targets
        ),
        "weapon_enchantment_to_hit": _weapon_enchantment_to_hit(current, base_weapon, weapon)
        + _sacred_to_hit(live, current, weapon),
    }
