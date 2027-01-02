"""Numbers that may only move with the code.

A guard fails when a number rises, and when the number written down is higher
than the real one, so that every gain is kept. A module without a file is held
to zero.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.architecture.guards import GUARDS, KNOWN_EXCEPTIONS, Findings, Guard
from tests.architecture.source import engine_modules

RECORDED_ROOT = Path(__file__).parent
RECORD_COMMAND = "cd packages/dnd5e-engine && uv run python -m tests.architecture.record"

Numbers = dict[str, dict[str, int]]


def measure(guard: Guard) -> dict[str, Findings]:
    """``{module: {what: found}}`` of the code as it is, without the clean modules."""
    found = {name: GUARDS[guard](module) for name, module in engine_modules().items()}
    return {name: findings for name, findings in found.items() if findings}


def recorded(guard: Guard, root: Path = RECORDED_ROOT) -> Numbers:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((root / guard).glob("*.json"))
    }


def differences(guard: Guard, real: dict[str, Findings], written: Numbers) -> list[str]:
    problems = []
    for module in sorted({*real, *written}):
        findings, numbers = real.get(module, {}), written.get(module, {})
        for what in sorted({*findings, *numbers}):
            found = findings.get(what)
            now, before = found.number if found else 0, numbers.get(what, 0)
            if now == before:
                continue
            lines = ", ".join(map(str, found.lines)) if found and found.lines else "none"
            verdict = "rose" if now > before else "fell, so write the gain down"
            reason = KNOWN_EXCEPTIONS.get((guard, module, what))
            problems.append(
                f"{module}: {what!r} {verdict}: {before} recorded, {now} now (lines: {lines})"
                + (f"\n    known exception: {reason}" if reason else "")
            )
    return problems


def report(guard: Guard, problems: list[str]) -> str:
    return "\n".join(
        [
            f"{guard}: the code and tests/architecture/{guard}/ differ.",
            *problems,
            "A number that rose is a new breach: remove it. Once the numbers are right,",
            f"record them with: {RECORD_COMMAND}",
        ]
    )


def record(guard: Guard, root: Path = RECORDED_ROOT) -> list[str]:
    """Write today's numbers and return what had risen, so that no rise is silent."""
    real, written = measure(guard), recorded(guard, root)
    risen = [
        f"{guard}: {module}: {what!r} rose to {found.number}"
        for module, findings in real.items()
        for what, found in findings.items()
        if found.number > written.get(module, {}).get(what, 0)
    ]
    directory = root / guard
    directory.mkdir(exist_ok=True)
    for module in written.keys() - real.keys():
        (directory / f"{module}.json").unlink()
    for module, findings in real.items():
        numbers = {what: found.number for what, found in findings.items()}
        (directory / f"{module}.json").write_text(
            json.dumps(numbers, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return risen
