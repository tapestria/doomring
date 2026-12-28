"""The pictures of the creatures: who gets which, read from fights played through the tools."""

from __future__ import annotations

import json
import random
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import fights, homebrew, likeness, srd, tokens
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.store import Store
from glitnir_mcp.watching import Creature, shown
from tests.conftest import BROM, MIRA, Player

FROST_WOLF: dict[str, Any] = {
    "name": "Frost Wolf",
    "description": "A white wolf from the high passes.",
    "based_on": "wolf",
}
WREN = MIRA | {
    "name": "Wren",
    "class_levels": {"druid": 5},
    "subclass": "circle-of-the-land",
    "spells": ["guidance", "shillelagh"],
    "choices": ["background:wisdom+2,constitution+1"],
    "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 10, "wis": 15, "cha": 12},
}
_MONSTERS = sorted(slug for kind, slug, _ in srd.index() if kind == "monsters")


def stored(player: Player, database: Path) -> Campaign:
    return Campaign.model_validate(json.loads(Store(database).export(player.code))["campaign"])


async def seen(player: Player, database: Path) -> dict[str, Creature]:
    """What the page of the running fight tells of each creature, by name."""
    campaign = stored(player, database)
    homebrew.use(campaign, homebrew.Library())
    async with fights.as_it_stands(campaign, keeps=False) as battle:
        assert battle is not None
        return {creature.name: creature for creature in shown(campaign, battle).creatures}


def of(slug: str) -> str | None:
    return likeness.of_monster(slug)


def layers(token: str | None) -> list[str]:
    assert token
    return [tokens.layer_tile(layer) for layer in json.loads(token)["layers"]]


# ── the table ────────────────────────────────────────────────────────────────


def test_every_monster_of_the_rules_has_a_picture() -> None:
    assert sorted(tokens.table()["monsters"]) == _MONSTERS
    assert [slug for slug in _MONSTERS if not of(slug)] == []


@pytest.mark.parametrize("part", range(8))
def test_every_recipe_draws(part: int) -> None:
    for slug in _MONSTERS[part::8]:
        token = of(slug)
        assert token, slug
        assert tokens.has_tiles(json.loads(token)), slug
        picture = tokens.picture(token)
        rows = tokens.read_png(picture)
        assert (len(rows[0]), len(rows)) == (tokens.PICTURE, tokens.PICTURE), slug
        assert any(pixel[3] for row in rows for pixel in row), slug
        assert len(picture) < 32 * 1024, slug


def test_a_creature_can_lie_and_be_gray_and_have_an_edge_of_its_side() -> None:
    wolf = of("wolf")
    assert wolf
    red = (196, 42, 34)
    standing, edged = tokens.picture(wolf), tokens.picture(wolf, red)
    colors = {pixel for row in tokens.read_png(edged) for pixel in row}
    assert (*red, 255) in colors
    assert (*red, 255) not in {pixel for row in tokens.read_png(standing) for pixel in row}
    dead = tokens.read_png(tokens.picture(wolf, lying=True, dead=True))
    assert all(r == g == b for row in dead for r, g, b, _ in row)
    assert dead != tokens.read_png(standing)


def test_everyone_who_can_be_put_together_has_their_tiles() -> None:
    rng = random.Random(1)
    for n in range(3000):
        recipe = likeness.person(
            likeness.Sheet(
                f"N{n}",
                species=rng.choice(likeness.SPECIES),
                class_=rng.choice([None, *likeness.CLASSES]),
                ancestry=rng.choice(likeness.ANCESTRIES),
                armor=rng.choice([None, *likeness.ARMORS]),
                shield=rng.random() < 0.5,
                weapons=(rng.choice(sorted(likeness.WEAPONS)),),
                variant=rng.randrange(6),
            )
        )
        assert recipe is not None
        assert tokens.has_tiles(recipe), recipe["layers"]


# ── homebrew ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "more", "drawn"),
    [
        ("Frost Wolf", {}, "wolf"),
        ("Lava Toad", {"based_on": "giant frog"}, "giant-toad"),
        ("Lobo do Pantano", {}, "wolf"),
        ("Mushroom Knight", {"creature_type": "plant"}, "mushroom"),
        ("Sea Dog", {"based_on": "bandit"}, "bandit"),
        ("Clockwork Owl", {"creature_type": "construct"}, "owl"),
        ("Old Giant Owl", {"creature_type": "beast"}, "owl"),
        ("Sand Ferret", {}, "weasel"),
        ("Snow T. Rex", {}, "tyrannosaurus-rex"),
        ("Sea Horse", {}, "seahorse"),
        ("Flying Carpet", {"creature_type": "construct"}, "animated-rug-of-smothering"),
        ("Night Gardener", {"creature_type": "plant", "based_on": "bandit"}, None),
    ],
)
async def test_a_homebrew_monster_is_given_its_picture_when_it_is_made(
    player: Player, database: Path, name: str, more: dict[str, Any], drawn: str | None
) -> None:
    await player.begin()
    await player.play("create_monster", **FROST_WOLF | {"name": name} | more)
    [monster] = stored(player, database).monsters
    assert monster.token is not None
    assert monster.token.drawn == drawn
    assert (monster.token.recipe is None) == (drawn is None)


async def test_a_monster_saved_before_it_had_a_picture_is_drawn_all_the_same(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("create_monster", **FROST_WOLF)
    await player.play("start_fight", monsters=["frost wolf"], map="open-field")
    with_one = (await seen(player, database))["Frost Wolf 1"].token
    with closing(sqlite3.connect(database, autocommit=True)) as db:
        db.execute("UPDATE campaigns SET state = json_remove(state, '$.monsters[0].token')")
    assert stored(player, database).monsters[0].token is None
    assert (await seen(player, database))["Frost Wolf 1"].token == with_one


# ── who is shown as what ─────────────────────────────────────────────────────


async def test_a_fight_shows_each_as_what_it_is_now(
    player: Player, database: Path, dice: Any
) -> None:
    dice(5)
    await player.begin(WREN, BROM)
    await player.play("create_monster", **FROST_WOLF)
    await player.play(
        "start_fight",
        monsters=["wolf", "frost wolf", "shrieker fungus", "owl"],
        surprised="foes",
        map="open-field",
    )
    before = await seen(player, database)
    assert before["Wolf 1"].token == of("wolf")
    assert before["Frost Wolf 2"].token not in (None, of("wolf"))
    assert before["Owl 4"].token == of("owl")
    assert before["Wren"].token != before["Brom"].token
    assert "player/hand2/shield_knight_gray" in layers(before["Brom"].token)
    await player.play(
        "fight_action",
        character="Wren",
        action="use_feature",
        feature="wild shape",
        form="black bear",
        bonus_action=True,
    )
    after = await seen(player, database)
    assert after["Wren"].token == of("black-bear")
    assert after["Brom"].token == before["Brom"].token


async def test_a_summoned_creature_is_drawn_by_its_stat_block(
    player: Player, database: Path, dice: Any
) -> None:
    dice(3)
    await player.begin(MIRA | {"class_levels": {"wizard": 17}, "spells": ["summon-dragon"]})
    await player.play(
        "start_fight", monsters=["ogre"], distance_ft=60, surprised="foes", map="open-field"
    )
    await player.play("fight_action", action="cast_spell", spell="summon-dragon")
    creatures = await seen(player, database)
    [spirit] = [c for name, c in creatures.items() if "Draconic" in name]
    assert spirit.token == of("draconic-spirit")
    assert spirit.size == "large"


async def test_a_foe_that_nobody_sees_has_no_picture(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play(
        "start_fight", monsters=["invisible stalker", "wolf"], surprised="foes", map="open-field"
    )
    creatures = await seen(player, database)
    assert set(creatures) == {"Brom", "Wolf 2"}
    assert of("invisible-stalker") not in [c.token for c in creatures.values()]


@pytest.mark.parametrize(
    ("block", "name", "description", "shows"),
    [
        ("vampire", "Old Tom", "Keeps the inn.", False),
        ("vampire", "Old Tom", "A vampire, and says so.", True),
        ("wolf", "Old Wolf Hanna", "", True),
        ("commoner", "Old Marta", "Sells bread.", True),
    ],
)
async def test_the_picture_of_an_npc_tells_no_more_than_the_name(
    player: Player, database: Path, dice: Any, block: str, name: str, description: str, shows: bool
) -> None:
    # A foe that moves first can end the fight before anybody looks.
    dice(1)
    await player.begin(BROM)
    secrets = f"In truth a {block}."
    await player.play(
        "save_npc", name=name, stat_block=block, description=description, secrets=secrets
    )
    await player.play(
        "start_fight", monsters=[name], distance_ft=60, surprised="foes", map="open-field"
    )
    creature = (await seen(player, database))[name]
    assert creature.token == (of(block) if shows else None)


async def test_a_homebrew_stat_block_does_not_give_an_npc_away(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)
    await player.begin(BROM)
    thrall = {"name": "Night Thrall", "description": "Pale.", "based_on": "vampire"}
    await player.play("create_monster", **thrall, creature_type="humanoid")
    await player.play("save_npc", name="Old Tom", stat_block="night thrall")
    await player.play("start_fight", monsters=["Old Tom"], map="open-field")
    token = (await seen(player, database))["Old Tom"].token
    # A humanoid is drawn, but never as the vampire it was made from.
    assert token != of("vampire")
    assert any(layer.startswith("player/base/") for layer in layers(token))


# ── heroes ───────────────────────────────────────────────────────────────────


async def test_a_hero_is_drawn_with_what_they_wear(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)

    async def look() -> list[str]:
        await player.play("start_fight", monsters=["wolf"], map="open-field")
        token = (await seen(player, database))["Brom"].token
        await player.play("end_fight")
        return layers(token)

    await player.begin(BROM)
    armed = await look()
    assert {"player/body/mail_coat", "player/hand1/long_sword_slant"} <= set(armed)
    assert "player/hand2/shield_knight_gray" in armed
    await player.play("change_inventory", character="Brom", take_off=["chain mail", "shield"])
    bare = await look()
    assert not {"player/body/mail_coat", "player/hand2/shield_knight_gray"} & set(bare)


async def test_magic_armor_and_weapons_are_drawn_as_what_they_are_made_from(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)
    await player.begin(BROM | {"equipment": []})
    plate = {"name": "Sunward", "description": "Bright.", "kind": "armor", "base": "plate armor"}
    blade = {"name": "Winter's Tooth", "description": "Cold.", "kind": "weapon", "base": "trident"}
    for made in (plate, blade):
        await player.play("create_item", rarity="rare", **made)
    await player.play(
        "change_inventory", character="Brom", gain={"sunward": 1, "winter's tooth": 1}
    )
    await player.play("change_inventory", character="Brom", wear=["sunward"])
    await player.play("start_fight", monsters=["wolf"], map="open-field")
    token = (await seen(player, database))["Brom"].token
    assert {"player/body/half_plate3", "player/hand1/trident"} <= set(layers(token))


async def test_two_alike_in_one_party_look_different(
    player: Player, database: Path, dice: Any
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["wolf"], map="open-field")
    first = (await seen(player, database))["Brom"].token
    await player.play("end_fight")
    await player.play("add_character", **BROM | {"name": "Bram"})
    await player.play("start_fight", monsters=["wolf"], map="open-field")
    creatures = await seen(player, database)
    # Whoever came later takes another look: the first one keeps theirs.
    assert creatures["Brom"].token == first
    assert creatures["Bram"].token != first
