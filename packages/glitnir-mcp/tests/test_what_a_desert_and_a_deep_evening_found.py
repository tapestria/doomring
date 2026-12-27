"""What an evening in the desert and one in the deep found wrong or misleading, in fights and
between them. The heroes and the foes are those of the evenings, as far as it matters."""

from __future__ import annotations

import re
from typing import Any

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
