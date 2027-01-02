"""Did a change to the engine change how a fight plays?

Plays 120 seeded fights with the public API and prints a fingerprint of each. In fights 0 to 59
heroes of every class, all spells of their lists and all monsters come up by chance, with refused
intents, Reactions and rulings among them. From 200 on the heroes use what their class and species
teach them, cast the spells that stay on the ground, and meet Undead and spellcasters more often.
The scripted scenes of ``fight_scenes.py`` follow: paths that chance rarely or never reaches.

A fingerprint has four parts, each taken act by act:

- ``events``: every event and refusal as it is written, byte for byte. A change that should do
  nothing keeps it.
- ``norm``: the events by what they say. It holds when events gain fields, and when a refusal or
  an effect is written another way. A change of the events' shape keeps it.
- ``state``: every value that can change how the fight goes on, and the outcome.
- ``dice``: the state of the generator.

While the engine keeps a fact twice, each act also checks that the two copies agree.

    python scripts/fight_check.py --save before.json       # without the change
    python scripts/fight_check.py --against before.json    # with it: exit code 1 if a fight differs
    python scripts/fight_check.py --show 12 > after.txt    # one fight in full, to compare as text
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import sys
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from enum import StrEnum
from functools import cache, partial
from hashlib import sha256
from pathlib import Path
from typing import Any

from dnd5e_srd_data.schema.monster import Monster
from pydantic import BaseModel

from dnd5e_engine import (
    Adjudication,
    CombatHandle,
    CombatInstance,
    EncounterMemberSpec,
    GridScene,
    IntentRejectedError,
    LiveCombatView,
    PartyMemberSpec,
    PlayerIntent,
    ReactionOffer,
    WallSegment,
    adjudicate,
    advance_monster_turn,
    build_party_member,
    cell_id,
    drain_pending_events,
    end_combat,
    get_live,
    hold_opportunity_attacks,
    make_build_spec,
    parse_cell,
    preview_area,
    resolved_feature_activities,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.activities.effects import opens_to_attack
from dnd5e_engine.combat.brutal_strike import SUNDERED
from dnd5e_engine.events import (
    ALL_COMBAT_EVENT_TYPES,
    AttackFailed,
    CastFailed,
    CombatEvent,
    ConcentrationDropped,
    EffectApplied,
    MoveFailed,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.outcome import CombatOutcome
from dnd5e_engine.testing import PrivateState, private_state
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect

FIGHTS = 60
#: The fights of heroes who know their trade.
TRAINED = range(200, 260)
MOST_ACTS = 160
WIDTH, HEIGHT = 16, 10

SPECIES = ("human", "dwarf", "dragonborn", "elf-high", "goliath", "halfling", "orc")
SUBCLASSES = {
    "barbarian": "berserker",
    "bard": "lore",
    "cleric": "life",
    "druid": "land",
    "fighter": "champion",
    "monk": "hand",
    "paladin": "devotion",
    "ranger": "hunter",
    "rogue": "thief",
    "sorcerer": "draconic",
    "warlock": "fiend",
    "wizard": "evoker",
}
WEAPONS = (
    *("longsword", "greataxe", "dagger", "shortsword", "mace", "quarterstaff", "rapier"),
    *("glaive", "longbow", "javelin", "light-crossbow", "maul", "scimitar", "unarmed-strike"),
)
REACTIONS = ("shield", "counterspell")
# Spells with much code of their own come up more often than the rest.
USUAL = (
    *("polymorph", "summon-dragon", "spiritual-weapon", "spirit-guardians", "hold-person"),
    *("web", "fireball", "bless", "bane", "hex", "hunters-mark", "healing-word", "magic-missile"),
    *("misty-step", "haste", "sleep", "scorching-ray", "moonbeam", "thunderwave", "ice-storm"),
)
ITEMS = ("potion-of-healing", "alchemists-fire", "wand-of-magic-missiles", "wand-of-fireballs")
GROUNDS = (
    *("black-tentacles", "cloudkill", "entangle", "grease", "ice-storm", "insect-plague"),
    *("moonbeam", "sleet-storm", "spike-growth", "web"),
)
# What heroes who know their trade cast, whatever the list of their class says.
TRAINED_SPELLS = (
    *GROUNDS,
    *("spirit-guardians", "conjure-woodland-beings", "guiding-bolt", "aid", "death-ward"),
    *("mage-armor", "vicious-mockery", "eldritch-blast", "ray-of-frost", "banishment"),
)
TRAINED_FOES = (
    *("zombie", "skeleton", "ghoul", "wight", "vampire-spawn", "mage", "priest", "druid"),
    *("archmage", "giant-spider", "young-red-dragon", "troll", "werewolf", "medusa"),
)
# What each class does on its turns: fields of an intent. The target is a foe, if it names none.
ROUTINES: dict[str, tuple[dict[str, Any], ...]] = {
    "barbarian": (
        {"intent_type": "use_feature", "feature_id": "rage"},
        *[{"intent_type": "attack", "feature_id": "reckless-attack"}] * 3,
    ),
    "bard": ({"intent_type": "use_feature", "feature_id": "bardic-inspiration"},),
    "cleric": (
        *[{"intent_type": "use_feature", "feature_id": "channel-divinity-cleric"}] * 2,
        {"intent_type": "cast_spell", "spell_id": "spirit-guardians"},
        {"intent_type": "cast_spell", "spell_id": "guiding-bolt"},
    ),
    "druid": (
        {"intent_type": "use_feature", "feature_id": "wild-shape", "form_id": "brown-bear"},
        {"intent_type": "attack", "stat_block_action_id": "bite"},
    ),
    "fighter": (
        {"intent_type": "use_feature", "feature_id": "second-wind"},
        {"intent_type": "use_feature", "feature_id": "action-surge"},
    ),
    "monk": (
        *[{"intent_type": "attack", "weapon_id": "unarmed-strike"}] * 3,
        {"intent_type": "attack", "weapon_id": "unarmed-strike", "use_bonus_action": True},
        *[{"intent_type": "use_feature", "feature_id": "monks-focus"}] * 2,
        *[{"intent_type": "use_feature", "feature_id": "stunning-strike"}] * 2,
        *[{"intent_type": "use_feature", "feature_id": "open-hand-technique"}] * 2,
        {"intent_type": "use_feature", "feature_id": "wholeness-of-body"},
        {"intent_type": "dash", "use_bonus_action": True},
    ),
    "paladin": (
        {"intent_type": "use_feature", "feature_id": "sacred-weapon"},
        {"intent_type": "use_feature", "feature_id": "lay-on-hands", "pool_points": 7},
        *[{"intent_type": "attack", "damage_type": "radiant"}] * 2,
    ),
    "ranger": (
        {"intent_type": "cast_spell", "spell_id": "hunters-mark"},
        {"intent_type": "move_mark"},
    ),
    "rogue": (
        {"intent_type": "use_feature", "feature_id": "steady-aim"},
        {"intent_type": "use_feature", "feature_id": "cunning-action"},
        {"intent_type": "hide", "use_bonus_action": True},
        *[{"intent_type": "attack"}] * 2,
    ),
    "sorcerer": tuple(
        {"intent_type": "cast_spell", "spell_id": spell, "feature_id": "quickened-spell"}
        for spell in ("fireball", "ray-of-frost", "hold-person")
    ),
    "warlock": (
        {"intent_type": "cast_spell", "spell_id": "hex"},
        {"intent_type": "cast_spell", "spell_id": "eldritch-blast"},
    ),
    "wizard": ({"intent_type": "cast_spell", "spell_id": "shield"},),
}
OF_A_SPECIES = {"dragonborn": "breath-weapon", "goliath": "clouds-jaunt"}
PLAIN_ACTS = (
    *("dodge", "dash", "disengage", "hide", "help", "stand_up", "escape_grapple"),
    *("grapple", "shove", "drop_concentration", "ready", "move_mark"),
)
HELPLESS = {"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"}
CONDITIONS = ("prone", "poisoned", "restrained", "frightened", "stunned", "blinded")


# ── who fights ──────────────────────────────────────────────────────────────


@cache
def _spells(class_slug: str, highest: int) -> list[str]:
    loader = get_lib_loader()
    spells = filter(None, map(loader.get_spell, loader.list_slugs("spells")))
    return [s.slug for s in spells if class_slug in s.classes and s.level <= highest]


@cache
def _monsters() -> list[Monster]:
    loader = get_lib_loader()
    return [m for m in map(loader.get_monster, loader.list_slugs("monsters")) if m is not None]


def _hero(dice: random.Random, number: int, level: int) -> PartyMemberSpec:
    class_slug = dice.choice(sorted(SUBCLASSES))
    weapons = dice.sample(WEAPONS[:-1], 3)
    # SRD 5.2 Martial Arts works only for a Monk without armor.
    armor = () if class_slug == "monk" else ("chain-shirt",)
    build = make_build_spec(
        species_slug=dice.choice(SPECIES),
        class_slug=class_slug,
        level=level,
        subclass_slug=SUBCLASSES[class_slug] if level >= 3 else None,
        ability_scores=dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 14),
        equipment=(*weapons, *armor, *ITEMS),
    )
    seat = CombatInstance(
        entity_id=f"char:{number}",
        name=f"{class_slug.title()} {number}",
        initiative=None,
        zone_id=cell_id(dice.randrange(3), 2 * number),
    )
    member = build_party_member(build, seat, loader=get_lib_loader())
    slots = [*member.spell_slots, *member.pact_slots]
    known = _spells(class_slug, max(slots)) if slots else []
    usual = [spell for spell in (*REACTIONS, *USUAL) if spell in known]
    others = dice.sample(known, min(12, len(known)))
    return member.model_copy(
        update={
            # Enough to stand for a few rounds more.
            "hp_current": 3 * member.hp_max,
            "hp_max": 3 * member.hp_max,
            "spells_known": [*member.spells_known, *usual, *others],
            "attuned_items": [item for item in ITEMS if item.startswith("wand")],
        }
    )


def _trained(dice: random.Random, member: PartyMemberSpec) -> PartyMemberSpec:
    """``member`` with the spells and the choices that its routine asks for."""
    spells = [*member.spells_known, *TRAINED_SPELLS] if member.spells_known else []
    traits = ("stones-endurance", "clouds-jaunt") if member.species_slug == "goliath" else ()
    return member.model_copy(
        update={
            "spells_known": list(dict.fromkeys(spells)),
            "chosen_features": (*member.chosen_features, *traits),
            "strength": 18,
            "dexterity": 18,
        }
    )


def _foe(
    dice: random.Random, number: int, toughest: float, *, least: float = 0, ally: bool = False
) -> EncounterMemberSpec:
    blocks = [m for m in _monsters() if least <= m.cr <= toughest]
    return _member(dice, number, dice.choice(blocks), ally=ally)


def _member(
    dice: random.Random, number: int, block: Monster, *, ally: bool = False
) -> EncounterMemberSpec:
    return EncounterMemberSpec(
        entity_id=f"foe:{number}",
        entity_type="Monster",
        name=f"{block.name} {number}",
        initiative=None,
        hp_current=block.hp,
        hp_max=block.hp,
        ac=block.ac,
        monster_template_slug=block.slug,
        side="party" if ally else "encounter",
        zone_id=cell_id(4 if ally else 5 + dice.randrange(4), number),
    )


def _scene(dice: random.Random) -> GridScene:
    def somewhere(most: int) -> list[str]:
        """Cells right of where everybody starts."""
        cells = [cell_id(c, r) for c in range(10, WIDTH) for r in range(HEIGHT)]
        return dice.sample(cells, dice.randint(0, most))

    walls = [WallSegment(x1=10, y1=0, x2=10, y2=dice.randint(2, HEIGHT - 2))]
    return GridScene(
        width=WIDTH,
        height=HEIGHT,
        blocked_cells=somewhere(6),
        difficult_terrain_cells=somewhere(12),
        cover_cells=dict.fromkeys(somewhere(4), "half"),
        wall_segments=walls if dice.random() < 0.4 else [],
        default_lighting=dice.choice(("bright", "bright", "dim", "dark")),
    )


# ── what they do ────────────────────────────────────────────────────────────


def takes_reaction(offer: ReactionOffer) -> bool:
    return random.Random(repr(offer)).random() < 0.6


def _intent(dice: random.Random, view: LiveCombatView, hero: PartyMemberSpec) -> PlayerIntent:
    away = view.dead_ids | view.knocked_out_ids
    foes = sorted(view.encounter_ids - away)
    friends = sorted(view.party_ids - view.dead_ids)
    foe, friend = dice.choice(foes), dice.choice(friends)
    act = dice.random()
    if hero.spells_known and act < 0.5:
        usual = [spell for spell in hero.spells_known if spell in USUAL]
        chosen = dice.choice(usual if usual and dice.random() < 0.6 else hero.spells_known)
        spell = get_lib_loader().get_spell(chosen)
        level = spell.level if spell else 0
        aim = dice.random()
        return PlayerIntent(
            intent_type="cast_spell",
            spell_id=spell.slug if spell else None,
            target_id=foe if aim < 0.7 else friend,
            target_ids=(foe, foe, dice.choice(foes)) if aim < 0.2 else None,
            target_zone_id=_towards(dice, view, hero, foe, 6) if dice.random() < 0.5 else None,
            slot_level=level + dice.randint(0, 1) if level else None,
            form_id="wolf" if spell and spell.slug == "polymorph" else None,
            willing_target_ids=(friend,),
        )
    if act < 0.62:
        steps = view.initiative[view.current_turn_index].movement_remaining // 5
        there = _towards(dice, view, hero, foe, steps)
        if there != view.actor_zone.get(hero.entity_id):
            return PlayerIntent(intent_type="move", target_zone_id=there)
    if act < 0.70:
        own = get_lib_loader().get_class(hero.class_slug or "")
        features = {grant.slug for grant in own.granted_features} if own else set()
        usable = [pair for pair in sorted(resolved_feature_activities()) if pair[0] in features]
        if usable:
            feature, activity = dice.choice(usable)
            return PlayerIntent(
                intent_type="use_feature",
                feature_id=feature,
                activity_id=activity,
                target_id=dice.choice((foe, friend, hero.entity_id)),
                form_id="wolf" if feature == "wild-shape" else None,
            )
    if act < 0.75:
        item = dice.choice(ITEMS)
        whom = friend if item.startswith("potion") else foe
        return PlayerIntent(intent_type="use_item", item_id=item, target_id=whom)
    if act < 0.82:
        plain = dice.choice(PLAIN_ACTS)
        ready = {"spell_id": "shield", "reaction_trigger": "hit_by_attack"}
        return PlayerIntent.model_validate(
            {"intent_type": plain, "target_id": foe} | (ready if plain == "ready" else {})
        )
    return PlayerIntent(
        intent_type="attack",
        weapon_id=dice.choice((*hero.equipment[:3], "unarmed-strike")),
        target_id=foe,
        two_handed=dice.random() < 0.3,
        use_bonus_action=dice.random() < 0.2,
        knock_out=dice.random() < 0.1,
    )


def _routine(dice: random.Random, view: LiveCombatView, hero: PartyMemberSpec) -> PlayerIntent:
    """Something the class or the species of ``hero`` is good at, or a spell that stays."""
    away = view.dead_ids | view.knocked_out_ids
    foe = dice.choice(sorted(view.encounter_ids - away))
    friend = dice.choice(sorted(view.party_ids - view.dead_ids))
    acts = [*ROUTINES[hero.class_slug or ""]]
    if hero.species_slug in OF_A_SPECIES:
        acts.append({"intent_type": "use_feature", "feature_id": OF_A_SPECIES[hero.species_slug]})
    if hero.spells_known:
        acts += [{"intent_type": "cast_spell", "spell_id": s} for s in dice.sample(GROUNDS, 2)]
        acts.append({"intent_type": "cast_spell", "spell_id": dice.choice(TRAINED_SPELLS)})
    act = {"target_id": foe} | dice.choice(acts)
    if act["intent_type"] == "attack" and "stat_block_action_id" not in act:
        act |= (
            {"redeem_granted_die": "feature_grant:bardic-inspiration"}
            if (dice.random() < 0.1)
            else {}
        )
        act.setdefault("weapon_id", dice.choice(hero.equipment[:3]))
    elif act["intent_type"] == "cast_spell":
        spell = get_lib_loader().get_spell(act["spell_id"])
        helps = act["spell_id"] in ("aid", "death-ward", "mage-armor", "shield")
        act["target_id"] = friend if helps else foe
        act["slot_level"] = spell.level if spell and spell.level else None
        if act["spell_id"] in GROUNDS or dice.random() < 0.3:
            act["target_zone_id"] = view.actor_zone.get(foe)
    elif act["intent_type"] == "use_feature":
        feature = act["feature_id"]
        ways = sorted(pair[1] for pair in resolved_feature_activities() if pair[0] == feature)
        act["activity_id"] = dice.choice(ways)
        if feature == "sacred-weapon":
            # SRD 5.2 Sacred Weapon is for a Melee weapon; any three of WEAPONS have one.
            weapons = filter(None, map(get_lib_loader().get_weapon, hero.equipment[:3]))
            melee = [w.slug for w in weapons if w.weapon_category.endswith("_melee")]
            act["weapon_id"] = dice.choice(melee)
        if feature in ("lay-on-hands", "bardic-inspiration"):
            act["target_id"] = friend
        if feature == "clouds-jaunt":
            act["target_zone_id"] = _towards(dice, view, hero, foe, 6)
    return PlayerIntent.model_validate(act)


def _towards(
    dice: random.Random, view: LiveCombatView, hero: PartyMemberSpec, foe: str, steps: int
) -> str:
    """A cell next to ``foe``, or as far that way as ``steps`` cells lead."""
    here, there = (parse_cell(view.actor_zone.get(who, "0,0")) for who in (hero.entity_id, foe))
    col, row = (
        min(max(end - dice.randint(-1, 1), start - steps, 0), start + steps, size - 1)
        for start, end, size in zip(here, there, (WIDTH, HEIGHT), strict=True)
    )
    return cell_id(col, row)


def _ruling(dice: random.Random, view: LiveCombatView) -> Adjudication:
    kind = dice.choice(("damage", "healing", "condition", "end_condition"))
    return Adjudication(
        target_id=dice.choice([one.entity_id for one in view.initiative]),
        kind=kind,
        reason="A beam falls",
        amount=dice.randint(1, 12) if kind in ("damage", "healing") else 0,
        damage_type="bludgeoning" if kind == "damage" else None,
        condition=dice.choice(CONDITIONS) if "condition" in kind else None,
    )


async def _act(
    record: Recorder,
    dice: random.Random,
    heroes: dict[str, PartyMemberSpec],
    trained: bool,
) -> None:
    """One thing that whoever's turn it is does, or a ruling about somebody."""
    handle = record.handle
    view = get_live(handle)
    actor = view.initiative[view.current_turn_index]
    who = actor.entity_id
    if dice.random() < 0.04:
        record.doing(None, "adjudicate")
        adjudicate(handle, _ruling(dice, view))
        return
    summon = view.summons.get(who)
    played_by = heroes.get(summon.owner_id if summon else who)
    if played_by is None:
        record.doing(who, "monster_turn")
        await advance_monster_turn(handle)
        for monster in view.legendary_actions_by_entity:
            record.doing(monster, "legendary_action")
            await advance_monster_turn(handle, legendary=True, actor_id=monster)
        return
    can_act = actor.action_available or actor.bonus_action_available or view.turn.attacks_remaining
    helpless = view.active_conditions.get(who, set()) & HELPLESS
    if helpless or summon or not can_act or dice.random() < 0.15:
        skip = PlayerIntent(intent_type="pass")
        record.doing(who, skip)
        await submit_player_intent(handle, who, skip)
        return
    if trained and dice.random() < 0.05:
        record.doing(who, "hold_opportunity_attacks")
        hold_opportunity_attacks(handle, who, hold=dice.random() < 0.5)
    routine = trained and dice.random() < 0.65
    intent = (_routine if routine else _intent)(dice, view, played_by)
    record.doing(who, intent)
    preview_area(handle, who, intent)
    await submit_player_intent(handle, who, intent)


# ── what is left behind ─────────────────────────────────────────────────────

#: The kinds of origin that end in the creature an effect comes from.
ORIGINS_OF_A_CREATURE = ("cast", "grapple", "action")


def _json(value: Any) -> Any:
    """``value`` as JSON takes it, a set in an order of its own."""
    if isinstance(value, BaseModel):
        return _json(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _json(entry) for key, entry in value.items()}
    if isinstance(value, set | frozenset):
        return sorted(map(str, value))
    if isinstance(value, list | tuple):
        return [_json(entry) for entry in value]
    return value if value is None or isinstance(value, bool | int | float) else str(value)


def _tidy(value: Any) -> Any:
    """``value`` without what is None, false or empty, so that a value that nobody has and a
    field that is gone look alike. Zero stays."""
    if isinstance(value, dict):
        kept = {}
        for key, entry in value.items():
            if isinstance(entry, dict | list):
                entry = _tidy(entry)
            if not (entry is None or entry is False or entry in ("", [], {})):
                kept[key] = entry
        return kept
    if isinstance(value, list):
        return [_tidy(entry) for entry in value]
    return value


def _caster(origin: str) -> str | None:
    parts = origin.split(":", 2)
    return parts[2] if len(parts) == 3 and parts[0] in ORIGINS_OF_A_CREATURE else None


def _effect(effect: ActiveEffect) -> dict[str, Any]:
    source = effect.source
    return {
        "id": effect.id,
        "name": effect.name,
        "source": {"kind": source.kind, "id": source.id} if source else None,
        "caster": _caster(effect.origin),
        "target": effect.target_id,
        "rounds": effect.duration.rounds,
        "changes": [
            {"key": c.key, "mode": c.mode, "value": c.value, "priority": c.priority}
            for c in effect.changes
        ],
        "statuses": sorted(effect.statuses),
        "flags": _json(effect.flags),
    }


def _creature(view: LiveCombatView, private: PrivateState, c: Combatant) -> dict[str, Any]:
    who = c.entity_id
    uses = view.monster_action_uses_by_entity.get(who, {})
    form = view.transformations.get(who)
    summon = view.summons.get(who)
    saves = c.death_saves
    return {
        "id": who,
        "side": "party"
        if who in view.party_ids
        else "encounter"
        if who in view.encounter_ids
        else "summon",
        "initiative": c.initiative,
        "life": {
            "hp": c.hp_current,
            "hp_max": c.hp_max,
            "temp_hp": c.temp_hp,
            "alive": c.is_alive,
            "knocked_out": who in view.knocked_out_ids,
            "fled": c.has_fled,
            "death_successes": saves.get("successes"),
            "death_failures": saves.get("failures"),
            "stable": saves.get("is_stable"),
        },
        "defence": {
            "ac": c.ac,
            "ac_on_top": c.ac_on_top,
            "resistances": sorted(c.damage_resistances),
            "immunities": sorted(c.damage_immunities),
            "vulnerabilities": sorted(c.damage_vulnerabilities),
            "condition_immunities": sorted(c.condition_immunities),
        },
        "place": {
            "cell": view.actor_zone.get(who),
            "speed": c.base_speed,
            "movement_left": c.movement_remaining,
            "climb": c.movement_modes.climb,
            "swim": c.movement_modes.swim,
            "fly": c.movement_modes.fly,
            "burrow": c.movement_modes.burrow,
        },
        "conditions": sorted(
            (
                {
                    "name": a.condition,
                    "from": a.source_entity_id,
                    "effect": a.source_effect_id,
                    "rounds": a.duration_rounds,
                    "dc": a.save_dc,
                    "level": a.exhaustion_level if a.condition == "exhaustion" else None,
                }
                for a in c.conditions
            ),
            key=json.dumps,
        ),
        "condition_sources": view.condition_sources_by_entity.get(who),
        "effects": [_effect(e) for e in private.active_effects.get(who, ())],
        "concentration": {
            "held": sorted(
                [target, effect, origin.split(":")[1] if ":" in origin else origin]
                for target, effect, origin in view.concentration_chain.get(who, ())
            ),
            "rounds": private.concentration_rounds.get(who),
        },
        "turn": {
            "action": c.action_available,
            "bonus_action": c.bonus_action_available,
            "reaction": c.reaction_available,
            "attacks_left": c.attacks_remaining,
            "extra_actions": c.extra_actions_remaining,
            "action_surge_used": c.action_surge_used_this_turn,
            "disengaging": c.disengaging_this_turn,
            "sneak_attack_spent": c.sneak_attack_spent_this_turn,
            "strike_spent": c.strike_spent_this_turn,
            "steady_aim": c.steady_aim,
            "speed_held": c.speed_held,
            "reckless": c.reckless,
            "frenzy_ready": c.frenzy_ready,
            "brutal_strike_used": c.brutal_strike_used_this_turn,
            "cast_leveled_spell": c.cast_leveled_spell_this_turn,
            "quickened": c.quickened_this_turn,
            "spent_slot": c.spent_slot_this_turn,
            "stunning_strike_used": c.stunning_strike_used_this_turn,
            "savage_attacker_spent": c.savage_attacker_spent_this_turn,
            "attack_action_engaged": c.attack_action_engaged,
            "light_weapon_swung": c.light_weapon_swing_slug,
            "offhand_attack_spent": c.offhand_attack_spent,
            "dodging": c.dodging,
            "hide_attempted": c.hide_attempted_this_turn,
            "loading_weapon_fired": c.loading_weapon_fired_this_turn,
            "cleave_spent": c.cleave_spent_this_turn,
            "flurry_strikes": c.flurry_strikes_remaining,
            "open_hand_on": c.open_hand_on,
            "attacks_replaced": sorted(private.attacks_replaced.get(who, ())),
        },
        "until_later": {
            "speed_halved_by": c.speed_halved_by,
            "open_to_attack_by": c.open_to_attack_by,
            "lit_by_guiding_bolt": c.lit_by_guiding_bolt,
            "sundered_by": sorted(c.sundered_by),
            "holds_opportunity_attacks": c.holds_opportunity_attacks,
        },
        "resources": {
            "slots": _json(view.spell_slots_by_entity.get(who)),
            "pact_slots": _json(view.pact_slots_by_entity.get(who)),
            "counters": _json(view.custom_counters_by_entity.get(who)),
            "recharge_spent": sorted(slug for slug, use in uses.items() if use.recharge_spent),
            "daily_uses": {slug: dict(use.uses_remaining) for slug, use in sorted(uses.items())},
            "legendary_actions": view.legendary_actions_by_entity.get(who),
            "legendary_resistances": view.legendary_resistances_by_entity.get(who),
            "legendary_resistance_armed": private.legendary_resistance_armed.get(who) or None,
        },
        "gear": {
            "equipment": list(c.equipment),
            "armor": c.worn_armor,
            "shield": c.shield_equipped,
            "imbued": view.sacred_weapons.get(who),
        },
        "given": {
            "helped_against_by": list(private.help_grants.get(who, ())),
            "vex": dict(private.vex_grants.get(who, {})),
            "studied": dict(private.study_grants.get(who, {})),
            "sapped_by": private.sap_marks.get(who),
            "slowed_by": sorted(private.slow_marks.get(who, ())),
            "hidden": who in private.hidden,
            "readied": [
                {"trigger": r.trigger, "spell": r.spell_id, "slot": r.slot_level}
                for r in private.readied
                if r.owner_id == who
            ],
        },
        "forms_and_bonds": {
            "abilities": [
                c.strength,
                c.dexterity,
                c.constitution,
                c.intelligence,
                c.wisdom,
                c.charisma,
            ],
            "form": {
                "of": form.form_slug,
                "source": form.source,
                "effect": form.effect_id,
                "caster": _caster(form.origin),
            }
            if form
            else None,
            "summon": {
                "owner": summon.owner_id,
                "spell": summon.spell_id,
                "stat_block": summon.stat_block_slug,
                "slot": summon.slot_level,
            }
            if summon
            else None,
            "raging": who in view.raging_ids,
            "rage_extended": who in private.rage_extended,
            "turned_by": view.turned_by_entity.get(who),
            "ways_out": [
                {
                    "spell": way.spell_id,
                    "ability": way.ability,
                    "skill": way.skill,
                    "dc": way.dc,
                    "by_itself": way.by_itself,
                    "by_others": way.by_others,
                }
                for way in view.ways_out_by_entity.get(who, ())
            ],
            "marks_to_move": sorted(view.marks_to_move.get(who, ())),
            "marks_to_move_later": sorted(view.marks_to_move_later.get(who, ())),
        },
    }


def _fight(view: LiveCombatView, private: PrivateState) -> dict[str, Any]:
    at = view.current_turn_index
    return {
        "round": view.round_number,
        "turn_of": view.initiative[at].entity_id if 0 <= at < len(view.initiative) else None,
        "ended": view.ended,
        "constructs": [
            {
                "id": one.construct_id,
                "owner": one.owner_id,
                "spell": one.spell_id,
                "cell": one.zone_id,
                "slot": one.slot_level,
            }
            for one in view.constructs.values()
        ],
        "emanations": [
            {
                "owner": one.owner_id,
                "spell": one.spell_id,
                "slot": one.slot_level,
                "size": one.size_ft,
                "halves_speed": one.halves_speed,
                "cells": list(one.cells),
                "affected": sorted(one.affected_ids),
                "spared": sorted(one.spared_ids),
            }
            for one in view.emanations.values()
        ],
        "grounds": [
            {
                "owner": one.owner_id,
                "spell": one.spell_id,
                "slot": one.slot_level,
                "shape": one.shape,
                "size": one.size_ft,
                "origin": one.origin,
                "cells": list(one.cells),
                "difficult": one.difficult,
                "inside": sorted(one.inside_ids),
            }
            for one in view.grounds
        ],
        "repeated_saves": sorted(
            (
                {
                    "target": target,
                    "effect": effect,
                    "caster": _caster(origin),
                    "saves": [
                        {
                            "dc": spec.get("dc"),
                            "ability": spec.get("ability"),
                            "slot": spec.get("slot_level"),
                            "successes": spec.get("successes"),
                            "failures": spec.get("failures"),
                        }
                        for spec in specs
                    ],
                }
                for (target, effect, origin), specs in private.repeat_saves.items()
            ),
            key=json.dumps,
        ),
        "fell_this_turn": sorted(private.fell_this_turn),
        "movement_withheld": private.movement_withheld,
        "movement_overrun": private.movement_overrun,
        "dashes": private.dashes_this_turn,
        "reaction_ends": {
            owner: [[target, effect, _caster(origin)] for target, effect, origin in ends]
            for owner, ends in sorted(private.reaction_ends.items())
        },
        "expended": _json(dict(private.expended_resources)),
        "deaths": [_json(record) for record in view.deaths],
        "knock_outs": [_json(record) for record in private.knock_outs],
    }


def read_state(view: LiveCombatView, private: PrivateState) -> str:
    """Where a fight stands: every value that can change how it goes on, each
    named here and read here, so that an engine that keeps a fact elsewhere keeps the hash."""
    state = {
        "creatures": [_creature(view, private, c) for c in view.initiative],
        "fight": _fight(view, private),
    }
    return json.dumps(_tidy(state), sort_keys=True)


def _outcome(outcome: CombatOutcome) -> str:
    told = {
        "ended_reason": outcome.ended_reason,
        "deaths": [_json(record) for record in outcome.deaths],
        "knock_outs": [_json(record) for record in outcome.knock_outs],
        "residual_hp": _json(outcome.residual_hp),
        "residual_temp_hp": _json(outcome.residual_temp_hp),
        "loot": [_json(drop) for drop in outcome.loot_drops],
        "xp": _json(outcome.xp_awarded),
        "expended": _json(outcome.expended_resources),
    }
    return json.dumps(_tidy(told), sort_keys=True)


# ── facts that are kept twice ───────────────────────────────────────────────


class Copy(StrEnum):
    """A fact that the engine keeps in two places, by its second one. The state reads each
    once; the check of the second goes when that copy goes."""

    HIT_POINTS = "tracked_hp"
    TEMPORARY_HIT_POINTS = "tracked_temp_hp"
    CONDITIONS = "active_conditions"
    CONDITIONS_OF_AN_EFFECT = "conditions_by_effect"
    CONCENTRATION = "concentration_effect_id"
    KNOCKED_OUT = "knocked_out_ids"
    GUIDING_BOLT = "lit_by_guiding_bolt"
    SUNDERING_BLOW = "sundered_by"


# Where two copies differ today. No other difference passes.
#
# 1. An effect's status that is no SRD condition (a mark, a curse) is folded onto
#    ``Combatant.conditions``, but no ``ConditionApplied`` can name it, so
#    ``active_conditions`` does not get it.
STATUSES_OUTSIDE_THE_CONDITIONS = frozenset({"marked", "cursed"})
# 2. ``conditions_by_effect`` is written for seeded effects and for some of the ways an effect
#    lands, and an entry outlives an effect that ran out. So it is compared only from its own
#    side, and only for effects that are on their target.
# 3. An effect that gives Unconscious to a creature that is Unconscious at 0 Hit Points
#    already adds no condition of its own: the one that no effect owns stands for both.


class CopiesDisagreeError(AssertionError):
    pass


def _copies(
    view: LiveCombatView, private: PrivateState
) -> Iterator[tuple[Copy, str, object, object]]:
    """Each copy of each creature: what it says, and what the store that stays says."""
    knocked_out = {record.target_id for record in private.knock_outs}
    yield Copy.KNOCKED_OUT, "", view.knocked_out_ids, knocked_out
    for c in view.initiative:
        who = c.entity_id
        effects = private.active_effects.get(who, ())
        names = {a.condition for a in c.conditions}
        told = view.active_conditions.get(who, set())
        yield Copy.HIT_POINTS, who, view.tracked_hp.get(who), c.hp_current
        yield Copy.TEMPORARY_HIT_POINTS, who, view.tracked_temp_hp.get(who, 0), c.temp_hp
        yield Copy.CONDITIONS, who, told, names - (STATUSES_OUTSIDE_THE_CONDITIONS - told)
        held = [effect for _, effect, _ in view.concentration_chain.get(who, ())]
        named = c.concentration_effect_id
        yield Copy.CONCENTRATION, who, named, named if named in held else next(iter(held), None)
        yield Copy.GUIDING_BOLT, who, c.lit_by_guiding_bolt, any(map(opens_to_attack, effects))
        yield (
            Copy.SUNDERING_BLOW,
            who,
            sorted(c.sundered_by),
            sorted(str(_caster(e.origin)) for e in effects if e.id == SUNDERED),
        )
        on_it = {(e.id, e.origin) for e in effects}
        for (target, effect, origin), conditions in private.conditions_by_effect.items():
            if target != who or (effect, origin) not in on_it:
                continue
            given = {a.condition for a in c.conditions if a.source_effect_id == effect}
            own = {a.condition for a in c.conditions if a.source_effect_id is None}
            given |= own & {"unconscious"}
            yield Copy.CONDITIONS_OF_AN_EFFECT, who, set(conditions), given & set(conditions)


def check_copies(view: LiveCombatView, private: PrivateState) -> None:
    for copy, who, second, first in _copies(view, private):
        if second != first:
            raise CopiesDisagreeError(f"{copy} of {who!r}: {second!r}, but {first!r}")


# ── the events by what they say ─────────────────────────────────────────────

Refusal = CastFailed | AttackFailed | MoveFailed
#: The field names of each event type: what ``norm`` compares. A baseline keeps its own.
Fields = Mapping[str, Sequence[str]]


def event_fields() -> dict[str, list[str]]:
    return {
        cls.model_fields["type"].default: sorted(cls.model_fields) for cls in ALL_COMBAT_EVENT_TYPES
    }


def _line(value: dict[str, Any]) -> str:
    return json.dumps(_tidy(value), sort_keys=True)


def _refusal(actor: str | None, asked: PlayerIntent | str | None, reason: str) -> str:
    """One line for a refusal, however the engine tells it: who, what was asked for and what
    that names, and why. The prose is not part of it."""
    if isinstance(asked, PlayerIntent):
        names = asked.model_dump(mode="json", exclude_defaults=True)
        asked = names.pop("intent_type")
    else:
        names = {}
    return _line({"refused": reason, "actor": actor, "intent": asked, "names": names})


def _normal(
    event: CombatEvent, known: Fields, actor: str | None, asked: PlayerIntent | str | None
) -> str:
    told = event.model_dump(mode="json")
    # A field that the baseline does not know is not compared; a type it does not know is.
    said = {name: told[name] for name in known.get(event.type, told) if name in told}
    if isinstance(event, Refusal) and event.reason != "countered":
        # Nobody asked for what has an ``action_slug``, or for what another creature does.
        unasked = isinstance(event, CastFailed) and event.action_slug is not None
        if isinstance(asked, PlayerIntent) and event.actor_id == actor and not unasked:
            return _refusal(actor, asked, event.reason)
        names = {k: v for k, v in said.items() if k not in ("type", "actor_id", "reason")}
        return _line({"refused": event.reason, "actor": event.actor_id, "names": names})
    if isinstance(event, EffectApplied):
        said["effect"] = _effect(event.effect)
    return _line(said)


# ── the record of a fight ───────────────────────────────────────────────────

#: What a run of play leaves behind: lines by part of the fingerprint.
Played = dict[str, list[str]]


def _unchanged(handle: CombatHandle) -> CombatHandle:
    return handle


class Recorder:
    """The record of one fight. Before an act, ``doing`` says who is asked to do what; after
    it, ``note`` reads what came of it. ``between`` then gives the handle to go on with."""

    def __init__(
        self,
        handle: CombatHandle,
        known: Fields | None = None,
        between: Callable[[CombatHandle], CombatHandle] = _unchanged,
    ) -> None:
        self.handle = handle
        self.lines: Played = {"events": [], "norm": [], "state": [], "dice": []}
        self._known = event_fields() if known is None else known
        self._between = between
        self._actor: str | None = None
        self._asked: PlayerIntent | str | None = None

    def doing(self, actor: str | None, asked: PlayerIntent | str | None) -> None:
        """``asked`` is the intent that is submitted, or the name of another call."""
        self._actor, self._asked = actor, asked

    def _tell(self, events: Iterable[CombatEvent]) -> None:
        dropped: set[str] = set()
        for event in events:
            self.lines["events"].append(event.model_dump_json())
            line = _normal(event, self._known, self._actor, self._asked)
            if isinstance(event, ConcentrationDropped):
                # How often one act says that a Concentration ended is not compared.
                if line in dropped:
                    continue
                dropped.add(line)
            self.lines["norm"].append(line)

    def note(self, refused: IntentRejectedError | None = None) -> LiveCombatView:
        if refused:
            self.lines["events"].append(f"refused: {refused.reason} {refused.detail}")
            self.lines["norm"].append(_refusal(self._actor, self._asked, refused.reason))
        self._tell(drain_pending_events(self.handle))
        self.doing(None, None)
        self.handle = self._between(self.handle)
        view, private = get_live(self.handle), private_state(self.handle)
        check_copies(view, private)
        self.lines["state"].append(read_state(view, private))
        self.lines["dice"].append(sha256(repr(private.rng_state).encode()).hexdigest()[:16])
        return view

    async def end(self) -> Played:
        ended = await end_combat(self.handle)
        self._tell(ended.events)
        self.lines["state"].append(_outcome(ended.outcome))
        return self.lines


#: Opens the record of a fight that a scene has started: ``Recorder``, set up for this run.
Opening = Callable[[CombatHandle], Recorder]
#: A scripted run. One that has no fight returns its answers as ``events``.
Scene = Callable[[Opening], Coroutine[Any, Any, Played]]


def scenes() -> Mapping[str, Scene]:
    """The scripted scenes by name, played after the seeded fights and compared like them."""
    # Only a run of the command needs them, and it finds them beside this file.
    from fight_scenes import SCENES

    return SCENES


# ── one fight ───────────────────────────────────────────────────────────────


async def play(
    number: int,
    between: Callable[[CombatHandle], CombatHandle] = _unchanged,
    known: Fields | None = None,
) -> Played:
    """Fight ``number``, recorded. ``between`` is called after each act and gives the handle to
    go on with."""
    dice, trained = random.Random(number), number in TRAINED
    level = dice.choice((1, 3, 5, 7, 9, 11, 13, 17, 20))
    party = [_hero(dice, n, level) for n in range(dice.randint(1, 4))]
    foes = [_foe(dice, n, level / 2) for n in range(dice.randint(1, 5))]
    if dice.random() < 0.4:
        foes = [_foe(dice, 0, level + 5, least=level)]
    if dice.random() < 0.3:
        foes.append(_foe(dice, len(foes), level / 2, ally=True))
    if trained:
        party = [_trained(dice, hero) for hero in party]
        usual = [m for m in _monsters() if m.slug in TRAINED_FOES and m.cr <= level]
        foes += [_member(dice, len(foes) + n, dice.choice(usual)) for n in range(2)]
    started = await start_combat(
        session_id=f"check-{number}",
        party=party,
        encounter=foes,
        grid_scene=_scene(dice),
        rng_seed=number,
        choose_reaction=takes_reaction,
    )
    record = Recorder(started.handle, known, between)
    heroes = {hero.entity_id: hero for hero in party}
    for _ in range(MOST_ACTS):
        refused = None
        try:
            await _act(record, dice, heroes, trained)
        except IntentRejectedError as exc:
            refused = exc
        view = record.note(refused)
        standing = {who for who, hp in view.tracked_hp.items() if hp > 0} - view.knocked_out_ids
        if not standing & view.encounter_ids:
            break
        # A party that is down goes on with its Death Saving Throws for a while.
        if not standing & view.party_ids and dice.random() < 0.1:
            break
    return await record.end()


def fingerprint(played: Played) -> dict[str, str]:
    return {
        part: sha256("\n".join(lines).encode()).hexdigest()[:16] for part, lines in played.items()
    }


# ── the command ─────────────────────────────────────────────────────────────

PARTS = ("events", "norm", "state", "dice")
Prints = dict[str, dict[str, str]]


def _in_order(name: str) -> tuple[bool, int, str]:
    """The seeded fights by number, then the scenes by name."""
    return (False, int(name), "") if name.isdigit() else (True, 0, name)


def _compare(now: Prints, before: Prints) -> int:
    differ = 0
    for name in sorted({*now, *before}, key=_in_order):
        ours, theirs = now.get(name, {}), before.get(name, {})
        if parts := [part for part in PARTS if ours.get(part) != theirs.get(part)]:
            differ += 1
            print(f"fight {name} differs in: {', '.join(parts)}")
    print(f"{differ} of {len({*now, *before})} fights differ")
    return 1 if differ else 0


def _compare_fields(known: Fields) -> int:
    """Name each field that only one side has. A field that is gone counts as a difference
    until a new baseline accepts it: ``norm`` can miss it."""
    now = event_fields()
    gone = 0
    for kind in sorted({*now, *known}):
        ours, theirs = set(now.get(kind, ())), set(known.get(kind, ()))
        for name in sorted(ours - theirs):
            print(f"new in the events, not compared: {kind}.{name}")
        for name in sorted(theirs - ours):
            gone = 1
            print(f"gone from the events: {kind}.{name}")
    return gone


def main(arguments: Iterable[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--save", type=Path, metavar="FILE", help="keep the fingerprints")
    what.add_argument("--against", type=Path, metavar="FILE", help="compare with kept ones")
    what.add_argument("--show", metavar="N", help="print fight or scene N in full and stop")
    options = parser.parse_args([*arguments])
    logging.disable()  # what the engine can't resolve is part of the fights
    baseline = json.loads(options.against.read_text()) if options.against else None
    if baseline is not None and "event_fields" not in baseline:
        parser.error(f"{options.against} is of an older form of this script: save a new one")
    known = baseline["event_fields"] if baseline else event_fields()
    runs: dict[str, Callable[[], Coroutine[Any, Any, Played]]] = {
        str(n): partial(play, n, known=known) for n in (*range(FIGHTS), *TRAINED)
    }
    opening = partial(Recorder, known=known)
    from fight_scenes import MISSED

    runs |= {name: partial(scene, opening) for name, scene in scenes().items()}
    if options.show is not None:
        for part, lines in asyncio.run(runs[options.show]()).items():
            print(f"== {part}", *lines, sep="\n")
        return 0
    now, quiet = {}, False
    for name, run in runs.items():
        played = asyncio.run(run())
        for what in played.pop(MISSED, []):
            quiet = True
            print(f"scene {name} no longer shows: {what}")
        now[name] = fingerprint(played)
    if options.save:
        if quiet:
            return 1
        options.save.write_text(json.dumps({"event_fields": known, "fights": now}, indent=1))
    if baseline:
        gone = _compare_fields(known)
        return _compare(now, baseline["fights"]) or gone or int(quiet)
    for name, parts in now.items():
        print(name, *(f"{part}={value}" for part, value in parts.items()))
    return int(quiet)


if __name__ == "__main__":
    if "PYTHONHASHSEED" not in os.environ:
        # Python orders a set of strings anew in each process, unless it is told a seed.
        os.execve(
            sys.executable, [sys.executable, *sys.argv], {**os.environ, "PYTHONHASHSEED": "0"}
        )
    sys.exit(main(sys.argv[1:]))
