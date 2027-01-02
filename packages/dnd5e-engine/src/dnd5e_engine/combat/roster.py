"""The creatures in the order of turns: found, changed, seated and removed, and what each of
them has by its class, its stat block and the effects on it, ways out of what holds it included."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, NamedTuple, cast

from dnd5e_srd_data.schema.item import Item, Weapon
from dnd5e_srd_data.schema.monster import CreatureSize
from dnd5e_srd_data.schema.spell import SpellEnding

from dnd5e_engine.activities.actor_stats import (
    ABILITY_CODES,
    ability_modifier_of,
    ability_scores_of,
    check_modifier,
    proficiency_bonus_of,
)
from dnd5e_engine.activities.conjuration import SUMMONED_STAT_BLOCKS, StatBlockMagnitudes
from dnd5e_engine.activities.passive_stats import MOVE_WALK_KEY
from dnd5e_engine.activities.scale import build_scale_values, feature_owners
from dnd5e_engine.combat.live_state import _LiveCombat, _Transform
from dnd5e_engine.events import Ability
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rest import FEATURE_USE_COUNTER_PREFIX
from dnd5e_engine.rules.character import extra_attack_count, leveled_feature_slugs, names_weapon
from dnd5e_engine.rules.conditions import (
    active_condition_names,
    conditions_block_actions,
    exhaustion_level_of,
    project_speed,
)
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.rules.effects import filter_changes_by_bucket, once_per_spell
from dnd5e_engine.rules.skills import SKILL_CODE_TO_SLUG
from dnd5e_engine.rules.uses import UsesRollData, evaluate_uses_formula
from dnd5e_engine.specs import PartyMemberSpec
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import ActiveEffect

#: ``ActiveEffect.origin`` prefixes whose THIRD ``:``-segment is the entity that
#: created the effect: ``cast:<slug>:<caster_id>`` for a spell,
#: ``grapple:<slug>:<grappler_id>`` for a grapple (an Unarmed Strike's, or the
#: stat-block action's that holds), ``action:<slug>:<creature_id>`` for any
#: other condition a stat-block action causes (``_impose_action_condition``).
_ENTITY_ORIGIN_PREFIXES: frozenset[str] = frozenset({"cast", "grapple", "action"})


def _origin_entity(origin: str | None) -> str | None:
    """The creature an effect ``origin`` names (``_ENTITY_ORIGIN_PREFIXES``)."""
    parts = (origin or "").split(":", 2)
    return parts[2] if len(parts) == 3 and parts[0] in _ENTITY_ORIGIN_PREFIXES else None


def _attuned_to(item: Item, wielder: Combatant) -> bool:
    """SRD 5.2 Attunement: "Some magic items require a creature to form a
    bond—called Attunement—with them before the creature can use an item's
    magical properties." True unless ``item`` requires attunement and
    ``wielder`` is not attuned to it."""
    return not item.requires_attunement or item.slug in wielder.attuned_items


def can_use_mastery(wielder: Combatant, weapon: Weapon) -> bool:
    """SRD 5.2 Weapon Mastery: "Your training with weapons allows you to use the
    mastery properties of two kinds of weapons of your choice with which you have
    proficiency". No stat block has the feature."""
    if wielder.entity_type != "Character":
        return False
    if wielder.weapon_masteries is None:
        return True
    return names_weapon(wielder.weapon_masteries, weapon) and _is_proficient_with_weapon(
        wielder, weapon
    )


def _fell(live: _LiveCombat, actor: Combatant) -> bool:
    """Whether ``actor`` is down in the middle of its own act: its blow was thrown back
    at it (Deflect Attacks)."""
    now = _find_combatant(live, actor.entity_id)
    return now is None or now.hp_current <= 0


def _size_of(live: _LiveCombat, creature: Combatant) -> CreatureSize:
    """The size of ``creature``'s current stat block, else of its species; Medium
    for one with neither."""
    slug = _current_stat_block_slug(live, creature.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is not None:
        return monster.creature_size
    species = get_lib_loader().get_species(creature.species_slug) if creature.species_slug else None
    return species.size if species is not None else CreatureSize.MEDIUM


def _stat_block_athletics(live: _LiveCombat, creature: Combatant) -> int:
    """The Strength (Athletics) bonus ``creature``'s current stat block prints,
    its Strength modifier when it prints none."""
    slug = _current_stat_block_slug(live, creature.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None:  # pragma: no cover - the action that holds is a stat block's
        return ability_modifier(creature.strength)
    printed = monster.skills.athletics
    return printed if printed is not None else ability_modifier(monster.ability_scores.str)


def _current_actor(live: _LiveCombat) -> Combatant:
    return live.initiative[live.current_turn_index]


def _condition_names(c: Combatant) -> list[str]:
    """The combatant's active condition slugs (``is_condition_active`` resolves
    ``CONDITION_IMPLIES`` from the names, so implied conditions need not be
    materialised on ``Combatant.conditions``)."""
    return active_condition_names(c.conditions)


def _effective_speed(c: Combatant, live: _LiveCombat | None = None) -> int:
    """``_speed_outside_areas``, halved for a creature that stands in an Emanation.
    SRD 5.2 Spirit Guardians: "Any other creature's Speed is halved in the
    Emanation". Two of them halve it once: "the effects of the same spell cast multiple
    times don't combine"."""
    speed = _speed_outside_areas(c, live)
    slowed = live is not None and any(
        e.halves_speed and c.entity_id in e.inside for e in live.lasting_areas
    )
    return speed // 2 if slowed else speed


def _speed_outside_areas(c: Combatant, live: _LiveCombat | None = None) -> int:
    """SRD 5.2 walking Speed under the combatant's conditions
    (``rules.conditions.project_speed``): 0 under a Speed-0 condition, else
    ``base_speed`` plus its live ``speed.walk.bonus`` effects and what a spell
    on it changes (``_spell_speed``), minus ``5 x exhaustion level``.

    SRD 5.2 §Weapon Mastery, Slow: when ``live`` is supplied
    and ``c`` carries any outstanding ``live.slow_marks`` entry, a FLAT
    10 ft comes off on top ("the Speed reduction doesn't exceed 10 feet" —
    one deduction regardless of how many slow-weapon hits landed), floored
    at 0. ``live=None`` (unit-test / pre-combat callers) projects
    conditions only.
    """
    if c.speed_held:
        return 0
    walk = c.base_speed
    if live is not None:
        effects = once_per_spell(live.active_effects.get(c.entity_id, ()))
        walk = _spell_speed(walk + _walk_speed_bonus(effects), effects)
    speed = project_speed(walk, _condition_names(c), exhaustion_level_of(c.conditions))
    if live is not None and live.slow_marks.get(c.entity_id):
        speed = max(0, speed - 10)
    return speed // 2 if c.speed_halved_by is not None else speed


def _spell_speed(walk: int, effects: Sequence[ActiveEffect]) -> int:
    """``walk`` under the spells among ``effects`` that change a Speed.

    SRD 5.2 Haste: "the target's Speed is doubled"; Slow: "Its Speed is
    halved"; Ray of Frost: "its Speed is reduced by 10 feet"; Longstrider adds
    10; Haste's lethargy and Flesh to Stone leave 0. What adds counts before
    what multiplies, and a Speed set to 0 stays 0. A feature's or an item's own
    change is already in ``base_speed`` (``interpret_passive_stats``) and is
    not read again.
    """
    changes = [
        (change.mode, value)
        for effect in effects
        if _from_spell(effect)
        for change in effect.changes
        if change.key == MOVE_WALK_KEY and (value := _speed_value(change.value)) is not None
    ]
    speed = walk + sum(value for mode, value in changes if mode == "add")
    for mode, value in changes:
        if mode == "multiply":
            speed *= value
    for mode, value in changes:
        if mode == "downgrade":
            speed = min(speed, value)
    return max(0, int(speed))


def _from_spell(effect: ActiveEffect) -> bool:
    return effect.source is not None and effect.source.kind == "spell"


def _speed_value(value: bool | int | str) -> float | None:
    """The number a Speed change carries ("2", "0.5", "-10"), if it is one."""
    try:
        return float(value)
    except ValueError:
        return None


def _walk_speed_bonus(effects: Sequence[ActiveEffect]) -> int:
    """The flat walking-Speed bonus a combatant's live effects grant.

    Read on every Speed query rather than folded into ``base_speed`` so an
    effect that starts or ends mid-combat moves Speed from then on, and so the
    build-derived bonus ``base_speed`` already carries is never counted twice.
    Only ``add`` changes with an integer value count: the key names an
    additive bonus, and a dice value would draw from the seeded stream on a
    read-only query (determinism contract).
    """
    return sum(
        amount
        for change in filter_changes_by_bucket(effects, "speed.walk.bonus")
        if change.mode == "add" and (amount := _flat_change_value(change.value)) is not None
    )


def _dodge_benefit_active(live: _LiveCombat, c: Combatant) -> bool:
    """SRD 5.2 §Actions in Combat — Dodge. True while ``c``'s
    Dodge benefit is live: the combatant took the Dodge action this turn (or
    a prior turn, "until the start of your next turn") AND has not lost it
    under the SRD loss clause — *"You lose these benefits if you have the
    Incapacitated condition or if your Speed is 0."* ``live`` feeds the
    Slow-mastery Speed projection. This predicate does NOT
    itself apply the SRD "if you can see the attacker" conjunct on the
    attack-disadvantage half — callers building a ``target_dodging`` map
    (C16b) AND this result with ``_combatant_can_see(live, dodger,
    attacker)`` at the call site, since only the caller has the attacker in
    scope.
    """
    return (
        c.dodging
        and not conditions_block_actions(_condition_names(c))
        and _effective_speed(c, live) > 0
    )


def _movement_cap(live: _LiveCombat, c: Combatant) -> int:
    """The most movement ``c`` can have left: its effective Speed, once more
    for each Dash it has taken this turn."""
    dashes = live.dashes_this_turn if c.entity_id == live.current_actor_id else 0
    return _effective_speed(c, live) * (1 + dashes)


def _clamp_movement_budget(live: _LiveCombat, entity_id: str) -> None:
    """Re-project one combatant's ``movement_remaining`` after its conditions
    changed mid-turn: never above ``_movement_cap`` (a creature grappled
    mid-move loses the rest of its budget; the budget is never RAISED here —
    only the turn-start reset, Dash and ``_restore_withheld_movement`` add
    movement). What Speed 0 takes from the current actor is withheld, not
    lost."""
    c = _find_combatant(live, entity_id)
    if c is None:
        return
    cap = _movement_cap(live, c)
    if c.movement_remaining > cap:
        if cap == 0 and entity_id == live.current_actor_id:
            live.movement_withheld = c.movement_remaining
        _update_combatant(live, entity_id, movement_remaining=cap)


def _restore_withheld_movement(live: _LiveCombat, entity_id: str) -> None:
    """Give the current actor back the movement Speed 0 withheld, once its
    Speed is above 0 again. SRD 5.2 Unconscious, Grappled, Restrained,
    Paralyzed and Petrified set Speed 0 "while you have the ... condition", so
    a creature freed on its own turn has its Speed for the rest of it, less
    the movement it already spent. A no-op for any other creature, and while
    another source still holds its Speed at 0."""
    if entity_id != live.current_actor_id or live.movement_withheld == 0:
        return
    c = _find_combatant(live, entity_id)
    if c is None:
        return
    cap = _movement_cap(live, c)
    if cap == 0:
        return
    _update_combatant(live, entity_id, movement_remaining=min(cap, live.movement_withheld))
    live.movement_withheld = 0


def _find_combatant(live: _LiveCombat, entity_id: str) -> Combatant | None:
    """Locate a combatant in the live initiative by entity id."""
    for c in live.initiative:
        if c.entity_id == entity_id:
            return c
    return None


# What Turn Undead leaves on a creature that failed its save (the id from the
# effect's name, "Turned").
_TURNED_EFFECT_ID: Final = "effect:turned"


def _dashed_movement(live: _LiveCombat, current: Combatant) -> int:
    """The movement ``current`` has left with one more Dash. What it moved beyond its
    Speed, before an Emanation halved that, comes off."""
    dashed = _effective_speed(current, live) - live.movement_overrun
    live.movement_overrun = max(0, -dashed)
    return current.movement_remaining + max(0, dashed)


def _hp_max_for(live: _LiveCombat, entity_id: str) -> int:
    c = _find_combatant(live, entity_id)
    return 0 if c is None else c.hp_max or c.hp_current


def _makes_death_saves(creature: Combatant) -> bool:
    """Whether it falls Unconscious at 0 Hit Points instead of dying: a character, or
    whom the host treats like one (``EncounterMemberSpec.like_a_character``)."""
    return creature.entity_type == "Character" or creature.like_a_character


def _out_of_the_fight(live: _LiveCombat) -> frozenset[str]:
    """The dead, the knocked out, and the hostiles that lie at 0 Hit Points."""
    down = {
        c.entity_id
        for c in live.initiative
        if c.entity_id in live.encounter_ids and live.tracked_hp.get(c.entity_id, 1) <= 0
    }
    return live.dead_ids | live.knocked_out_ids | down


def _target_kind_for(live: _LiveCombat, entity_id: str) -> Literal["character", "npc", "monster"]:
    c = _find_combatant(live, entity_id)
    if c is not None and c.entity_type == "Character":
        return "character"
    return "npc" if c is not None and c.entity_type == "NPC" else "monster"


def _flat_change_value(value: bool | int | str) -> int | None:
    """The int a D20-test bonus change contributes, or ``None`` to skip it.

    ``check_modifiers[id]["ability_mods"/"skills"]`` and
    ``save_modifiers[id]["saves"]`` are RESOLVED INTEGER sidecars — the consumers
    (``activities/check.py::resolve_check``, ``activities/save.py``) add them to a
    natural d20 with no dice parser. So unlike the neighbouring
    ``passive_save_bonus`` / ``passive_to_hit_bonus`` sidecars (signed dice
    STRINGS their consumers roll), a dice-valued change on these buckets is
    dropped rather than folded: rolling it here would both mis-type the sidecar
    and consume RNG draws inside a projection that must stay draw-free
    (determinism contract). Plain integer strings ("2", "-1") still fold.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value.strip())
    except ValueError:
        return None


_PERSISTENT_RAGE_FEATURE: Final = "persistent-rage"
# The id ``passive_effect_to_active_effect`` gives the corpus effect named
# "Rage"; a Rage a host seeds through ``start_combat`` carries it too.
_RAGE_EFFECT_ID: Final = "effect:rage"


def _rage_effect(live: _LiveCombat, entity_id: str) -> ActiveEffect | None:
    """``entity_id``'s live Rage, or ``None`` when it isn't raging."""
    return _live_effect(live, entity_id, _RAGE_EFFECT_ID)


def _has_persistent_rage(live: _LiveCombat, entity_id: str) -> bool:
    """SRD 5.2 Persistent Rage (Barbarian 15): "your Rage is so fierce that it
    now lasts for 10 minutes without you needing to do anything to extend it
    from round to round." """
    c = _find_combatant(live, entity_id)
    return c is not None and _PERSISTENT_RAGE_FEATURE in _granted_feature_slugs(c)


def _endings_of(
    live: _LiveCombat, entity_id: str
) -> Iterator[tuple[tuple[str, str, str], dict[str, Any]]]:
    """Each way out of what holds ``entity_id``, as long as the ones before it leave it
    alive and held."""
    for identity, specs in list(live.repeat_save_on_turn_end.items()):
        for spec in list(specs) if identity[0] == entity_id else ():
            held = live.repeat_save_on_turn_end.get(identity, ())
            if entity_id not in live.dead_ids and any(spec is each for each in held):
                yield identity, spec


#: What ``WayOut.spell_id`` and ``DamageApplied.source_id`` name the flames of an
#: Alchemist's Fire, and the name of its effect in the data.
BURNING: Final = "burning"


def _flames_on(live: _LiveCombat, entity_id: str) -> list[ActiveEffect]:
    """The effects by which ``entity_id`` is burning."""
    return [e for e in live.active_effects.get(entity_id, []) if e.name.lower() == BURNING]


@dataclass(frozen=True)
class WayOut:
    """An action that frees a creature from what holds it, by the rules of a grapple
    or in the words of a spell: SRD 5.2 Entangle, "A Restrained target can take an action
    to make a Strength (Athletics) check against your spell save DC. On a success, it
    frees itself".

    ``spell_id`` is ``None`` for a grapple, and ``BURNING`` for the flames on a
    creature: SRD 5.2 Burning, "As an action, you can extinguish fire on yourself by
    giving yourself the Prone condition and rolling on the ground. The fire also goes out
    if it is doused, submerged, or suffocated". The SRD names no cost for the second, so
    somebody else pays what the creature itself would, an action. With a ``skill``,
    the action is an ability check against ``dc``; with an ``ability`` alone, the
    creature repeats its saving throw against ``dc`` (Irresistible Dance); with neither,
    the action ends the hold without a roll (somebody shakes a creature
    awake from Sleep). ``by_itself``: the held creature takes it with ``escape_grapple``.
    ``by_others``: somebody on its side within 5 feet takes it with ``help``."""

    spell_id: str | None
    ability: Ability | None
    skill: str | None
    dc: int | None
    by_itself: bool
    by_others: bool


def _escapable_grapple(current: Combatant) -> ActiveCondition | None:
    """The Grappled entry an escape rolls against: the first one storing an
    escape DC. Only a Grapple stores one; a Grappled an effect imposes (a
    seeded one, or one still kept by another effect after the grapple ends)
    carries none, so it gives an escape nothing to roll against."""
    return next(
        (ac for ac in current.conditions if ac.condition == "grappled" and ac.save_dc is not None),
        None,
    )


class _Hold(NamedTuple):
    """What an action can free a creature from: the way out, and the entry of
    ``_LiveCombat.repeat_save_on_turn_end`` it ends, ``None`` for a grapple."""

    way: WayOut
    spell: tuple[tuple[str, str, str], dict[str, Any]] | None


def _ways_out(live: _LiveCombat, held: Combatant) -> list[_Hold]:
    """What an action can free ``held`` from, a grapple first.

    SRD 5.2 "Ending a Grapple": the escaper picks Athletics or Acrobatics, by
    whichever check modifier is higher (tie -> Athletics). The escape DC is the
    STORED one, never recomputed: the grappler's Strength may have changed since."""
    holds: list[_Hold] = []
    if (grapple := _escapable_grapple(held)) is not None:
        athletics, acrobatics = (
            check_modifier(held, "str", "athletics").total,
            check_modifier(held, "dex", "acrobatics").total,
        )
        ability: Ability = "str" if athletics >= acrobatics else "dex"
        skill = "athletics" if athletics >= acrobatics else "acrobatics"
        way = WayOut(None, ability, skill, grapple.save_dc, by_itself=True, by_others=False)
        holds.append(_Hold(way, None))
    for identity, spec in _endings_of(live, held.entity_id):
        ending: SpellEnding | None = spec.get("ending")
        if ending is None:
            continue
        check, others = ending.check, ending.by_others
        repeats = ending.save is not None and "action" in ending.save.when
        if check is not None:
            way = WayOut(
                spec["spell_id"],
                cast(Ability, check.ability),
                SKILL_CODE_TO_SLUG[check.skill],
                check.dc or spec["dc"],
                by_itself=True,
                by_others=others,
            )
        elif repeats:
            way = WayOut(
                spec["spell_id"], spec["ability"], None, spec["dc"], by_itself=True, by_others=False
            )
        elif others:
            way = WayOut(spec["spell_id"], None, None, None, by_itself=False, by_others=True)
        else:
            continue
        holds.append(_Hold(way, (identity, spec)))
    if held.entity_id not in live.dead_ids and _flames_on(live, held.entity_id):
        holds.append(_Hold(WayOut(BURNING, None, None, None, by_itself=True, by_others=True), None))
    return holds


def _is_proficient_with_weapon(current: Combatant, weapon: Weapon | None) -> bool:
    """SRD 5.2 §Weapon Proficiency — "Anyone can wield a weapon, but you must
    have proficiency with it to add your Proficiency Bonus to an attack roll
    you make with it." (packs/_source/content24/chapter-6/equipment.yml, id
    dWQ2ZTLOuKr3PMAx). "A monster is proficient with any weapon in its stat
    block" (same source) — monsters never carry an explicit
    ``weapon_proficiencies`` list, so ``current.weapon_proficiencies is None``
    covers them for free.

    ``current.weapon_proficiencies is None`` is the unset sentinel: the host
    never opted into enforcement (``PartyMemberSpec.weapon_proficiencies``
    unset), so proficiency is assumed — this reproduces every pre-C15
    fixture byte-identically. ``weapon is None`` covers non-weapon resolution
    paths (spells, features) where proficiency never applies. Otherwise,
    proficient iff the caster's explicit list (empty for "proficient
    in nothing") names the weapon (``names_weapon``: its category, its slug or
    the kind it is).
    """
    if current.weapon_proficiencies is None or weapon is None:
        return True
    return names_weapon(current.weapon_proficiencies, weapon)


def _own_attacks_per_action(current: Combatant) -> int:
    """SRD 5.2 Extra Attack: one attack plus the highest qualifying tier's extra
    attacks (``rules.character.extra_attack_count``; tiers never add)."""
    if current.class_slug is None:
        return 1
    return 1 + extra_attack_count(_granted_feature_slugs(current))


def _attacks_per_action(live: _LiveCombat, current: Combatant) -> int:
    """The swings one Attack action gives ``current``: its form's count while
    it is transformed (C21 — the form's Multiattack, or for Wild Shape the
    higher of that and the creature's own Extra Attack, as ``_apply_transform``
    fixed it), a summon's Multiattack count at its spell's level (fixed when it
    was seated), else its own (``_own_attacks_per_action``)."""
    transform = _transform_of(live, current.entity_id)
    if transform is not None:
        return transform.attacks_per_action
    summon = live.summons.get(current.entity_id)
    if summon is not None:
        return summon.attacks_per_action
    return _own_attacks_per_action(current)


def _class_levels(c: Combatant | PartyMemberSpec) -> dict[str, int]:
    """Per-class levels: the host's ``classes`` map, else the one class at the
    total character level (every host before 0.6)."""
    if c.classes:
        return dict(c.classes)
    return {c.class_slug: c.character_level} if c.class_slug else {}


def _scale_values_of(c: Combatant) -> dict[str, int | str]:
    """``c``'s ``@scale.*`` values: each class and its subclass at that class's
    level, the species at the character level (``build_scale_values``)."""
    return build_scale_values(
        class_slug=c.class_slug,
        subclass_slug=c.subclass_slug,
        species_slug=c.species_slug,
        level=c.character_level,
        loader=get_lib_loader(),
        classes=_class_levels(c),
    )


def _granted_feature_slugs(caster: Combatant | PartyMemberSpec) -> frozenset[str]:
    """Feature slugs the caster's class(es) (+ subclass) + species grants at/below
    each source's own level, plus the options picked from their feature-choice
    pools (``Combatant.chosen_features``: an Eldritch Invocation, a Metamagic
    option, a Giant Ancestry boon).

    The USE_FEATURE repertoire gate: a PC may only invoke a feature its
    class, subclass, or species ``granted_features`` list grants at a level no
    higher than that source's own level — each class at its own level, the
    subclass at its class's level, the species at character level. A host
    routes both class AND species features through USE_FEATURE, so the
    gate must accept either source. Monsters / casters with no classes and no
    ``species_slug`` grant nothing (empty set ⇒ every USE_FEATURE rejected,
    the correct default).
    """
    owners = feature_owners(
        classes=_class_levels(caster),
        subclass_slug=caster.subclass_slug,
        species_slug=caster.species_slug,
        level=caster.character_level,
        loader=get_lib_loader(),
    )
    leveled = leveled_feature_slugs([(doc, level) for _, doc, level in owners])
    return frozenset(leveled) | frozenset(caster.chosen_features)


def _features_in_force(live: _LiveCombat, c: Combatant) -> frozenset[str]:
    """The features ``c`` has in the body it has now. SRD 5.2 Wild Shape lets it retain "class
    features ... and feats", not its species' traits; a Polymorph keeps neither."""
    if c.entity_id not in live.transforms:
        return _granted_feature_slugs(c)
    if not _is_wild_shaped(live, c.entity_id):
        return frozenset()
    return _granted_feature_slugs(c.model_copy(update={"species_slug": None}))


def _uses_roll_data(caster: Combatant, scale_values: Mapping[str, int | str]) -> UsesRollData:
    """The caster's numbers for a ``uses.max`` formula."""
    return UsesRollData(
        proficiency_bonus=proficiency_bonus_of(caster),
        ability_modifiers={code: ability_modifier_of(caster, code) for code in ABILITY_CODES},
        class_levels=_class_levels(caster),
        scale_values=scale_values,
    )


def _feature_use_cap(feature: Any, roll_data: UsesRollData) -> int | None:
    """Resolve a feature's per-rest use cap from its typed ``uses`` block.

    ``None`` — UNCAPPED, never gated — for no ``uses`` block, an empty
    ``uses.max``, a formula ``rules.uses.evaluate_uses_formula`` can't
    evaluate, or a result below 1 (no SRD feature has zero uses).
    """
    uses = getattr(feature, "uses", None)
    if uses is None:
        return None
    max_raw = str(getattr(uses, "max", "") or "").strip()
    if not max_raw:
        return None
    cap = evaluate_uses_formula(max_raw, roll_data)
    return cap if cap is not None and cap > 0 else None


def _feature_use_counter_key(feature_id: str) -> str:
    """The ``custom_counters`` sidecar key namespacing a feature's use tally."""
    return f"{FEATURE_USE_COUNTER_PREFIX}{feature_id}"


def _feature_use_spent(live: _LiveCombat, entity_id: str, feature_id: str) -> int:
    """Uses of ``feature_id`` already spent by ``entity_id`` this rest cycle."""
    return (
        live.custom_counters_by_entity.get(entity_id, {})
        .get(_feature_use_counter_key(feature_id), {})
        .get("spent", 0)
    )


def _increment_feature_use(
    live: _LiveCombat, entity_id: str, feature_id: str, amount: int = 1
) -> None:
    """Record ``amount`` spent uses of ``feature_id`` on the caster's sidecar counter."""
    counters = live.custom_counters_by_entity.setdefault(entity_id, {})
    counter = counters.setdefault(_feature_use_counter_key(feature_id), {"spent": 0})
    counter["spent"] = counter.get("spent", 0) + amount


def _turned_by(live: _LiveCombat, entity_id: str) -> list[str]:
    """The creatures whose Turn Undead ``entity_id`` is under."""
    return [
        turner
        for effect in live.active_effects.get(entity_id, [])
        if effect.id == _TURNED_EFFECT_ID and (turner := _origin_entity(effect.origin))
    ]


def _live_effect(live: _LiveCombat, entity_id: str, effect_id: str) -> ActiveEffect | None:
    """``entity_id``'s live effect with id ``effect_id``, or ``None``."""
    return next((e for e in live.active_effects.get(entity_id, []) if e.id == effect_id), None)


def _insert_into_roster(
    live: _LiveCombat, combatant: Combatant, index: int, *, zone_id: str
) -> None:
    """Seat ``combatant`` at ``index`` of the initiative order (C21).

    A positional insert, never a re-sort: SRD 5.2 Summon Dragon, "the
    creature shares your Initiative count, but it takes its turn immediately
    after yours". An insert at or before the current slot moves the pointer
    on by one, so the creature whose turn it is keeps it. Registers the
    creature's zone and tracked Hit Points; emits nothing (the caller emits
    ``CombatantJoined`` with the seat's own fields).
    """
    live.initiative.insert(index, combatant)
    if index <= live.current_turn_index:
        live.current_turn_index += 1
    live.actor_zone[combatant.entity_id] = zone_id
    live.tracked_hp[combatant.entity_id] = combatant.hp_current


def _purge_entity_state(live: _LiveCombat, entity_id: str) -> None:
    """Drop every trace of a creature that left the initiative order (C21):
    its own per-entity state, the marks and grants it holds or sourced, the
    constructs it owns, and the effect identities that target it.

    Another caster's concentration on it keeps running (its
    ``concentration_chain`` entry is kept): SRD 5.2 is silent on a spell whose
    target vanishes, so when that concentration ends its cascade still runs
    and may name the departed id. Its own chain is only dropped here: its
    concentration must already have ended through ``_drop_concentration``
    (``_leave_roster`` runs it first), or the effects it maintained on other
    creatures would outlive it with nothing left to end them.
    """
    per_entity: tuple[dict[str, Any], ...] = (
        live.actor_zone,
        live.monster_slug_by_entity,
        live.xp_value_by_entity,
        live.tracked_hp,
        live.tracked_temp_hp,
        live.undead_fortitude_holds,
        live.active_conditions,
        live.active_effects,
        live.expended_resources,
        live.spell_slots_by_entity,
        live.pact_slots_by_entity,
        live.spells_known_by_entity,
        live.spells_prepared_by_entity,
        live.custom_counters_by_entity,
        live.concentration_chain,
        live.concentration_rounds_remaining,
        live.reaction_effects_pending_expiry,
        live.help_grants,
        live.vex_grants,
        live.study_grants,
        live.sap_marks,
        live.slow_marks,
        live.monster_action_uses_by_entity,
        live.legendary_resistance_armed,
        live.transforms,
        live.summons,
    )
    for eff in live.active_effects.get(entity_id, []):
        live.ended_effects[(entity_id, eff.id, eff.origin)] = eff
    for state in per_entity:
        state.pop(entity_id, None)
    live.hidden_entities.discard(entity_id)
    live.rage_bonus_extensions.discard(entity_id)
    live.attacks_replaced.pop(entity_id, None)
    by_identity: tuple[dict[tuple[str, str, str], Any], ...] = (
        live.conditions_by_effect,
        live.repeat_save_on_turn_end,
    )
    for identities in by_identity:
        for identity in [key for key in identities if key[0] == entity_id]:
            del identities[identity]
    live.pending_reactions[:] = [r for r in live.pending_reactions if r.owner_id != entity_id]
    for construct_id in [k for k, c in live.constructs.items() if c.owner_id == entity_id]:
        del live.constructs[construct_id]
    live.lasting_areas = [area for area in live.lasting_areas if area.owner_id != entity_id]
    for area in live.lasting_areas:
        area.inside.discard(entity_id)
    _purge_references_to(live, entity_id)


def _purge_references_to(live: _LiveCombat, entity_id: str) -> None:
    """Drop ``entity_id`` where it appears inside another creature's entry: a
    Help grant it gave, a Vex grant against it, a Sap mark it sourced, a Slow
    mark it sourced. An entry left empty goes with it."""
    for target in list(live.help_grants):
        helpers = [h for h in live.help_grants[target] if h != entity_id]
        if helpers:
            live.help_grants[target] = helpers
        else:
            del live.help_grants[target]
    for grants in (live.vex_grants, live.study_grants):
        for attacker in list(grants):
            grants[attacker].pop(entity_id, None)
            if not grants[attacker]:
                del grants[attacker]
    for sapped in [s for s, source in live.sap_marks.items() if source == entity_id]:
        del live.sap_marks[sapped]
    for slowed in list(live.slow_marks):
        live.slow_marks[slowed].discard(entity_id)
        if not live.slow_marks[slowed]:
            del live.slow_marks[slowed]


def _remove_from_roster(live: _LiveCombat, entity_id: str) -> bool:
    """Splice ``entity_id`` out of the initiative order and purge its state
    (C21); return whether it was the current actor.

    A removal before the current slot moves the pointer back by one, so the
    current actor keeps its turn. Removing the current actor leaves the
    pointer where it is: that slot now names the next creature, or runs past
    the last slot (the caller opens that turn). Precondition: ``entity_id``
    is in the roster.
    """
    index = next(i for i, c in enumerate(live.initiative) if c.entity_id == entity_id)
    del live.initiative[index]
    _purge_entity_state(live, entity_id)
    was_current = index == live.current_turn_index
    if index < live.current_turn_index:
        live.current_turn_index -= 1
    return was_current


def _has_trait(live: _LiveCombat, entity_id: str, slug: str | None) -> bool:
    """Whether the stat block that ``entity_id`` has now lists the trait ``slug``."""
    block = _current_stat_block_slug(live, entity_id) if slug is not None else None
    monster = get_lib_loader().get_monster(block) if block is not None else None
    return monster is not None and any(a.slug == slug for a in monster.special_abilities)


def _current_movement_cap(live: _LiveCombat) -> int:
    current = _find_combatant(live, live.current_actor_id or "")
    return _movement_cap(live, current) if current is not None else 0


def _refit_movement(live: _LiveCombat, cap_before: int) -> None:
    """The movement the current actor has left once an Emanation has halved its Speed, or
    no longer does. SRD 5.2: "subtract the distance already moved from the new speed. The
    result determines how much farther you can move"."""
    current = _find_combatant(live, live.current_actor_id or "")
    if current is None or (change := _movement_cap(live, current) - cap_before) == 0:
        return
    left = current.movement_remaining - live.movement_overrun + change
    live.movement_overrun = max(0, -left)
    _update_combatant(live, current.entity_id, movement_remaining=max(0, left))


def _transform_of(live: _LiveCombat, entity_id: str) -> _Transform | None:
    return live.transforms.get(entity_id)


def _is_wild_shaped(live: _LiveCombat, entity_id: str) -> bool:
    """``entity_id`` is in a Wild Shape form; a polymorphed creature has no
    form of its own to leave."""
    transform = _transform_of(live, entity_id)
    return transform is not None and transform.source == "wild-shape"


def _stat_block_magnitudes_of(live: _LiveCombat, current: Combatant) -> StatBlockMagnitudes | None:
    """A transformed actor's stat-block numbers: its current six scores (the
    form's physical ones; Wild Shape keeps its own INT / WIS / CHA) and the
    form's Proficiency Bonus, which its stat-block attacks use. A summon's are
    the ones fixed when it was seated, its summoner's to-hit and damage bonus
    included. ``None`` for any other creature."""
    transform = live.transforms.get(current.entity_id)
    if transform is None:
        summon = live.summons.get(current.entity_id)
        return summon.magnitudes if summon is not None else None
    return StatBlockMagnitudes(
        ability_scores=ability_scores_of(current),
        proficiency_bonus=transform.form_proficiency_bonus,
    )


def _own_attack_magnitudes_of(live: _LiveCombat, current: Combatant) -> StatBlockMagnitudes | None:
    """The numbers ``current``'s own stat-block actions roll with: a transformed
    creature's or a summon's (``_stat_block_magnitudes_of``), else a template
    monster's current six scores and its stat block's Proficiency Bonus. SRD 5.2
    prints an action's to-hit, damage modifier and save DC from those: the
    Tough's Mace is "+4 ... 1d6 + 2", the Adult Red Dragon's Fire Breath DC 21.
    A to-hit the host pinned (``EncounterMemberSpec.attack_bonus``) replaces the
    attacks' own and nothing else. ``None``, which keeps the uniform
    ``attack_bonus`` model, for a creature with no stat block and for one whose
    block prints its summoner's numbers (Draconic Spirit: "Bonus equals your
    spell attack modifier"), fought with no summoner."""
    magnitudes = _stat_block_magnitudes_of(live, current)
    if (
        magnitudes is not None
        or current.proficiency_bonus_override is None
        or live.monster_slug_by_entity.get(current.entity_id) in SUMMONED_STAT_BLOCKS
    ):
        return magnitudes
    return StatBlockMagnitudes(
        ability_scores=ability_scores_of(current),
        proficiency_bonus=current.proficiency_bonus_override,
        attack_bonus=current.attack_bonus,
    )


def _current_stat_block_slug(live: _LiveCombat, entity_id: str) -> str | None:
    """The stat block ``entity_id`` acts from: its form's while it is
    transformed (C21), else its monster template's; ``None`` with neither (a
    PC, a template-less foe)."""
    transform = _transform_of(live, entity_id)
    if transform is not None:
        return transform.form_slug
    return live.monster_slug_by_entity.get(entity_id)


_SACRED_WEAPON_EFFECT_ID: Final = "effect:sacred_weapon"
_SACRED_WEAPON_FLAG: Final = "sacred_weapon"


def _sacred_weapons(live: _LiveCombat) -> dict[str, str]:
    return {
        holder: str(effect.flags[_SACRED_WEAPON_FLAG])
        for holder, effects in live.active_effects.items()
        for effect in effects
        if effect.id == _SACRED_WEAPON_EFFECT_ID
    }


def _imbued_with(live: _LiveCombat, holder_id: str, weapon: Weapon | None) -> bool:
    """Whether ``weapon`` is the one ``holder_id`` made a Sacred Weapon."""
    effect = _live_effect(live, holder_id, _SACRED_WEAPON_EFFECT_ID)
    return (
        effect is not None
        and weapon is not None
        and effect.flags.get(_SACRED_WEAPON_FLAG) == weapon.slug
    )


def _update_combatant(live: _LiveCombat, entity_id: str, **fields: Any) -> None:
    """Write ``fields`` onto ``entity_id``'s initiative slot (``model_copy``), so
    later reads of ``live.initiative`` see them."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == entity_id:
            live.initiative[idx] = c.model_copy(update=fields)
            return


def _can_take_a_reaction(reactor: Combatant) -> bool:
    return (
        reactor.is_alive
        and reactor.hp_current > 0
        and reactor.reaction_available
        and not conditions_block_actions(_condition_names(reactor))
    )


def _feature_uses_left(live: _LiveCombat, creature: Combatant, feature_id: str) -> int:
    feature = get_lib_loader().get_feature(feature_id)
    cap = _feature_use_cap(feature, _uses_roll_data(creature, _scale_values_of(creature)))
    return max(0, (cap or 0) - _feature_use_spent(live, creature.entity_id, feature_id))
