"""What two evenings of play found wrong or misleading in the replies of a fight and a rest."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_class_features import FINN, MOE, SHRIEKER, SU, begin, crush, use
from tests.test_told_in_a_fight import CLERIC, Dice, cast, caster, no_cast, slots, turn_of

GUARDIANS = "spirit guardians"
ODO: dict[str, Any] = CLERIC | {
    "spells": [GUARDIANS, "healing word", "sacred flame", "spare the dying"],
}


async def act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def no_act(player: Player, action: str, **rest: Any) -> str:
    return await player.denied("fight_action", action=action, **rest)


async def rule(player: Player, target: str, **decided: Any) -> str:
    return await player.play(
        "make_ruling", target=target, reason="The ground shakes and splits.", **decided
    )


# ── spells ───────────────────────────────────────────────────────────────────


async def test_a_turn_has_room_for_one_spell_slot(player: Player, dice: Dice) -> None:
    """SRD 5.2: "On a turn, you can expend only one spell slot to cast a spell." """
    dice(1)
    await begin(player, ODO)
    text = await cast(player, "healing word", "Odo")
    assert "and no second spell slot this turn" in text
    left = await slots(player)
    refused = await no_cast(player, GUARDIANS)
    assert "nothing was spent" in refused and "A turn has room for one spell slot" in refused
    assert await slots(player) == left
    await cast(player, "sacred flame", "Shrieker Fungus 1")
    await turn_of(player, "Odo")
    assert "casts Spirit Guardians with a level 3 slot" in await cast(player, GUARDIANS)


async def test_the_preview_says_that_spirit_guardians_ends_the_turn(player: Player) -> None:
    await begin(player, ODO)
    text = await cast(player, GUARDIANS, preview=True)
    assert "The cast ends the turn: move and use the Bonus Action first." in text


async def test_the_spell_somebody_concentrates_on_is_named(player: Player) -> None:
    await begin(player, ODO)
    await cast(player, GUARDIANS)
    for _ in range(2):  # A later reply knows it too.
        assert "concentrating on Spirit Guardians" in await turn_of(player, "Odo")
        await act(player, "end_turn")
    dropped = await act(player, "drop_concentration")
    assert "loses concentration on Spirit Guardians." in dropped
    assert "Spirit Guardians on Odo ends" not in dropped


async def test_the_webs_ground_is_played(player: Player) -> None:
    await begin(player, caster("web"), feet=30)
    text = await cast(player, "web", "Shrieker Fungus 1")
    assert "doesn't work out that its webs are Lightly Obscured" in text
    assert "of Mira: the 20-ft cube from " in text and "Difficult Terrain, a save for" in text


async def test_spare_the_dying_shows_its_range(player: Player) -> None:
    text = await player.call("get_srd_entry", category="spells", name="spare the dying")
    assert "Range: 15 ft" in text


# ── the dead and the turned ──────────────────────────────────────────────────


async def test_nobody_dead_is_turned_or_takes_a_turn(player: Player, dice: Dice) -> None:
    """Sear Undead kills one that failed its save, before Turn Undead has its say."""
    for seed in range(1, 60):
        dice(seed)
        await player.begin(ODO)
        await player.play(
            "start_fight", map="open-field", monsters=["skeleton"] * 4, distance_ft=20
        )
        await turn_of(player, "Odo")
        text = await use(player, "turn undead")
        fallen = re.findall(r"fails\.\nSkeleton \d takes \d+ radiant .*\n(Skeleton \d) dies", text)
        if fallen and "Odo's turn: has" in text:
            break
    text += await act(player, "end_turn")
    for name in fallen:
        after = text.partition(f"{name} dies.")[2]
        assert f"on {name}" not in after and f"{name} is now" not in after
        assert f"{name}'s turn" not in after


async def test_the_dead_are_not_in_spirit_guardians(player: Player, dice: Dice) -> None:
    for seed in range(1, 40):
        dice(seed)
        await player.begin(ODO)
        await player.play("start_fight", map="open-field", monsters=["ogre"] * 2, distance_ft=5)
        await turn_of(player, "Odo")
        text = await cast(player, GUARDIANS)
        if re.search(r"In it now: Ogre \d, Ogre \d\.", text):
            break
    for _ in range(4):
        text = await crush(player, "Ogre 1")
        if "Ogre 1 dies." in text:
            break
    assert "Dead: Ogre 1." in text and "In it now: Ogre 2." in text


async def test_a_save_against_sear_undead_deals_no_nought(player: Player, dice: Dice) -> None:
    saved = 0
    for seed in range(1, 12):
        dice(seed)
        await player.begin(ODO)
        await player.play(
            "start_fight", map="open-field", monsters=["ogre zombie"] * 2, distance_ft=30
        )
        await turn_of(player, "Odo")
        text = await use(player, "turn undead")
        assert "takes 0 radiant damage" not in text
        saved += text.count("(Channel Divinity), succeeds")
        if "Turned for a minute" in text:
            assert "make no Opportunity Attacks" in text
            assert "Any damage but that of Sear Undead ends it" in text
    assert saved


async def test_undead_fortitude_says_what_is_left(player: Player, dice: Dice) -> None:
    for seed in range(1, 40):
        dice(seed)
        await player.begin(BROM)
        await player.play("start_fight", map="open-field", monsters=["zombie"], distance_ft=30)
        await turn_of(player, "Brom")
        for _ in range(5):
            text = await rule(player, "Zombie 1", kind="damage", dice="2d8", damage_type="cold")
            if "(Undead Fortitude), succeeds" in text:
                assert "succeeds and drops to 1 HP instead of 0" in text
                return
            if "turn: has" not in text:
                break
    raise AssertionError("no zombie stood up to it")


async def test_a_creature_that_does_nothing_passes_its_turn(player: Player) -> None:
    await begin(player, BROM)
    await rule(player, "Shrieker Fungus 1", kind="condition", condition="stunned")
    text = await act(player, "end_turn")
    assert "Shrieker Fungus 1's turn begins.\nShrieker Fungus 1 passes the turn." in text


async def test_a_save_that_a_condition_fails_names_it(player: Player) -> None:
    await begin(player, BROM, feet=5)
    await rule(player, "Shrieker Fungus 1", kind="condition", condition="stunned")
    text = await act(player, "grapple", targets=["Shrieker Fungus 1"])
    assert re.search(r"save without rolling.*: Stunned\.", text), text


# ── what an action takes ─────────────────────────────────────────────────────


@pytest.mark.parametrize("ask", [{"action": "dodge"}, {"action": "use_item"}, {"action": "cast"}])
async def test_the_bonus_action_pays_for_no_action(player: Player, ask: dict[str, str]) -> None:
    hero = MIRA | {"equipment": ["quarterstaff", "healer's kit", "potion of healing"]}
    await begin(player, hero)
    asked: dict[str, Any] = {
        "dodge": {"action": "dodge"},
        "use_item": {"action": "use_item", "item": "healer's kit", "targets": ["Mira"]},
        "cast": {"action": "cast_spell", "spell": "fire bolt", "targets": ["Shrieker Fungus 1"]},
    }[ask["action"]]
    text = await player.denied("fight_action", bonus_action=True, **asked)
    assert "takes the action, not the Bonus Action. Nothing was spent" in text
    assert "Mira's turn: has action, bonus action" in await player.play("get_campaign")
    drunk = await act(player, "use_item", item="potion of healing", bonus_action=True)
    assert "Mira's turn: has action, 30 ft" in drunk


@pytest.mark.parametrize(
    "words",
    [
        {"feature": "step-of-the-wind"},
        {"feature": "patient-defense"},
        {"feature": "monks-focus", "option": "step-of-the-wind"},
    ],
)
async def test_a_hyphen_spends_no_focus_point(player: Player, words: dict[str, str]) -> None:
    await begin(player, MOE)
    text = await player.play("fight_action", action="use_feature", **words)
    assert "without a Focus Point" in text and "2 of 2 Focus Points left." in text


async def test_an_opportunity_attack_leaves_no_reaction(player: Player, dice: Dice) -> None:
    for seed in range(1, 60):
        dice(seed)
        await player.begin(SU)
        text = await player.play(
            "start_fight", map="open-field", monsters=["wolf"] * 2, distance_ft=5
        )
        for _ in range(8):
            if "Su's Opportunity Attack on" in text and "Round" in text:
                assert re.search(
                    r"Su's Reaction went on the Opportunity Attack: until their next turn there "
                    r"(is|was) none for Deflect Attacks\.",
                    text,
                )
                return
            if "THE FIGHT WAITS" in text:
                text = await act(player, "no_reaction")
            elif "Su's turn: has action" in text:
                target = re.search(r"- (Wolf \d)(?: \(\w\))?: (?!down)", text)
                assert target, text
                fist = {"weapon": "unarmed-strike", "targets": [target[1]]}
                text = await act(player, "attack", **fist)
            elif "Su's turn: has" in text:
                text = await act(player, "end_turn")
            else:
                break
    raise AssertionError("no wolf left Su's reach")


async def test_a_miss_that_hurts_says_why(player: Player, dice: Dice) -> None:
    """SRD 5.2 Graze: "If your attack roll with this weapon misses a creature, you can deal
    damage to that creature"."""
    hero = BROM | {
        "equipment": ["chain mail", "greatsword"],
        "choices": [*BROM["choices"], "mastery:greatsword"],
    }
    strike = {"weapon": "greatsword", "targets": ["Animated Armor 1"]}
    for seed in range(1, 30):
        dice(seed)
        await player.begin(hero)
        await player.play(
            "start_fight", map="open-field", monsters=["animated armor"], distance_ft=5
        )
        await turn_of(player, "Brom")
        text = await act(player, "attack", **strike)
        if re.search(r"Brom attacks Animated Armor 1: rolls \d+, misses", text):
            assert re.search(r"Animated Armor 1 takes \d+ slashing damage from Graze\.", text)
            return
    raise AssertionError("Brom never missed")


async def test_help_too_far_away_says_how_far(player: Player) -> None:
    await player.begin(BROM, MIRA)
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER], distance_ft=60)
    text = await turn_of(player, "Brom")
    away = re.search(r"- Shrieker Fungus 1.*?at (\S+), (\d+) ft away", text)
    assert away, text
    refused = await no_act(player, "help", targets=["Shrieker Fungus 1"])
    assert f"Help reaches 5 ft: Shrieker Fungus 1, at {away[1]}, is {away[2]} ft away." in refused


async def test_first_aid_says_for_whom_and_against_what(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM, FINN)
    await player.play("start_fight", map="open-field", monsters=[SHRIEKER], distance_ft=60)
    await turn_of(player, "Brom")
    await rule(player, "Finn", kind="damage", dice="8d6", damage_type="cold")
    text = await act(player, "help", targets=["Finn"])
    assert "Brom takes the Help action on Finn." in text
    assert re.search(r"Brom makes a wis \(\w+\) check: rolls \d+ vs DC 10, ", text), text


# ── what isn't played ────────────────────────────────────────────────────────


async def test_the_start_tells_of_open_hand_technique_and_alert(player: Player) -> None:
    await player.begin(SU | {"background": "criminal"})
    text = await player.play("start_fight", map="open-field", monsters=[SHRIEKER])
    assert "Su: after each hit of Flurry of Blows, Open Hand Technique can Addle" in text
    assert "The swap of Initiative with a willing ally isn't played" in text


async def test_second_wind_tells_of_tactical_shift(player: Player) -> None:
    await begin(player, BROM)
    assert "Tactical Shift isn't played" in await use(player, "second wind")


async def test_no_tool_gives_focus_points_back(player: Player) -> None:
    await begin(player, MOE)
    refused = await no_act(player, "use_feature", feature="uncanny metabolism")
    assert "No tool gives Focus Points back" in refused


# ── allies and NPCs ──────────────────────────────────────────────────────────


async def test_an_allys_number_tells_nothing_of_the_foes(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play(
        "start_fight", map="open-field", monsters=[SHRIEKER] * 3 + ["guard"], allies=["guard"] * 2
    )
    assert "At the party's side, played by the server: Guard 1, Guard 2." in text
    # The foe among the guards takes a number that no ally has.
    for foe in ("Shrieker Fungus 1", "Shrieker Fungus 2", "Shrieker Fungus 3", "Guard 4"):
        assert f"{foe} " in text.splitlines()[0]


async def test_a_guard_on_either_side_has_a_name_of_its_own(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play(
        "start_fight", map="open-field", monsters=["guard"], allies=["guard"], distance_ft=60
    )
    assert "played by the server: Guard 1." in text
    assert "Guard 2 " in text.splitlines()[0]


async def test_a_short_rest_and_the_npcs(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Vero", stat_block="priest", attitude="friendly")
    refused = await player.denied("take_rest", kind="short", hit_dice={"Vero": 1})
    assert "The server doesn't count an NPC's Hit Point Dice. Leave Vero out" in refused
    assert "Not rested" not in await player.play("take_rest", kind="short")
    await player.play("change_hp", character="Vero", kind="damage", amount="5")
    text = await player.play("take_rest", kind="short")
    assert "Not rested: Vero. If they rested too, use change_hp for what they regain" in text
