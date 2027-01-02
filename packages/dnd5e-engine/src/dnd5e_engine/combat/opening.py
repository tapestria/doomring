"""The roster, the map, Initiative and the effects a fight opens with."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any, Final

from dnd5e_engine.activities.d20 import HALFLING_LUCK, AdvantageSources, roll_d20_test
from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.activities.passive_stats import CombatantSenses, interpret_passive_stats
from dnd5e_engine.activities.scale import feature_owners
from dnd5e_engine.combat.aiming import _worn_armor
from dnd5e_engine.combat.conjurations import _monster_senses, _printed_expertise
from dnd5e_engine.combat.effects import _following_hp_max
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.resources import _legendary_action_uses_max, _legendary_resistance_max
from dnd5e_engine.combat.roster import (
    _class_levels,
    _find_combatant,
    _granted_feature_slugs,
    _update_combatant,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.character import (
    leveled_feature_slugs,
    mastery_categories,
    styles_from_feats,
    weapon_mastery_count,
)
from dnd5e_engine.rules.conditions import Condition, is_condition_active
from dnd5e_engine.rules.dice import ability_modifier, proficiency_bonus
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import ActiveEffect


def _pc_condition_immunities(pc: PartyMemberSpec) -> list[str]:
    """Union the PC spec's ``condition_immunities`` with those projected from
    its always-on granted-feature ``system.traits.ci.value`` changes.

    A PC built via ``build_party_member`` already carries its projected
    condition immunities on the spec; a host that constructs a raw
    ``PartyMemberSpec`` (as the S02 druid does) still gets its always-on
    subclass/class condition immunities projected here at combat-build time —
    Nature's Ward on a level-10 Circle-of-Land druid. Idempotent: the union
    dedupes, so re-projecting a ``build_party_member`` PC is a no-op. Scoped to
    condition immunities only — a brand-new field, so this cannot change any
    existing combat's damage/senses behavior; resistances/senses/movement stay
    owned by ``build_party_member`` (re-projecting them here would double-count
    the walk-speed bonus).
    """
    immunities = list(pc.condition_immunities)
    classes = _class_levels(pc)
    if not (classes or pc.subclass_slug or pc.species_slug):
        return immunities
    loader = get_lib_loader()
    owners = feature_owners(
        classes=classes,
        subclass_slug=pc.subclass_slug,
        species_slug=pc.species_slug,
        level=pc.character_level,
        loader=loader,
    )
    changes: list[Any] = []
    for slug in leveled_feature_slugs([(doc, level) for _, doc, level in owners]):
        feature = loader.get_feature(slug)
        if feature is None:
            continue
        for passive in feature.passive_effects:
            if passive.transfer and not passive.disabled:
                changes.extend(passive.changes)
    derived = interpret_passive_stats(changes=changes, trait_grants=(), species_senses=None)
    for ci in derived.condition_immunities:
        if ci not in immunities:
            immunities.append(ci)
    return immunities


def _pc_weapon_masteries(pc: PartyMemberSpec) -> list[str] | None:
    """The weapons whose mastery property ``pc`` can use. When the spec names
    none, its classes decide: every weapon a Weapon Mastery feature could have
    chosen, since that choice is free to change after any Long Rest and a host
    that never made it is owed the feature. ``None`` (any weapon) for a class the
    dataset doesn't have, or no class."""
    if pc.weapon_masteries is not None:
        return list(pc.weapon_masteries)
    loader = get_lib_loader()
    classes = [(slug, loader.get_class(slug), level) for slug, level in _class_levels(pc).items()]
    if not classes or any(cls is None for _, cls, _ in classes):
        return None
    return sorted(
        {
            category
            for slug, cls, level in classes
            if cls is not None and weapon_mastery_count(cls, level)
            for category in mastery_categories(slug)
        }
    )


def _build_pc_combatants(
    party: list[PartyMemberSpec],
    combatants: list[Combatant],
    actor_zone: dict[str, str],
    tracked_hp: dict[str, int],
    spell_slots_by_entity: dict[str, dict[int, int]],
    pact_slots_by_entity: dict[str, dict[int, int]],
    spells_known_by_entity: dict[str, list[str]],
    spells_prepared_by_entity: dict[str, list[str]],
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]],
) -> None:
    """Append a ``Combatant`` per party member and populate the passed
    accumulator dicts (actor_zone, tracked_hp, spell_slots/pact_slots/
    spells_known/spells_prepared/custom_counters) in place. Mutation-only helper — returns
    ``None``.
    """
    for pc in party:
        worn_armor, shield_equipped = _worn_armor(pc.equipment)
        combatants.append(
            Combatant(
                entity_id=pc.entity_id,
                entity_type="Character",
                name=pc.name,
                initiative=pc.initiative,
                hp_current=pc.hp_current,
                hp_max=pc.hp_max,
                ac=pc.ac,
                ac_on_top=pc.ac_on_top,
                # C15 sentinel (mirrors weapon_proficiencies below): ``None``
                # when the host never explicitly set
                # ``PartyMemberSpec.attack_bonus`` — lets a bare-ability PC's
                # weapon attack fall through to the real ability-mod +
                # proficiency-bonus computation instead of being pinned to a
                # 0 override. See ``Combatant.attack_bonus``.
                attack_bonus=(pc.attack_bonus if "attack_bonus" in pc.model_fields_set else None),
                strength=pc.strength,
                dexterity=pc.dexterity,
                constitution=pc.constitution,
                intelligence=pc.intelligence,
                wisdom=pc.wisdom,
                charisma=pc.charisma,
                concentration_effect_id=pc.concentration_effect_id,
                creature_type=pc.creature_type,
                damage_resistances=list(pc.damage_resistances),
                physical_resistances_nonmagical_only=pc.physical_resistances_nonmagical_only,
                damage_immunities=list(pc.damage_immunities),
                damage_vulnerabilities=list(pc.damage_vulnerabilities),
                condition_immunities=_pc_condition_immunities(pc),
                senses=pc.senses,
                character_level=pc.character_level,
                base_speed=pc.base_speed,
                movement_remaining=pc.base_speed,
                movement_modes=pc.movement_modes,
                melee_reach_ft=pc.reach_ft,
                class_slug=pc.class_slug,
                classes=dict(pc.classes),
                fighting_styles=styles_from_feats(pc.feats, pc.fighting_style),
                feats=tuple(pc.feats),
                chosen_features=tuple(pc.chosen_features),
                chosen_traits=tuple(pc.chosen_traits),
                attuned_items=tuple(pc.attuned_items),
                equipment=tuple(pc.equipment),
                spell_abilities=dict(pc.spell_abilities),
                slotless_casts=tuple(pc.slotless_casts),
                at_will_casts=tuple(pc.at_will_casts),
                worn_armor=worn_armor,
                shield_equipped=shield_equipped,
                subclass_slug=pc.subclass_slug,
                species_slug=pc.species_slug,
                save_proficiencies=list(pc.save_proficiencies),
                skill_proficiencies=list(pc.skill_proficiencies),
                skill_expertise=list(pc.skill_expertise),
                # The unset sentinel: thread ``None`` when the host never
                # explicitly set the spec field (legacy "assume proficient"
                # behaviour, byte-identical to every pre-C15 fixture);
                # thread the real (possibly empty) list only when the host
                # opted in. See ``Combatant.weapon_proficiencies``.
                weapon_proficiencies=(
                    list(pc.weapon_proficiencies)
                    if "weapon_proficiencies" in pc.model_fields_set
                    else None
                ),
                weapon_masteries=_pc_weapon_masteries(pc),
            )
        )
        actor_zone[pc.entity_id] = pc.zone_id
        tracked_hp[pc.entity_id] = pc.hp_current
        if pc.spell_slots:
            spell_slots_by_entity[pc.entity_id] = dict(pc.spell_slots)
        if pc.pact_slots:
            pact_slots_by_entity[pc.entity_id] = dict(pc.pact_slots)
        if pc.spells_known:
            spells_known_by_entity[pc.entity_id] = list(pc.spells_known)
        if pc.spells_prepared is not None:
            spells_prepared_by_entity[pc.entity_id] = list(pc.spells_prepared)
        if pc.custom_counters:
            custom_counters_by_entity[pc.entity_id] = {
                k: dict(v) for k, v in pc.custom_counters.items()
            }


def _build_foe_combatants(
    encounter: list[EncounterMemberSpec],
    combatants: list[Combatant],
    actor_zone: dict[str, str],
    tracked_hp: dict[str, int],
    monster_slug_by_entity: dict[str, str],
    xp_value_by_entity: dict[str, int],
) -> None:
    """Append a ``Combatant`` per encounter foe and populate the passed
    accumulator dicts (actor_zone, tracked_hp, monster_slug, xp_value) in
    place. Mutation-only helper — returns ``None``.
    """
    for foe in encounter:
        # hydrate the monster's SRD-canonical damage vulnerabilities
        # from its template when the spec leaves the field empty (the Skeleton's
        # ``["bludgeoning"]``). Scoped to vulnerabilities — the field is new, so
        # this cannot change any existing combat's behavior; resistances/
        # immunities stay host-populated by the existing convention.
        vulnerabilities = list(foe.damage_vulnerabilities)
        # C18 — hydrate damage resistances/immunities from the SRD 5.2
        # template when the spec leaves BOTH empty (host never authored
        # them). SRD 5.2 stat blocks are unconditional (no "from nonmagical
        # attacks" carve-out), so a template-hydrated resistance list always
        # pairs with ``physical_resistances_nonmagical_only=False`` — unlike
        # ``foe.physical_resistances_nonmagical_only`` (host-authored,
        # defaults True for the SRD 5.1 convention).
        resistances = list(foe.damage_resistances)
        immunities = list(foe.damage_immunities)
        nonmagical_only = foe.physical_resistances_nonmagical_only
        # F1b (2026-08-26) — hydrate the five non-DEX ability scores,
        # proficiency bonus, and save/skill proficiencies from the SRD
        # monster template when one is set. Dexterity is spec-authoritative
        # only when the host moved it away from the ``10`` default sentinel
        # (an EncounterMemberSpec can't distinguish "left at 10" from
        # "explicitly set to 10", so 10 always defers to the template).
        # Read by ``activities/actor_stats`` on every save/check path (F1c/F1d);
        # a foe with no ``monster_template_slug`` keeps the spec's values.
        # SRD 5.2 stat blocks list Senses and Condition Immunities: the
        # template supplies both unless the host set them (``senses`` not
        # ``None``; a non-empty ``condition_immunities``).
        template_kw: dict[str, Any] = {}
        senses = foe.senses
        condition_immunities = list(foe.condition_immunities)
        if foe.monster_template_slug:
            monster = get_lib_loader().get_monster(foe.monster_template_slug)
            if monster is not None:
                if senses is None:
                    senses = _monster_senses(monster)
                if not condition_immunities:
                    condition_immunities = list(monster.condition_immunities)
                if not vulnerabilities:
                    vulnerabilities = list(monster.damage_vulnerabilities)
                if not resistances and not immunities:
                    resistances = list(monster.damage_resistances)
                    immunities = list(monster.damage_immunities)
                    nonmagical_only = False
                sc = monster.ability_scores
                template_kw = {
                    "strength": sc.str,
                    "constitution": sc.con,
                    "intelligence": sc.int,
                    "wisdom": sc.wis,
                    "charisma": sc.cha,
                    "proficiency_bonus_override": monster.proficiency_bonus,
                    "save_proficiencies": [
                        a
                        for a in ("str", "dex", "con", "int", "wis", "cha")
                        if getattr(monster.saving_throws, a) is not None
                    ],
                    "skill_proficiencies": [
                        k for k, v in monster.skills.model_dump().items() if v is not None
                    ],
                    "skill_expertise": _printed_expertise(monster),
                    "trait_mechanics": [
                        a.mechanic for a in monster.special_abilities if a.mechanic is not None
                    ],
                    # SRD §Spellcasting — the ability a monster's innate/
                    # prepared spells key off. ``None`` for a
                    # template with no cast-bearing actions (unchanged
                    # ``Combatant`` default).
                    "spellcasting_ability": monster.spellcasting_ability,
                }
                legendary_actions_max = _legendary_action_uses_max(monster)
                if legendary_actions_max:
                    template_kw["legendary_actions_max"] = legendary_actions_max
                    template_kw["legendary_actions_remaining"] = legendary_actions_max
                legendary_resistances_max = _legendary_resistance_max(monster)
                if legendary_resistances_max:
                    template_kw["legendary_resistances_max"] = legendary_resistances_max
                    template_kw["legendary_resistances_remaining"] = legendary_resistances_max
                if foe.dexterity == 10:
                    template_kw["dexterity"] = sc.dex
        combatants.append(
            Combatant(
                entity_id=foe.entity_id,
                entity_type=foe.entity_type,
                name=foe.name,
                initiative=foe.initiative,
                hp_current=foe.hp_current,
                hp_max=foe.hp_max,
                ac=foe.ac,
                attack_bonus=foe.attack_bonus,
                damage_dice=foe.damage_dice,
                damage_type=foe.damage_type,
                behavior_profile=foe.behavior_profile,
                dexterity=template_kw.pop("dexterity", foe.dexterity),
                creature_type=foe.creature_type,
                damage_resistances=resistances,
                damage_immunities=immunities,
                damage_vulnerabilities=vulnerabilities,
                condition_immunities=condition_immunities,
                senses=senses if senses is not None else CombatantSenses(),
                physical_resistances_nonmagical_only=nonmagical_only,
                base_speed=foe.base_speed,
                movement_remaining=foe.base_speed,
                like_a_character=foe.like_a_character,
                **template_kw,
            )
        )
        actor_zone[foe.entity_id] = foe.zone_id
        tracked_hp[foe.entity_id] = foe.hp_current
        if foe.monster_template_slug:
            monster_slug_by_entity[foe.entity_id] = foe.monster_template_slug
        if foe.xp_value > 0:
            xp_value_by_entity[foe.entity_id] = foe.xp_value


def _resolve_topology(
    party: list[PartyMemberSpec],
    encounter: list[EncounterMemberSpec],
    grid_scene: GridScene,
) -> GridTopology:
    """The combat's ``GridTopology``, after validating every start cell. Raises
    ``ValueError`` when ``grid_scene`` is missing or a start cell is out of
    bounds or blocked.
    """
    if grid_scene is None:
        raise ValueError("start_combat: grid_scene is required")
    grid = GridTopology(grid_scene)
    # Reject combatants whose start cell is out of bounds or impassable —
    # an illegal start position would silently disable the range/move gates
    # for that actor (they read actor_zone, which would hold a bad cell).
    members: list[PartyMemberSpec | EncounterMemberSpec] = [*party, *encounter]
    for spec in members:
        if not grid.is_valid_cell(spec.zone_id):
            raise ValueError(
                f"start_combat: {spec.entity_id} start cell {spec.zone_id!r} "
                f"is out of bounds or blocked"
            )
    return grid


def _seed_active_effects(live: _LiveCombat, active_effects: Sequence[ActiveEffect]) -> None:
    """Seed ``live`` from caller-supplied ActiveEffects, mutating ``live`` in
    place: append to active_effects, parse the concentration chain (and write
    the caster's concentration_effect_id), build conditions_by_effect, and
    project active_conditions + per-combatant Combatant.conditions.
    """
    for eff in active_effects:
        with _following_hp_max(live, eff.target_id):
            live.active_effects.setdefault(eff.target_id, []).append(eff)

        # Concentration chain: parse caster_id from origin convention
        # "cast:<slug>:<caster_id>". Equipped-item enchantments use
        # "item:<item_id>:<effect_id>" — no caster, skipped.
        if eff.flags.get("concentration"):
            origin = eff.origin or ""
            caster_id: str | None = None
            if origin.startswith("cast:"):
                parts = origin.split(":", 2)
                if len(parts) == 3:
                    caster_id = parts[2]
            if caster_id:
                chain = live.concentration_chain.setdefault(caster_id, [])
                identity = (eff.target_id, eff.id, eff.origin)
                if identity not in chain:
                    chain.append(identity)
                # The caster's own field too, or a host doesn't see that they
                # concentrate on it.
                holder = _find_combatant(live, caster_id)
                if holder is not None and holder.concentration_effect_id is None:
                    _update_combatant(live, caster_id, concentration_effect_id=eff.id)

        # SRD §Condition Immunity — the same gate the runtime
        # ``EffectApplied`` fold and ``activities/effects.py`` apply: a status
        # the target is immune to never attaches, on EITHER store. A seeded
        # effect is the one path that writes ``live.active_conditions``
        # directly, so without this the host-facing view (``views.py``) and
        # ``Combatant.conditions`` would BOTH carry a condition the creature
        # cannot suffer. The ActiveEffect itself is still seeded (its non-
        # condition riders stay live), exactly as the emit-path keeps the
        # ``EffectApplied`` and drops only the ``ConditionApplied``.
        target_combatant = _find_combatant(live, eff.target_id)
        statuses = [
            s
            for s in sorted(eff.statuses)
            if target_combatant is None
            or not is_condition_immune(target_combatant, s, imposed=eff.statuses)
        ]

        # Conditions-by-effect: every status the effect imposes is
        # attributed to (target_id, id, origin), so expire/concentration
        # cascade can find them.
        if statuses:
            key = (eff.target_id, eff.id, eff.origin)
            existing = live.conditions_by_effect.get(key)
            if existing is None:
                live.conditions_by_effect[key] = statuses
            else:
                for status in statuses:
                    if status not in existing:
                        existing.append(status)

        if not statuses:
            continue
        # Also project into live.active_conditions — the coarse per-entity
        # name set a host mirrors into its own storage — so a seeded status
        # is there on the next sync. Without this, statuses only land on
        # initiative[*].conditions (set below) and are silently dropped when
        # a host rebuilds its own condition storage from active_conditions.
        live.active_conditions.setdefault(eff.target_id, set()).update(statuses)
        if target_combatant is None:
            continue
        existing_keys = {(ac.condition, ac.source_effect_id) for ac in target_combatant.conditions}
        added = [
            ActiveCondition(
                condition=status,
                source_entity_id="implied:effect",
                scope="combat",
                source_effect_id=eff.id,
            )
            for status in statuses
            if (status, eff.id) not in existing_keys
        ]
        _update_combatant(live, eff.target_id, conditions=[*target_combatant.conditions, *added])


def _seeded_incapacitated_ids(active_effects: Sequence[ActiveEffect]) -> frozenset[str]:
    """Entity ids whose SEEDED ``active_effects`` (passed into ``start_combat``,
    before any ``Combatant`` exists) carry a status that is Incapacitated or
    implies it (Paralyzed / Petrified / Stunned / Unconscious — SRD 5.2
    ``CONDITION_IMPLIES``). Reuses the same implication chain
    ``is_condition_active`` walks for the live-combat Incapacitated read
    (``_sneak_ally_adjacent_map`` et al.), applied here to the pre-seat
    effect statuses rather than ``Combatant.conditions``.
    """
    ids: set[str] = set()
    for eff in active_effects:
        if is_condition_active(Condition.INCAPACITATED, list(eff.statuses)):
            ids.add(eff.target_id)
    return frozenset(ids)


def _resolve_initiative(
    spec: PartyMemberSpec | EncounterMemberSpec,
    rng: random.Random,
    seeded_incapacitated: frozenset[str],
) -> int:
    """SRD 5.2 Initiative: "every participant rolls Initiative; they make a
    Dexterity check". ``spec.initiative`` being an explicit int always wins
    (zero RNG draws — the legacy / host-supplied path). ``None`` opts into an
    engine-rolled d20 + ``_initiative_modifier``. Surprise (and Incapacitated at roll
    time — both SRD-cited on the spec fields / ``_seeded_incapacitated_ids``)
    impose Disadvantage per SRD 5.2 Surprise / the Incapacitated glossary
    entry.
    """
    if spec.initiative is not None:
        return spec.initiative
    disadvantage = spec.is_surprised or spec.entity_id in seeded_incapacitated
    features = _granted_feature_slugs(spec) if isinstance(spec, PartyMemberSpec) else set()
    sources = AdvantageSources(
        advantage=("trait",) if features & _QUICK_TO_ACT else (),
        disadvantage=("condition:attacker",) if disadvantage else (),
    )
    modifier = _initiative_modifier(spec)
    return roll_d20_test(rng, modifier, sources, lucky=HALFLING_LUCK in features).total


def _with_group_initiative(
    encounter: list[EncounterMemberSpec],
    rng: random.Random,
    seeded_incapacitated: frozenset[str],
) -> list[EncounterMemberSpec]:
    """SRD 5.2 Initiative: "For a group of identical creatures, the GM makes a single
    roll, so each member of the group has the same Initiative." Identical are those of
    one stat block, on one side, that would roll the same way: a surprised one and one
    that isn't roll apart. A member without a stat block rolls for itself."""
    rolled: dict[tuple[str, str, int, bool], int] = {}
    seated = []
    for member in encounter:
        slug = member.monster_template_slug
        if member.initiative is not None or slug is None:
            initiative = _resolve_initiative(member, rng, seeded_incapacitated)
        else:
            hindered = member.is_surprised or member.entity_id in seeded_incapacitated
            group = (slug, member.side, _initiative_modifier(member), hindered)
            if group not in rolled:
                rolled[group] = _resolve_initiative(member, rng, seeded_incapacitated)
            initiative = rolled[group]
        seated.append(member.model_copy(update={"initiative": initiative}))
    return seated


#: SRD 5.2 Feral Instinct, Remarkable Athlete: "you have Advantage on Initiative rolls".
_QUICK_TO_ACT: Final = frozenset({"feral-instinct", "remarkable-athlete"})

# SRD 5.2 feat slugs this module applies (``PartyMemberSpec.feats``).
_ALERT: Final = "alert"


def _initiative_modifier(spec: PartyMemberSpec | EncounterMemberSpec) -> int:
    """What an engine-rolled Initiative adds. A character's Dexterity modifier,
    and with SRD 5.2 Alert its Proficiency Bonus: "When you roll Initiative, you
    can add your Proficiency Bonus to the roll." An encounter member with a
    resolvable ``monster_template_slug`` and its Dexterity, or the ``10`` that
    defers to it (``_build_foe_combatants``), adds what that stat block prints
    ("Initiative +12 (22)"); any other one its Dexterity modifier."""
    if isinstance(spec, PartyMemberSpec):
        alert = proficiency_bonus(spec.character_level) if _ALERT in spec.feats else 0
        return ability_modifier(spec.dexterity) + alert
    slug = spec.monster_template_slug
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None or spec.dexterity not in (10, monster.ability_scores.dex):
        return ability_modifier(spec.dexterity)
    if monster.initiative_bonus is None:
        return ability_modifier(monster.ability_scores.dex)
    return monster.initiative_bonus
