"""What the text of a spell or an item says of certain creatures: whom it can affect at all,
and whose save goes another way. The dataset has the sentences alone, so they stand here by
the slug of the spell or item. Pure: no live state, no dice."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from dnd5e_engine.lib_loader import get_lib_loader

if TYPE_CHECKING:
    from dnd5e_engine.types.combat import Combatant

#: The creature types it affects; anyone else it does nothing to. SRD 5.2 Hold Person:
#: "Choose a Humanoid that you can see within range". Holy Water: "take 2d8 Radiant damage
#: if it is a Fiend or an Undead".
ONLY_ON: Final[Mapping[str, tuple[str, ...]]] = {
    "animal-friendship": ("beast",),
    "animal-messenger": ("beast",),
    "calm-emotions": ("humanoid",),
    "charm-person": ("humanoid",),
    "dominate-beast": ("beast",),
    "dominate-person": ("humanoid",),
    "hold-person": ("humanoid",),
    "holy-water": ("fiend", "undead"),
    "potion-of-animal-friendship": ("beast",),
}

#: The spells for the willing alone that an unwilling creature would come to harm by. SRD 5.2
#: Sequester: "an object or a willing creature", which then is Unconscious.
NOT_ON_THE_UNWILLING: Final = frozenset({"animal-shapes", "gaseous-form", "sequester"})

#: What becomes of a save: it succeeds or fails with no die, or is rolled with Advantage or
#: Disadvantage.
SaveOutcome = Literal["succeeds", "fails", "advantage", "disadvantage"]


class SaveClause(NamedTuple):
    outcome: SaveOutcome
    #: The creature types it holds for; empty for all.
    types: tuple[str, ...] = ()
    #: Only while its caster's side is fighting the creature.
    fought: bool = False
    #: "Creatures that don't sleep, such as elves, or that have Immunity to the Exhaustion
    #: condition".
    sleepless: bool = False


_WARY: Final = SaveClause("advantage", fought=True)
_SAVES: Final[Mapping[str, SaveClause]] = {
    "blight": SaveClause("fails", types=("plant",)),
    "charm-monster": _WARY,
    "charm-person": _WARY,
    "dominate-beast": _WARY,
    "dominate-monster": _WARY,
    "dominate-person": _WARY,
    "dust-of-sneezing-and-choking": SaveClause(
        "succeeds", types=("construct", "elemental", "ooze", "plant", "undead")
    ),
    "enthrall": SaveClause("succeeds", fought=True),
    "flesh-to-stone": SaveClause("succeeds", types=("construct",)),
    "modify-memory": _WARY,
    "shatter": SaveClause("disadvantage", types=("construct",)),
    "sleep": SaveClause("succeeds", sleepless=True),
}


def creature_type_of(creature: Combatant) -> str:
    """Its creature type. A character without one is its species' (Humanoid in SRD 5.2)."""
    if creature.creature_type:
        return creature.creature_type
    slug = creature.species_slug
    species = get_lib_loader().get_species(slug) if slug else None
    return species.creature_type.value if species is not None else "humanoid"


def can_affect(slug: str, creature: Combatant) -> bool:
    """Whether the spell or item can do anything to ``creature`` (``ONLY_ON``). It can to a
    monster or an NPC whose type nobody gave."""
    if creature.creature_type is None and creature.entity_type != "Character":
        return True
    allowed = ONLY_ON.get(slug)
    return allowed is None or creature_type_of(creature) in allowed


def save_clause(slug: str, creature: Combatant, *, fought: bool) -> tuple[SaveOutcome, str] | None:
    """How ``creature``'s save against the spell or item differs from others', and why;
    ``fought`` when the caster's side is fighting it."""
    clause = _SAVES.get(slug)
    if clause is None or (clause.fought and not fought):
        return None
    kind = creature_type_of(creature)
    if clause.types and kind not in clause.types:
        return None
    if clause.sleepless:
        if (creature.species_slug or "").partition("-")[0] == "elf":
            return clause.outcome, "Elf"
        if "exhaustion" not in creature.condition_immunities:
            return None
        return clause.outcome, "Immunity to Exhaustion"
    return clause.outcome, "In a fight with the caster" if clause.fought else kind.title()


__all__ = [
    "NOT_ON_THE_UNWILLING",
    "ONLY_ON",
    "SaveOutcome",
    "can_affect",
    "creature_type_of",
    "save_clause",
]
