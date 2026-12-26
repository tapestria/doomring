"""Patient Defense and Step of the Wind (SRD 5.2 Monk 2).

"You can take the Disengage action as a Bonus Action. Alternatively, you can
expend 1 Focus Point to take both the Disengage and the Dodge actions as a Bonus
Action." and "You can take the Dash action as a Bonus Action. Alternatively, you
can expend 1 Focus Point to take both the Disengage and Dash actions as a Bonus
Action". No die is drawn but Heightened Focus's; Speed is 30, more for a Monk's
Unarmored Movement.
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import CastFailed, DashTaken, IntentSubmitted, TempHpApplied
from dnd5e_engine.orchestrator import IntentRejectedError
from tests.c20_support import act, combatant, events, pc, start

MONK_2: dict[str, Any] = {"class_slug": "monk", "character_level": 2}
MONK_10: dict[str, Any] = {"class_slug": "monk", "character_level": 10}
PATIENT_POINT = "7xj7b6e8tDznDSrE"
STEP_POINT = "0MuRZ0Ur95xQTKFq"
PATIENT_FREE = "EFzidO6yAapw8d60"


def _focus_spent(live) -> int:
    counters = live.custom_counters_by_entity.get("char:hero", {})
    return counters.get("feature_use:monks-focus", {}).get("spent", 0)


def _use(handle, activity_id: str) -> None:
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="monks-focus",
        activity_id=activity_id,
    )


@pytest.mark.parametrize("intent_type", ["dash", "disengage"])
def test_a_monk_dashes_or_disengages_with_the_bonus_action_for_nothing(intent_type: str) -> None:
    handle, live = start([pc(**MONK_2)], seed=1)
    act(handle, "char:hero", intent_type=intent_type, use_bonus_action=True)
    monk = combatant(live)
    assert (monk.bonus_action_available, monk.action_available) == (False, True)
    assert _focus_spent(live) == 0


def test_a_monk_cannot_hide_with_the_bonus_action() -> None:
    handle, live = start([pc(**MONK_2)], seed=1)
    with pytest.raises(IntentRejectedError, match="without Cunning Action"):
        act(handle, "char:hero", intent_type="hide", use_bonus_action=True)
    assert combatant(live).bonus_action_available


def test_patient_defense_without_a_point_is_a_disengage() -> None:
    handle, live = start([pc(**MONK_2)], seed=1)
    _use(handle, PATIENT_FREE)
    monk = combatant(live)
    assert monk.disengaging_this_turn
    assert not monk.dodging
    assert not monk.bonus_action_available
    assert _focus_spent(live) == 0


def test_patient_defense_with_a_point_disengages_and_dodges() -> None:
    """The Dodge lasts until the monk's next turn starts."""
    handle, live = start([pc(**MONK_2)], seed=1)
    _use(handle, PATIENT_POINT)
    monk = combatant(live)
    assert monk.disengaging_this_turn
    assert monk.dodging
    assert (monk.bonus_action_available, monk.action_available) == (False, True)
    assert _focus_spent(live) == 1
    assert [e.intent_type for e in events(live, IntentSubmitted)] == ["use_feature"]
    assert not events(live, TempHpApplied)  # that is Heightened Focus, level 10


def test_step_of_the_wind_with_a_point_disengages_and_dashes() -> None:
    handle, live = start([pc(**MONK_2)], seed=1)
    speed = combatant(live).movement_remaining
    _use(handle, STEP_POINT)
    monk = combatant(live)
    assert monk.disengaging_this_turn
    assert not monk.dodging
    assert (monk.movement_remaining, monk.action_available) == (2 * speed, True)
    [dash] = events(live, DashTaken)
    assert dash.budget_consumed == "bonus_action"
    assert _focus_spent(live) == 1


def test_heightened_focus_gives_temporary_hit_points_with_patient_defense() -> None:
    """Monk 10: "Temporary Hit Points equal to two rolls of your Martial Arts die"
    (1d8 at this level)."""
    handle, live = start([pc(**MONK_10)], seed=3)
    _use(handle, PATIENT_POINT)
    [given] = events(live, TempHpApplied)
    assert 2 <= given.amount <= 16
    assert combatant(live).temp_hp == given.amount


@pytest.mark.parametrize("activity_id", [PATIENT_POINT, STEP_POINT])
def test_with_no_focus_point_left_nothing_is_spent(activity_id: str) -> None:
    handle, live = start([pc(**MONK_2)], seed=1)
    live.custom_counters_by_entity.setdefault("char:hero", {})["feature_use:monks-focus"] = {
        "spent": 2
    }
    _use(handle, activity_id)
    [refused] = events(live, CastFailed)
    assert refused.reason == "no_uses_remaining"
    assert combatant(live).bonus_action_available
    assert not combatant(live).disengaging_this_turn
