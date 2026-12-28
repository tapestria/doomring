"""What an item asks of its user and its target, through the server's tools."""

from __future__ import annotations

from typing import Any

import pytest

from glitnir_mcp import gear, srd
from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import Dice, turn_of


async def _use(player: Player, item: str, *targets: str, **rest: Any) -> str:
    return await player.play(
        "fight_action", action="use_item", item=item, targets=list(targets), **rest
    )


async def _no_use(player: Player, item: str, *targets: str, **rest: Any) -> str:
    said = await player.denied(
        "fight_action", action="use_item", item=item, targets=list(targets), **rest
    )
    assert "spent" in said or "The player chooses" in said, said
    return said


async def _begin(player: Player, hero: dict[str, Any], *foes: str, **rest: Any) -> None:
    await player.begin(hero)
    where = {"distance_ft": 10, "surprised": "foes", "map": "open-field"} | rest
    await player.play("start_fight", monsters=list(foes), **where)
    await turn_of(player, hero["name"])


async def test_an_item_needs_attunement_and_the_right_class(player: Player) -> None:
    await player.begin(BROM, MIRA)
    for name in ("Brom", "Mira"):
        await player.play("change_inventory", character=name, gain={"wand of web": 1})
        said = await player.denied("cast_or_use", character=name, item="wand of web")
        assert "isn't attuned to Wand of Web" in said
    said = await player.denied("change_inventory", character="Brom", attuned_items=["wand of web"])
    assert "requires attunement by a Spellcaster, which Brom isn't" in said
    await player.play("change_inventory", character="Mira", attuned_items=["wand of web"])
    assert "6 left" in await player.play("cast_or_use", character="Mira", item="wand of web")


async def test_the_uses_of_an_item_come_back_when_its_text_says(player: Player) -> None:
    await player.begin(MIRA | {"equipment": ["quarterstaff", "hat of many spells"]})
    said = await player.denied("cast_or_use", character="Mira", item="hat of many spells")
    assert "isn't attuned" in said
    await player.play("change_inventory", character="Mira", gain={"cape of the mountebank": 1})
    use = {"character": "Mira", "item": "cape of the mountebank"}
    assert "0 left" in await player.play("cast_or_use", **use)
    assert "no uses left" in await player.denied("cast_or_use", **use)
    await player.play("take_rest", kind="long")
    assert "0 left" in await player.play("cast_or_use", **use)


async def test_nobody_casts_in_armor_without_training(player: Player) -> None:
    await _begin(player, MIRA | {"equipment": ["quarterstaff", "chain mail"]}, "ogre")
    for spell in ("fire bolt", "magic missile"):
        said = await player.denied(
            "fight_action", action="cast_spell", spell=spell, targets=["ogre"]
        )
        assert "wears Chain Mail without training, and can't cast spells in it" in said
    await player.play("end_fight")
    said = await player.denied("cast_or_use", character="Mira", spell="magic missile")
    assert "without training" in said


async def test_the_player_names_what_the_item_leaves_open(player: Player, dice: Dice) -> None:
    dice(3)
    await _begin(player, BROM | {"equipment": ["longsword", "potion of resistance"]}, "ogre")
    assert "`damage_type`" in await _no_use(player, "potion of resistance")
    text = await _use(player, "potion of resistance", damage_type="cold")
    assert "Cold Resistance takes effect on Brom." in text
    assert "Fire Resistance" not in text


@pytest.mark.parametrize(
    ("item", "foe", "why"),
    [
        ("net", "hill giant", "is too large: a Net never holds anyone Huge or larger"),
        ("manacles", "ogre", "only a creature that is Grappled, Incapacitated or Restrained"),
        ("holy water", "ogre", "affects only a Fiend or Undead"),
        ("dust of dryness", "ogre", "affects only an Elemental"),
        ("oil", "ogre", "The rules engine doesn't play Douse Space (Oil)"),
        ("longsword", "ogre", "is a weapon: use attack, with it as `weapon`"),
    ],
)
async def test_an_item_is_refused_where_it_does_nothing(
    player: Player, dice: Dice, item: str, foe: str, why: str
) -> None:
    dice(3)
    await _begin(player, BROM | {"equipment": ["longsword", item]}, foe)
    option = {
        "manacles": "Bind",
        "dust of dryness": "Sprinkle on Elemental",
        "oil": "Douse Space",
    }.get(item)
    assert why in await _no_use(player, item, foe, option=option)
    assert "has action, bonus action" in await player.play("get_campaign")


async def test_what_is_drunk_or_worn_works_without_a_save(player: Player, dice: Dice) -> None:
    """A potion's spell and boots that lift their wearer ask for no saving throw, but a
    potion that is a poison does."""
    drinks = ["potion of growth", "potion of poison"]
    for seed in range(1, 5):
        dice(seed)
        await _begin(player, BROM | {"equipment": ["longsword", *drinks]}, "ogre")
        assert "Enlarged takes effect on Brom." in await _use(player, "potion of growth")
        await player.play("fight_action", action="end_turn")
        await turn_of(player, "Brom")
        text = await _use(player, "potion of poison")
        assert "Brom rolls a con save" in text
        assert "without rolling" not in text


async def test_a_weapon_says_its_power_after_the_hit(player: Player, dice: Dice) -> None:
    dice(2)
    await _begin(player, BROM | {"equipment": ["dagger of venom"]}, "ogre", distance_ft=5)
    said = await _no_use(player, "dagger of venom", "ogre", option="Poison Save")
    assert "goes with a hit" in said
    for _ in range(12):
        text = await player.play(
            "fight_action", action="attack", weapon="dagger of venom", targets=["ogre"]
        )
        if ", hits" in text:
            assert "The power Poison Save (Dagger of Venom) goes with a hit." in text
            return
        await turn_of(player, "Brom")
    pytest.fail("Never hit")


async def test_a_homebrew_item_takes_as_long_as_the_spell_in_it(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(BROM)
    ring = {"kind": "ring", "rarity": "rare", "charges": 1, "description": "Cold to the touch."}
    for name, spell in (("Step Ring", "misty step"), ("Ward Ring", "shield")):
        await player.play("create_item", name=name, casts=spell, **ring)
        await player.play("change_inventory", character="Brom", gain={name: 1})
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    await turn_of(player, "Brom")
    assert "is a Reaction" in await _no_use(player, "Ward Ring")
    assert "Brom teleports" in await _use(player, "Step Ring", cell="7,9")
    assert "Brom's turn: has action, " in await player.play("get_campaign")


async def test_the_magic_that_is_only_a_text_is_said(player: Player) -> None:
    """A Cloak of Displacement does nothing in the engine: the table has to know."""
    texts = [
        slug
        for slug in srd.library().list_slugs("items")
        if srd.lookup("items", slug).item_kind in ("magic_item", "armor") and gear.only_a_text(slug)
    ]
    assert {
        "belt-of-dwarvenkind",
        "cloak-of-displacement",
        "mantle-of-spell-resistance",
        "periapt-of-wound-closure",
        "ring-of-warmth",
        "spellguard-shield",
    } <= set(texts)
    for slug in texts:
        name = srd.name_of("items", slug)
        player.code = ""
        attuned = [slug] if srd.lookup("items", slug).requires_attunement else []
        await player.begin(BROM | {"equipment": ["longsword"], "attuned_items": []})
        text = await player.play("change_inventory", character="Brom", gain={slug: 1})
        assert "not all of it is applied for you" in text or "no wearing it" in text, slug
        await player.play("take_rest", kind="short")
        worn = {"wear": [slug]} if srd.lookup("items", slug).item_kind == "armor" else {}
        if worn or attuned:
            await player.play(
                "change_inventory", character="Brom", **worn, attuned_items=attuned or None
            )
        text = await player.play("start_fight", monsters=["shrieker fungus"], map="open-field")
        assert f"The rules engine doesn't play Brom's {name}, so apply it yourself" in text, slug
        await player.play("end_fight")
