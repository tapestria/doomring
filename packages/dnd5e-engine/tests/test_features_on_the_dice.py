"""Features that change how dice are rolled, or what a roll means, count in a combat."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from dnd5e_engine import ActiveEffect
from dnd5e_engine.events import (
    AttackRolled,
    CheckRolled,
    CombatantMoved,
    ConcentrationCheck,
    DamageApplied,
    DeathSaveRolled,
    HealingApplied,
    SaveRolled,
    TempHpApplied,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
HALFLING = {"species_slug": "halfling"}
FIGHTER = {
    "class_slug": "fighter",
    "subclass_slug": "champion",
    "strength": 20,
    "dexterity": 14,
}


def _swings(
    seeds: range, weapon: str = "longsword", *, enemy: dict[str, Any] | None = None, **hero: Any
) -> Iterator[tuple[AttackRolled, _LiveCombat]]:
    """The hero's first swing at a foe next to them, a combat per seed."""
    for seed in seeds:
        handle, live = start([pc(HERO, **hero)], seed=seed, encounter=[foe(**(enemy or {}))])
        act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
        yield events(live, AttackRolled)[0], live


# ── the d20 ──────────────────────────────────────────────────────────────────


def _d20s(seed: int, **hero: Any) -> Iterator[Any]:
    """A hero's attack roll, ability check, death save and three saving throws."""
    handle, live = start([pc(HERO, **hero)], seed=seed)
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    yield events(live, AttackRolled)[0]
    mage = {
        "class_slug": "wizard",
        "character_level": 9,
        "spells_known": ["fireball", "maze", "bless"],
        "spell_slots": {3: 1, 8: 1},
    }
    party = [pc("char:mage", **mage), pc(HERO, initiative=15, zone_id=cell_id(5, 0), **hero)]
    handle, live = start(party, seed=seed)
    act(
        handle,
        "char:mage",
        intent_type="cast_spell",
        spell_id="fireball",
        slot_level=3,
        target_id=HERO,
    )
    yield events(live, SaveRolled)[0]
    dying = pc(HERO, hp_current=0, **hero)
    handle, live = start([dying, pc("char:friend", initiative=30)], seed=seed)
    act(handle, "char:friend", intent_type="pass")
    yield events(live, DeathSaveRolled)[0]


def test_a_halfling_rolls_a_1_again_whatever_the_test() -> None:
    """SRD 5.2 Luck: "When you roll a 1 on the d20 of a D20 Test, you can reroll the die"."""
    again = set()
    for seed in range(60):
        for lucky, plain in zip(_d20s(seed, **HALFLING), _d20s(seed), strict=False):
            assert plain.dice == [plain.natural]
            if plain.natural == 1:
                assert lucky.dice == [1, lucky.natural]
                again.add(type(lucky))
            else:
                assert lucky.dice == plain.dice
    assert again == {AttackRolled, SaveRolled, DeathSaveRolled}


def test_a_halfling_s_check_and_initiative_are_lucky_too() -> None:
    dice = []
    for seed in range(60):
        giant = foe(monster_template_slug="ogre", ac=11)
        fallen = pc("char:friend", hp_current=0, zone_id=cell_id(0, 1), initiative=2)
        handle, live = start([pc(HERO, **HALFLING), fallen], seed=seed, encounter=[giant])
        act(handle, HERO, intent_type="help", target_id="char:friend")
        dice += [check.dice for check in events(live, CheckRolled)]
    assert dice
    assert all(len(rolled) == 1 + (rolled[0] == 1) for rolled in dice)
    assert any(rolled[0] == 1 for rolled in dice)
    first = [
        combatant(start([pc(HERO, initiative=None, **fields)], seed=seed)[1]).initiative
        for fields in ({}, HALFLING)
        for seed in range(60)
    ]
    assert 1 in first[:60]
    assert [n for n, plain in zip(first[60:], first[:60], strict=True) if plain != 1] == [
        n for n in first[:60] if n != 1
    ]


@pytest.mark.parametrize(("level", "threshold"), [(2, 20), (3, 19), (14, 19), (15, 18), (20, 18)])
def test_a_champion_s_critical_hits(level: int, threshold: int) -> None:
    """SRD 5.2 Improved Critical and Superior Critical, with weapons and Unarmed Strikes. A
    19 that misses the Armor Class is no hit."""
    champion = FIGHTER | {"character_level": level}
    for weapon in ("longsword", "longbow", "unarmed-strike"):
        enemy = {"zone_id": cell_id(6, 0)} if weapon == "longbow" else {}
        rolls = [roll for roll, _ in _swings(range(150), weapon, enemy=enemy, **champion)]
        crits = {roll.natural for roll in rolls if roll.is_crit}
        assert crits == set(range(threshold, 21)), weapon
    out_of_reach = _swings(range(150), enemy={"ac": 40}, **champion)
    assert {roll.natural for roll, _ in out_of_reach if roll.is_hit} == {20}


@pytest.mark.parametrize(
    "owner",
    [
        {"class_slug": "barbarian", "character_level": 7},
        {"class_slug": "fighter", "subclass_slug": "champion", "character_level": 3},
    ],
)
def test_advantage_on_initiative(owner: dict[str, Any]) -> None:
    """SRD 5.2 Feral Instinct and Remarkable Athlete."""

    def rolled(fields: dict[str, Any]) -> list[int]:
        starts = [start([pc(HERO, initiative=None, **fields)], seed=s)[1] for s in range(40)]
        return [combatant(live).initiative for live in starts]

    plain, keen = rolled({}), rolled(owner)
    assert all(b >= a for a, b in zip(plain, keen, strict=True))
    assert sum(keen) > sum(plain) + 80


def test_a_survivor_defies_death() -> None:
    """SRD 5.2 Survivor: Advantage on Death Saving Throws, and an 18 or 19 is a 20."""
    outcomes = {}
    for seed in range(120):
        dying = pc(HERO, hp_current=0, **(FIGHTER | {"character_level": 18}))
        handle, live = start([dying, pc("char:friend", initiative=30)], seed=seed)
        act(handle, "char:friend", intent_type="pass")
        [save] = events(live, DeathSaveRolled)
        assert len(save.dice) == 2
        assert save.natural == max(save.dice)
        outcomes.setdefault(save.outcome, set()).add(save.natural)
    assert outcomes["crit_success"] == {18, 19, 20}
    assert max(outcomes["success"]) == 17


# ── Advantage and what takes it away ─────────────────────────────────────────


def test_a_miss_teaches_a_fighter_of_level_13() -> None:
    """SRD 5.2 Studied Attacks: Advantage on the next attack roll against that creature."""
    told = []
    for level in (12, 13):
        fighter = FIGHTER | {"character_level": level, "weapon_masteries": ()}
        handle, live = start([pc(HERO, **fighter)], seed=4, encounter=[foe(ac=60)])
        for _ in range(3):
            act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
        if live.current_actor_id == HERO:
            act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
        mine = [roll for roll in events(live, AttackRolled) if roll.attacker_id == HERO]
        assert not any(roll.is_hit for roll in mine)
        told.append([roll.causes for roll in mine])
    assert told == [[[]] * 4, [[], *[["Studied Attacks"]] * 3]]


def test_nobody_has_advantage_against_an_elusive_rogue() -> None:
    """SRD 5.2 Elusive, "unless you have the Incapacitated condition"."""

    def modes(level: int, *statuses: str) -> set[str]:
        rogue = pc(HERO, class_slug="rogue", character_level=level, hp_current=400, hp_max=400)
        held = ActiveEffect(
            id="e", name="E", origin="cast:e:e", target_id=HERO, statuses=list(statuses)
        )
        handle, live = start([rogue], seed=1, active_effects=[held])
        if live.current_actor_id == HERO:
            act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        return {roll.advantage for roll in events(live, AttackRolled)}

    assert modes(17, "restrained") == {"advantage"}
    assert modes(18, "restrained") == {"normal"}
    assert modes(18, "paralyzed") == {"advantage"}


def _hunt(level: int) -> tuple[Any, _LiveCombat]:
    ranger = {
        "class_slug": "ranger",
        "character_level": level,
        "wisdom": 16,
        "dexterity": 16,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": ["hunters-mark"],
        "spell_slots": {1: 1},
        "weapon_masteries": (),
    }
    handle, live = start([pc(HERO, **ranger)], seed=5)
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    for _ in range(3):
        for _ in range(2):
            act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
        if live.current_actor_id == HERO:
            act(handle, HERO, intent_type="pass")
        monster_turn(handle)
    return handle, live


@pytest.mark.parametrize("level", [12, 13, 17, 20])
def test_a_ranger_s_hunter_s_mark(level: int) -> None:
    """SRD 5.2 Relentless Hunter (13): damage can't break it. Precise Hunter (17): Advantage
    against its target. Foe Slayer (20): a d10 rather than a d6."""
    _, live = _hunt(level)
    mine = [roll for roll in events(live, AttackRolled) if roll.attacker_id == HERO]
    struck = [d for d in events(live, DamageApplied) if d.target_id == HERO]
    assert struck
    assert bool(events(live, ConcentrationCheck)) is (level < 13)
    assert {roll.advantage for roll in mine} == {"advantage" if level >= 17 else "normal"}
    marked = [d for d in events(live, DamageApplied) if d.damage_type == "force"]
    sides = {die.die_size for d in marked if d.roll for die in d.roll.dice}
    assert sides == {10 if level == 20 else 6}


# ── damage ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("owner", "level"), [("rogue", 7), ("monk", 7), ("rogue", 6)])
def test_evasion(owner: str, level: int) -> None:
    """SRD 5.2 Evasion: "you instead take no damage if you succeed on the saving throw and
    only half damage if you fail", for a Dexterity save and not while Incapacitated."""

    def taken(spell: str, *statuses: str) -> set[tuple[bool, int]]:
        found = set()
        for seed in range(12):
            mage = pc(
                "char:mage",
                class_slug="wizard",
                character_level=9,
                intelligence=14,
                spells_known=[spell],
                spell_slots={level: 1 for level in range(1, 6)},
            )
            hero = pc(
                HERO,
                class_slug=owner,
                character_level=level,
                hp_current=200,
                hp_max=200,
                initiative=10,
                zone_id=cell_id(8, 0),
            )
            held = ActiveEffect(
                id="e", name="E", origin="cast:e:e", target_id=HERO, statuses=list(statuses)
            )
            handle, live = start([mage, hero], seed=seed, active_effects=[held])
            slot = get_lib_loader().get_spell(spell).level  # type: ignore[union-attr]
            act(
                handle,
                "char:mage",
                intent_type="cast_spell",
                spell_id=spell,
                slot_level=slot,
                target_id=HERO,
            )
            [save] = [e for e in events(live, SaveRolled) if e.target_id == HERO]
            hits = [e for e in events(live, DamageApplied) if e.target_id == HERO]
            whole = sum(sum(die.faces) for die in hits[0].roll.dice) if hits else 0  # type: ignore[union-attr]
            share = 0 if not hits else round(4 * hits[0].amount / whole)
            evaded = [spell == "fireball" and level >= 7 and not statuses] * len(hits)
            assert ["evasion" in hit.adjustments for hit in hits] == evaded
            found.add((save.succeeded, share))
        return found

    # Shares are in quarters of the whole roll.
    evades = level >= 7
    assert taken("fireball") == ({(True, 0), (False, 2)} if evades else {(True, 2), (False, 4)})
    assert taken("cone-of-cold") == {(True, 2), (False, 4)}
    assert taken("fireball", "incapacitated") == {(True, 2), (False, 4)}


def test_rage_helps_a_strength_attack_alone() -> None:
    """SRD 5.2 Rage Damage: "When you make an attack using Strength"."""

    def bonus(strength: int, dexterity: int) -> set[int]:
        extra = set()
        for seed in range(6):
            hero = pc(
                HERO,
                class_slug="barbarian",
                character_level=1,
                strength=strength,
                dexterity=dexterity,
                weapon_masteries=(),
            )
            handle, live = start([hero], seed=seed)
            act(handle, HERO, intent_type="use_feature", feature_id="rage")
            act(handle, HERO, intent_type="attack", weapon_id="rapier", target_id=FOE)
            for hit in events(live, DamageApplied)[:1]:
                assert hit.roll is not None
                extra.add(hit.amount - sum(sum(die.faces) for die in hit.roll.dice))
        return extra

    assert bonus(strength=16, dexterity=10) == {5}
    assert bonus(strength=10, dexterity=16) == {3}


@pytest.mark.parametrize(("monster", "moves"), [("ogre", True), ("hill-giant", False)])
def test_push_moves_nothing_bigger_than_large(monster: str, moves: bool) -> None:
    """SRD 5.2 Push: "if it is Large or smaller"."""
    fighter = FIGHTER | {"character_level": 1, "weapon_masteries": ("warhammer",)}
    enemy = {"monster_template_slug": monster, "ac": 11}
    pushed = {
        bool(events(live, CombatantMoved))
        for roll, live in _swings(range(20), "warhammer", enemy=enemy, **fighter)
        if roll.is_hit
    }
    assert pushed == {moves}


# ── healing ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("level", "least"), [(16, None), (17, 16)])
def test_supreme_healing(level: int, least: int | None) -> None:
    """SRD 5.2: "use the highest number possible for each die": Cure Wounds' 2d8."""
    amounts = set()
    for seed in range(8):
        healer = pc(
            HERO,
            class_slug="cleric",
            subclass_slug="life",
            character_level=level,
            hp_current=1,
            hp_max=200,
            spells_known=["cure-wounds"],
            spell_slots={1: 1},
        )
        handle, live = start([healer], seed=seed)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="cure-wounds",
            slot_level=1,
            target_id=HERO,
        )
        amounts.add(events(live, HealingApplied)[0].amount)
    # Disciple of Life adds 2 plus the slot's level.
    assert (amounts == {least + 3}) if least else len(amounts) > 1


@pytest.mark.parametrize(("level", "amounts"), [(16, None), (17, {27})])
def test_supreme_healing_with_channel_divinity(level: int, amounts: set[int] | None) -> None:
    """ "with a spell or Channel Divinity": Divine Spark's 3d8 and Wisdom modifier."""
    found = set()
    for seed in range(8):
        healer = pc(
            HERO,
            class_slug="cleric",
            subclass_slug="life",
            character_level=level,
            wisdom=16,
        )
        handle, live = start([healer], seed=seed, encounter=[foe(hp_current=1)])
        spark = {"feature_id": "channel-divinity-cleric", "activity_id": "UdbUwbvrWwgDuNy9"}
        act(handle, HERO, intent_type="use_feature", **spark, target_id=FOE)
        found.add(events(live, HealingApplied)[0].amount)
    assert found == amounts if amounts else len(found) > 1


def test_fiendish_vigor_rolls_no_dice() -> None:
    """SRD 5.2: "you automatically get the highest number on the die", but only for the False
    Life it lets the Warlock cast without a slot."""

    def gained(**fields: Any) -> set[int]:
        found = set()
        for seed in range(8):
            warlock = pc(
                HERO, class_slug="warlock", character_level=2, spells_known=["false-life"], **fields
            )
            handle, live = start([warlock], seed=seed)
            act(
                handle,
                HERO,
                intent_type="cast_spell",
                spell_id="false-life",
                slot_level=1,
                target_id=HERO,
            )
            found.add(events(live, TempHpApplied)[0].amount)
        return found

    assert gained(at_will_casts=("false-life",)) == {12}
    assert len(gained(pact_slots={1: 1})) > 1
