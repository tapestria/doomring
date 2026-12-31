"""The one error a tool raises on purpose, and what the log says of any other."""

from __future__ import annotations

import traceback
from pathlib import Path


class GameError(Exception):
    """A request the rules or the campaign refuse. Its message is written for
    the assistant: what is wrong and what to do instead. Nothing was changed.

    ``why`` is for the log, where the place that raised it doesn't say enough."""

    def __init__(self, message: str, *, why: str = "") -> None:
        super().__init__(message)
        self.why = why


def reason_for(refusal: GameError) -> str:
    """Why a call was refused, in a word for the log: its message can quote a campaign."""
    if refusal.why:
        return refusal.why
    step = traceback.extract_tb(refusal.__traceback__)[-1]
    return f"{Path(step.filename).stem}:{step.name.strip('_')}"


def where(exc: Exception) -> str:
    """A crash for the log, by its kind and place alone: its message can quote a campaign."""
    steps = traceback.extract_tb(exc.__traceback__)[-5:]
    places = " > ".join(f"{Path(s.filename).name}:{s.lineno} {s.name}" for s in steps)
    return f"{type(exc).__name__} at {places}"


__all__ = ["GameError", "reason_for", "where"]
