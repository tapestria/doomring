"""Class features used in a fight: refused with nothing spent, used, ended, and the same after
a reload (the server replays a kept fight for every action)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import ANY_LIST, Dice, turn_of

MOE: dict[str, Any] = {
    **BROM,
    "name": "Moe",
    "subclass": None,
    "class_levels": {"monk": 2},
    "equipment": [],
    "choices": [],
    "ability_scores": {"str": 10, "dex": 15, "con": 13, "int": 8, "wis": 14, "cha": 12},
}
SHRIEKER = "shrieker fungus"  # It hurts nobody.


async def begin(player: Player, hero: dict[str, Any], feet: int = 60, foes: int = 1) -> None:
    await player.begin(hero)
    await player.play("start_fight", monsters=[SHRIEKER] * foes, distance_ft=feet)
    await turn_of(player, hero["name"])


async def use(player: Player, feature: str, **rest: Any) -> str:
    return await player.play("fight_action", action="use_feature", feature=feature, **rest)


@pytest.mark.parametrize(
    ("feature", "told"),
    [("patient defense", "the Disengage, as"), ("step of the wind", "the Dash, as")],
)
async def test_a_monk_feature_by_its_name_costs_no_point(
    player: Player, feature: str, told: str
) -> None:
    await begin(player, MOE)
    text = await use(player, feature)
    assert "without a Focus Point" in text and told in text
    assert "2 of 2 Focus Points left." in text
    assert "no Bonus Action remaining" in await player.denied(
        "fight_action", action="use_feature", feature=feature
    )


@pytest.mark.parametrize(
    ("feature", "told"),
    [("patient defense", "Disengage and Dodge"), ("step of the wind", "Disengage and Dash")],
)
async def test_a_monk_spends_a_point_when_asked(player: Player, feature: str, told: str) -> None:
    await begin(player, MOE)
    text = await use(player, feature, option="Focus Point")
    assert told in text and "1 of 2 Focus Points left." in text
    # The next action replays the fight: the point is still spent and the turn still runs.
    text = await player.play("fight_action", action="end_turn")
    await turn_of(player, "Moe")
    text = await use(player, feature, option="Focus Point")
    assert "0 of 2 Focus Points left." in text
    await player.play("fight_action", action="end_turn")
    await turn_of(player, "Moe")
    text = await player.denied(
        "fight_action", action="use_feature", feature=feature, option="Focus Point"
    )
    assert "nothing was spent" in text.lower() and "no uses remaining" in text
    assert "without a Focus Point" in await use(player, feature)


FINN: dict[str, Any] = {
    **BROM,
    "name": "Finn",
    "class_levels": {"rogue": 3},
    "subclass": "thief",
    "equipment": ["shortbow", "leather armor"],
    "choices": [],
    "ability_scores": {"str": 8, "dex": 15, "con": 13, "int": 10, "wis": 12, "cha": 14},
}


async def test_steady_aim_gives_advantage_once_and_holds_the_rogue_still(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await begin(player, FINN, foes=3)
    text = await use(player, "steady aim")
    assert "Advantage on the next attack roll" in text and "can't move" in text
    text = await player.denied("fight_action", action="move", cell="0,0")
    assert "Steady Aim: the Speed is 0" in text
    shot = {"action": "attack", "weapon": "shortbow"}
    one, two = (shot | {"targets": [f"Shrieker Fungus {n}"]} for n in (1, 2))
    assert "(Advantage: Steady Aim)" in await player.play("fight_action", **one)
    # The next turn: moving first is allowed, and then Steady Aim is not.
    await turn_of(player, "Finn")
    assert "Steady Aim" not in await player.play("fight_action", **two)
    where = await turn_of(player, "Finn")
    step = re.search(r"Finn[^\n]*? at (\d+),(\d+)", where)
    assert step, where
    cell = f"{step[1]},{int(step[2]) + 1}"
    await player.play("fight_action", action="move", cell=cell)
    text = await player.denied("fight_action", action="use_feature", feature="steady aim")
    assert "use it before moving" in text and "nothing was spent" in text.lower()


GRETA: dict[str, Any] = {
    **BROM,
    "name": "Greta",
    "class_levels": {"barbarian": 3},
    "subclass": "berserker",
    "equipment": ["greataxe", "shortbow"],
    "choices": [],
}
AXE = {"weapon": "greataxe", "targets": ["Shrieker Fungus 1"]}


async def test_reckless_attack_goes_with_the_first_attack_and_frenzy_by_itself(
    player: Player, dice: Dice
) -> None:
    for seed in range(1, 40):
        dice(seed)
        await begin(player, GRETA, feet=5, foes=3)
        await use(player, "rage")
        text = await use(player, "reckless attack", **AXE)
        assert "(Advantage: Reckless Attack)" in text
        assert "against them have Advantage until their next turn" in text
        if ", hits" in text:
            assert "Frenzy included" in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Greta never hit")


async def test_reckless_attack_lasts_until_the_next_turn_starts(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await begin(player, GRETA, feet=5, foes=3)
    text = await player.play("fight_action", action="attack", feature="Reckless Attack", **AXE)
    assert "(Advantage: Reckless Attack)" in text
    assert "Frenzy" not in text
    await turn_of(player, "Greta")
    text = await player.play(
        "fight_action", action="attack", weapon="greataxe", targets=["Shrieker Fungus 3"]
    )
    assert "Reckless" not in text


async def test_reckless_attack_is_refused_after_the_first_attack(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await begin(player, GRETA | {"class_levels": {"barbarian": 5}}, feet=5, foes=3)
    await player.play("fight_action", action="attack", **AXE)
    other = AXE | {"targets": ["Shrieker Fungus 2"]}
    text = await player.denied(
        "fight_action", action="use_feature", feature="reckless attack", **other
    )
    assert "decided with the first attack roll" in text and "nothing was spent" in text.lower()
    await player.play("fight_action", action="attack", **other)


async def test_reckless_attack_with_dexterity_says_it_gave_nothing(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await begin(player, GRETA, foes=1)
    text = await use(player, "reckless attack", weapon="shortbow", targets=["shrieker"])
    assert "didn't use Strength" in text
    assert "no `feature`" not in text


async def test_an_attack_takes_no_other_feature(player: Player) -> None:
    await begin(player, GRETA, feet=5)
    text = await player.denied("fight_action", action="attack", feature="rage", **AXE)
    assert "takes no `feature`" in text
    text = await player.denied("fight_action", action="use_feature", feature="frenzy")
    assert "never add its dice again" in text


ANA: dict[str, Any] = {
    **BROM,
    "name": "Ana",
    "class_levels": {"paladin": 5},
    "subclass": "devotion",
    "equipment": ["longsword", "shortbow", "chain mail"],
    "choices": [],
    "ability_scores": {"str": 15, "dex": 10, "con": 13, "int": 8, "wis": 12, "cha": 14},
}


async def test_sacred_weapon_spends_channel_divinity_and_deals_radiant_damage(
    player: Player, dice: Dice
) -> None:
    swing = {"action": "attack", "weapon": "longsword", "targets": ["Shrieker Fungus 1"]}
    for seed in range(1, 40):
        dice(seed)
        await begin(player, ANA, feet=5, foes=3)
        text = await use(player, "sacred weapon", weapon="longsword")
        assert "Longsword is a Sacred Weapon" in text and "+2 to attack rolls" in text
        assert "1 of 2 Channel Divinity left." in text
        assert "doesn't work out" not in text
        text = await player.play("fight_action", **swing, damage_type="radiant")
        if ", hits" in text:
            assert re.search(r"takes \d+ radiant damage", text), text
            break
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    else:
        pytest.fail("Ana never hit")
    assert "channel-divinity-paladin 1/2" in await player.play("get_campaign")
    await player.play("end_fight")
    await player.play("take_rest", kind="long")
    assert "channel-divinity-paladin 2/2" in await player.play("get_campaign")


async def test_sacred_weapon_refuses_a_bow_and_an_empty_pool(player: Player) -> None:
    await begin(player, ANA)
    text = await player.denied(
        "fight_action", action="use_feature", feature="sacred weapon", weapon="shortbow"
    )
    assert "takes a Melee weapon" in text and "nothing was spent" in text.lower()
    for left in (1, 0):
        text = await use(player, "sacred weapon", weapon="longsword")
        assert f"{left} of 2 Channel Divinity left." in text
    text = await player.denied(
        "fight_action", action="use_feature", feature="sacred weapon", weapon="longsword"
    )
    assert "no uses remaining" in text


ZIA: dict[str, Any] = {
    **MIRA,
    "name": "Zia",
    "class_levels": {"sorcerer": 5},
    "subclass": "draconic",
    "spells": ["magic-missile", "fire-bolt", "misty-step"],
    "house_rule": ANY_LIST,
    "choices": ["quickened-spell", "subtle-spell"],
}
MISSILE = {"spell": "magic-missile", "targets": ["Shrieker Fungus 1"]}
BOLT = {"spell": "fire-bolt", "targets": ["Shrieker Fungus 2"]}


async def sorcery(player: Player, dice: Dice) -> None:
    dice(3)
    await begin(player, ZIA | {"spells": [*ZIA["spells"], "fireball"]}, foes=3)


async def test_a_quickened_spell_leaves_the_action_for_a_cantrip(
    player: Player, dice: Dice
) -> None:
    await sorcery(player, dice)
    text = await use(player, "quickened spell", **MISSILE)
    assert "cast with the Bonus Action" in text and "3 of 5 Sorcery Points left." in text
    assert "Zia casts Magic Missile" in text
    refused = await player.denied("fight_action", action="cast_spell", **MISSILE)
    assert "only a cantrip can follow" in refused and "nothing was spent" in refused.lower()
    assert "Zia casts Fire Bolt" in await player.play("fight_action", action="cast_spell", **BOLT)


async def test_quickened_spell_is_named_with_the_cast_too(player: Player, dice: Dice) -> None:
    await sorcery(player, dice)
    text = await player.play(
        "fight_action", action="cast_spell", feature="Quickened Spell", **BOLT
    )
    assert "3 of 5 Sorcery Points left." in text
    await player.play("fight_action", action="end_turn")
    await turn_of(player, "Zia")
    # A new turn: a level 1 spell is allowed again.
    assert "Zia casts" in await player.play("fight_action", action="cast_spell", **MISSILE)


async def test_quickened_spell_refusals_spend_nothing(player: Player, dice: Dice) -> None:
    await sorcery(player, dice)
    text = await player.denied(
        "fight_action",
        action="use_feature",
        feature="quickened spell",
        spell="misty-step",
        cell="0,1",
    )
    assert "takes an action to cast" in text
    await player.play("fight_action", action="cast_spell", spell="misty-step", cell="0,1")
    text = await player.denied(
        "fight_action", action="use_feature", feature="quickened spell", **MISSILE
    )
    assert "after a level 1+ spell" in text and "quicken first" in text
    assert "font-of-magic 5/5" in await player.play("get_campaign")


async def test_a_quickened_area_can_be_looked_at_first(player: Player, dice: Dice) -> None:
    await sorcery(player, dice)
    text = await use(
        player, "quickened spell", spell="fireball", targets=["Shrieker Fungus 1"], preview=True
    )
    assert "Nothing was done or spent yet" in text


SU: dict[str, Any] = MOE | {"name": "Su", "class_levels": {"monk": 5}}
SU |= {"subclass": "warrior-of-the-open-hand"}


async def test_stunning_strike_follows_a_hit(player: Player, dice: Dice) -> None:
    fist = {"action": "attack", "weapon": "unarmed-strike", "targets": ["Shrieker Fungus 1"]}
    stun = {"feature": "stunning strike", "targets": ["Shrieker Fungus 1"]}
    wanted = {"failed": "is Stunned until Su's next turn", "saved": "its Speed is halved"}
    seen: set[str] = set()
    for seed in range(1, 80):
        dice(seed)
        await begin(player, SU, feet=5, foes=2)
        text = await player.denied("fight_action", action="use_feature", **stun)
        assert "follows a hit" in text and "nothing was spent" in text.lower()
        text = await player.play("fight_action", **fist)
        if "Stunning Strike is open on Shrieker Fungus 1" in text:
            text = await use(player, **stun)
            outcome = "saved" if "saved:" in text else "failed"
            assert wanted[outcome] in text and "4 of 5 Focus Points left." in text, text
            assert "doesn't work out" not in text
            seen.add(outcome)
            text = await player.denied("fight_action", action="use_feature", **stun)
            assert "used this turn already" in text
            if outcome == "saved":
                again = await player.play("fight_action", **fist)
                assert "(Advantage: Stunning Strike)" in again
            else:
                await player.play("fight_action", action="end_turn")
                await turn_of(player, "Su")
                assert "Stunned" not in await player.play("get_campaign")
            if len(seen) == 2:
                return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail(f"saw only {seen}")
