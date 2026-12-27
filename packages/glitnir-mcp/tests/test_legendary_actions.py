"""SRD 5.2 Legendary Actions: "Immediately after another creature's turn"."""

from __future__ import annotations

from collections.abc import Callable

from tests.conftest import BROM, MIRA, Player


async def test_a_legendary_action_comes_before_the_next_turn(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(3)
    await player.begin(BROM, MIRA)
    await player.play("save_npc", name="Vero", stat_block="guard", attitude="friendly")
    text = await player.play(
        "start_fight",
        monsters=["adult white dragon"],
        allies=["Vero"],
        distance_ft=30,
        surprised="foes",
        map="open-field",
    )
    ally = text.index("Vero's turn begins.")
    dragon = text.index("Adult White Dragon 1 uses legendary action")
    assert ally < dragon < text.index("Mira's turn: has")
