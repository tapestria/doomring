"""What the active effects and conditions change, as the numbers and roll modes that the
resolvers read."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final, TypedDict

from dnd5e_srd_data.schema.common import DamagePartBlock
from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.actor_stats import (
    ABILITY_CODES,
    ability_modifier_of,
    skill_ability,
)
from dnd5e_engine.activities.conjuration import ENCHANTED_WEAPON_FLAG
from dnd5e_engine.activities.effects import (
    HP_MAX_KEY,
    blurs,
    is_duplicate,
    passive_effect_to_active_effect,
    shows_up,
    spoils_next_attack,
    takes_invisibility_away,
    wards_from,
)
from dnd5e_engine.activities.passive_stats import MOVE_WALK_KEY
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.roster import (
    RAGE_EFFECT_ID,
    class_levels_of,
    dodge_benefit_active,
    feature_slugs_of,
    features_in_force,
    flat_change_value,
    from_spell,
)
from dnd5e_engine.combat.targeting import (
    allied_ids,
    are_enemies,
    combatant_can_see,
    condition_check_sources,
    perceives_beyond_sight,
    sees_source_of_fear,
    target_visibility_maps,
)
from dnd5e_engine.creature.numbers import CreatureNumbers
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import (
    Condition,
    active_condition_names,
    conditions_block_actions,
    d20_test_penalty,
    is_condition_active,
    project_passive_check_modifiers,
    project_passive_damage_modifiers,
    project_passive_save_modifiers,
)
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.rules.effects import once_per_spell
from dnd5e_engine.spell_clauses import creature_type_of, save_clause
from dnd5e_engine.spellcasting import on_hit_extra_damage
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange


class Hydration(TypedDict):
    """Everybody's modifiers, each map keyed by ``entity_id`` (``hydration_payload``), by the
    name of the argument of ``build_activity_context``."""

    passive_damage_modifiers: dict[str, dict[str, Any]]
    save_modifiers: dict[str, dict[str, Any]]
    check_modifiers: dict[str, dict[str, Any]]
    d20_test_penalty: dict[str, int]
    # A resolution spends from these two, so they are copies of the fight's own.
    legendary_resistance_armed: dict[str, int]
    legendary_resistances_remaining_by_entity: dict[str, int]


class Wards(TypedDict, total=False):
    """What spells take from a creature's attack rolls (``what_wards``), by the name of the
    argument of ``build_activity_context``."""

    blurred_ids: frozenset[str]
    warded_ids: frozenset[str]
    duplicates: dict[str, int]
    next_attack_spoiled_by: tuple[str, ...]


def extra_damage_on_marked(
    live: LiveCombat, attacker: Combatant
) -> dict[str, tuple[DamagePartBlock, ...]]:
    """Per creature ``attacker`` has Hunter's Mark or Hex on, the damage each
    of its attack rolls that hit adds (``spellcasting.on_hit_extra_damage``).
    Read from the live effects, so it follows a moved mark and ends with the
    spell; Hex lands several effects and still adds its damage once. SRD 5.2 Foe
    Slayer: "The damage die of your Hunter's Mark is a d10 rather than a d6." """
    slays = "foe-slayer" in features_in_force(live, attacker)
    extra: dict[str, tuple[DamagePartBlock, ...]] = {}
    for target_id, effects in live.active_effects.items():
        slugs = {
            effect.source.id: None
            for effect in effects
            if effect.source is not None
            and effect.source.kind == "spell"
            and effect.origin.split(":", 2)[2:] == [attacker.entity_id]
        }
        spells = [get_lib_loader().get_spell(slug) for slug in slugs]
        parts = tuple(
            p.model_copy(update={"denomination": 10})
            if slays and spell.slug == "hunters-mark"
            else p
            for spell in spells
            if spell
            for p in on_hit_extra_damage(spell)
        )
        if parts:
            extra[target_id] = parts
    return extra


def shown_up_by(
    live: LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> dict[str, str]:
    """Per creature among ``targets`` whom a spell makes easy to hit for ``attacker``, the
    spell's name (``activities.effects.shows_up``)."""
    found = {}
    for target in targets:
        if effects := live.active_effects.get(target.entity_id):
            seen = combatant_can_see(live, attacker, target)
            if spells := [spell for effect in effects if (spell := shows_up(effect, seen=seen))]:
                found[target.entity_id] = spells[0]
    return found


def what_wards(live: LiveCombat, attacker: Combatant, targets: Sequence[Combatant]) -> Wards:
    """What the spells on ``targets``, and on ``attacker``, take from its attack rolls."""
    borne = {target.entity_id: live.active_effects.get(target.entity_id, []) for target in targets}
    blurred = {target_id for target_id, effects in borne.items() if any(map(blurs, effects))}
    duplicates = {
        target_id: sum(map(is_duplicate, effects)) for target_id, effects in borne.items()
    }
    # SRD 5.2 Mirror Image: "A creature is unaffected by this spell if it has the Blinded
    # condition, Blindsight, or Truesight." It has that condition "while trying to see something in
    # a Heavily Obscured space", Darkness among them.
    unseen, _ = target_visibility_maps(live, attacker, targets)
    sees_through = (
        attacker.senses.blindsight
        or attacker.senses.truesight
        or is_condition_active(Condition.BLINDED, active_condition_names(attacker.conditions))
    )
    return {
        "blurred_ids": frozenset(
            target.entity_id
            for target in targets
            if target.entity_id in blurred and not perceives_beyond_sight(live, attacker, target)
        ),
        "warded_ids": frozenset(
            target.entity_id for target in targets if is_warded(live, target, attacker)
        ),
        "duplicates": {}
        if sees_through
        else {
            target_id: count
            for target_id, count in duplicates.items()
            if count and not unseen.get(target_id, False)
        },
        "next_attack_spoiled_by": tuple(
            filter(None, map(spoils_next_attack, live.active_effects.get(attacker.entity_id, [])))
        ),
    }


def is_warded(live: LiveCombat, target: Combatant, other: Combatant | None) -> bool:
    """Whether Protection from Evil and Good keeps ``target`` from ``other``."""
    effects = live.active_effects.get(target.entity_id, [])
    return other is not None and any(
        wards_from(effect, creature_type_of(other)) for effect in effects
    )


def saves_settled_by_text(
    live: LiveCombat,
    caster: Combatant,
    slug: str,
    targets: Sequence[Combatant],
    save_modifiers: dict[str, dict[str, Any]],
) -> dict[str, tuple[bool, str]]:
    """What the text of the spell or item ``slug`` says of its targets' saves
    (``spell_clauses.save_clause``): the saves it settles, with Advantage and Disadvantage
    written into ``save_modifiers``."""
    settled: dict[str, tuple[bool, str]] = {}
    for target in targets:
        fought = are_enemies(live, caster.entity_id, target.entity_id)
        clause = save_clause(slug, target, fought=fought)
        if clause is None:
            continue
        outcome, why = clause
        if outcome in ("succeeds", "fails"):
            settled[target.entity_id] = (outcome == "succeeds", why)
            continue
        entry = save_modifiers[target.entity_id]
        for ability in entry["saves"]:
            code = ability.upper()
            entry["passive_save_adv" if outcome == "advantage" else "passive_save_dis"].append(code)
            _name_save_mode(entry, code, why)
    return settled


# Features whose lasting effect is extra damage on a hit, by the class that has them. SRD
# 5.2 Radiant Strikes: "When you hit a target with an attack roll using a Melee weapon or an
# Unarmed Strike, the target takes an extra 1d8 Radiant damage."
_EXTRA_DAMAGE_FEATURES: Final = {"paladin": "radiant-strikes"}


def _extra_damage_features(c: Combatant) -> list[ActiveEffect]:
    """The effects of the ``_EXTRA_DAMAGE_FEATURES`` that ``c`` has. Nobody invokes them,
    so they are not among the combat's own active effects."""
    of_class = [slug for name, slug in _EXTRA_DAMAGE_FEATURES.items() if name in class_levels_of(c)]
    if not of_class:
        return []
    granted = feature_slugs_of(c)
    features = [get_lib_loader().get_feature(slug) for slug in of_class if slug in granted]
    return [
        passive_effect_to_active_effect(passive, target_id=c.entity_id, caster_id=c.entity_id)
        for feature in features
        if feature is not None
        for passive in feature.passive_effects
    ]


def hp_max_raise(effects: Sequence[ActiveEffect]) -> int:
    """What the effects on a creature add to its Hit Point maximum. Aid alone does it in the
    SRD 5.2, and "the effects of the same spell cast multiple times don't combine": the
    highest counts."""
    return max(
        (
            flat_change_value(change.value) or 0
            for effect in effects
            for change in effect.changes
            if change.key == HP_MAX_KEY and change.mode == "add"
        ),
        default=0,
    )


# Foundry-native attack-CATEGORY to-hit bonus change keys. An attack roll is melee
# or ranged and made with a weapon or a spell, so each key folds into its OWN
# category-scoped sidecar and ``attack.py`` reads the one of the attack it rolls:
# a Wand of the War Mage ("a bonus to spell attack rolls", ``msak`` + ``rsak``)
# never reaches a weapon attack, and Bless, which carries all four keys, adds its
# die once.
_FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR = {
    "system.bonuses.mwak.attack": "passive_melee_to_hit_bonus",
    "system.bonuses.rwak.attack": "passive_ranged_to_hit_bonus",
    "system.bonuses.msak.attack": "passive_melee_spell_to_hit_bonus",
    "system.bonuses.rsak.attack": "passive_ranged_spell_to_hit_bonus",
}
_FOUNDRY_SPELL_ATTACK_BONUS_KEYS = frozenset(
    {"system.bonuses.msak.attack", "system.bonuses.rsak.attack"}
)

# Foundry-native attack-CATEGORY damage-bonus change keys (Rage's Rage Damage
# rides ``mwak``; 's ranged analog rides ``rwak``; melee/ranged SPELL
# attack damage bonuses ride ``msak``/``rsak``). A creature attacks in exactly
# one category at a time (mirrors the to-hit fold above), so each key folds
# into its OWN category-scoped sidecar (never a shared bucket) — the consumer
# (``attack.py``) gates each on the swing's own melee/ranged + weapon/spell
# shape.
_FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR = {
    "system.bonuses.mwak.damage": "passive_melee_damage_bonus",
    "system.bonuses.rwak.damage": "passive_ranged_damage_bonus",
    "system.bonuses.msak.damage": "passive_melee_spell_damage_bonus",
    "system.bonuses.rsak.damage": "passive_ranged_spell_damage_bonus",
}

# Spells whose damage bonus is for weapons alone. SRD 5.2 Divine Favor: "your attacks with
# weapons deal an extra 1d4 Radiant damage on a hit". The data has one key for melee
# attacks, with a weapon or an Unarmed Strike.
_WEAPONS_ALONE: Final = frozenset({"divine-favor"})

# Foundry-native flat/dice bonus to the CASTER's own spell save DC (e.g. a Rod
# of the Pact Keeper). Folds into the save-DC path (item 1's real
# spellcasting-ability formula) via ``build_context.py::_spell_dc_bonus``.
_FOUNDRY_SPELL_DC_BONUS_KEY = "system.bonuses.spell.dc"

# Foundry-native damage-RESISTANCE trait key on an ACTIVE effect (Rage's
# activation-gated ``dr``: bludgeoning/piercing/slashing while raging). Foundry
# ``mode=2`` here means "add this damage-type to the resistance SET", NOT "add to
# a numeric bucket" — so the value is a damage-type STRING, not a signed number.
# Handled at the very top of the change loop, BEFORE the numeric mode guard and
# the signed-string coercion, appending into the ``resistances`` sidecar list
# ``apply.py`` already reads (see docs/dev/passive-projection.md).
_FOUNDRY_RESISTANCE_KEY = "system.traits.dr.value"

# F1d — the three D20-test bonus buckets that land on the per-actor CHECK sidecar
# (``check_modifiers[id]``) and the per-ability SAVE sidecar
# (``save_modifiers[id]["saves"]``). Both the engine's short internal key form and
# the Foundry-native ``system.bonuses.*`` / ``system.abilities.*`` form are
# accepted, mirroring the ``system.bonuses.abilities.save`` → ``save.bonus``
# aliasing above.
#
# ``abilities.check`` — a bonus to EVERY ability check (Guidance-shaped); it
# reaches skill checks too, because a skill check IS an ability check (SRD 5.2
# §Ability Checks).
_FOUNDRY_CHECK_BONUS_KEYS = frozenset({"abilities.check", "system.bonuses.abilities.check"})
# ``abilities.skill`` — a bonus to skill checks only.
_FOUNDRY_SKILL_BONUS_KEYS = frozenset({"abilities.skill", "system.bonuses.abilities.skill"})
# ``abilities.<ab>.save`` — a bonus to ONE ability's saving throw (the per-ability
# counterpart of the generic ``system.bonuses.abilities.save`` bucket, which stays
# on the action-agnostic ``passive_save_bonus`` dice sidecar).
_FOUNDRY_PER_ABILITY_SAVE_KEYS: dict[str, str] = {
    key: ability
    for ability in ("str", "dex", "con", "int", "wis", "cha")
    for key in (f"abilities.{ability}.save", f"system.abilities.{ability}.bonuses.save")
}

# Advantage (a positive value) or Disadvantage on ONE ability's saving throws:
# Haste's Dexterity, Enlarge's and Reduce's Strength. Lands on the UPPER-case
# ability lists the save resolver reads.
_FOUNDRY_SAVE_MODE_KEYS: dict[str, str] = {
    f"system.abilities.{ability}.save.roll.mode": ability.upper() for ability in ABILITY_CODES
}

# The same on Death Saving Throws (SRD 5.2 Beacon of Hope), which no ability has.
_FOUNDRY_DEATH_SAVE_MODE_KEY = "system.attributes.death.roll.mode"

# The two ways a spell sets an Armor Class outright instead of adding to it
# (``_set_ac_gain``): Mage Armor's formula and Barkskin's floor.
_FOUNDRY_AC_FORMULA_KEY = "system.attributes.ac.calc"
_FOUNDRY_AC_FLOOR_KEY = "system.attributes.ac.min"
_FOUNDRY_AC_BONUS_KEYS = frozenset({"ac.bonus", "system.attributes.ac.bonus"})

_ENCHANTMENT_KEYS = frozenset({"system.magicalBonus", "system.properties"})
_ADDED_KEYS = (
    frozenset(_FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR)
    | frozenset(_FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR)
    | frozenset(_FOUNDRY_PER_ABILITY_SAVE_KEYS)
    | frozenset(_FOUNDRY_SAVE_MODE_KEYS)
    | _FOUNDRY_CHECK_BONUS_KEYS
    | _FOUNDRY_SKILL_BONUS_KEYS
    | _FOUNDRY_AC_BONUS_KEYS
    | {
        _FOUNDRY_SPELL_DC_BONUS_KEY,
        _FOUNDRY_DEATH_SAVE_MODE_KEY,
        "attack.roll.bonus",
        "damage.bonus",
        "save.bonus",
        "speed.walk.bonus",
        "system.bonuses.abilities.save",
        HP_MAX_KEY,
    }
)
# What a change says about how an item is shown, not what it does.
_MOVEMENT = "system.attributes.movement."
_COSMETIC_KEYS = frozenset({"img", "name", "system.description.value"})


def unread_changes(effect: ActiveEffect) -> tuple[str, ...]:
    """The keys of ``effect``'s changes that nothing in a combat reads, each
    once and in order: what the effect says and the numbers do not show (a
    doubled Speed, a raised Hit Point maximum, Disadvantage on ability checks).
    A host tells its table to apply them. Empty for an effect wholly applied,
    and for one with no changes at all. An effect that changes a walking Speed
    changes the others with it (Haste's Fly, Climb, Swim and Burrow Speeds):
    combat moves on foot, so those are not told apart."""
    unread = dict.fromkeys(
        change.key
        for change in effect.changes
        if change.key not in _COSMETIC_KEYS and not _is_read(change, effect)
    )
    walks = any(c.key == MOVE_WALK_KEY and _is_read(c, effect) for c in effect.changes)
    return tuple(key for key in unread if not (walks and key.startswith(_MOVEMENT)))


def _is_read(change: ActiveEffectChange, effect: ActiveEffect) -> bool:
    key = change.key
    if key in _ENCHANTMENT_KEYS:
        return bool(effect.flags.get(ENCHANTED_WEAPON_FLAG))
    if key == _FOUNDRY_AC_FORMULA_KEY:
        return change.value == "mage"
    if key == MOVE_WALK_KEY:
        return from_spell(effect) and change.mode in ("add", "multiply", "downgrade")
    if key.endswith(".mirrorImages"):
        return is_duplicate(effect)
    if key.startswith(("flags.advantage.", "flags.disadvantage.")):
        return change.mode == "override"
    if key == "system.traits.ci.value" and change.value == "invisible":
        return takes_invisibility_away(effect)
    return key in (_FOUNDRY_RESISTANCE_KEY, _FOUNDRY_AC_FLOOR_KEY) or (
        change.mode == "add" and key in _ADDED_KEYS
    )


def _set_ac_gain(c: Combatant, active: Sequence[ActiveEffect]) -> int:
    """What the effects that set ``c``'s Armor Class add to ``c.ac``.

    SRD 5.2 Mage Armor: "Until the spell ends, the target's base AC becomes 13
    plus its Dexterity modifier" for a creature "who isn't wearing armor"; what
    lies on top of the base stays (``Combatant.ac_on_top``). Barkskin: "the target
    has an Armor Class of 17 if its AC is lower than that", whatever raises it.
    Neither lowers an Armor Class that is better already.
    """
    changes = [change for effect in active for change in effect.changes]
    ac = c.ac
    if c.worn_armor is None and any(
        change.key == _FOUNDRY_AC_FORMULA_KEY and change.value == "mage" for change in changes
    ):
        shield = 2 if c.shield_equipped else 0
        on_top = shield if c.ac_on_top is None else c.ac_on_top
        ac = max(ac, 13 + ability_modifier(c.dexterity) + on_top)
    floors = [
        floor
        for change in changes
        if change.key == _FOUNDRY_AC_FLOOR_KEY
        and (floor := flat_change_value(change.value)) is not None
    ]
    if floors:
        added = sum(
            flat_change_value(change.value) or 0
            for change in changes
            if change.key in _FOUNDRY_AC_BONUS_KEYS and change.mode == "add"
        )
        ac = max(ac, max(floors) - added)
    return ac - c.ac


def _fold_d20_test_bonus(
    change: ActiveEffectChange,
    per_target_check: dict[str, Any],
    per_target_entry: dict[str, Any],
) -> None:
    """Fold one ``abilities.check`` / ``abilities.skill`` / ``abilities.<ab>.save``
    ``add`` change into the per-actor check + per-ability save sidecars.

    SRD 5.2 §Ability Checks — a skill check IS an ability check, so an
    ``abilities.check`` bonus reaches both the six ability-check modifiers and
    every proficient skill; ``abilities.skill`` reaches skills only.
    """
    amount = flat_change_value(change.value)
    if amount is None:
        return
    key = change.key
    if key in _FOUNDRY_CHECK_BONUS_KEYS or key in _FOUNDRY_SKILL_BONUS_KEYS:
        skills = per_target_check.setdefault("skills", {})
        for skill in skills:
            skills[skill] += amount
        if key in _FOUNDRY_CHECK_BONUS_KEYS:
            ability_mods = per_target_check.setdefault("ability_mods", {})
            for ability in ability_mods:
                ability_mods[ability] += amount
        return
    ability = _FOUNDRY_PER_ABILITY_SAVE_KEYS[key]
    saves = per_target_entry.setdefault("saves", {})
    saves[ability] = saves.get(ability, 0) + amount


def _name_save_mode(entry: dict[str, Any], ability: str, cause: str) -> None:
    """Note what gives Advantage or Disadvantage on these saves (``SaveRolled.causes``)."""
    causes = entry.setdefault("save_mode_causes", {}).setdefault(ability, [])
    if cause not in causes:
        causes.append(cause)


def _join_bonus(entry: dict[str, Any], field: str, signed: str) -> None:
    """Add ``signed`` ("+1", "-1d4") to the formula of bonuses at ``field``."""
    existing = entry.get(field)
    entry[field] = f"{existing} {signed}" if existing else signed.lstrip("+")


def _damage_bonus_sidecar(key: str, effect: ActiveEffect) -> str:
    """The sidecar for ``effect``'s bonus to damage under ``key``."""
    if key == "system.bonuses.mwak.damage" and effect.id == RAGE_EFFECT_ID:
        return "passive_strength_damage_bonus"
    source = effect.source
    if key == "system.bonuses.mwak.damage" and source is not None and source.id in _WEAPONS_ALONE:
        return "passive_held_melee_damage_bonus"
    return _FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR[key]


def _fold_active_effect_changes(
    active: Sequence[ActiveEffect],
    per_target_dmg: dict[str, Any],
    per_target_entry: dict[str, Any],
    per_target_check: dict[str, Any],
) -> bool:
    """Fold each live effect's Foundry-shaped ``changes`` into the per-target
    ``per_target_dmg`` (attack/damage sidecar), ``per_target_entry`` (save/ac
    sidecar) and ``per_target_check`` (ability/skill-check sidecar) dicts in
    place. Returns whether ``per_target_dmg`` was mutated
    (``dmg_dirty``) so the caller knows to re-store it.

    Pure projection over the passed dicts — no ``live`` mutation.
    """
    dmg_dirty = False
    for active_effect in active:
        # Equipped enchantments and other
        # ActiveEffects carry mechanically-relevant `changes` entries
        # (Foundry-shaped: attack.roll.bonus / damage.bonus /
        # ac.bonus / save.bonus / save.<ability>.bonus). Fold their
        # int-valued mode=add changes into the engine's attack and
        # save sidecar surfaces so the resolvers see them on
        # monster-driven turns. Dice formulas ("1d4") pass through as
        # additive strings — the handler's existing parser already
        # handles them.
        #
        # An ``applicable_action_types`` restriction containing
        # ``"attack"`` (a +1 weapon) routes the effect's
        # attack.roll.bonus / damage.bonus to the weapon-only sidecars
        # below, so it never buffs a spell attack.
        applicable = active_effect.flags.get("applicable_action_types")
        applicable_set: set[str] | None = None
        if isinstance(applicable, list) and applicable:
            applicable_set = {str(a).lower() for a in applicable}
        for change in active_effect.changes:
            # Rage's ``system.traits.dr.value`` resistance change.
            # Foundry ``mode=2`` on this key means "add to the resistance SET"
            # (value is a damage-type string like ``"bludgeoning"``), not a
            # numeric bonus — so it must bypass BOTH the ``mode != "add"`` guard
            # and the signed-string coercion below. Append the cleaned type into
            # the ``resistances`` sidecar list ``apply.py`` unions with the
            # target's static resistances. Producer-only fix.
            if change.key == _FOUNDRY_RESISTANCE_KEY:
                dmg_type = str(change.value).strip().strip('"').strip()
                if dmg_type:
                    existing = per_target_dmg.get("resistances")
                    resist_list = list(existing) if existing else []
                    if dmg_type not in resist_list:
                        resist_list.append(dmg_type)
                    per_target_dmg["resistances"] = resist_list
                    dmg_dirty = True
                continue
            if change.mode != "add":
                continue
            if change.key in _FOUNDRY_SAVE_MODE_KEYS:
                step = flat_change_value(change.value) or 0
                side = "passive_save_adv" if step > 0 else "passive_save_dis"
                ability = _FOUNDRY_SAVE_MODE_KEYS[change.key]
                per_target_entry.setdefault(side, []).append(ability)
                _name_save_mode(per_target_entry, ability, active_effect.name)
                continue
            if change.key == _FOUNDRY_DEATH_SAVE_MODE_KEY:
                if (flat_change_value(change.value) or 0) > 0:
                    per_target_entry.setdefault("death_save_adv", []).append(active_effect.name)
                continue
            # F1d — the three D20-test buckets land on INT sidecars, so they are
            # folded before the signed-dice-string coercion below.
            if (
                change.key in _FOUNDRY_CHECK_BONUS_KEYS
                or change.key in _FOUNDRY_SKILL_BONUS_KEYS
                or change.key in _FOUNDRY_PER_ABILITY_SAVE_KEYS
            ):
                _fold_d20_test_bonus(change, per_target_check, per_target_entry)
                continue
            val = change.value
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                signed_str = f"{val:+d}"
            elif isinstance(val, str) and val:
                signed_str = val if val.startswith("-") else f"+{val}"
            else:
                continue
            key = change.key
            # Route attack/damage by action-type tag. Effects
            # tagged ["attack"] (right-hand weapon enchantments)
            # write to a weapon-only sidecar surface
            # (passive_weapon_to_hit_bonus / passive_weapon_damage_bonus);
            # untagged effects write to the
            # broadly-applicable passive_to_hit_bonus /
            # passive_damage_bonus that buff weapon AND spell
            # attacks alike. Defensive buckets (ac/save) ignore
            # the tag — they apply against any attacker.
            weapon_only = applicable_set is not None and "attack" in applicable_set
            if key in ("save.bonus", "system.bonuses.abilities.save"):
                # Only the generic bonus. A per-ability bucket (save.wisdom.bonus)
                # would leak into every saving throw; ``resolve_check`` reads
                # those from the effects (``apply_changes_to_check``).
                _join_bonus(per_target_entry, "passive_save_bonus", signed_str)
                continue
            if key in ("ac.bonus", "system.attributes.ac.bonus"):
                _join_bonus(per_target_entry, "passive_ac_bonus", signed_str)
                continue
            if key in _FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR:
                # Foundry-native attack-bonus keys: each normalizes into its OWN
                # category-scoped to-hit sidecar. An effect restricted to weapon
                # attacks adds nothing to a spell attack, whatever keys it has.
                if weapon_only and key in _FOUNDRY_SPELL_ATTACK_BONUS_KEYS:
                    continue
                field = _FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR[key]
            elif key in _FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR:
                # Rage's ``system.bonuses.mwak.damage`` and its siblings, one
                # sidecar each; attack.py gates each on the swing's own
                # melee/ranged + weapon/spell shape.
                field = _damage_bonus_sidecar(key, active_effect)
            elif key == _FOUNDRY_SPELL_DC_BONUS_KEY:
                # A flat/dice bonus to the CASTER's own spell save DC (e.g. a
                # Rod of the Pact Keeper), on top of the spellcasting-ability
                # formula (build_context.py::_spell_dc_bonus).
                field = "passive_spell_dc_bonus"
            elif key == "attack.roll.bonus":
                field = "passive_weapon_to_hit_bonus" if weapon_only else "passive_to_hit_bonus"
            elif key == "damage.bonus":
                field = "passive_weapon_damage_bonus" if weapon_only else "passive_damage_bonus"
            else:
                continue
            _join_bonus(per_target_dmg, field, signed_str)
            dmg_dirty = True
    return dmg_dirty


def _project_target_modifiers(
    c: Combatant,
    live: LiveCombat,
    passive_damage_modifiers: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project one combatant's per-target save/check entries, folding SRD
    conditions, per-creature resistances/immunities, and active-effect changes.

    Mutates ``passive_damage_modifiers[c.entity_id]`` in place (the damage
    projection lands there directly). Returns ``(save_entry, check_entry)``;
    both are always present (F1d — every combatant carries the six ability-check
    modifiers, so the check entry is no longer condition-gated).
    """
    cond_names = [ac.condition for ac in c.conditions]
    damage_proj = project_passive_damage_modifiers(cond_names)
    save_proj = project_passive_save_modifiers(cond_names)
    check_proj = project_passive_check_modifiers(
        cond_names, fear_source_in_sight=sees_source_of_fear(live, c)
    )
    # Merge per-creature damage_resistances / damage_immunities (from the
    # monster/character stat block) into the condition-derived projection.
    # SRD §Damage Resistance / §Damage Immunity — both sources are
    # additive (resistance + resistance does not stack per SRD, but
    # union-set membership reflects that correctly: the handler only
    # checks set membership, not count).
    if c.damage_resistances:
        merged_res = list(damage_proj.get("resistances", []) or [])
        for dt in c.damage_resistances:
            if dt not in merged_res:
                merged_res.append(dt)
        damage_proj["resistances"] = merged_res
    if c.damage_immunities:
        merged_imm = list(damage_proj.get("immunities", []) or [])
        for dt in c.damage_immunities:
            if dt not in merged_imm:
                merged_imm.append(dt)
        damage_proj["immunities"] = merged_imm
    # fold the creature's static damage vulnerabilities into the same
    # sidecar (the ONLY producer — vulnerability has no condition-derived
    # source). ``apply.py`` reads ``sidecar["vulnerabilities"]`` and doubles a
    # matching hit. Mirrors the resistances/immunities merge above exactly.
    if c.damage_vulnerabilities:
        merged_vuln = list(damage_proj.get("vulnerabilities", []) or [])
        for dt in c.damage_vulnerabilities:
            if dt not in merged_vuln:
                merged_vuln.append(dt)
        damage_proj["vulnerabilities"] = merged_vuln
    if any(damage_proj.values()):
        passive_damage_modifiers[c.entity_id] = dict(damage_proj)
    # Per-target ``saves`` ability-code → modifier projection. SRD 5.2
    # §Saving Throws: ``d20 + ability modifier + proficiency bonus (if
    # proficient in that save)``. save.py reads ``entry["saves"][ability]`` on the
    # lower-case ability key.
    per_target_entry: dict[str, Any] = dict(save_proj)
    numbers = CreatureNumbers.from_combatant(c)
    per_target_entry["saves"] = {ab: numbers.save_modifier(ab).total for ab in ABILITY_CODES}
    for hindered in save_proj["passive_save_dis"]:
        # Restrained; the other conditions on this list fail the save without a roll.
        _name_save_mode(per_target_entry, hindered, "Restrained")

    # Active-effect projection: fold each live effect's Foundry-shaped
    # ``changes`` (Bless +1d4 save, Bane −1d4 save, +1 weapon, etc.) into
    # the per-target save_modifiers and attack-side
    # passive_damage_modifiers. The canonical store is
    # ``live.active_effects[entity_id]`` (event-log-derived). The typed
    # change-fold below is the sole source of these passive modifiers;
    # condition-derived save adv/dis comes from the SRD-condition
    # projection (``project_passive_save_modifiers``).
    # Per-actor ability/skill CHECK projection. SRD 5.2 §D20 Tests: an ability
    # check is ``d20 + ability modifier``, plus the proficiency bonus when the
    # actor is proficient in the skill used (doubled with Expertise). The
    # condition-derived adv/dis lists
    # (``passive_check_adv`` / ``passive_check_dis``) are MERGED, not replaced,
    # and ``disadvantage`` is their resolved boolean for consumers that want the
    # answer rather than the list. ``activities/check.py`` reads
    # ``entry["skills"][slug]`` first, falling back to
    # ``entry["ability_mods"][ability]``.
    check_entry: dict[str, Any] = dict(check_proj)
    check_entry["ability_mods"] = {ab: numbers.ability_modifier(ab) for ab in ABILITY_CODES}
    skills: dict[str, int] = {}
    for skill in c.skill_proficiencies:
        ability = skill_ability(skill)
        if ability is None:
            # Not an SRD skill slug (a tool proficiency, or a Foundry 3-letter
            # code): no governing ability to project, so the check falls back to
            # the ability modifier rather than guessing.
            continue
        skills[skill] = numbers.check_modifier(ability, skill).total
    check_entry["skills"] = skills
    hindered_checks = bool(check_proj["passive_check_dis"])
    check_entry["disadvantage"] = hindered_checks
    check_entry["disadvantage_causes"] = (
        list(condition_check_sources(live, c).causes) if hindered_checks else []
    )

    active = [
        *_extra_damage_features(c),
        *once_per_spell(live.active_effects.get(c.entity_id, [])),
    ]
    if active:
        per_target_dmg = passive_damage_modifiers.get(c.entity_id, dict(damage_proj))
        dmg_dirty = _fold_active_effect_changes(
            active, per_target_dmg, per_target_entry, check_entry
        )
        if dmg_dirty:
            passive_damage_modifiers[c.entity_id] = per_target_dmg
        gain = _set_ac_gain(c, active)
        if gain:
            added = per_target_entry.get("passive_ac_bonus")
            per_target_entry["passive_ac_bonus"] = f"{added} +{gain}" if added else str(gain)

    return per_target_entry, check_entry


#: Species traits: "You have Advantage on saving throws you make to avoid or end
#: the Poisoned [Frightened, Charmed] condition."
_ADVANTAGE_TO_AVOID: Final = {
    "dwarven-resilience": "poisoned",
    "brave": "frightened",
    "fey-ancestry": "charmed",
}


def avoided_with_advantage(live: LiveCombat, c: Combatant) -> list[str]:
    """The conditions ``c`` has Advantage on saves to avoid or end. A shape-shifted
    creature has none: species traits aren't among what SRD 5.2 Wild Shape and
    Polymorph let it retain."""
    if c.species_slug is None:
        return []
    granted = features_in_force(live, c)
    return [condition for trait, condition in _ADVANTAGE_TO_AVOID.items() if trait in granted]


#: Features that give Advantage on every saving throw with these abilities. SRD 5.2 Danger
#: Sense: "You have Advantage on Dexterity saving throws unless you have the Incapacitated
#: condition." Gnomish Cunning: "on Intelligence, Wisdom, and Charisma saving throws."
_DANGER_SENSE: Final = "danger-sense"
_ADVANTAGE_ON_SAVES: Final = {
    _DANGER_SENSE: ("DEX",),
    "gnomish-cunning": ("INT", "WIS", "CHA"),
}
_AURA_OF_PROTECTION: Final = "aura-of-protection"


def aura_of_protection(live: LiveCombat, c: Combatant) -> int:
    """What the best Aura of Protection around ``c`` adds to its saving throws. SRD 5.2: "You
    and your allies in the aura gain a bonus to saving throws equal to your Charisma modifier
    (minimum bonus of +1)"; "a creature can benefit from only one Aura of Protection at a
    time"; "inactive while you have the Incapacitated condition"."""
    best = 0
    cell = live.actor_zone.get(c.entity_id)
    for paladin in live.initiative:
        if "paladin" not in class_levels_of(paladin) or not paladin.is_alive:
            continue
        features = features_in_force(live, paladin)
        if _AURA_OF_PROTECTION not in features or conditions_block_actions(
            active_condition_names(paladin.conditions)
        ):
            continue
        center = live.actor_zone.get(paladin.entity_id)
        reach = 30 if "aura-expansion" in features else 10
        if paladin.entity_id == c.entity_id or (
            cell is not None
            and center is not None
            and c.entity_id in allied_ids(live, paladin.entity_id)
            and live.topology.within_range(center, cell, reach)
        ):
            best = max(best, 1, ability_modifier_of(paladin, "cha"))
    return best


def _add_what_helps_saves(live: LiveCombat, c: Combatant, entry: dict[str, Any]) -> None:
    """Add to ``c``'s save entry what neither its conditions nor its active effects say."""
    # SRD 5.2 Dodge: "you make Dexterity saving throws with Advantage". Unlike the attack
    # half of the benefit it asks for no sight of whoever forces the save.
    if dodge_benefit_active(live, c):
        entry["passive_save_adv"].append("DEX")
        _name_save_mode(entry, "DEX", "Dodge")
    if avoided := avoided_with_advantage(live, c):
        entry["save_adv_against"] = avoided
    if c.entity_type == "Character":
        features = entry["features"] = features_in_force(live, c)
        blocked = conditions_block_actions(active_condition_names(c.conditions))
        for feature, abilities in _ADVANTAGE_ON_SAVES.items():
            if feature not in features or (feature == _DANGER_SENSE and blocked):
                continue
            for ability in abilities:
                entry["passive_save_adv"].append(ability)
                _name_save_mode(entry, ability, feature.replace("-", " ").title())
    if bonus := aura_of_protection(live, c):
        entry["saves"] = {ability: mod + bonus for ability, mod in entry["saves"].items()}


def save_entry(live: LiveCombat, c: Combatant) -> dict[str, Any]:
    """``c``'s entry of ``save_modifiers`` (``hydration_payload``), for a save that no
    activity forces."""
    entry, _ = _project_target_modifiers(c, live, {})
    _add_what_helps_saves(live, c, entry)
    return entry


def no_hydration() -> Hydration:
    """Nobody's modifiers."""
    return {
        "passive_damage_modifiers": {},
        "save_modifiers": {},
        "check_modifiers": {},
        "d20_test_penalty": {},
        "legendary_resistance_armed": {},
        "legendary_resistances_remaining_by_entity": {},
    }


def hydration_payload(live: LiveCombat) -> Hydration:
    """What ``build_activity_context`` needs to know of every creature in the combat, each
    map keyed by ``entity_id``: ``passive_damage_modifiers``, ``save_modifiers``,
    ``check_modifiers``, ``d20_test_penalty`` and what is left of Legendary Resistance.

    Their conditions come first, then what their active effects change (Bless +1d4, a +1
    weapon), read from each effect's Foundry-shaped ``changes``. The int and dice ``add``
    changes surface under ``passive_save_bonus`` / ``passive_to_hit_bonus`` /
    ``passive_ac_bonus`` / ``passive_damage_bonus``, a condition's Advantage and
    Disadvantage on saves under ``passive_save_adv`` / ``passive_save_dis``.
    """
    # ── Per-target passive modifiers (from SRD conditions) ──────────────────
    passive_damage_modifiers: dict[str, dict[str, Any]] = {}
    save_modifiers: dict[str, dict[str, Any]] = {}
    check_modifiers: dict[str, dict[str, Any]] = {}
    for c in live.initiative:
        per_target_entry, check_entry = _project_target_modifiers(c, live, passive_damage_modifiers)
        _add_what_helps_saves(live, c, per_target_entry)
        save_modifiers[c.entity_id] = per_target_entry
        check_modifiers[c.entity_id] = check_entry

    # ── C12 — SRD 5.2 Exhaustion ``-2 x level`` on every D20 Test, per entity ─
    # Only exhausted entities get a row, so an unexhausted combat hands the
    # resolvers an EMPTY dict and every d20 is byte-identical to before.
    d20_penalty: dict[str, int] = {}
    for c in live.initiative:
        penalty = d20_test_penalty(c.conditions)
        if penalty != 0:
            d20_penalty[c.entity_id] = penalty

    # C18 §Monster action economy — Legendary Resistance. Fresh
    # COPIES per resolution: ``activities/save_primitive.roll_save`` mutates
    # both dicts in place on a conversion, and ``sync_legendary_resistance``
    # reads the resulting ``LegendaryResistanceUsed`` events afterward rather
    # than these dicts directly, so mutating a throwaway copy here is safe.
    legendary_resistance_armed = dict(live.legendary_resistance_armed)
    legendary_resistances_remaining_by_entity = {
        c.entity_id: c.legendary_resistances_remaining
        for c in live.initiative
        if MonsterTraitMechanic.LEGENDARY_RESISTANCE in c.trait_mechanics
    }
    return {
        "passive_damage_modifiers": passive_damage_modifiers,
        "save_modifiers": save_modifiers,
        "check_modifiers": check_modifiers,
        "d20_test_penalty": d20_penalty,
        "legendary_resistance_armed": legendary_resistance_armed,
        "legendary_resistances_remaining_by_entity": legendary_resistances_remaining_by_entity,
    }
