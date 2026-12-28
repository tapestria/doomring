"""Class features used in a fight: refused with nothing spent, used, ended, and the same after
a reload (the server replays a kept fight for every action)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import srd
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import ANY_LIST, CLERIC, Dice, turn_of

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
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER] * foes, distance_ft=feet)
    await turn_of(player, hero["name"])


async def use(player: Player, feature: str, **rest: Any) -> str:
    return await player.play("fight_action", action="use_feature", feature=feature, **rest)


async def crush(player: Player, name: str) -> str:
    hit = {"kind": "damage", "dice": "20d6", "damage_type": "bludgeoning"}
    return await player.play("make_ruling", target=name, reason="A rock falls from above.", **hit)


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
        if ", hits" in text:
            assert "Frenzy included" in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Greta never hit")


async def test_reckless_attack_lasts_until_the_next_turn_starts(player: Player, dice: Dice) -> None:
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


async def brute(player: Player, level: int = 9, foe: str = SHRIEKER) -> str:
    """Greta at 5,7 begins, with a creature at 6,6, 6,7 and 6,8. The start of the fight."""
    await player.begin(GRETA | {"class_levels": {"barbarian": level}})
    text = await player.play("start_fight", map="open-field", monsters=[foe] * 3, distance_ft=5)
    await turn_of(player, "Greta")
    return text


def brutal(option: str | None, **rest: Any) -> dict[str, Any]:
    blow = {"action": "attack", "feature": "brutal strike", "option": option}
    return blow | {"weapon": "greataxe", "targets": ["Shrieker Fungus 1"]} | rest


async def test_a_forceful_blow_pushes_and_the_barbarian_follows(player: Player, dice: Dice) -> None:
    """SRD 5.2 Brutal Strike: one attack gives up its Advantage for 1d10 and an effect, here
    "The target is pushed 15 feet straight away from you. You can then move up to half your
    Speed straight toward the target"."""
    dice(4)
    text = await brute(player)
    assert "`feature` 'brutal strike' and `option` naming its effect" in text
    text = await player.play("fight_action", **brutal("forceful blow", cell="8,4"))
    assert "hits (Brutal Strike: Advantage given up)" in text
    assert "slashing damage, Brutal Strike included." in text
    assert "Shrieker Fungus 1 is pushed 15 ft (6,6 -> 9,3)" in text
    assert "Greta attacks recklessly" in text and "didn't use Strength" not in text
    assert "- Greta: 86/86 HP, at 8,4" in text and "40 ft of movement" in text
    text = await player.denied("fight_action", **brutal("hamstring blow"))
    assert "A turn has one Brutal Strike" in text and "nothing was spent" in text
    # The other attack of the turn has the Advantage of Reckless Attack.
    text = await player.play("fight_action", **brutal(None, feature=None))
    assert "Advantage: Reckless Attack" in text and "Brutal Strike" not in text


async def test_the_way_after_a_forceful_blow_is_straight_or_isnt_taken(
    player: Player, dice: Dice
) -> None:
    dice(4)
    await brute(player)
    text = await player.play("fight_action", **brutal("forceful blow", cell="8,5"))
    assert "Greta doesn't follow: 8,5 isn't free" in text and "at 5,7" in text


async def test_a_brutal_strike_asks_for_an_effect_that_the_level_has(
    player: Player, dice: Dice
) -> None:
    dice(4)
    await brute(player)
    for option in (None, "staggering blow", "forceful blow and hamstring blow"):
        text = await player.denied("fight_action", **brutal(option))
        assert "takes one of these as `option`: Forceful Blow, Hamstring Blow." in text
    text = await player.play("fight_action", **brutal("hamstring blow"))
    assert "Shrieker Fungus 1's Speed is 15 ft less until Greta's next turn." in text


async def test_a_brutal_strike_can_be_the_second_attack_of_a_reckless_turn(
    player: Player, dice: Dice
) -> None:
    dice(4)
    await brute(player, 17, "ogre")
    on = {"targets": ["Ogre 1"]}
    await player.play("fight_action", **brutal(None, feature="reckless attack", **on))
    both = brutal("Staggering Blow and Sundering Blow", action="use_feature", **on)
    text = await player.play("fight_action", **both)
    assert "hits (Brutal Strike: Advantage given up)" in text
    assert "Disadvantage on its next saving throw" in text and "no Opportunity Attacks" in text
    assert "somebody other than Greta against Ogre 1 gets +5" in text


async def test_a_staggered_foe_makes_no_opportunity_attack_after_a_save_either(
    player: Player, dice: Dice
) -> None:
    """The maul's Topple has the ogre make the save that its Disadvantage was for."""
    dice(1)
    await player.begin(GRETA | {"class_levels": {"barbarian": 13}, "equipment": ["maul"]})
    await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=5)
    await turn_of(player, "Greta")
    hit = brutal("staggering blow", weapon="maul", targets=["Ogre 1"])
    text = await player.play("fight_action", **hit)
    assert "Ogre 1 has Disadvantage on its next saving throw." in text
    assert "Ogre 1 makes no Opportunity Attacks until Greta's next turn." in text
    text += await player.play("fight_action", **hit | {"feature": None, "option": None})
    assert "Staggered on Ogre 1 ends (expended)." in text
    text = await player.play("fight_action", action="move", cell="1,3")
    assert "Opportunity Attack" not in text and "at 1,3" in text


async def test_an_action_is_kept_with_what_it_said_alone(
    player: Player, database: Path, dice: Dice
) -> None:
    """A server of the version before can't read an action with a word that it doesn't know."""
    dice(4)
    await brute(player)
    await player.play("fight_action", **brutal(None, feature=None))
    await player.play("fight_action", action="end_turn")
    saved = Store(database).load(player.code).campaign.model_dump(mode="json")
    attack, passed = [command["intent"] for command in saved["fight"]["commands"]][-2:]
    assert "brutal_strike" not in attack and attack["weapon_id"] == "greataxe"
    assert passed == {"intent_type": "pass"}


async def test_a_brutal_strike_after_a_plain_attack_is_refused(player: Player, dice: Dice) -> None:
    dice(4)
    await brute(player)
    await player.play("fight_action", **brutal(None, feature=None))
    text = await player.denied("fight_action", **brutal("forceful blow"))
    assert "decided with the first attack roll" in text and "nothing was spent" in text.lower()


async def test_no_brutal_strike_before_level_9_or_with_a_bow(player: Player, dice: Dice) -> None:
    dice(4)
    await brute(player, 8)
    text = await player.denied("fight_action", **brutal("forceful blow"))
    assert "Brutal Strike comes at Barbarian level 9" in text
    await player.play("end_fight")
    await player.play("level_up", character="Greta")
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER], distance_ft=60)
    await turn_of(player, "Greta")
    bow = brutal("forceful blow", weapon="shortbow", targets=["shrieker"])
    assert "takes Strength" in await player.denied("fight_action", **bow)


async def test_a_brutal_strike_can_be_a_thrown_dart(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(GRETA | {"class_levels": {"barbarian": 9}, "equipment": ["dart", "dart"]})
    await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=15)
    await turn_of(player, "Greta")
    dart = brutal("hamstring blow", weapon="dart", targets=["Ogre 1"])
    text = await player.play("fight_action", **dart)
    assert "(Brutal Strike: Advantage given up)" in text


async def test_an_attack_takes_no_other_feature(player: Player) -> None:
    await begin(player, GRETA, feet=5)
    text = await player.denied("fight_action", action="attack", feature="rage", **AXE)
    assert "takes no `feature`" in text and "as `use_feature`" in text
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


async def test_divine_favor_and_radiant_strikes_deal_radiant_damage(
    player: Player, dice: Dice
) -> None:
    """With each hit, in the fight that the server replays for every action."""
    swing = {"action": "attack", "weapon": "longsword", "targets": ["Shrieker Fungus 1"]}
    ana = ANA | {"spells": ["divine-favor"]}
    for level, dealt in ((5, "takes [1-4] radiant damage"), (11, r"takes \d+ radiant damage")):
        dice(2)
        hero = ana | {"name": f"Ana {level}", "class_levels": {"paladin": level}}
        await begin(player, hero, feet=5, foes=3)
        text = await player.play("fight_action", action="cast_spell", spell="divine-favor")
        assert "doesn't work out" not in text
        text = await player.play("fight_action", **swing)
        while ", hits" not in text:
            await turn_of(player, f"Ana {level}")
            text = await player.play("fight_action", **swing)
        assert re.search(r"takes \d+ slashing damage", text), text
        assert re.search(dealt, text), text
        # The next action replays the fight with that hit in it.
        await player.play("fight_action", action="end_turn")
        await player.play("end_fight")


async def test_divine_favor_cast_again_deals_no_more(player: Player, dice: Dice) -> None:
    dice(2)
    await begin(player, ANA | {"spells": ["divine-favor"], "class_levels": {"paladin": 5}}, feet=5)
    for _ in range(3):
        await turn_of(player, "Ana")
        await player.play("fight_action", action="cast_spell", spell="divine-favor")
        await player.play("fight_action", action="end_turn")
    text = ""
    while ", hits" not in text:
        await turn_of(player, "Ana")
        text = await player.play(
            "fight_action", action="attack", weapon="longsword", targets=["Shrieker Fungus"]
        )
    assert re.search(r"takes [1-4] radiant damage", text), text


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
    text = await player.play("fight_action", action="cast_spell", feature="Quickened Spell", **BOLT)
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


@pytest.mark.parametrize(
    ("hero", "feature", "weapon"),
    [(FINN, "sneak attack", "shortbow"), (GRETA, "frenzy", "greataxe")],
)
async def test_naming_what_counts_by_itself_leaves_the_attack_as_it_is(
    player: Player, hero: dict[str, Any], feature: str, weapon: str
) -> None:
    await begin(player, hero, feet=5, foes=2)
    name = hero["name"]
    shot = {"action": "attack", "weapon": weapon, "targets": ["Shrieker Fungus 1"]}
    assert f"{name} attacks" in await player.play("fight_action", feature=feature, **shot)


async def test_a_feature_beside_an_attack_that_has_its_own_way(player: Player) -> None:
    await begin(player, SU, feet=5)
    fist = {"action": "attack", "weapon": "unarmed-strike", "targets": ["shrieker"]}
    text = await player.denied("fight_action", feature="stunning strike", **fist)
    assert "by itself, after a hit, as `use_feature`" in text
    text = await player.denied("fight_action", feature="sneak attack", **fist)
    assert "Su doesn't have Sneak Attack" in text


async def test_sculpt_spells_beside_a_cast_asks_whom_to_spare(player: Player) -> None:
    await begin(player, MIRA | {"class_levels": {"wizard": 6}}, foes=2)
    bolt = {"action": "cast_spell", "spell": "fire bolt", "targets": ["Shrieker Fungus 1"]}
    text = await player.denied("fight_action", feature="sculpt spells", **bolt)
    assert "Name whom it protects in `spare`" in text
    assert "Mira casts" in await player.play("fight_action", feature="potent cantrip", **bolt)


@pytest.mark.parametrize(
    "asked",
    [
        {"feature": "reckless"},
        {"feature": "Reckless Attack"},
    ],
)
async def test_reckless_attack_by_a_short_name(
    player: Player, dice: Dice, asked: dict[str, str]
) -> None:
    dice(3)
    await begin(player, GRETA, feet=5, foes=3)
    text = await player.play("fight_action", action="attack", **asked, **AXE)
    assert "(Advantage: Reckless Attack)" in text


async def test_the_reckless_note_holds_while_the_turn_goes_on(player: Player, dice: Dice) -> None:
    dice(3)
    await begin(player, GRETA | {"class_levels": {"barbarian": 5}}, feet=5, foes=3)
    text = await use(player, "reckless attack", **AXE)
    assert "against them have Advantage until their next turn" in text


async def test_the_reckless_note_says_when_it_is_over_already(player: Player, dice: Dice) -> None:
    dice(3)
    await begin(player, GRETA, feet=5, foes=3)
    text = await use(player, "reckless attack", **AXE)
    assert "had Advantage until this turn of theirs began" in text
    assert "have Advantage until" not in text


async def test_metamagic_with_quickened_spell_as_the_option(player: Player, dice: Dice) -> None:
    await sorcery(player, dice)
    text = await use(player, "metamagic", option="Quickened Spell", **BOLT)
    assert "3 of 5 Sorcery Points left." in text


async def test_a_monk_too_low_for_patient_defense_is_told_the_level(player: Player) -> None:
    await begin(player, MOE | {"class_levels": {"monk": 1}})
    text = await player.denied("fight_action", action="use_feature", feature="patient defense")
    assert "at Monk level 2" in text and "Nothing was spent" in text


@pytest.mark.parametrize("option", ["no focus point", "without a Focus Point"])
async def test_an_option_that_says_no_point_spends_none(player: Player, option: str) -> None:
    await begin(player, MOE)
    text = await use(player, "patient defense", option=option)
    assert "without a Focus Point" in text and "2 of 2 Focus Points left." in text


async def test_an_option_that_is_not_understood_spends_nothing(player: Player) -> None:
    await begin(player, MOE)
    text = await player.denied(
        "fight_action", action="use_feature", feature="step of the wind", option="1 Focus"
    )
    assert "Nothing was spent" in text and "'Focus Point'" in text
    assert "1 of 2 Focus Points left." in await use(
        player, "step of the wind", option="1 Focus Point"
    )


async def test_refusals_of_a_riding_feature_name_what_is_missing(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await begin(player, FINN, feet=5)
    text = await player.denied(
        "fight_action",
        action="attack",
        feature="reckless attack",
        weapon="shortbow",
        targets=["shrieker"],
    )
    assert "Finn doesn't have Reckless Attack: leave `feature` out." in text


async def test_quickened_spell_without_points_says_what_still_works(
    player: Player, dice: Dice
) -> None:
    await sorcery(player, dice)
    for n in (2, 3):
        await use(player, "quickened spell", spell="fire bolt", targets=[f"Shrieker Fungus {n}"])
        await player.play("fight_action", action="end_turn")
        await turn_of(player, "Zia")
    text = await player.denied(
        "fight_action", action="use_feature", feature="quickened spell", **MISSILE
    )
    assert "costs 2 Sorcery Points" in text and "Without `feature`" in text


async def test_no_wand_casts_a_leveled_spell_after_a_quickened_one(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await player.begin(ZIA)
    await player.play("change_inventory", character="Zia", gain={"wand of magic missiles": 1})
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER], distance_ft=60)
    await turn_of(player, "Zia")
    await use(player, "quickened spell", **BOLT | {"targets": ["shrieker"]})
    text = await player.denied(
        "fight_action", action="use_item", item="wand of magic missiles", targets=["shrieker"]
    )
    assert "only a cantrip can follow" in text


async def test_stunning_strike_on_a_creature_immune_to_stunned(player: Player, dice: Dice) -> None:
    fist = {"action": "attack", "weapon": "unarmed-strike", "targets": ["Swarm of Rats"]}
    for seed in range(1, 80):
        dice(seed)
        await player.begin(SU)
        await player.play(
            "start_fight", map="open-field", monsters=["swarm of rats"], distance_ft=5
        )
        await turn_of(player, "Su")
        if "Stunning Strike is open" in await player.play("fight_action", **fist):
            text = await use(player, "stunning strike", targets=["Swarm of Rats"])
            if "saved:" not in text:
                assert "immune to being Stunned" in text
                assert "takes effect" not in text and "is Stunned until" not in text
                assert "doesn't work out" not in text
                return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("the swarm never failed its save")


async def test_the_campaign_shows_what_a_feature_left(player: Player, dice: Dice) -> None:
    dice(3)
    await begin(player, ANA, feet=5, foes=3)
    await use(player, "sacred weapon", weapon="longsword")
    assert "Sacred Weapon on Longsword" in await player.play("get_campaign")
    await player.play("end_fight")
    await begin(player, GRETA | {"class_levels": {"barbarian": 5}}, feet=5, foes=3)
    await use(player, "reckless attack", **AXE)
    assert "reckless (attacks against them have Advantage)" in await player.play("get_campaign")


async def test_radiant_leaves_the_extra_damage_of_a_magic_weapon(
    player: Player, dice: Dice
) -> None:
    swing = {"action": "attack", "weapon": "Emberfang", "targets": ["Shrieker Fungus 1"]}
    for seed in range(1, 40):
        dice(seed)
        await player.begin(ANA)
        await player.play(
            "create_item",
            name="Emberfang",
            description="It glows.",
            kind="weapon",
            rarity="rare",
            base="longsword",
            extra_damage="1d6 fire",
        )
        await player.play("change_inventory", character="Ana", gain={"Emberfang": 1})
        await player.play("start_fight", map="open-field", monsters=[SHRIEKER] * 3, distance_ft=5)
        await turn_of(player, "Ana")
        await use(player, "sacred weapon", weapon="Emberfang")
        text = await player.play("fight_action", **swing, damage_type="radiant")
        if ", hits" in text:
            assert "radiant" in text and "fire damage" in text, text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Ana never hit")


async def test_the_paladin_s_sheet_leaves_divine_sense_to_the_table(player: Player) -> None:
    await player.begin(ANA)
    assert "keep count of Divine Sense yourself" in await player.play("get_campaign")


async def test_a_second_quickened_spell_is_refused_for_the_first(
    player: Player, dice: Dice
) -> None:
    await sorcery(player, dice)
    await use(player, "quickened spell", **MISSILE)
    text = await player.denied(
        "fight_action", action="use_feature", feature="quickened spell", **MISSILE
    )
    assert "A spell was quickened this turn, so only a cantrip can follow." in text
    assert "quicken first" not in text


# ── Turn Undead ──────────────────────────────────────────────────────────────


async def turning(
    player: Player, dice: Dice, *foes: str, level: int = 2, allies: tuple[str, ...] = ()
) -> str:
    """Odo turns the ``foes`` 15 ft away, in the first fight where the first one fails."""
    await player.begin(CLERIC | {"class_levels": {"cleric": level}, "subclass": None})
    for seed in range(1, 60):
        dice(seed)
        await player.play(
            "start_fight",
            map="open-field",
            monsters=list(foes),
            allies=list(allies),
            distance_ft=15,
            surprised="foes",
        )
        text = await player.play("get_campaign")
        if "Round 1, Odo's turn" in text:
            text = await use(player, "turn undead")
            if "Turned for a minute: Skeleton" in text:
                return text
        if "The fight is over" not in text:
            await player.play("end_fight")
        await player.play("take_rest", kind="long")
    raise AssertionError("no skeleton was turned")


async def test_turn_undead_drives_the_undead_off(player: Player, dice: Dice) -> None:
    text = await turning(player, dice, "skeleton")
    assert "Skeleton 1 rolls a wis save" in text
    assert "1 of 2 Channel Divinity left." in text
    assert "doesn't work out" not in text
    assert "turned (runs, until damaged)" in text
    assert "Every foe left is turned or fleeing: if nobody goes after them, end_fight fits." in text
    # A reload replays the fight, and it is still turned.
    text = await player.play("fight_action", action="end_turn")
    assert "Skeleton 1 moves 30 ft" in text and "Skeleton 1 attacks" not in text
    assert "frightened, incapacitated, turned" in text
    await player.play("end_fight")


async def test_turn_undead_is_refused_where_it_does_nothing(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(CLERIC)
    await player.play(
        "start_fight", map="open-field", monsters=["skeleton", SHRIEKER], distance_ft=40
    )
    await turn_of(player, "Odo")
    ask = {"action": "use_feature", "feature": "turn undead"}
    text = await player.denied("fight_action", **ask, targets=["Shrieker Fungus"])
    assert "affects Undead alone, and not Shrieker Fungus" in text
    text = await player.denied("fight_action", action="use_feature", feature="sear undead")
    assert "counts by itself when Turn Undead is used" in text
    await player.play("end_fight")
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER], distance_ft=5)
    await turn_of(player, "Odo")
    text = await player.denied("fight_action", **ask)
    assert "No Undead stands against the party" in text and "Nothing was spent" in text
    await player.play("end_fight")
    await player.play(
        "start_fight", map="open-field", monsters=["skeleton"], distance_ft=60, surprised="foes"
    )
    text = await player.play("get_campaign")
    if "Odo's turn" in text:
        text = await player.denied("fight_action", **ask)
        assert "Turn Undead reaches 30 ft: Skeleton 1 is 60 ft away." in text


async def test_nobody_turns_the_dead(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(CLERIC)
    await player.play(
        "start_fight", map="open-field", monsters=["skeleton", "zombie", "rat"], distance_ft=15
    )
    for name in ("Skeleton 1", "Rat 3"):
        await crush(player, name)
    await turn_of(player, "Odo")
    for named in (["Skeleton 1"], ["Rat 3"], ["Skeleton 1", "Zombie 2"]):
        for preview in (False, True):
            ask = {"action": "use_feature", "feature": "turn undead", "preview": preview}
            text = await player.denied("fight_action", **ask, targets=named)
            assert f"{named[0]}: dead already. Name someone who still stands." in text
    text = await use(player, "turn undead", spare=["Skeleton 1"])
    assert "Zombie 2 rolls a wis save" in text and "1 of 2 Channel Divinity left." in text


@pytest.mark.parametrize("chosen", [{"targets": ["Zombie 2"]}, {"spare": ["Skeleton 1"]}])
async def test_the_cleric_chooses_whom_to_turn(
    player: Player, dice: Dice, chosen: dict[str, Any]
) -> None:
    dice(3)
    await player.begin(CLERIC)
    await player.play(
        "start_fight", map="open-field", monsters=["skeleton", "zombie"], distance_ft=15
    )
    await turn_of(player, "Odo")
    text = await use(player, "turn undead", preview=True)
    assert "would catch Skeleton 1, Zombie 2." in text
    text = await use(player, "turn undead", **chosen)
    assert "Zombie 2 rolls a wis save" in text
    assert "Skeleton 1 rolls a wis save" not in text


async def test_sear_undead_adds_its_damage_and_an_ally_leaves_the_turned_alone(
    player: Player, dice: Dice
) -> None:
    text = await turning(player, dice, "skeleton", level=5, allies=("guard",))
    assert "radiant damage" in text and "Turned on Skeleton 1 ends" not in text
    text = await player.play("fight_action", action="end_turn")
    assert "Guard 2 attacks" not in text and "turned (runs, until damaged)" in text


# ── Open Hand Technique ──────────────────────────────────────────────────────

FUNGUS = {"targets": ["Shrieker Fungus 1"]}


async def flurried(player: Player, dice: Dice, seed: int, feet: int = 5) -> str:
    """Su's first strike of a Flurry of Blows, in a fight of the ``seed``."""
    dice(seed)
    await begin(player, SU, feet=feet, foes=2)
    await use(player, "flurry of blows")
    return await player.play("fight_action", action="attack", weapon="unarmed-strike", **FUNGUS)


@pytest.mark.parametrize(
    ("way", "failed"),
    [("topple", "Shrieker Fungus 1 is now prone"), ("push", "Shrieker Fungus 1 is pushed 15 ft")],
)
async def test_an_open_hand_topples_or_pushes_after_a_flurry_hit(
    player: Player, dice: Dice, way: str, failed: str
) -> None:
    for seed in range(1, 80):
        text = await flurried(player, dice, seed)
        if "Open Hand Technique is open on Shrieker Fungus 1" in text:
            text = await use(player, "open hand technique", option=way, **FUNGUS)
            assert "doesn't work out" not in text and "vs DC 13" in text
            again = await player.denied("fight_action", action="use_feature", feature=way, **FUNGUS)
            assert "once for each hit" in again and "nothing was spent" in again.lower()
            if ", fails" in text:
                assert failed in text, text
                return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("no seed gives a hit and a failed save")


async def test_an_open_hand_addles_and_says_which_ways_there_are(
    player: Player, dice: Dice
) -> None:
    for seed in range(1, 80):
        text = await flurried(player, dice, seed)
        if "Open Hand Technique is open" in text:
            break
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    ask = {"action": "use_feature", "feature": "open hand technique"}
    text = await player.denied("fight_action", **ask, **FUNGUS)
    assert "as `option`: Addle, Push, Topple" in text
    text = await use(player, "addle", **FUNGUS)
    assert "Shrieker Fungus 1 makes no Opportunity Attacks until its next turn." in text
    assert "doesn't work out" not in text


async def test_a_push_with_no_room_says_so(player: Player, dice: Dice) -> None:
    """The second shrieker fungus stands right behind the first."""
    for seed in range(1, 80):
        dice(seed)
        await begin(player, SU, feet=5, foes=2)
        where = await player.play("get_campaign")
        spots = dict(re.findall(r"Shrieker Fungus (\d): unhurt, at (\d+,\d+)", where))
        (col, row), (_, other) = (map(int, spots[n].split(",")) for n in "12")
        await player.play("fight_action", action="move", cell=f"{col},{2 * row - other}")
        await use(player, "flurry of blows")
        text = await player.play("fight_action", action="attack", weapon="unarmed-strike", **FUNGUS)
        if "Open Hand Technique is open" in text:
            text = await use(player, "push", **FUNGUS)
            if ", fails" in text:
                assert "is pushed" not in text
                assert "Shrieker Fungus 1 stays where it is: the way behind it isn't free." in text
                return
            assert "stays where it is" not in text
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("no seed gives a hit and a failed save")


async def test_no_open_hand_and_no_stunning_strike_on_the_dead(player: Player, dice: Dice) -> None:
    dice(1)
    await begin(player, SU, feet=5, foes=2)
    fallen = FUNGUS["targets"][0]
    await crush(player, fallen)
    for feature in ("addle", "push", "topple", "stunning strike"):
        text = await player.denied("fight_action", action="use_feature", feature=feature, **FUNGUS)
        assert "Shrieker Fungus 1: dead already. Name someone who still stands." in text


async def test_an_open_hand_needs_a_flurry(player: Player, dice: Dice) -> None:
    dice(1)
    await begin(player, SU, feet=5)
    text = await player.denied(
        "fight_action", action="use_feature", feature="topple", targets=["Shrieker Fungus"]
    )
    assert "follows a strike of Flurry of Blows" in text and "Stunning Strike" not in text


async def test_a_part_of_a_feature_nobody_has_is_named_as_such(player: Player) -> None:
    """The SRD does have a Flurry of Blows: it is the Monk's."""
    await player.begin(BROM)
    await player.play("start_fight", monsters=["shrieker fungus"], distance_ft=60, map="open-field")
    await turn_of(player, "Brom")
    names = {
        activity.name
        for slug in srd.library().list_slugs("features")
        for activity in srd.lookup("features", slug).activities
        if activity.name and activity.name in srd.lookup("features", slug).description
    }
    assert {"Flurry of Blows", "Turn Undead"} <= names
    for name in sorted(names):
        refused = await player.denied("fight_action", action="use_feature", feature=name)
        if srd.features_with(name):
            assert "The SRD has no feature called" not in refused, name
    refused = await player.denied("fight_action", action="use_feature", feature="flurry of blows")
    assert "Brom doesn't have flurry of blows: it is a part of Monk's Focus" in refused
    assert "Nothing was spent" in refused
