"""Class features used in a fight: refused with nothing spent, used, ended, and the same after
a reload (the server replays a kept fight for every action)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import BROM, Player
from tests.test_told_in_a_fight import Dice, turn_of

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


async def begin(player: Player, hero: dict[str, Any], feet: int = 60) -> None:
    await player.begin(hero)
    await player.play("start_fight", monsters=[SHRIEKER], distance_ft=feet)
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
