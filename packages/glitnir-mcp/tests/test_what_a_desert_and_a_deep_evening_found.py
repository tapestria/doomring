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
from tests.test_told_in_a_fight import Dice, turn_of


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
    for seed in (5, 6):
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
