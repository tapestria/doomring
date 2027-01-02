"""The shape of the engine's code: who may import whom, where content is named and
read, how many stores and builders there are, and how large a module may grow.

Each rule is a ratchet over today's breaches (``tests/architecture/``).
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from dnd5e_engine.testing import LiveCombat
from tests.architecture import purge
from tests.architecture.guards import GUARDS, KNOWN_EXCEPTIONS, Found, Guard
from tests.architecture.ratchet import differences, measure, record, recorded, report
from tests.architecture.source import parse_module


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


#: One breach of every kind a guard is to see: the guard, the module it is planted
#: in, the code, and what the guard calls it.
_BREACHES = [
    (Guard.LAYERING, "rest", "from dnd5e_engine.views import A, B", {"views.A": 1, "views.B": 1}),
    (Guard.LAYERING, "rest", "from dnd5e_engine import views", {"views": 1}),
    (Guard.LAYERING, "rules.dice", "import dnd5e_engine.creature.advice", {"creature.advice": 1}),
    (
        Guard.LAYERING,
        "events",
        "from dnd5e_srd_data.loader import AssetLoader",
        {"dnd5e_srd_data.loader.AssetLoader": 1},
    ),
    (
        Guard.LAYERING,
        "combat.roster",
        "def f():\n    from dnd5e_engine.combat.event_folding import emit_event",
        {"circle: combat.event_folding.emit_event": 1},
    ),
    (
        Guard.LAYERING,
        "combat.roster",
        "from dnd5e_engine.combat import event_folding",
        {"circle: combat.event_folding": 1},
    ),
    (Guard.CONTENT_SLUGS, "areas", "SPELLS = {'fire-bolt', 'hex'}", {"fire-bolt": 1, "hex": 1}),
    (
        Guard.CONTENT_SLUGS,
        "areas",
        "SPELLS = 'fire-bolt hex web'.split()",
        {"fire-bolt": 1, "hex": 1, "web": 1},
    ),
    (Guard.CONTENT_SLUGS, "areas", "loader.get_spell('slow')", {"slow": 1}),
    (
        Guard.PRIVATE_IMPORTS,
        "combat.targeting",
        "from .roster import _purge_entity_state",
        {"combat.roster._purge_entity_state": 1},
    ),
    (
        Guard.PRIVATE_IMPORTS,
        "combat.targeting",
        "from dnd5e_engine.combat import roster as r\nr._purge_entity_state(live, 'x')",
        {"combat.roster._purge_entity_state": 1},
    ),
    (
        Guard.PRIVATE_IMPORTS,
        "combat.targeting",
        "import dnd5e_engine.combat.movement\ndnd5e_engine.combat.movement._walk_must_stop(live)",
        {"combat.movement._walk_must_stop": 1},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "rest",
        "from dnd5e_engine.activities.build_context import build_activity_context as b\nb()",
        {"build_activity_context": 1},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "rest",
        "make = partial(build_activity_context, caster)",
        {"build_activity_context": 1},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "combat.context",
        "build_activity_context()\nbuild_activity_context()",
        {"build_activity_context": 1},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "rest",
        "ActivityResolutionContext(**kw)\npartial(ActivityResolutionContext, x=1)",
        {"ActivityResolutionContext": 2},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "rest",
        "from dataclasses import replace as _swap\n_swap(ctx, targets=[])\n_swap(built, **kw)",
        {"replace(ActivityResolutionContext)": 2},
    ),
    (
        Guard.CONTEXT_BUILDS,
        "rest",
        "ctx.rng = rng\ndel actx.variables['a']\nctx.passive_save_adv[key].append('dex')\n"
        "self.ctx.targets += [t]\nobject.__setattr__(context, 'rng', rng)",
        {"write(ActivityResolutionContext)": 5},
    ),
    (
        Guard.DROPPED_OUTPUTS,
        "rest",
        "from dnd5e_engine.activities.apply import apply_damage as hurt\n"
        "hurt(target, {}, ctx)\nresolve_activity(activity, ctx, weapon=None)",
        {"apply_damage": 1, "resolve_activity": 1},
    ),
    (
        Guard.SECOND_STORES,
        "rest",
        "live.legendary_resistance_applied_event_indices.add(1)\ncombatant.sundered_by",
        {"legendary_resistance_applied_event_indices": 1, "sundered_by": 1},
    ),
    (
        Guard.LOADER_READS,
        "rest",
        "OverlayAssetLoader(base=MemoryAssetLoader()).get_spell(slug)",
        {"OverlayAssetLoader": 1, "MemoryAssetLoader": 1, "get_spell": 1},
    ),
    (Guard.LOADER_READS, "rest", "known = ('spells', slug) in loader", {"in loader": 1}),
    (Guard.SIZE_BUDGETS, "rest", "def f():\n" + "    x = 1\n" * 120, {"function f": 121}),
    (Guard.SIZE_BUDGETS, "rest", "x = 1\n" * 1501, {"module lines": 1501}),
]


@pytest.mark.parametrize(("guard", "module", "code", "seen"), _BREACHES)
def test_a_guard_sees_a_breach(guard: Guard, module: str, code: str, seen: dict[str, int]) -> None:
    findings = GUARDS[guard](parse_module(module, code))
    assert {what: found.number for what, found in findings.items()} == seen


def test_every_guard_sees_one() -> None:
    assert {guard for guard, *_ in _BREACHES} == set(Guard)


@pytest.mark.parametrize(
    ("guard", "code"),
    [
        (Guard.LAYERING, "if TYPE_CHECKING:\n    from dnd5e_engine.combat import event_folding"),
        (Guard.PRIVATE_IMPORTS, "from .live_state import LiveCombat as _Live\nself._x = _Live"),
        (Guard.CONTEXT_BUILDS, "name.replace('-', ' ')\ndef f(c: ActivityResolutionContext): ..."),
        (Guard.CONTEXT_BUILDS, "ctx.variables.get('a')\nout.spent.add('a')\nself.context = ctx"),
        (
            Guard.DROPPED_OUTPUTS,
            "resolve_save(activity, ctx, out)\napply_damage(target, {}, ctx, out=out)",
        ),
        (Guard.CONTENT_SLUGS, "raise ValueError('the source of fear is in sight')"),
        (Guard.LOADER_READS, "known = ('other', slug) in seen"),
    ],
)
def test_a_guard_lets_the_rest_be(guard: Guard, code: str) -> None:
    assert GUARDS[guard](parse_module("combat.roster", code)) == {}


def test_every_collection_of_a_fight_is_declared() -> None:
    declared = {*purge.PER_CREATURE, *purge.NOT_PURGED}
    assert not set(purge.PER_CREATURE) & set(purge.NOT_PURGED)
    assert purge.collection_fields(LiveCombat) == declared, (
        "a collection of LiveCombat goes in PER_CREATURE, and the purge clears it, "
        "or in NOT_PURGED with its reason (tests/architecture/purge.py)"
    )


def test_a_collection_is_known_by_its_type() -> None:
    @dataclass
    class State:
        name: str
        turn: int | None
        answer: Callable[[list[str]], str] | None
        counted: Counter[str]
        queued: deque[str]
        fixed: tuple[str, ...]
        mapped: Mapping[str, int] | None

    assert purge.collection_fields(State) == {"counted", "queued", "fixed", "mapped"}


def test_a_creature_that_leaves_takes_its_own_state_and_no_more() -> None:
    assert purge.wrongly_purged() == {}, (
        "the purge (combat/roster.py) leaves exactly what tests/architecture/purge.py "
        "declares; a collection it has learned to clear leaves KNOWN_UNPURGED"
    )
