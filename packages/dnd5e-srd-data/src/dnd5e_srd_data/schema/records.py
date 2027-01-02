"""Rules that an entry's text states and upstream has no field for, as typed records.

The translator fills them from the text. Pure data.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, NonNegativeInt, PositiveInt, field_serializer

from dnd5e_srd_data.schema.monster import CreatureType

#: What becomes of a save: it succeeds or fails with no die, or is rolled with Advantage or
#: Disadvantage.
SaveOutcome = Literal["succeeds", "fails", "advantage", "disadvantage"]


class SaveClause(BaseModel, frozen=True):
    """How the save of certain creatures against a spell or item goes another way."""

    outcome: SaveOutcome
    types: tuple[CreatureType, ...] = ()
    """The creature types it holds for; empty for all."""
    fought: bool = False
    """Only while its caster's side is fighting the creature."""
    sleepless: bool = False
    """Only for creatures that don't sleep, such as elves, or that have Immunity to the
    Exhaustion condition."""


#: When a creature is caught by the area of a spell that stays where it was put: as it is
#: cast, on coming in, for every 5 feet it goes there, at the start of its turn, at the end.
CaughtWhen = Literal["cast", "enter", "step", "start", "end"]


class LastingGround(BaseModel, frozen=True):
    """What an area does that stays on the ground for as long as its spell lasts."""

    caught: frozenset[CaughtWhen]
    difficult: bool = False
    """"Difficult Terrain", for everybody."""
    once_a_turn: bool = False
    """"A creature makes this save only once per turn", whichever way it is caught."""
    once_entering: bool = False
    """"The first time a creature enters the webs on a turn": coming in again is free."""
    knocks_prone: bool = False
    """A failed save gives the Prone condition."""
    breaks_concentration: bool = False
    """A failed save ends Concentration."""
    drifts_ft: NonNegativeInt = 0
    """How far it moves away from its caster at the start of each of the caster's turns."""
    crossed_with: str | None = None
    """The trait of a stat block that crosses its Difficult Terrain at no extra cost."""
    no_hold_with: str | None = None
    """The trait of a stat block that it can't hold."""
    turns: PositiveInt | None = None
    """For a spell without Concentration, how many more of its caster's turns it lasts."""

    @field_serializer("caught")
    def _serialize_caught(self, value: frozenset[str]) -> list[str]:
        # A frozenset's order differs between processes, and canonical/ is byte-stable.
        return sorted(value)


class Teleport(BaseModel, frozen=True):
    """A teleport that needs no more than a destination on the map."""

    range_ft: PositiveInt
    seen: bool = True
    """Only to "an unoccupied space you can see"."""
    takes_a_companion: bool = False
    """"You can also teleport one willing creature" from within 5 feet."""


ForcedMovementTrigger = Literal["failed_save", "hit"]
ForcedMovementDirection = Literal["away_from_caster"]


class ForcedMovementRider(BaseModel, frozen=True):
    """A push that comes with a spell."""

    distance_ft: PositiveInt
    trigger: ForcedMovementTrigger
    direction: ForcedMovementDirection
