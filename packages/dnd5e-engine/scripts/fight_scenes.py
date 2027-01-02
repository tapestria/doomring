"""Scripted runs of the engine paths that seeded play rarely or never reaches.

``fight_check.py`` plays and compares them after its seeded fights. A scene uses the public
API and gives its creatures as specs, so a change to the character builder does not move it.

A scene also says what it must show. A change that shifts the dice can leave a scene quiet:
the save succeeds and the path no longer runs. The scene then lists what it missed instead of
comparing two runs that both test nothing.
"""

from __future__ import annotations

import itertools
import json
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from dnd5e_engine import (
    ActiveEffect,
    ActiveEffectChange,
    ActiveEffectDuration,
    Adjudication,
    EncounterMemberSpec,
    GridScene,
    IntentRejectedError,
    LiveCombatView,
    PartyMemberSpec,
    PlayerIntent,
    ReactionOffer,
    adjudicate,
    advance_monster_turn,
    get_actor_active_effects,
    get_live,
    movement_by_cell,
    open_bonus_attacks,
    resolve_legendary_resistance,
    start_combat,
    submit_player_intent,
    unread_changes,
)
from dnd5e_engine.check import CheckKind, CheckSpec, resolve_check
from dnd5e_engine.combat.intents import Defenses
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rest import (
    HitDicePool,
    recover_feature_uses,
    recover_item_uses,
    recover_slotless_casts,
    resolve_long_rest,
    resolve_short_rest,
)

if TYPE_CHECKING:
    from fight_check import Opening, Played, Recorder

#: The part of a scene's record that names what the scene no longer reaches.
MISSED = "missed"


def takes_every_reaction(offer: ReactionOffer) -> bool:
    return True


@dataclass(frozen=True)
class Shown:
    """Lines that a scene must leave in its normal form: events of one type, or refusals
    (``refused``), whose named fields are these."""

    type: str
    where: Mapping[str, object] = field(default_factory=dict)
    count: int = 1

    def met_by(self, lines: Sequence[Mapping[str, Any]]) -> bool:
        found = sum(
            ("refused" if "refused" in line else line.get("type")) == self.type
            and all(line.get(name) == value for name, value in self.where.items())
            for line in lines
        )
        return found >= self.count

    def __str__(self) -> str:
        return f"{self.count} x {self.type} {dict(self.where)}"


def refused(reason: str, count: int = 1) -> Shown:
    return Shown("refused", {"refused": reason}, count)


# ── who plays ───────────────────────────────────────────────────────────────


def pc(
    entity_id: str, at: str, initiative: int, class_slug: str, level: int, **over: Any
) -> PartyMemberSpec:
    spec: dict[str, Any] = {
        "entity_id": entity_id,
        "name": entity_id.split(":")[1].title(),
        "initiative": initiative,
        "hp_current": 300,
        "hp_max": 300,
        "ac": 14,
        "zone_id": at,
        "class_slug": class_slug,
        "character_level": level,
    }
    return PartyMemberSpec(**(spec | over))


def creature(
    entity_id: str, at: str, initiative: int, slug: str | None = None, **over: Any
) -> EncounterMemberSpec:
    """A creature of ``slug``'s stat block, or without one a plain target of 400 Hit Points."""
    block = get_lib_loader().get_monster(slug) if slug else None
    spec: dict[str, Any] = {
        "entity_id": entity_id,
        "entity_type": "Monster",
        "name": entity_id,
        "initiative": initiative,
        "hp_current": block.hp if block else 400,
        "hp_max": block.hp if block else 400,
        "ac": block.ac if block else 10,
        "zone_id": at,
        "monster_template_slug": slug,
    }
    return EncounterMemberSpec(**(spec | over))


# ── playing ─────────────────────────────────────────────────────────────────


def _asked(view: LiveCombatView, record: Recorder) -> str:
    """What a host asks between two acts, by named values."""
    handle = record.handle
    cells = sorted(set(view.actor_zone.values()))
    answers = {}
    for one in view.initiative:
        who = one.entity_id
        feet = movement_by_cell(handle, who)
        answers[who] = {
            "feet_by_cell": {cell: feet(cell) for cell in cells},
            "bonus_attacks": [
                [attack.kind, attack.paid_by, sorted(attack.weapon_ids), attack.count]
                for attack in open_bonus_attacks(handle, who)
            ],
            "effects": [
                [effect.id, sorted(unread_changes(effect))]
                for effect in get_actor_active_effects(handle, who)
            ],
        }
    return json.dumps(answers, sort_keys=True)


class Table:
    """One run of a scene. Each call is one act, recorded."""

    def __init__(self, record: Recorder) -> None:
        self.record = record
        self.missed: list[str] = []

    def view(self) -> LiveCombatView:
        return get_live(self.record.handle)

    def turn(self) -> str:
        view = self.view()
        return view.initiative[view.current_turn_index].entity_id

    def uses(self, who: str, action: str) -> list[int]:
        """What is left of each counted use of a creature's ``action``."""
        counted = self.view().monster_action_uses_by_entity[who][action].uses_remaining
        return list(counted.values())

    def expect(self, holds: bool, what: str) -> None:
        if not holds:
            self.missed.append(what)

    def told(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.record.lines["norm"]]

    def _note(self, refusal: IntentRejectedError | None = None) -> None:
        view = self.record.note(refusal)
        if not view.ended:
            self.record.lines["state"].append(_asked(view, self.record))

    async def act(self, actor: str, **fields: Any) -> None:
        intent = PlayerIntent(**fields)
        self.record.doing(actor, intent)
        refusal = None
        try:
            await submit_player_intent(self.record.handle, actor, intent)
        except IntentRejectedError as exc:
            refusal = exc
        self._note(refusal)

    async def cast(self, actor: str, spell: str, level: int | None = None, **fields: Any) -> None:
        await self.act(actor, intent_type="cast_spell", spell_id=spell, slot_level=level, **fields)

    async def monster(self) -> None:
        self.record.doing(self.turn(), "monster_turn")
        refusal = None
        try:
            await advance_monster_turn(self.record.handle)
        except IntentRejectedError as exc:
            refusal = exc
        self._note(refusal)

    def rule(self, target: str, kind: str, **fields: Any) -> None:
        self.record.doing(None, "adjudicate")
        ruling = Adjudication.model_validate(
            {"target_id": target, "kind": kind, "reason": "The scene says so", **fields}
        )
        adjudicate(self.record.handle, ruling)
        self._note()

    def arm(self, who: str) -> None:
        """Legendary Resistance, declared before the save it turns."""
        self.record.doing(who, "arm_legendary_resistance")
        refusal = None
        try:
            resolve_legendary_resistance(self.record.handle, who)
        except IntentRejectedError as exc:
            refusal = exc
        self._note(refusal)

    async def until(self, actor: str) -> None:
        """Pass and play monsters until the turn of ``actor``."""
        for _ in range(40):
            view = self.view()
            if view.ended or self.turn() == actor:
                return
            current = view.initiative[view.current_turn_index]
            if current.entity_type == "Character":
                await self.act(current.entity_id, intent_type="pass")
            else:
                await self.monster()
        self.missed.append(f"the turn of {actor} never came")

    async def next_turn(self, actor: str) -> None:
        await self.act(actor, intent_type="pass")
        await self.until(actor)


Script = Callable[[Table], Awaitable[None]]
Cast = tuple[list[PartyMemberSpec], list[EncounterMemberSpec], Script]


@dataclass(frozen=True)
class Scripted:
    """A scene: who plays it, on what ground, with what dice, and what it must show."""

    players: Callable[[], Cast]
    seed: int
    shows: tuple[Shown, ...]
    width: int = 16
    height: int = 10
    ground: Mapping[str, Any] = field(default_factory=dict)
    active_effects: tuple[ActiveEffect, ...] = ()

    async def __call__(self, opening: Opening) -> Played:
        party, encounter, script = self.players()
        grid = GridScene(width=self.width, height=self.height, **self.ground)
        started = await start_combat(
            session_id="scene",
            party=party,
            encounter=encounter,
            grid_scene=grid,
            rng_seed=self.seed,
            choose_reaction=takes_every_reaction,
            active_effects=list(self.active_effects),
        )
        table = Table(opening(started.handle))
        table._note()
        await script(table)
        lines = await table.record.end()
        told = [json.loads(line) for line in lines["norm"]]
        gone = [str(shown) for shown in self.shows if not shown.met_by(told)]
        return lines | {MISSED: [*table.missed, *gone]}


# ── the scenes ──────────────────────────────────────────────────────────────


def _brutal_strike() -> Cast:
    barbarian = pc(
        "char:bar",
        "2,2",
        20,
        "barbarian",
        17,
        strength=18,
        dexterity=14,
        equipment=("greataxe", "handaxe"),
        weapon_masteries=("handaxe",),
    )
    young = pc("char:young", "2,3", 19, "barbarian", 9, strength=18, equipment=("greataxe",))
    fighter = pc(
        "char:fig",
        "3,1",
        21,
        "fighter",
        5,
        strength=18,
        equipment=("greataxe",),
        weapon_masteries=("greataxe",),
    )
    wizard = pc("char:wiz", "2,6", 14, "wizard", 9, intelligence=18, spells_known=["acid-splash"])
    foes = [
        creature("foe:big", "3,2", 5, damage_dice="1d4", attack_bonus=5, base_speed=0),
        creature("foe:guard", "4,1", 4, damage_dice="1d4", attack_bonus=5, base_speed=0),
    ]

    async def script(t: Table) -> None:
        blow: dict[str, Any] = {
            "intent_type": "attack",
            "target_id": "foe:big",
            "weapon_id": "greataxe",
        }
        reckless = blow | {"feature_id": "reckless-attack"}
        for _ in range(2):
            await t.act("char:fig", **blow)
        await t.until("char:bar")
        await t.act("char:bar", **blow, brutal_strike=("hamstring-blow",))
        await t.act(
            "char:bar",
            **reckless,
            brutal_strike=("forceful-blow", "hamstring-blow"),
            target_zone_id="5,2",
        )
        await t.act("char:bar", **blow, brutal_strike=("staggering-blow",))
        await t.until("char:young")
        await t.act("char:young", **reckless, brutal_strike=("sundering-blow",))
        await t.until("char:bar")
        await t.act("char:bar", **reckless, brutal_strike=("staggering-blow", "sundering-blow"))
        await t.until("char:wiz")
        await t.cast("char:wiz", "acid-splash", target_id="foe:big")
        await t.until("char:bar")
        await t.act("char:bar", **reckless)

    return [barbarian, young, fighter, wizard], foes, script


def _hands_full() -> Cast:
    paladin = pc(
        "char:pal",
        "2,2",
        20,
        "paladin",
        5,
        subclass_slug="devotion",
        strength=16,
        charisma=16,
        ac=18,
        equipment=("longsword", "mace", "shield", "chain-mail"),
        spells_known=["guiding-bolt"],
        slotless_casts=("guiding-bolt",),
        spell_slots={1: 2},
    )
    mate = pc("char:mate", "2,3", 15, "fighter", 5, equipment=("longsword",))
    mage = pc(
        "char:mage",
        "1,4",
        25,
        "wizard",
        5,
        intelligence=18,
        spell_slots={3: 1},
        spells_known=["counterspell"],
    )
    foes = [creature("foe:a", "3,2", 5, base_speed=0)]

    async def script(t: Table) -> None:
        await t.act(
            "char:mage",
            intent_type="ready",
            spell_id="counterspell",
            reaction_trigger="cast_spell",
        )
        await t.until("char:pal")
        await t.cast("char:pal", "guiding-bolt", 1, target_id="foe:a")
        # Help against an enemy: the next attack on it has Advantage.
        await t.until("char:mate")
        await t.act("char:mate", intent_type="help", target_id="foe:a")
        await t.until("char:pal")
        imbue: dict[str, Any] = {
            "intent_type": "use_feature",
            "feature_id": "sacred-weapon",
            "activity_id": "Ew70lNTD8dR3vREt",
        }
        hit: dict[str, Any] = {
            "intent_type": "attack",
            "target_id": "foe:a",
            "damage_type": "radiant",
        }
        await t.act("char:pal", **imbue, weapon_id="longsword")
        await t.act("char:pal", **hit, weapon_id="longsword")
        await t.act("char:pal", **imbue, weapon_id="mace")
        t.expect(t.view().sacred_weapons.get("char:pal") == "mace", "the mace is not imbued")
        await t.act("char:pal", **hit, weapon_id="mace")
        await t.next_turn("char:pal")
        t.rule("char:mate", "condition", condition="poisoned")
        await t.act(
            "char:pal",
            intent_type="use_feature",
            feature_id="lay-on-hands",
            activity_id="K6UeXQwTyDHWvis8",
            target_id="char:mate",
        )
        off: dict[str, Any] = {
            "intent_type": "doff_shield",
            "item_id": "shield",
            "defenses": Defenses(ac=16, base_speed=35),
        }
        await t.act("char:pal", **off)
        await t.act("char:pal", **off)
        await t.next_turn("char:pal")
        await t.act(
            "char:pal",
            intent_type="don_shield",
            item_id="shield",
            defenses=Defenses(ac=18, ac_on_top=2, base_speed=30),
        )

    return [paladin, mate, mage], foes, script


def _evoker() -> Cast:
    wizard = pc(
        "char:wiz",
        "1,1",
        20,
        "wizard",
        9,
        subclass_slug="evoker",
        intelligence=18,
        spells_known=["fireball", "dimension-door", "slow", "heroism"],
        spell_slots={1: 2, 2: 1, 3: 3, 4: 1},
        equipment=("wand-of-fireballs", "staff-of-striking", "wand-of-web"),
        attuned_items=("wand-of-fireballs", "staff-of-striking", "wand-of-web"),
    )
    fighter = pc("char:a", "6,4", 15, "fighter", 5, equipment=("longsword",))
    thief = pc(
        "char:b",
        "1,2",
        14,
        "rogue",
        5,
        subclass_slug="thief",
        equipment=("dagger",),
        skill_proficiencies=("stealth",),
    )
    foes = [
        creature("foe:a", "7,4", 5, base_speed=0),
        creature("foe:b", "7,5", 4, base_speed=0),
    ]

    async def script(t: Table) -> None:
        await t.cast(
            "char:wiz", "fireball", 3, target_zone_id="7,4", excluded_target_ids=("char:a",)
        )
        await t.next_turn("char:wiz")
        wand: dict[str, Any] = {
            "intent_type": "use_item",
            "item_id": "wand-of-fireballs",
            "target_zone_id": "7,4",
        }
        await t.act("char:wiz", **wand, charges_to_spend=5)
        await t.act("char:wiz", **wand, charges_to_spend=3)
        await t.next_turn("char:wiz")
        await t.cast("char:wiz", "slow", 3, target_zone_id="7,4", target_ids=("foe:a", "foe:b"))
        await t.next_turn("char:wiz")
        await t.cast("char:wiz", "dimension-door", 4, target_zone_id="15,5", target_id="char:b")
        await t.until("char:b")
        await t.act(
            "char:b",
            intent_type="use_feature",
            feature_id="fast-hands",
            activity_id="G2QVu7o56FSQvuhy",
        )
        await t.until("char:wiz")
        await t.cast("char:wiz", "heroism", 1, target_id="char:b")
        await t.next_turn("char:wiz")
        await t.next_turn("char:wiz")
        # The webs stay with the wand's own DC of 13; that of the wizard is 16.
        await t.act("char:wiz", intent_type="use_item", item_id="wand-of-web", target_zone_id="7,4")
        await t.until("foe:b")

    return [wizard, fighter, thief], foes, script


def _held_for_long() -> Cast:
    def wizard(entity_id: str, at: str, initiative: int, **over: Any) -> PartyMemberSpec:
        return pc(entity_id, at, initiative, "wizard", 17, intelligence=24, **over)

    one = wizard(
        "char:one",
        "1,1",
        20,
        spells_known=["phantasmal-killer", "flesh-to-stone"],
        spell_slots={4: 1, 5: 1, 6: 1},
    )
    two = wizard("char:two", "1,3", 19, spells_known=["weird"], spell_slots={9: 1})
    three = wizard(
        "char:thr",
        "2,5",
        18,
        spells_known=["contagion"],
        spell_slots={5: 1},
        spell_abilities={"contagion": "int"},
    )
    foes = [
        creature(entity_id, at, initiative, "ogre", hp_current=300, hp_max=300)
        for entity_id, at, initiative in (
            ("foe:a", "4,1", 5),
            ("foe:b", "4,3", 4),
            ("foe:c", "3,5", 3),
        )
    ]

    async def script(t: Table) -> None:
        await t.cast("char:one", "phantasmal-killer", 5, target_id="foe:a")
        await t.until("char:two")
        await t.cast("char:two", "weird", 9, target_zone_id="4,3")
        await t.until("char:thr")
        await t.cast("char:thr", "contagion", 5, target_id="foe:c")
        for _ in range(2):
            await t.until("char:one")
            await t.act("char:one", intent_type="pass")
        await t.until("char:one")
        await t.cast("char:one", "flesh-to-stone", 6, target_id="foe:a")
        for _ in range(4):
            await t.until("char:one")
            await t.act("char:one", intent_type="pass")

    return [one, two, three], foes, script


def _asleep() -> Cast:
    wizard = pc(
        "char:w",
        "1,1",
        20,
        "wizard",
        17,
        intelligence=30,
        spells_known=["sleep"],
        spell_slots={1: 3},
    )
    fighter = pc("char:f", "4,2", 19, "fighter", 5, strength=20, equipment=("longsword",))
    foes = [
        creature("foe:o", "5,2", 5, "ogre", hp_current=3),
        creature("foe:p", "4,3", 4, "ogre", hp_current=3),
    ]

    async def script(t: Table) -> None:
        await t.cast("char:w", "sleep", 1, target_zone_id="5,2", excluded_target_ids=("char:f",))
        await t.until("char:f")
        pulled: dict[str, Any] = {
            "intent_type": "attack",
            "weapon_id": "longsword",
            "knock_out": True,
        }
        await t.act("char:f", **pulled, target_id="foe:p")
        for _ in range(4):
            await t.until("char:f")
            if "unconscious" in t.view().active_conditions.get("foe:o", ()):
                await t.act("char:f", **pulled, target_id="foe:o")
            if t.view().ended:
                return
            await t.act("char:f", intent_type="pass")

    return [wizard, fighter], foes, script


def _first_aid() -> Cast:
    healer = pc("char:h", "2,2", 20, "fighter", 5, wisdom=14, skill_proficiencies=("medicine",))
    dying = [
        pc("char:d1", "2,3", 3, "fighter", 5, hp_current=5, hp_max=40),
        pc("char:d2", "8,6", 2, "fighter", 5, hp_current=5, hp_max=40),
        pc("char:d3", "3,6", 1, "rogue", 3, hp_current=5, hp_max=40),
    ]
    ally: dict[str, Any] = {"side": "party", "entity_type": "NPC", "creature_type": "humanoid"}
    foes = [
        creature("npc:priest", "6,6", 12, "priest", **ally),
        creature("npc:com", "2,7", 11, "commoner", **ally),
        creature("foe:a", "14,9", 5, base_speed=0, attack_bonus=0),
    ]

    async def script(t: Table) -> None:
        for who in ("char:d1", "char:d2", "char:d3"):
            t.rule(who, "damage", amount=8, damage_type="bludgeoning")
        for _ in range(3):
            await t.act("char:h", intent_type="help", target_id="char:d1")
            await t.until("char:h")
        t.rule("npc:priest", "damage", amount=30, damage_type="cold")
        await t.next_turn("char:h")

    return [healer, *dying], foes, script


def _the_spirit() -> Cast:
    summoner = pc(
        "char:s",
        "2,2",
        20,
        "wizard",
        11,
        intelligence=18,
        spells_known=["summon-dragon"],
        spell_slots={5: 2, 6: 1},
    )
    foes = [
        creature("foe:a", "4,2", 5, "goblin-warrior"),
        creature("foe:b", "6,6", 4, "ogre", hp_current=200, hp_max=200),
        creature("foe:c", "6,7", 3),
    ]

    async def script(t: Table) -> None:
        await t.cast("char:s", "summon-dragon", 5)
        spirit = next(iter(t.view().summons), None)
        if spirit is None:
            t.missed.append("no spirit came")
            return
        if t.turn() != spirit:
            await t.act("char:s", intent_type="pass")
        for _ in range(2):
            await t.act(spirit, intent_type="move", target_zone_id="3,2")
            await t.act(
                spirit,
                intent_type="attack",
                stat_block_action_id="rend",
                target_id="foe:a",
                knock_out=True,
            )
            if t.turn() == spirit:
                await t.act(spirit, intent_type="pass")
            if spirit in t.view().summons:
                await t.until(spirit)
            if "foe:a" in t.view().knocked_out_ids:
                break
        await t.until("char:s")
        # No command: the spirit takes the Dodge action on its own turn.
        await t.act("char:s", intent_type="pass")
        await t.monster()
        await t.until("char:s")
        await t.cast("char:s", "summon-dragon", 6)
        await t.until("char:s")
        await t.act("char:s", intent_type="drop_concentration")
        await t.act("char:s", intent_type="pass")

    return [summoner], foes, script


#: A Concentration spell that a dragon already holds as the fight starts.
HELD_BY_A_DRAGON = ActiveEffect(
    id="effect:bane",
    name="Bane",
    origin="cast:bane:foe:d",
    target_id="char:g",
    flags={"concentration": True},
    duration=ActiveEffectDuration(rounds=10),
)


def _legendary() -> Cast:
    def wizard(entity_id: str, at: str, initiative: int, spell: str) -> PartyMemberSpec:
        return pc(
            entity_id,
            at,
            initiative,
            "wizard",
            17,
            intelligence=30,
            hp_current=900,
            hp_max=900,
            spells_known=[spell],
            spell_slots={5: 1, 9: 1},
        )

    one = wizard("char:one", "1,1", 30, "hold-monster")
    two = wizard("char:two", "1,2", 29, "hold-monster")
    three = wizard("char:thr", "1,3", 28, "finger-of-death")
    grappler = pc(
        "char:g",
        "7,4",
        27,
        "fighter",
        17,
        strength=30,
        hp_current=900,
        hp_max=900,
        equipment=("longsword",),
    )
    foes = [
        creature(entity_id, at, initiative, "adult-silver-dragon", hp_current=900, hp_max=900)
        for entity_id, at, initiative in (("foe:e", "15,9", 6), ("foe:d", "8,4", 5))
    ]

    async def script(t: Table) -> None:
        # The four places that use up a Legendary Resistance: a spell's save, the save it
        # repeats, the Concentration check that damage asks for, and a Grapple.
        t.arm("foe:e")
        t.arm("char:one")
        await t.cast("char:one", "hold-monster", 5, target_id="foe:e")
        await t.until("char:two")
        await t.cast("char:two", "hold-monster", 5, target_id="foe:e")
        t.arm("foe:e")
        await t.until("char:thr")
        for _ in range(3):
            t.arm("foe:d")
        await t.cast("char:thr", "finger-of-death", 9, target_id="foe:d")
        await t.until("char:g")
        await t.act("char:g", intent_type="grapple", target_id="foe:d")
        await t.until("char:one")

    return [one, two, three, grappler], foes, script


def _marks() -> Cast:
    ranger = pc(
        "char:r",
        "2,2",
        20,
        "ranger",
        5,
        dexterity=18,
        wisdom=16,
        spells_known=["hunters-mark"],
        spell_slots={1: 2},
        equipment=("longbow",),
    )
    warlock = pc(
        "char:k",
        "2,4",
        19,
        "warlock",
        5,
        charisma=18,
        spells_known=["hex", "eldritch-blast"],
        pact_slots={3: 2},
        chosen_features=("repelling-blast", "agonizing-blast"),
    )
    foes = [
        creature("foe:a", "6,2", 5, hp_current=3, hp_max=3),
        creature("foe:b", "6,4", 4, hp_current=3, hp_max=3),
        creature("foe:c", "8,3", 3),
    ]

    async def script(t: Table) -> None:
        await t.cast("char:r", "hunters-mark", 1, target_id="foe:a")
        await t.act("char:r", intent_type="move_mark", target_id="foe:c")
        await t.until("char:k")
        await t.cast("char:k", "hex", 3, target_id="foe:b")
        await t.until("char:r")
        t.rule("foe:a", "damage", amount=9, damage_type="force")
        t.rule("foe:b", "damage", amount=9, damage_type="force")
        await t.act("char:r", intent_type="move_mark", target_id="foe:c")
        for _ in range(2):
            await t.act("char:r", intent_type="attack", weapon_id="longbow", target_id="foe:c")
        await t.until("char:k")
        # Its first target is dead, so Hex moves without a Pact Magic slot.
        slots = t.view().pact_slots_by_entity["char:k"]
        await t.cast("char:k", "hex", 1, target_id="foe:c")
        t.expect(t.view().pact_slots_by_entity["char:k"] == slots, "Hex took a slot to move")
        await t.cast("char:k", "eldritch-blast", target_id="foe:c")
        await t.until("char:k")
        await t.cast("char:k", "eldritch-blast", target_id="foe:c", excluded_target_ids=("foe:c",))

    return [ranger, warlock], foes, script


def _light_feet() -> Cast:
    rogue = pc(
        "char:r",
        "2,2",
        20,
        "rogue",
        5,
        dexterity=18,
        skill_proficiencies=("stealth",),
        skill_expertise=("stealth",),
        equipment=("shortsword", "dagger", "frost-brand-longsword"),
    )
    monk = pc(
        "char:m",
        "5,5",
        19,
        "monk",
        5,
        subclass_slug="hand",
        dexterity=18,
        wisdom=16,
        equipment=("quarterstaff",),
    )
    foes = [
        creature("foe:a", "6,5", 5),
        creature("foe:bat", "3,3", 4, "giant-bat", hp_current=200, hp_max=200),
    ]

    async def script(t: Table) -> None:
        await t.act("char:r", intent_type="hide", use_bonus_action=True)
        await t.act("char:r", intent_type="hide")
        await t.act("char:r", intent_type="attack", weapon_id="shortsword", target_id="foe:bat")
        await t.act(
            "char:r",
            intent_type="attack",
            weapon_id="dagger",
            target_id="foe:bat",
            use_bonus_action=True,
        )
        await t.until("char:m")
        t.rule("char:m", "condition", condition="prone")
        await t.act("char:m", intent_type="stand_up")
        hit: dict[str, Any] = {
            "intent_type": "attack",
            "weapon_id": "unarmed-strike",
            "target_id": "foe:a",
        }
        await t.act("char:m", **hit)
        await t.act("char:m", **hit, use_bonus_action=True)
        await t.until("char:r")
        await t.act("char:r", intent_type="hide")
        await t.next_turn("char:r")

    return [rogue, monk], foes, script


def _the_ledge() -> Cast:
    cleric = pc(
        "char:c",
        "3,2",
        20,
        "cleric",
        5,
        wisdom=20,
        spells_known=["thunderwave"],
        spell_slots={1: 3},
        equipment=("mace",),
    )
    archer = pc("char:a", "9,3", 15, "fighter", 5, equipment=("longbow",), dexterity=16)
    undead: dict[str, Any] = {"creature_type": "undead", "hp_current": 200, "hp_max": 200}
    foes = [
        creature("foe:z", "4,2", 5, "zombie", **undead),
        creature("foe:y", "5,4", 4, "zombie", **undead),
        creature("foe:s", "12,2", 3, "skeleton", hp_current=200, hp_max=200),
        # Not Frightened, so nothing but the turning itself keeps it from stepping nearer.
        creature("foe:w", "0,5", 2, "zombie", condition_immunities=("frightened",), **undead),
    ]

    async def script(t: Table) -> None:
        await t.act(
            "char:c",
            intent_type="use_feature",
            feature_id="channel-divinity-cleric",
            activity_id="aOptL5pMaj3WtR8S",
            excluded_target_ids=("foe:y",),
        )
        await t.until("char:a")
        await t.act("char:a", intent_type="attack", weapon_id="longbow", target_id="foe:y")
        await t.act("char:a", intent_type="move", target_zone_id="6,2")
        await t.next_turn("char:c")
        t.expect(t.view().actor_zone["foe:w"] == "0,5", "foe:w stepped nearer to get away")
        await t.cast("char:c", "thunderwave", 1, direction=(1, 0))
        await t.next_turn("char:c")
        await t.next_turn("char:c")

    return [cleric, archer], foes, script


def _the_hidden_caster() -> Cast:
    caster = pc(
        "char:r",
        "2,2",
        20,
        "rogue",
        5,
        dexterity=18,
        skill_proficiencies=("stealth",),
        skill_expertise=("stealth",),
        spells_known=["hunters-mark", "bless"],
        spell_slots={1: 3},
    )
    foes = [creature("foe:a", "8,2", 5, base_speed=0)]

    async def script(t: Table) -> None:
        await t.cast("char:r", "hunters-mark", 1, target_id="foe:a")
        await t.act("char:r", intent_type="hide")
        await t.next_turn("char:r")
        before = len(t.record.lines["norm"])
        await t.cast("char:r", "bless", 1, target_id="char:r")
        # SRD 5.2 Hide: "You stop being hidden immediately after ... you cast a spell with a
        # Verbal component". The new spell has taken effect by then; the old one has not ended.
        ends = [
            line["type"]
            for line in t.told()[before:]
            if (line.get("type"), line.get("condition")) == ("condition_removed", "invisible")
            or line.get("type") == "concentration_dropped"
        ]
        t.expect(
            ends == ["condition_removed", "concentration_dropped"],
            f"Hide does not end before the old spell: {ends}",
        )

    return [caster], foes, script


def _the_next_in_line() -> Cast:
    low = pc("char:low", "7,5", 2, "fighter", 5, hp_current=900, hp_max=900, ac=1)
    other = pc("char:other", "7,6", 1, "fighter", 5, hp_current=900, hp_max=900, ac=1)
    dragon = creature("foe:d", "5,5", 30, "adult-red-dragon", hp_current=900, hp_max=900)
    oni = creature("foe:o", "3,3", 20, "oni")

    async def script(t: Table) -> None:
        # The dragon breathes, which its Recharge counts.
        await t.monster()
        breath = t.view().monster_action_uses_by_entity["foe:d"]["fire-breath"]
        t.expect(breath.recharge_spent, "the breath is not marked as used")
        before = sum(t.uses("foe:o", "spellcasting"))
        await t.monster()
        left = sum(t.uses("foe:o", "spellcasting"))
        t.expect(left == before - 1, "the oni's spell is not marked as used")
        await t.until("char:low")
        await t.act("char:low", intent_type="pass")
        await t.act("char:other", intent_type="pass")
        # The first ray of its spell drops the one it aims at; its two attacks go on to the
        # next.
        t.rule("char:low", "damage", amount=t.view().tracked_hp["char:low"] - 1, damage_type="cold")
        await t.monster()

    return [low, other], [dragon, oni], script


def _the_cast_after_the_blow() -> Cast:
    low = pc("char:low", "2,5", 2, "fighter", 5, ac=1)
    other = pc("char:other", "2,6", 1, "fighter", 5, ac=1)
    foes = [
        creature("foe:m", "15,5", 30, "mage", base_speed=0),
        creature("foe:y", "8,5", 20, "dryad"),
        creature("foe:s", "8,8", 10, "sphinx-of-valor"),
    ]

    async def script(t: Table) -> None:
        async def uses_one(who: str, action: str, left: int) -> None:
            """Play the turn of ``who``. A count stops at 0, so only one that stays above it
            tells one mark from two."""
            before = t.uses(who, action)
            await t.monster()
            after = t.uses(who, action)
            spent = [(b, a) for b, a in zip(before, after, strict=True) if b != a]
            t.expect(spent == [(left + 1, left)], f"{who} does not mark {action} once: {spent}")

        await uses_one("foe:m", "spellcasting", left=1)
        # The one attack of the dryad drops the hero, and its spell goes on to the next.
        t.rule("char:low", "damage", amount=t.view().tracked_hp["char:low"] - 1, damage_type="cold")
        await t.monster()
        # A roar is counted for the action, not for a spell in it.
        await uses_one("foe:s", "roar", left=2)

    return [low, other], foes, script


def _outside_lines() -> list[str]:
    """What a host asks outside a fight, answered with seeded dice."""
    out: list[str] = []
    rng = random.Random(1)
    scores = {
        "strength": 8,
        "dexterity": 14,
        "constitution": 12,
        "intelligence": 10,
        "wisdom": 16,
        "charisma": 18,
    }
    bless = ActiveEffect(
        id="effect:bless",
        name="Bless",
        origin="cast:bless:char:a",
        target_id="char:b",
        changes=[
            ActiveEffectChange(key=key, mode="add", value="1d4")
            for key in ("check.bonus", "save.bonus")
        ],
    )
    kinds: tuple[CheckKind, ...] = ("skill", "ability", "saving_throw")
    overs: tuple[dict[str, Any], ...] = (
        {},
        {"advantage": True},
        {"disadvantage": True},
        {
            "jack_of_all_trades": True,
            "reliable_talent": True,
            "expertise_skills": ("perception",),
        },
    )
    for kind, over, effects in itertools.product(kinds, overs, ((), (bless,))):
        spec = CheckSpec(
            kind=kind,
            skill="perception" if kind == "skill" else None,
            ability="wisdom",
            ability_scores=scores,
            proficient_skills=("perception",),
            proficient_saves=("wisdom",),
            proficiency_bonus=3,
            dc=15,
            active_effects=effects,
            rng=rng,
            **over,
        )
        out.append(f"check {_values(resolve_check(spec))}")
    for die, left, spend, constitution in (
        (10, 5, 3, 2),
        (6, 4, 4, -2),
        (12, 1, 1, 0),
        (8, 3, 0, 5),
    ):
        short = resolve_short_rest(
            HitDicePool(hit_die_size=die, dice_remaining=left, dice_total=5),
            dice_to_spend=spend,
            con_modifier=constitution,
            rng=rng,
            pact_slots={3: 0},
            pact_slot_max={3: 2},
        )
        out.append(f"short rest {_values(short)}")
    long = resolve_long_rest(
        HitDicePool(hit_die_size=10, dice_remaining=1, dice_total=5),
        hp_current=10,
        hp_max=50,
        spell_slots={1: 0},
        spell_slot_max={1: 4},
        pact_slots={3: 0},
        pact_slot_max={3: 2},
        exhaustion_level=2,
    )
    out.append(f"long rest {_values(long)}")
    rules = [
        SimpleNamespace(period="lr", type="recoverAll", formula=""),
        SimpleNamespace(period="sr", type="formula", formula="1"),
        SimpleNamespace(period="dawn", type="formula", formula="1d3"),
    ]
    recoveries: tuple[tuple[Callable[..., dict[str, int]], str, int], ...] = (
        (recover_feature_uses, "feature_use:second-wind", 3),
        (recover_item_uses, "item_use:wand-of-fireballs", 5),
    )
    for period in ("sr", "lr", "dawn"):
        for recover, key, spent in recoveries:
            slug = key.split(":")[1]
            left_spent = recover({key: {"spent": spent}}, period, {slug: rules}, rng=rng)
            out.append(f"{period} {key} {left_spent}")
        slotless = recover_slotless_casts({"slotless_cast:guiding-bolt": {"spent": 1}}, period)
        out.append(f"{period} slotless {slotless}")
    return out


def _values(answer: Any) -> str:
    """A dataclass or a model by its named values, in an order of its own."""
    values = answer.model_dump() if hasattr(answer, "model_dump") else vars(answer)
    return json.dumps(values, sort_keys=True, default=str)


async def _outside_a_fight(opening: Opening) -> Played:
    lines = _outside_lines()
    # Three kinds of check, four ways, with and without an effect; four short rests, one long
    # rest; three periods of recovery for three tallies.
    missed = [] if len(lines) == 24 + 4 + 1 + 9 else [f"{len(lines)} answers"]
    return {"events": lines, MISSED: missed}


def _shown(kind: str, count: int = 1, **where: object) -> Shown:
    return Shown(kind, where, count)


#: What the scenes must show is the reason to have them: a scene that stops showing it is
#: mended, not thinned.
SCENES: Mapping[str, Callable[[Opening], Any]] = {
    "brutal strike": Scripted(
        _brutal_strike,
        seed=2,
        shows=(
            _shown("attack_rolled", cleave=True),
            refused("not_reckless"),
            refused("used_this_turn"),
            refused("feature_not_granted"),
            _shown("damage_applied", count=2, brutal_strike=True),
            _shown("combatant_moved", actor_id="foe:big", forced=True),
            _shown("actor_moved", actor_id="char:bar"),
            _shown("effect_expired", name="Hamstrung"),
            _shown("effect_expired", name="Staggered", reason="expended"),
            _shown("effect_expired", name="Sundered"),
        ),
    ),
    "hands full": Scripted(
        _hands_full,
        seed=3,
        shows=(
            _shown("reaction_triggered", reaction_name="counterspell"),
            _shown("cast_failed", reason="countered", spell_id="guiding-bolt"),
            _shown("intent_submitted", actor_id="char:mate", intent_type="help"),
            _shown("attack_rolled", attacker_id="char:pal", advantage="advantage"),
            _shown("effect_expired", name="Sacred Weapon", reason="remove_ieffect"),
            _shown("damage_applied", count=2, damage_type="radiant"),
            _shown("condition_removed", condition="poisoned"),
            _shown("intent_submitted", intent_type="doff_shield"),
            refused("shield_unavailable"),
            _shown("intent_submitted", intent_type="don_shield"),
        ),
    ),
    "evoker": Scripted(
        _evoker,
        seed=1,
        width=20,
        shows=(
            _shown("area_targeted", source_id="fireball", excluded_ids=["char:a"]),
            refused("invalid_charge_spend"),
            _shown("area_targeted", source_id="wand-of-fireballs"),
            _shown("spell_cast", spell_id="slow"),
            _shown("combatant_moved", actor_id="char:b"),
            _shown("check_rolled", actor_id="char:b"),
            _shown("temphp_applied", target_id="char:b"),
            _shown("save_rolled", target_id="foe:a", source_id="web", dc=13),
        ),
    ),
    "held for long": Scripted(
        _held_for_long,
        seed=16,
        shows=(
            _shown("save_rolled", count=10, cause="repeat"),
            _shown("damage_applied", count=3, damage_type="psychic", target_id="foe:a"),
            _shown("condition_applied", condition="poisoned", target_id="foe:c"),
            _shown("condition_applied", condition="restrained", target_id="foe:a"),
            _shown("condition_applied", condition="petrified", target_id="foe:a"),
        ),
    ),
    "asleep": Scripted(
        _asleep,
        seed=1,
        width=8,
        height=6,
        active_effects=(
            ActiveEffect(
                id="effect:sleep",
                name="Sleep",
                origin="cast:sleep:char:w",
                target_id="foe:p",
                statuses={"unconscious"},
                duration=ActiveEffectDuration(rounds=2),
            ),
        ),
        shows=(
            _shown("knocked_out", target_id="foe:p"),
            _shown("save_rolled", cause="repeat", source_id="sleep"),
            # The failed repeat gives it, and the knock out keeps it as the spell ends.
            _shown("condition_applied", count=2, condition="unconscious", target_id="foe:o"),
            _shown("concentration_dropped", target_id="char:w"),
            _shown("knocked_out", target_id="foe:o"),
        ),
    ),
    "first aid": Scripted(
        _first_aid,
        seed=4,
        shows=(
            _shown("check_rolled", count=2, skill="medicine", dc=10),
            _shown("stabilized", count=2),
            _shown("healing_applied", count=2),
            _shown("spell_cast", actor_id="npc:priest", spell_id="healing-word"),
            refused("target_invalid"),
        ),
    ),
    "the spirit": Scripted(
        _the_spirit,
        seed=7,
        shows=(
            _shown("combatant_joined", count=2),
            _shown("knocked_out", attacker_id="summon:char:s:draconic-spirit:1"),
            _shown("combatant_left", count=2, reason="concentration_drop"),
        ),
    ),
    "legendary": Scripted(
        _legendary,
        seed=16,
        active_effects=(HELD_BY_A_DRAGON,),
        shows=(
            refused("no_legendary_resistance"),
            _shown("legendary_resistance_used", count=2, actor_id="foe:e"),
            _shown("legendary_resistance_used", count=3, actor_id="foe:d"),
            _shown("save_rolled", cause="repeat", source_id="hold-monster", succeeded=True),
            _shown("concentration_check", target_id="foe:d", succeeded=True),
            _shown("save_rolled", cause="contest", target_id="foe:d", succeeded=True),
        ),
    ),
    "marks": Scripted(
        _marks,
        seed=3,
        shows=(
            refused("no_action_economy"),
            _shown("death", count=2),
            _shown("intent_submitted", intent_type="move_mark"),
            _shown("effect_expired", name="Hunter's Mark", reason="moved"),
            _shown("spell_cast", count=2, spell_id="hex"),
            _shown("combatant_moved", actor_id="foe:c", forced=True),
        ),
    ),
    "light feet": Scripted(
        _light_feet,
        seed=6,
        ground={"cover_cells": {"2,2": "three_quarters"}},
        shows=(
            _shown("check_rolled", count=2, skill="stealth"),
            _shown("condition_applied", condition="invisible", target_id="char:r"),
            _shown("condition_removed", condition="invisible", target_id="char:r"),
            refused("no_action_economy"),
            _shown("condition_removed", condition="prone", target_id="char:m"),
            _shown("attack_rolled", count=2, attacker_id="char:m", weapon_id="unarmed-strike"),
        ),
    ),
    "the ledge": Scripted(
        _the_ledge,
        seed=8,
        height=8,
        ground={
            # From where foe:w stands, every way to get farther first comes 5 feet nearer.
            "blocked_cells": ["0,6", "1,5", "1,6"],
            "elevation_ft": {f"{c},{r}": 10 for c in (8, 9) for r in range(8)} | {"7,2": 5},
            "stairs": [("6,2", "7,2"), ("7,2", "8,2")],
        },
        shows=(
            _shown("area_targeted", excluded_ids=["foe:y"], shape="emanation"),
            _shown("condition_applied", condition="frightened", target_id="foe:z"),
            _shown("actor_moved", actor_id="foe:z"),
            _shown("area_targeted", affected_ids=["foe:z", "foe:w"]),
            _shown("effect_applied", count=2),
            _shown("combatant_moved", actor_id="char:a", forced=True, to_zone="8,2"),
        ),
    ),
    "the hidden caster": Scripted(
        _the_hidden_caster,
        seed=1,
        ground={"cover_cells": {"2,2": "three_quarters"}},
        shows=(
            _shown("condition_applied", condition="invisible", target_id="char:r"),
            _shown("condition_removed", condition="invisible", target_id="char:r"),
            _shown("concentration_dropped", target_id="char:r"),
        ),
    ),
    "the next in line": Scripted(
        _the_next_in_line,
        seed=1,
        shows=(
            _shown("area_targeted", source_id="fire-breath"),
            _shown("spell_cast", actor_id="foe:o", spell_id="sleep"),
            _shown("spell_cast", actor_id="foe:d", spell_id="scorching-ray"),
            _shown("unconscious", target_id="char:low"),
            _shown("attack_rolled", count=2, attacker_id="foe:d", target_id="char:other"),
        ),
    ),
    "the cast after the blow": Scripted(
        _the_cast_after_the_blow,
        seed=1,
        shows=(
            _shown("spell_cast", actor_id="foe:m", spell_id="fireball"),
            _shown("unconscious", target_id="char:low"),
            _shown("spell_cast", actor_id="foe:y", spell_id="charm-monster"),
            _shown("save_rolled", target_id="char:other", source_id="charm-monster"),
            _shown("attack_rolled", count=2, attacker_id="foe:s", target_id="char:other"),
            _shown("area_targeted", actor_id="foe:s", source_id="roar"),
        ),
    ),
    "outside a fight": _outside_a_fight,
}
