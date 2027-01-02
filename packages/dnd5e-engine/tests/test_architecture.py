"""The shape of the engine's code: who may import whom, where content is named and
read, how many stores and builders there are, and how large a module may grow.

Each rule is a ratchet over today's breaches (``tests/architecture/``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.architecture import purge
from tests.architecture.guards import GUARDS, KNOWN_EXCEPTIONS, Found, Guard
from tests.architecture.ratchet import differences, measure, record, recorded, report


@pytest.mark.parametrize("guard", list(Guard))
def test_the_code_matches_the_recorded_numbers(guard: Guard) -> None:
    problems = differences(guard, measure(guard), recorded(guard))
    assert not problems, report(guard, problems)


def test_every_guard_counts() -> None:
    assert set(GUARDS) == set(Guard)


def test_every_known_exception_is_still_there() -> None:
    gone = [key for key in KNOWN_EXCEPTIONS if key[2] not in recorded(key[0]).get(key[1], {})]
    assert gone == [], f"these breaches ended: take them out of KNOWN_EXCEPTIONS: {gone}"


@pytest.mark.parametrize(
    ("now", "before", "verdict"),
    [(2, 1, "rose"), (1, 2, "fell"), (1, 0, "rose"), (0, 1, "fell")],
)
def test_a_ratchet_fails_both_ways(now: int, before: int, verdict: str) -> None:
    real = {"module": {"thing": Found(now, (7,) * now)}} if now else {}
    written = {"module": {"thing": before}} if before else {}
    problems = differences(Guard.LAYERING, real, written)
    assert len(problems) == 1
    assert verdict in problems[0]


def test_recording_writes_what_the_ratchet_then_accepts(tmp_path: Path) -> None:
    stale = tmp_path / Guard.LOADER_READS / "a_module_that_left.json"
    stale.parent.mkdir()
    stale.write_text('{"get_spell": 3}\n', encoding="utf-8")
    record(Guard.LOADER_READS, tmp_path)
    assert not stale.exists()
    written = recorded(Guard.LOADER_READS, tmp_path)
    assert differences(Guard.LOADER_READS, measure(Guard.LOADER_READS), written) == []


def test_every_collection_of_a_fight_is_declared() -> None:
    declared = {*purge.PER_CREATURE, *purge.NOT_PURGED}
    assert not set(purge.PER_CREATURE) & set(purge.NOT_PURGED)
    assert purge.collection_fields() == declared, (
        "a collection of _LiveCombat goes in PER_CREATURE, and the purge clears it, "
        "or in NOT_PURGED with its reason (tests/architecture/purge.py)"
    )


def test_a_creature_that_leaves_takes_its_state_with_it() -> None:
    assert purge.left_behind() == set(purge.KNOWN_UNPURGED), (
        "every collection in PER_CREATURE is cleared by the purge "
        "(combat/roster.py); one that now is leaves KNOWN_UNPURGED"
    )
