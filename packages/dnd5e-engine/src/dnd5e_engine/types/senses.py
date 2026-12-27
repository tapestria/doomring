"""What a creature senses and how it moves besides walking."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CombatantSenses(BaseModel):
    """A creature's special senses in feet (lib ``Senses`` minus
    passive_perception). ``None`` = sense unavailable. Carried on the spec and
    the live ``Combatant``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    darkvision: int | None = None
    blindsight: int | None = None
    tremorsense: int | None = None
    truesight: int | None = None


class CombatantMovementModes(BaseModel):
    """A creature's non-walk movement speeds in feet (SRD §Movement). ``None`` =
    that mode unavailable. Mirrors ``CombatantSenses``'s shape; carried on
    the spec and the live ``Combatant`` alongside the scalar walk ``base_speed``.
    Kept multi-mode (not collapsed to one scalar — collapsing is lossy: a
    creature may have distinct climb / swim / fly / burrow speeds)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    climb: int | None = None
    swim: int | None = None
    fly: int | None = None
    burrow: int | None = None


__all__ = ["CombatantMovementModes", "CombatantSenses"]
