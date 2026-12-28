"""A character who can stay up at 0 Hit Points does, and pays for it."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import Adjudication, adjudicate, get_live
from dnd5e_engine.combat.roster import _feature_use_spent
from dnd5e_engine.events import Death, HeldOn, SaveRolled, Unconscious
from tests.c21_support import act, combatant, events, pc, start

HERO = "char:hero"
BARBARIAN = {"class_slug": "barbarian", "character_level": 11, "constitution": 14, "hp_max": 100}


def _hit(handle: Any, amount: int) -> None:
    adjudicate(
        handle,
        Adjudication(target_id=HERO, kind="damage", amount=amount, damage_type="force", reason="x"),
    )


def test_an_orc_drops_to_1_hit_point_once() -> None:
    handle, live = start([pc(HERO, species_slug="orc")], seed=1)
    _hit(handle, 45)
    assert combatant(live, HERO).hp_current == 1
    assert events(live, HeldOn) == [HeldOn(target_id=HERO, feature_id="relentless-endurance", hp=1)]
    assert not events(live, Unconscious)
    assert _feature_use_spent(live, HERO, "relentless-endurance") == 1
    _hit(handle, 5)
    assert combatant(live, HERO).hp_current == 0
    assert len(events(live, HeldOn)) == len(events(live, Unconscious)) == 1


def test_nobody_holds_on_when_killed_outright_or_without_the_feature() -> None:
    handle, live = start([pc(HERO, species_slug="orc")], seed=1)
    _hit(handle, 80)
    assert events(live, Death)
    assert not events(live, HeldOn)
    handle, live = start([pc(HERO, species_slug="human")], seed=1)
    _hit(handle, 45)
    assert events(live, Unconscious)
    assert not events(live, HeldOn)


def test_a_use_spent_before_the_fight_is_gone() -> None:
    spent = {"feature_use:relentless-endurance": {"spent": 1}}
    handle, live = start([pc(HERO, species_slug="orc", custom_counters=spent)], seed=1)
    _hit(handle, 45)
    assert events(live, Unconscious)


@pytest.mark.parametrize("raging", [True, False])
def test_a_raging_barbarian_rolls_for_twice_the_level(raging: bool) -> None:
    held = set()
    for seed in range(20):
        handle, live = start([pc(HERO, **BARBARIAN)], seed=seed)
        if raging:
            act(handle, HERO, intent_type="use_feature", feature_id="rage")
        for time in range(3):
            up = combatant(live, HERO).hp_current
            # Rage doesn't halve force damage.
            _hit(handle, up + 3)
            saves = [s for s in events(live, SaveRolled) if s.source_id == "relentless-rage"]
            assert len(saves) == (time + 1 if raging else 0)
            if raging:
                assert saves[-1].dc == 10 + 5 * time
            stood = raging and saves[-1].succeeded
            assert combatant(live, HERO).hp_current == (22 if stood else 0)
            held.add(stood)
            if not stood:
                break
    assert held == ({True, False} if raging else {False})


def test_the_view_shows_what_was_spent() -> None:
    handle, _ = start([pc(HERO, species_slug="orc")], seed=1)
    _hit(handle, 45)
    counters = get_live(handle).custom_counters_by_entity[HERO]
    assert counters["feature_use:relentless-endurance"] == {"spent": 1}
