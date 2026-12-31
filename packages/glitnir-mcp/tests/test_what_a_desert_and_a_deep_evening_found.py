"""What an evening in the desert and one in the deep found wrong or misleading, in fights and
between them. The heroes and the foes are those of the evenings, as far as it matters."""

from __future__ import annotations

import re
from typing import Any

import pytest

from glitnir_mcp import srd
from glitnir_mcp.items import kind_of
from tests.conftest import BROM, MIRA, Player
from tests.test_class_features import FINN, SHRIEKER, crush
from tests.test_told_in_a_fight import CLERIC, Dice, turn_of

REPELS = MIRA | {
    "class_levels": {"warlock": 2},
    "subclass": None,
    "spells": ["hex", "eldritch blast"],
    "choices": ["repelling blast"],
}


async def act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def no_act(player: Player, action: str, **rest: Any) -> str:
    return await player.denied("fight_action", action=action, **rest)


async def fight(player: Player, *monsters: str, feet: int = 30, **rest: Any) -> str:
    return await player.play(
        "start_fight", map="open-field", monsters=list(monsters), distance_ft=feet, **rest
    )


# ── what foes do ─────────────────────────────────────────────────────────────


async def test_a_mummy_beside_a_hero_strikes(player: Player, dice: Dice) -> None:
    """SRD 5.2 Mummy: "The mummy makes two Rotting Fist attacks and uses Dreadful Glare"."""
    dice(3)
    await player.begin(BROM, MIRA)
    await fight(player, "mummy", feet=5)
    await turn_of(player, "Mira")
    assert "Mira moves 30 ft" in await act(player, "move", cell="5,14")
    await act(player, "end_turn")
    text = await act(player, "end_turn")
    assert text.count("Mummy 1 attacks Brom") == 2
    assert "(Dreadful Glare)" in text


async def test_nobody_acts_on_the_turn_of_the_dead(player: Player, dice: Dice) -> None:
    """SRD 5.2 Legendary Actions: "Immediately after another creature's turn"."""
    acted = 0
    for seed in (19, 48):
        dice(seed)
        await player.begin(BROM | {"class_levels": {"fighter": 17}})
        await fight(player, "mummy lord", "commoner", "commoner", feet=60)
        await turn_of(player, "Brom")
        for commoner in ("Commoner 2", "Commoner 3"):
            assert f"{commoner} dies." in await crush(player, commoner)
        text = await act(player, "end_turn")
        acted += text.count("Mummy Lord 1 uses legendary action")
        assert not re.search(r"Commoner \d's turn", text)
    # Brom's is the only turn before the lord's own.
    assert acted == 2


# ── why a number is what it is ───────────────────────────────────────────────


async def test_evasion_and_luck_are_told(player: Player, dice: Dice) -> None:
    """SRD 5.2 Evasion and Halfling Luck."""
    pip = FINN | {"name": "Pip", "species": "halfling", "class_levels": {"rogue": 7}}
    told = ""
    for seed in range(1, 60):
        dice(seed)
        await player.begin(pip)
        await fight(player, "hell hound", feet=5)
        await turn_of(player, "Pip")
        told += await act(player, "end_turn")
        if "(Evasion" in told and "Luck rerolled a 1" in told:
            break
    assert re.search(r"Pip rolls a dex save: .*\(Fire Breath\), ", told)
    assert re.search(r"Pip takes \d+ fire damage \(Evasion", told)
    assert "Luck rerolled a 1" in told


async def test_the_second_attack_of_cleave_is_told(player: Player, dice: Dice) -> None:
    hero = BROM | {
        "equipment": ["chain mail", "greataxe"],
        "choices": [*BROM["choices"], "mastery:greataxe"],
    }
    for seed in range(1, 30):
        dice(seed)
        await player.begin(hero)
        await fight(player, SHRIEKER, SHRIEKER, feet=5)
        await turn_of(player, "Brom")
        text = await act(player, "attack", weapon="greataxe", targets=["Shrieker Fungus 1"])
        if "with Cleave" in text:
            break
    assert "Brom attacks Shrieker Fungus 2 with Cleave: rolls" in text


async def test_the_half_damage_of_a_missed_cantrip_is_told(player: Player, dice: Dice) -> None:
    for seed in range(1, 30):
        dice(seed)
        await player.begin(MIRA)
        await fight(player, "animated armor")
        await turn_of(player, "Mira")
        text = await act(player, "cast_spell", spell="fire bolt", targets=["Animated Armor 1"])
        if "misses" in text.partition("Animated Armor 1's turn")[0]:
            break
    assert re.search(r"Animated Armor 1 takes \d+ fire damage from Potent Cantrip", text)


# ── potions ──────────────────────────────────────────────────────────────────

POTIONS = [
    slug
    for slug in srd.library().list_slugs("items")
    if kind_of(item := srd.lookup("items", slug)) == "potion"
    and re.search(r"[Ww]hen you drink|swallow", item.description)
]


def test_the_potions_are_all_here() -> None:
    assert len(POTIONS) > 25


@pytest.mark.parametrize("potion", POTIONS)
async def test_drinking_takes_the_bonus_action(player: Player, dice: Dice, potion: str) -> None:
    """SRD 5.2: "Drinking a potion or administering it to another creature requires a Bonus
    Action"."""
    dice(1)
    await player.begin(BROM | {"equipment": ["chain mail", potion]})
    await fight(player, SHRIEKER, feet=60)
    await turn_of(player, "Brom")
    asked = {"item": potion, "bonus_action": True}
    if potion == "potion-of-resistance":
        asked["damage_type"] = "fire"
    result = await player.client.call_tool(
        "fight_action", {"campaign": player.code, "action": "use_item", **asked}
    )
    text = result.content[0].text
    assert "takes the action" not in text
    if not result.is_error:
        assert "Round 1, Brom's turn: has action, 30 ft of movement" in text


async def test_a_potion_of_giant_strength_says_whose(player: Player) -> None:
    await player.begin(BROM | {"equipment": ["chain mail", "potion of giant strength"]})
    await fight(player, SHRIEKER)
    await turn_of(player, "Brom")
    refused = await no_act(player, "use_item", item="potion of giant strength")
    assert "comes in six kinds" in refused and "Nothing was spent" in refused


async def test_a_potion_of_resistance_outside_a_fight_asks_against_what(player: Player) -> None:
    """SRD 5.2 Potion of Resistance: "The GM chooses the type or determines it randomly"."""
    await player.begin(BROM | {"equipment": ["chain mail", *["potion of resistance"] * 2]})
    drink = {"character": "Brom", "item": "potion of resistance"}
    for option in ({}, {"option": "cheese"}):
        refused = await player.denied("cast_or_use", **drink, **option)
        assert "Say against which damage, as `option`: acid, cold, fire," in refused
        assert "Nothing was spent" in refused
    text = await player.play("cast_or_use", **drink, option="fire")
    assert "against fire damage: 1 left." in text
    assert "1d10: 1 acid, 2 cold, 3 fire," in text and "10 thunder." in text
    assert "a fight starts without it" in text and "the item has to be used there" in text
    await fight(player, SHRIEKER)
    await turn_of(player, "Brom")
    text = await act(player, "use_item", item="potion of resistance", option="fire")
    assert "Fire Resistance takes effect on Brom" in text


async def test_a_ring_of_resistance_has_its_table(player: Player) -> None:
    text = await player.call("get_srd_entry", name="ring of resistance")
    assert "1d10: 1 acid (pearl), 2 cold (tourmaline)" in text


# ── what is thrown in place of an attack ─────────────────────────────────────

TOR = BROM | {
    "name": "Tor",
    "class_levels": {"fighter": 5},
    "equipment": ["longsword", "net", *["alchemist's fire"] * 2],
}


async def test_a_net_takes_the_place_of_one_attack(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(TOR)
    await fight(player, "ogre", feet=5)
    await turn_of(player, "Tor")
    text = await no_act(player, "attack", weapon="net", targets=["Ogre 1"])
    assert "Net is no weapon: use_item uses it" in text and "place of one attack" in text
    text = await act(player, "attack", weapon="longsword", targets=["Ogre 1"])
    text = await act(player, "use_item", item="net", targets=["Ogre 1"])
    assert "Ogre 1 rolls a dex save" in text


async def test_a_flask_leaves_the_other_attack(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(TOR)
    await fight(player, "ogre", feet=5)
    await turn_of(player, "Tor")
    flask = {"item": "alchemist's fire", "targets": ["Ogre 1"]}
    assert "with 1 more attack in the Attack action" in await act(player, "use_item", **flask)
    text = await no_act(player, "use_item", **flask)
    assert "One attack of the Attack action can be replaced so" in text
    text = await act(player, "attack", weapon="longsword", targets=["Ogre 1"])
    assert "Tor attacks Ogre 1" in text


async def _set_on_fire(player: Player, dice: Dice, whom: str) -> str:
    for seed in range(1, 20):
        dice(seed)
        await player.begin(TOR, MIRA)
        await fight(player, "ogre", feet=20)
        await turn_of(player, "Tor")
        text = await act(player, "use_item", item="alchemist's fire", targets=[whom])
        if f"Burning takes effect on {whom}." in text:
            return text
    raise AssertionError("nobody caught fire")


async def test_an_ogre_on_fire_burns_as_its_turn_starts(player: Player, dice: Dice) -> None:
    """SRD 5.2 Burning: "takes 1d4 Fire damage at the start of each of its turns"."""
    text = await _set_on_fire(player, dice, "Ogre 1")
    assert "The rules engine doesn't work out" not in text
    assert re.search(r"- Ogre 1: [^\n]*, burning", text)
    for _ in range(4):
        if "Ogre 1's turn begins." in text:
            break
        text = await act(player, "end_turn")
    assert re.search(r"Ogre 1's turn begins\.\nOgre 1 takes [1-4] fire damage from burning", text)


async def test_a_hero_on_fire_is_told_how_to_put_it_out(player: Player, dice: Dice) -> None:
    await _set_on_fire(player, dice, "Mira")
    text = await turn_of(player, "Mira")
    assert "Burning, 1d4 Fire damage as each turn starts: escape_grapple takes the action" in text
    text = await act(player, "escape_grapple")
    assert "Mira drops to the ground and rolls to put out the flames." in text
    assert "Mira is now prone" in text
    assert "burning" not in await player.play("get_campaign")


# ── what the start of a fight says ───────────────────────────────────────────


async def test_a_trait_that_gives_advantage_is_no_ruling(player: Player) -> None:
    await player.begin(BROM)
    text = await fight(player, "hobgoblin captain")
    assert "Aura of Authority" in text
    assert "It can't give Advantage, Disadvantage or a bonus" in text


async def test_repelling_blast_pushes_unless_the_player_holds_it_back(
    player: Player, dice: Dice
) -> None:
    """SRD 5.2: "you can push the creature up to 10 feet straight away from you"."""
    pushed = {}
    for held in (False, True):
        for seed in range(1, 40):
            dice(seed)
            await player.begin(REPELS)
            text = await fight(player, SHRIEKER, feet=20)
            assert "`spare` names whom the player doesn't want to push" in text
            await turn_of(player, "Mira")
            blast = {"spell": "eldritch blast", "targets": ["Shrieker Fungus 1"]}
            text = await act(
                player, "cast_spell", **blast, **({"spare": blast["targets"]} if held else {})
            )
            if "hits" in text:
                break
        pushed[held] = "Shrieker Fungus 1 is pushed 10 ft" in text
    assert pushed == {False: True, True: False}


async def test_repelling_blast_pushes_along_the_way_of_the_beam(player: Player, dice: Dice) -> None:
    """Mira is fifteen columns from the shrieker and one row below: it goes back along its row."""
    for seed in range(1, 40):
        dice(seed)
        await player.begin(REPELS)
        await player.play("start_fight", monsters=[SHRIEKER], map="gorge-bridge", distance_ft=30)
        text = await turn_of(player, "Mira")
        mira, foe = (
            tuple(map(int, re.search(rf"- {who}[^\n]*? at (\d+),(\d+)", text).groups()))
            for who in ("Mira", "Shrieker Fungus 1")
        )
        text = await act(player, "cast_spell", spell="eldritch blast", targets=[SHRIEKER])
        if "hits" in text:
            break
    x, y = foe
    assert (x - mira[0], y - mira[1]) == (15, -1)
    assert f"Shrieker Fungus 1 is pushed 10 ft ({x},{y} -> {x + 2},{y})" in text


@pytest.mark.parametrize(("foe", "wall"), [("giant crocodile", False), (SHRIEKER, True)])
async def test_a_reply_says_why_repelling_blast_pushed_nobody(
    player: Player, dice: Dice, foe: str, wall: bool
) -> None:
    for seed in range(1, 40):
        dice(seed)
        await player.begin(REPELS)
        start = {"map": "arena"} if wall else {"map": "open-field", "distance_ft": 60}
        await player.play("start_fight", monsters=[foe], **start)
        told = []
        # The Shrieker stands still, and a few blasts bring it to the wall.
        for _ in range(8 if wall else 1):
            await turn_of(player, "Mira")
            told.append(await act(player, "cast_spell", spell="eldritch blast", targets=[foe]))
            if "isn't pushed" in told[-1] or "The fight is over" in told[-1]:
                break
        if "isn't pushed" in told[-1]:
            break
        if "The fight is over" not in told[-1]:
            await player.play("end_fight")
    assert "is pushed" not in told[-1]
    assert "isn't pushed: it is larger than Large, or the way straight behind it" in told[-1]


async def test_repelling_blast_is_nothing_to_use_by_itself(player: Player, dice: Dice) -> None:
    dice(1)  # The ogre can fell her before her first turn.
    await player.begin(REPELS)
    await fight(player, "ogre", feet=60)
    await turn_of(player, "Mira")
    refused = await no_act(player, "use_feature", feature="repelling blast")
    assert "It counts by itself with Eldritch Blast" in refused


# ── an Opportunity Attack that nobody wanted ─────────────────────────────────


async def test_the_invisible_are_told_how_to_hold_their_opportunity_attack_back(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin(TOR | {"equipment": [*TOR["equipment"], "potion of invisibility"]}, MIRA)
    await fight(player, "ogre", feet=5)
    await turn_of(player, "Mira")
    await act(player, "move", cell="5,14")
    await turn_of(player, "Tor")
    text = await act(player, "use_item", item="potion of invisibility")
    assert "Tor stays Invisible until they make an attack roll, deal damage or cast a" in text
    assert "action no_reaction and character Tor" in text
    for _ in range(6):
        if "Tor's Opportunity Attack ended their Invisible condition" in text:
            assert text.count("action no_reaction and character Tor") == 1
            return
        assert "ended their Invisible" not in text
        text = await act(player, "end_turn")
    pytest.fail("The ogre never walked away")


# ── refusals that show the way on ────────────────────────────────────────────


async def test_too_many_charges_or_points_are_told_what_there_is(player: Player) -> None:
    wand = MIRA | {"equipment": ["quarterstaff", "wand of magic missiles"]}
    paladin = BROM | {"class_levels": {"paladin": 2}, "name": "Pal", "subclass": None}
    await player.begin(wand, paladin)
    await fight(player, SHRIEKER)
    await turn_of(player, "Mira")
    zap = {"item": "wand of magic missiles", "targets": ["Shrieker Fungus"]}
    refused = await no_act(player, "use_item", amount=5, **zap)
    assert "One use takes up to 3 charges, and 7 are left: `amount` 1 to 3." in refused
    await turn_of(player, "Pal")
    heal = {"feature": "lay on hands", "option": "Lay on Hands", "targets": ["Pal"]}
    refused = await no_act(player, "use_feature", amount=15, **heal)
    assert "Pal has 10 left of Lay on Hands: `amount` 10." in refused


async def test_a_move_too_far_is_told_what_the_way_takes(player: Player) -> None:
    await player.begin(BROM | {"equipment": ["longsword"]})
    await player.play("start_fight", map="river-crossing", monsters=[SHRIEKER], distance_ft=60)
    assert "Brom (A): 44/44 HP, at 4,4" in await turn_of(player, "Brom")
    await act(player, "move", cell="8,4")
    refused = await no_act(player, "move", cell="10,4")
    assert "10,4 is 10 ft away" in refused
    assert "The way there takes 15 ft, as difficult ground on it counts double." in refused


async def test_fast_hands_says_what_it_plays_and_names_the_skill(player: Player) -> None:
    await player.begin(FINN)
    await fight(player, SHRIEKER)
    await turn_of(player, "Finn")
    refused = await no_act(player, "use_feature", feature="fast hands")
    assert "a fight plays Sleight of Hand, with that as `option`" in refused
    text = await act(player, "use_feature", feature="fast hands", option="Sleight of Hand")
    assert "Finn makes a dex (sleight of hand) check" in text


async def test_a_wrong_dragonborn_ancestry_is_told_the_right_ones(player: Player) -> None:
    await player.begin(BROM)
    drak = BROM | {"name": "Drak", "species": "dragonborn", "choices": ["dr:blue"]}
    refused = await player.denied("add_character", **drak)
    assert "dr:acid, dr:cold, dr:fire, dr:lightning, dr:poison" in refused


async def test_an_item_is_found_in_the_plural(player: Player) -> None:
    await player.begin(BROM)
    many = {"potions of healing": 2, "healing potions": 1, "torches": 3}
    text = await player.play("change_inventory", character="Brom", gain=many)
    assert "potion-of-healing x5" in text and "torch x3" in text


async def test_who_cannot_fight_is_told_why_and_what_helps(player: Player) -> None:
    await player.begin(BROM, MIRA)
    alone = {"monsters": ["ogre"], "characters": ["Mira"], "map": "open-field"}
    await player.play("change_hp", character="Mira", kind="damage", amount="32")
    refused = await player.denied("start_fight", **alone)
    assert "Unconscious at 0 HP: heal them with change_hp" in refused
    await player.play("change_hp", character="Mira", kind="damage", amount="500")
    refused = await player.denied("start_fight", **alone)
    assert "Can't fight: Mira. Dead." in refused and "kind revive" in refused


# ── between fights ───────────────────────────────────────────────────────────


async def test_temporary_hit_points_from_before_a_fight_are_said_to_be_missing(
    player: Player,
) -> None:
    await player.begin(MIRA | {"spells": ["false life"], "spellbook": ["false life"]})
    text = await player.play("cast_or_use", character="Mira", spell="false life")
    assert "a fight starts without them" in text


async def test_a_long_rest_that_ends_aid_tells_one_hit_point_total(player: Player) -> None:
    await player.begin(CLERIC | {"class_levels": {"cleric": 3}, "spells": ["aid"]})
    name = CLERIC["name"]
    await player.play("cast_or_use", character=name, spell=f"aid on {name}")
    await player.play("change_hp", character=name, kind="damage", amount="9")
    text = await player.play("take_rest", kind="long")
    totals = re.findall(r"\d+/\d+ HP", text)
    assert "Aid on" in text and len(totals) == 2 and len(set(totals)) == 1


async def test_a_curse_moves_on_from_the_fallen_without_a_slot(player: Player) -> None:
    """SRD 5.2 Hex: "you can take a Bonus Action on a later turn to curse a new creature"."""
    warlock = {"class_levels": {"warlock": 5}, "subclass": None, "choices": []}
    await player.begin(MIRA | warlock | {"spells": ["hex", "eldritch blast"]})
    await fight(player, *[SHRIEKER] * 4)
    await turn_of(player, "Mira")

    async def curse(number: int) -> str:
        on = [f"Shrieker Fungus {number}"]
        return await act(player, "cast_spell", spell="hex", option="Strength", targets=on)

    assert "Mira casts Hex with a level 3 slot." in await curse(1)
    await crush(player, "Shrieker Fungus 1")
    await act(player, "end_turn")
    await turn_of(player, "Mira")
    text = await curse(2)
    assert "No slot was spent: Hex moved on from a creature at 0 HP." in text
    assert "with a level" not in text and "no second spell slot" not in text
    assert "concentrating on Hex" in text and "loses concentration" not in text
    # The one it is on stands: a new cast takes a slot.
    await act(player, "end_turn")
    await turn_of(player, "Mira")
    assert "Mira casts Hex with a level 3 slot." in await curse(3)


async def test_a_frightened_monster_comes_no_nearer(player: Player, dice: Dice) -> None:
    """An Ogre 30 feet from Mira has a Greatclub and Javelins, and walks up to her unafraid."""
    await player.begin(MIRA | {"class_levels": {"wizard": 5}, "spells": ["fear"]})
    for feared in (False, True):
        dice(1)
        await player.play(
            "start_fight", map="open-field", monsters=["ogre"], distance_ft=30, surprised="foes"
        )
        assert "30 ft away" in await turn_of(player, "Mira")
        if feared:
            # The end of the turn too: nothing is left to do in it.
            text = await act(player, "cast_spell", spell="fear", targets=["Ogre 1"])
            assert "Ogre 1 is now frightened." in text
        else:
            text = await act(player, "end_turn")
        assert "Ogre 1 attacks Mira" in text
        assert ("Ogre 1 moves" in text) is not feared
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
