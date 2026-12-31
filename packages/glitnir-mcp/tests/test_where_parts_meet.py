"""Where two parts of the server meet: characters made by questions, corrected or put in another's
place, NPCs, drawn maps, and how fights are played and told."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dnd5e_engine import GridScene
from mcp import Client

from glitnir_mcp.kept import SHELF
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, restamp
from tests.map_service import CODE, MapService
from tests.test_accounts import Glitnir
from tests.test_deflected_attacks import DEFLECTS, MONK, THROWS
from tests.test_guided_creation import ready, row
from tests.test_map_server import beside, maps, server, service, the_key  # noqa: F401
from tests.test_maps import cell_of
from tests.test_npcs_who_cast import HILD, hild, left, with_a_priest
from tests.test_spells_that_last import still_on
from tests.test_told_in_a_fight import CLERIC, cast, caster, turn_of

Dice = Callable[[int], None]


def _without(character: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in character.items() if key not in keys}


# ── heroes corrected or replaced, on a drawn map ─────────────────────────────


async def test_whoever_took_a_heros_place_holds_the_door_of_a_drawn_map(
    server: Glitnir,  # noqa: F811
    maps: MapService,  # noqa: F811
) -> None:
    # The two rooms meet between 5,4 and 6,4 alone.
    maps.file["fight_map"]["starts"] = {"party": [[5, 4], [4, 4]], "foes": [[8, 4]]}
    with beside(server, maps):
        async with server.player("user_door") as player:
            await player.begin(BROM, MIRA)
            await player.play("change_hp", character="Mira", kind="damage", amount="5")
            hurt = await player.hp("Mira")
            await player.play("add_character", replaces="Mira", equipment=["dagger"])
            await player.play("add_character", **BROM | {"name": "Cy"}, replaces="Brom")
            text = await player.play("start_fight", monsters=["brown bear"], map=CODE)
            # Cy has the first place, which was Brom's, and the wound outlived the correction.
            assert (cell_of(text, "Cy"), cell_of(text, "Mira")) == ((5, 4), (4, 4))
            assert re.search(rf"- Mira \(\w\): {hurt}/", text), text
            assert "Brom" not in text
            # Mira is weaker, and out of the bear's reach. It fights the one in the door.
            for _ in range(3):
                if "Brown Bear 1 attacks" in text:
                    break
                text = await player.play("fight_action", action="end_turn")
            assert "Brown Bear 1 attacks Cy" in text
            assert "attacks Mira" not in text
            assert cell_of(text, "Brown Bear 1") == (6, 4)


# ── an NPC who joins, and then fights ────────────────────────────────────────


async def test_an_npc_who_joined_by_questions_fights_as_a_hero(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("save_npc", name="Vero Stone", stat_block="guard")
    await player.play("change_inventory", character="Vero", gain={"spear": 1})
    await player.play("change_hp", character="Vero", kind="damage", amount="3")
    asked = await player.play("add_character", replaces="Vero Stone", class_levels={"fighter": 5})
    assert "chooses the background" in asked and "`replaces`: 'Vero Stone'" in asked
    await player.play(
        "start_fight", monsters=["ogre"], allies=["Vero"], distance_ft=60, map="open-field"
    )
    await player.play("end_fight")  # Nothing is saved by a question: he still was an NPC.

    answers = _without(BROM, "name", "equipment")
    joined = await player.play("add_character", replaces="Vero Stone", **answers)
    assert joined.startswith("Vero Stone joins the party and is no longer an NPC.")
    assert "Vero Stone keeps their wounds: 3 Hit Points lost." in joined
    left = await player.hp("Vero Stone")

    refused = await player.denied(
        "start_fight", monsters=["ogre"], allies=["Vero"], map="open-field"
    )
    assert "Vero Stone is one of the players' characters" in refused
    # A foe that hurts nobody, so that the wounds are those of before.
    text = await player.play(
        "start_fight",
        monsters=["shrieker fungus"],
        characters=["Vero"],
        distance_ft=5,
        map="open-field",
    )
    assert re.search(rf"- Vero Stone.*: {left}/\d+ HP", text), text
    assert "ally" not in text and "played by the server" not in text
    await turn_of(player, "Vero Stone")
    text = await player.play(
        "fight_action", action="attack", character="Vero", weapon="spear", targets=["fungus"]
    )
    assert "Vero Stone attacks Shrieker Fungus 1" in text


# ── names in `replaces` ──────────────────────────────────────────────────────


async def test_a_first_name_in_replaces_that_fits_two_changes_nobody(player: Player) -> None:
    await player.begin(BROM | {"name": "Brenna Ironvow"})
    await player.play("save_npc", name="Brenna Vale", stat_block="guard")
    before = await player.play("get_campaign")
    for change in ({"gold": 3}, {"new_name": "Bryn"}, {"drop": ["defense"]}, MIRA):
        reason = await player.denied("add_character", **change, replaces="Brenna")
        assert "More than one creature is called 'Brenna': Brenna Ironvow, Brenna Vale" in reason
    assert await player.play("get_campaign") == before
    # The whole name means one of them, and so does a part that fits one alone.
    await player.play("add_character", replaces="Ironvow", gold=3)
    assert row(await player.play("get_campaign"), "Money") == "3 GP"


@pytest.mark.parametrize("name", ["Brenna", "Brenna O\u2019Dell", "brenna o'dell"])
async def test_a_part_or_another_spelling_of_the_name_is_no_other_person(
    player: Player, name: str
) -> None:
    await player.begin(BROM | {"name": "Brenna O'Dell"}, MIRA)
    before = await player.play("get_campaign")
    reply = await player.play("add_character", replaces="Brenna", name=name, gold=7)
    assert "takes the place of" not in reply and "Nothing is saved" not in reply
    after = await player.play("get_campaign")
    assert row(after, "Choices") == row(before, "Choices") != ""
    assert row(after, "Money") == "7 GP"
    assert after.casefold().replace("\u2019", "'").count("brenna o'dell: ") == 1


# ── a guided caster in a fight that tells its reasons ────────────────────────


async def test_a_caster_made_by_suggestions_is_told_what_helps_a_spell(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await player.begin(BROM)
    made = _without(MIRA, "equipment", "spells", "choices", "subclass")
    reply = await player.play(
        "add_character", **made, choices=["background:intelligence+2,constitution+1"]
    )
    assert "Saved, and can play now." in reply
    for _ in range(3):
        if (rest := ready(reply)) is None:
            break
        reply = await player.play("add_character", **rest)
    sheet = (await player.play("get_campaign")).partition("Mira: ")[2]
    assert "ray-of-frost" in row(sheet, "Spells")

    await player.play("start_fight", monsters=["ogre"], distance_ft=5, map="open-field")
    await turn_of(player, "Brom")
    await player.play("fight_action", action="help", targets=["ogre"])
    await turn_of(player, "Mira")
    text = await cast(player, "ray of frost", "ogre")
    # The Ogre stands beside Mira too, which is bad for a ranged attack.
    both = r"\(Advantage and Disadvantage cancel out: ranged attack next to an enemy, Help\)\."
    assert re.search(rf"Mira attacks Ogre 1: rolls \d+, \w+ {both}", text), text
    # "until the start of your next turn": the slower Speed holds through the Ogre's turn.
    ends = "Reduced Movement on Ogre 1 ends"
    for _ in range(3):
        if ends in text:
            break
        text += await player.play("fight_action", action="end_turn")
    order = ["Reduced Movement takes effect on Ogre 1", "Ogre 1's turn begins", ends]
    assert sorted(order, key=text.index) == order
    assert text[: text.index(ends)].rstrip().endswith("Mira's turn begins.")


# ── an ally who spares the heroes ────────────────────────────────────────────


@pytest.mark.parametrize("among_them", [True, False])
async def test_an_npc_ally_spares_a_hero_with_an_area(
    database: Path, dice: Dice, among_them: bool
) -> None:
    dice(5)
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        # In the party by a correction, which is no reason to be spared less.
        await player.begin(MIRA | {"name": "Brom"})
        await player.play("add_character", **_without(BROM, "name"), replaces="Brom")
        await player.play("save_npc", name="Ilsa Thorn", stat_block="mage")
        await player.play("start_fight", monsters=["ogre"] * 3, allies=["Ilsa"], map="open-field")
        saved = store.load(player.code)
        fight = saved.campaign.fight
        assert fight is not None
        fight.scene = GridScene(width=40, height=11)
        fight.party[0].zone_id = "21,5" if among_them else "0,0"
        fight.party[0].initiative = 20
        *foes, ilsa = fight.foes
        ilsa.zone_id, ilsa.initiative = "0,5", 10
        for foe, cell in zip(foes, ("20,4", "20,5", "20,6"), strict=True):
            foe.zone_id, foe.initiative = cell, 1
        await restamp(fight)
        store.save(saved)

        text = await player.play("fight_action", action="dodge")
        assert re.search(r"Ilsa Thorn (casts|attacks)", text), text
        assert ("Fireball" in text) is not among_them
        assert "Brom rolls a dex save" not in text


# ── class features, spells and allies in one fight ───────────────────────────


@pytest.mark.parametrize("spared", [False, True])
async def test_spirit_guardians_brought_to_a_turned_creature(
    player: Player, dice: Dice, spared: bool
) -> None:
    """Their damage ends the turning, unless the cast spared the creature."""
    dice(2)
    await player.begin(CLERIC | {"spells": ["spirit guardians"]})
    await player.play("start_fight", monsters=["ogre zombie"], distance_ft=15, map="open-field")
    await turn_of(player, "Odo")
    text = await player.play("fight_action", action="use_feature", feature="turn undead")
    assert "Turned for a minute: Ogre Zombie 1." in text
    await turn_of(player, "Odo")
    await cast(player, "spirit guardians", **({"spare": ["Ogre Zombie 1"]} if spared else {}))
    text = ""
    for _ in range(4):
        await turn_of(player, "Odo")
        text += await player.play("fight_action", action="move", targets=["ogre zombie"])
        if ", 5 ft away" in text:
            break
        await player.play("fight_action", action="end_turn")
    assert ", 5 ft away" in text
    assert ("Ogre Zombie 1 rolls a wis save" in text) != spared
    assert ("Turned on Ogre Zombie 1 ends (damage)." in text) != spared
    standing = text.rpartition("On the map")[2]
    assert ("turned (runs, until damaged)" in standing) == spared
    assert f"In it now: {'nobody it affects' if spared else 'Ogre Zombie 1'}." in standing


async def test_an_ally_heals_while_a_monk_deflects(player: Player, dice: Dice) -> None:
    """The questions stop the bear's turn, and the priest's turn comes with the last answer."""
    dice(335)
    await player.begin(MONK, BROM)
    await player.play("save_npc", name="Sister Ana", stat_block="priest")
    await player.play(
        "start_fight",
        monsters=["brown bear"],
        allies=["Sister Ana"],
        distance_ft=5,
        map="open-field",
    )
    await turn_of(player, "Wren")
    await player.play(
        "make_ruling",
        target="Brom",
        kind="damage",
        dice=f"1d4+{await player.hp('Brom')}",
        damage_type="force",
        reason="A chandelier falls on him.",
    )
    text = await player.play("fight_action", action="end_turn")
    assert DEFLECTS in text and "Sister Ana" not in text
    text = await player.play("fight_action", action="react")
    assert THROWS in text
    SHELF.clear()  # The rest is played from the start of the fight.
    text = await player.play("fight_action", action="react")
    thrown = text.index("Brown Bear 1 rolls a dex save")
    assert thrown < text.index("Sister Ana casts Healing Word") < text.index("Brom heals")
    assert "Sister Ana attacks Brown Bear 1" in text  # It took a Bonus Action alone.
    assert "Brown Bear 1 rolls a wis save: 16 vs DC 13 (Spirit Guardians)" in text
    assert "Round 2, Wren's turn" in text
    assert await player.hp("Brom") > 0
    assert "monks-focus 4/5" in await player.play("get_campaign")


# ── spells from before the fight, on ground that a spell has changed ─────────


KEEPER = caster(
    *("stoneskin", "aid", "death ward", "longstrider"),
    *("web", "spike growth", "sleet storm", "shield"),
    class_levels={"wizard": 9},
)


async def test_laying_a_ground_lets_go_of_a_spell_from_before(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, KEEPER)
    await player.play("cast_or_use", character="Mira", spell="Stoneskin on Brom")
    await player.play("cast_or_use", character="Mira", spell="Aid on Brom and Mira")
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    assert "concentrating on Stoneskin" in await turn_of(player, "Mira")
    text = await cast(player, "web", "Ogre 1")
    assert text.count("Mira loses concentration on Stoneskin.") == 1
    assert "concentrating on Web" in text and "- Web of Mira: the 20-ft cube" in text
    # The webs are gone with the fight, and Aid isn't.
    assert "Web" not in (await player.play("end_fight")).partition("Spells still on")[2]
    assert await still_on(player) == ["Aid on Brom", "Aid on Mira"]


async def test_sleet_breaks_what_is_held_for_somebody_who_stayed_away(
    player: Player, dice: Dice
) -> None:
    """Odo holds Stoneskin on Brom, who isn't in the fight, and Mira's sleet falls on Odo."""
    kept = {True: 0, False: 0}
    for seed in range(1, 9):
        dice(seed)
        await player.begin(BROM, KEEPER, KEEPER | {"name": "Odo"})
        await player.play("cast_or_use", character="Odo", spell="Stoneskin on Brom")
        await player.play(
            "start_fight",
            monsters=["shrieker fungus"],
            characters=["Mira", "Odo"],
            distance_ft=60,
            map="open-field",
        )
        column, row = cell_of(await turn_of(player, "Mira"), "Odo")
        cell = f"{column},{row}"
        text = await player.play(
            "fight_action", action="cast_spell", spell="sleet storm", cell=cell
        )
        if "Odo rolls a dex save" not in text:
            text = await player.play("fight_action", action="end_turn")
        if "Odo rolls a dex save" not in text:
            continue  # Mira's own sleet broke her Concentration first.
        fell = "Odo is now prone." in text
        assert ("Odo loses concentration on Stoneskin." in text) == fell
        assert await still_on(player) == ([] if fell else ["Stoneskin on Brom"])
        await player.play("end_fight")
        assert await still_on(player) == ([] if fell else ["Stoneskin on Brom"])
        kept[not fell] += 1
    assert all(kept.values()), kept


async def test_death_ward_and_longstrider_on_spikes(player: Player, dice: Dice) -> None:
    """The first cell of the spikes would drop Mira, and the ward holds her up. The next one drops
    her, unless that damage broke her Concentration and with it the spikes."""
    ends = {True: 0, False: 0}
    for seed in range(1, 9):
        dice(seed)
        await player.begin(KEEPER)
        for spell in ("death ward", "longstrider"):
            await player.play("cast_or_use", character="Mira", spell=spell)
        lost = str(await player.hp("Mira") - 2)
        await player.play("change_hp", character="Mira", kind="damage", amount=lost)
        await player.play(
            "start_fight", monsters=["shrieker fungus"], distance_ft=60, map="open-field"
        )
        column, row = cell_of(await turn_of(player, "Mira"), "Mira")
        await player.play(
            "fight_action", action="cast_spell", spell="spike growth", cell=f"{column + 5},{row}"
        )
        # The spikes begin beside her, so 40 ft of movement are four cells of them.
        refused = await player.denied("fight_action", action="move", cell=f"{column + 5},{row}")
        assert "40 ft of movement" in refused
        text = await player.play("fight_action", action="move", cell=f"{column + 4},{row}")
        before, ended, after = text.partition("Death Ward keeps Mira at 1 Hit Point")
        assert ended and "falls unconscious" not in before
        fell = "Mira falls unconscious" in after
        assert "loses concentration on Spike Growth" in after
        assert ("Mira: 1/56 HP" in re.sub(r" \(\w\)", "", after)) != fell
        assert "- Spike Growth of Mira" not in text
        gone = "Mira dies." in after
        assert await still_on(player) == ([] if gone else ["Longstrider on Mira"])
        ends[fell] += 1
    assert all(ends.values()), ends


# ── an NPC who heals between fights and in them ──────────────────────────────


@pytest.mark.parametrize("spent", [2, 3])
async def test_a_wounded_priest_heals_with_what_the_day_has_left(
    player: Player, dice: Dice, spent: int
) -> None:
    await with_a_priest(player, "priest", KEEPER)
    await player.play("cast_or_use", character="Mira", spell=f"Aid on {HILD}")
    for _ in range(spent):
        await hild(player, "healing word")
    text = await player.play("change_hp", character=HILD, kind="damage", amount="40")
    assert "Now 3/43 HP." in text
    dice(4)
    text = await player.play(
        "start_fight",
        monsters=["shrieker fungus"],
        allies=[HILD],
        distance_ft=60,
        map="open-field",
    )
    for _ in range(3):
        if "Mother Hild's turn begins" in text:
            break
        text = await player.play("fight_action", action="end_turn")
    healed = "Mother Hild casts Healing Word" in text
    assert healed == (spent == 2)
    assert "healing-word and lesser-restoration 0/3" in await left(player)
    await player.play("end_fight")
    shown = await player.play("get_campaign", npc=HILD)
    now = re.search(r"(\d+)/43 HP", shown)
    assert now and (int(now[1]) > 3) == healed
    assert "Spells still on: Aid" in shown


# ── held back, with all of it, from the record ───────────────────────────────


async def test_a_fight_with_all_of_it_goes_on_from_its_record(player: Player, dice: Dice) -> None:
    dice(4)
    await with_a_priest(player, "priest", BROM, KEEPER)
    for spell in ("Aid on Brom, Mira and Mother Hild", "Stoneskin on Brom", "Longstrider on Mira"):
        await player.play("cast_or_use", character="Mira", spell=spell)
    await hild(player, "bless")
    await player.play(
        "start_fight", monsters=["ogre"] * 2, allies=[HILD], distance_ft=30, map="open-field"
    )
    for action in ("no_reaction", "react", "no_reaction"):
        await player.play("fight_action", action=action, character="Mira")
    await turn_of(player, "Mira")
    await cast(player, "web", "Ogre 1")
    for _ in range(4):
        shown = await player.play("get_campaign")
        SHELF.clear()
        assert await player.play("get_campaign") == shown
        assert re.search(r"- Mira: .*no Opportunity Attacks", shown), shown
        asked = "THE FIGHT WAITS FOR A PLAYER" in shown
        await player.play("fight_action", action="no_reaction" if asked else "end_turn")
