"""Which entries have the records of ``schema/records.py``, each with the sentences of its text
that the record says. Upstream has no field for any of it.

A sentence is quoted as ``spell_ending.plain_text`` gives the entry's description, and
``tests/test_typed_records.py`` checks that it is there.
"""

from __future__ import annotations

from typing import Final, NamedTuple

from dnd5e_srd_data.schema.monster import CreatureType
from dnd5e_srd_data.schema.records import (
    CaughtWhen,
    ForcedMovementRider,
    LastingGround,
    SaveClause,
    Teleport,
)


class Row[R](NamedTuple):
    record: R
    said: tuple[str, ...]


_FIGHTING: Final = SaveClause(outcome="advantage", fought=True)
_CHARM: Final = "It does so with Advantage if you or your allies are fighting it."
_DOMINATE: Final = "The target has Advantage on the save if you or your allies are fighting it."

SPELL_SAVE_CLAUSES: Final[dict[str, Row[SaveClause]]] = {
    "blight": Row(
        SaveClause(outcome="fails", types=(CreatureType.PLANT,)),
        ("A Plant creature automatically fails the save.",),
    ),
    "charm-monster": Row(_FIGHTING, (_CHARM,)),
    "charm-person": Row(_FIGHTING, (_CHARM,)),
    "dominate-beast": Row(_FIGHTING, (_DOMINATE,)),
    "dominate-monster": Row(_FIGHTING, (_DOMINATE,)),
    "dominate-person": Row(_FIGHTING, (_DOMINATE,)),
    "enthrall": Row(
        SaveClause(outcome="succeeds", fought=True),
        ("Any creature you or your companions are fighting automatically succeeds on this save.",),
    ),
    "flesh-to-stone": Row(
        SaveClause(outcome="succeeds", types=(CreatureType.CONSTRUCT,)),
        ("Constructs automatically succeed on the save.",),
    ),
    # The text names the caster alone ("you"), where the Charm and Dominate spells say "you or
    # your allies". The record counts the caster's whole side, as the engine does.
    "modify-memory": Row(
        _FIGHTING, ("If you are fighting the creature, it has Advantage on the save.",)
    ),
    "shatter": Row(
        SaveClause(outcome="disadvantage", types=(CreatureType.CONSTRUCT,)),
        ("A Construct has Disadvantage on the save.",),
    ),
    "sleep": Row(
        SaveClause(outcome="succeeds", sleepless=True),
        (
            "Creatures that don't sleep, such as elves, or that have Immunity to the Exhaustion "
            "condition automatically succeed on saves against this spell.",
        ),
    ),
}

ITEM_SAVE_CLAUSES: Final[dict[str, Row[SaveClause]]] = {
    "dust-of-sneezing-and-choking": Row(
        SaveClause(
            outcome="succeeds",
            types=(
                CreatureType.CONSTRUCT,
                CreatureType.ELEMENTAL,
                CreatureType.OOZE,
                CreatureType.PLANT,
                CreatureType.UNDEAD,
            ),
        ),
        ("Constructs, Elementals, Oozes, Plants, and Undead succeed on the save automatically.",),
    ),
}

_WHENEVER_THERE: Final = frozenset[CaughtWhen]({"cast", "enter", "end"})

#: The spells whose area stays. ``crossed_with`` and ``no_hold_with`` name a trait, whose own
#: sentence is in ``GROUND_TRAITS``.
LASTING_GROUNDS: Final[dict[str, Row[LastingGround]]] = {
    "black-tentacles": Row(
        LastingGround(caught=_WHENEVER_THERE, difficult=True, once_a_turn=True),
        (
            "For the duration, these tentacles turn the ground in that area into DifficultTerrain.",
            "Each creature in that area makes a Strength saving throw.",
            "A creature also makes that save if it enters the area or ends it turn there.",
            "A creature makes that save only once per turn.",
        ),
    ),
    "cloudkill": Row(
        LastingGround(caught=_WHENEVER_THERE, once_a_turn=True, drifts_ft=10),
        (
            "Each creature in the Sphere makes a Constitution saving throw",
            "A creature must also make this save when the Sphere moves into its space and when it "
            "enters the Sphere or ends its turn there.",
            "A creature makes this save only once per turn.",
            "The Sphere moves 10 feet away from you at the start of each of your turns.",
        ),
    ),
    "entangle": Row(
        LastingGround(caught=frozenset({"cast"}), difficult=True),
        (
            "For the duration, these plants turn the ground in the area into difficultterrain.",
            "Each creature (other than you) in the area when you cast the spell must succeed on a "
            "Strength saving throw",
        ),
    ),
    "grease": Row(
        # "for the duration", which is 1 minute.
        LastingGround(caught=_WHENEVER_THERE, difficult=True, knocks_prone=True, turns=10),
        (
            "turns it into difficultterrain for the duration.",
            "When the grease appears, each creature standing in its area must succeed on a "
            "Dexterity saving throw",
            "A creature that enters the area or ends its turn there must also succeed on that save "
            "or fall Prone.",
        ),
    ),
    "ice-storm": Row(
        LastingGround(caught=frozenset({"cast"}), difficult=True, crossed_with="ice-walk", turns=1),
        (
            "Each creature in the Cylinder makes a Dexterity saving throw.",
            "Hailstones turn ground in the Cylinder into DifficultTerrain until the end of your "
            "next turn.",
        ),
    ),
    "insect-plague": Row(
        LastingGround(caught=_WHENEVER_THERE, difficult=True, once_a_turn=True),
        (
            "its area is LightlyObscured and DifficultTerrain.",
            "When the swarm appears, each creature in it makes a Constitution saving throw",
            "A creature also makes this save when it enters the spell's area for the first time on "
            "a turn or ends its turn there.",
            "A creature makes this save only once per turn.",
        ),
    ),
    "moonbeam": Row(
        LastingGround(caught=_WHENEVER_THERE, once_a_turn=True),
        (
            "When the Cylinder appears, each creature in it makes a Constitution saving throw.",
            "A creature also makes this save when the spell's area moves into its space and when "
            "it enters the spell's area or ends its turn there.",
            "A creature makes this save only once per turn.",
        ),
    ),
    "sleet-storm": Row(
        LastingGround(
            caught=frozenset({"enter", "start"}),
            difficult=True,
            once_entering=True,
            knocks_prone=True,
            breaks_concentration=True,
            crossed_with="ice-walk",
        ),
        (
            "Ground in the Cylinder is difficultterrain.",
            "When a creature enters the Cylinder for the first time on a turn or starts its turn "
            "there, it must succeed on a Dexterity saving throw or have the prone condition and "
            "lose concentration.",
        ),
    ),
    "spike-growth": Row(
        LastingGround(caught=frozenset({"step"}), difficult=True),
        (
            "The area becomes Difficult Terrain for the duration.",
            "When a creature moves into or within the area, it takes 2d4 damage for "
            "every 5 feet it travels.",
        ),
    ),
    "web": Row(
        LastingGround(
            caught=frozenset({"enter", "start"}),
            difficult=True,
            once_entering=True,
            crossed_with="web-walker",
            no_hold_with="web-walker",
        ),
        (
            "The webs are difficultterrain",
            "The first time a creature enters the webs on a turn or starts its turn there, it "
            "must succeed on a Dexterity saving throw",
        ),
    ),
}

#: What the traits that ``LASTING_GROUNDS`` names say, by the trait's slug.
GROUND_TRAITS: Final = {
    "ice-walk": "composed of ice or snow doesn't cost it extra movement.",
    "web-walker": "The monster ignores movement restrictions caused by webs",
}

SPELL_TELEPORTS: Final[dict[str, Row[Teleport]]] = {
    "dimension-door": Row(
        Teleport(range_ft=500, seen=False, takes_a_companion=True),
        (
            "You teleport to a location within range.",
            "It can be a place you can see, one you can visualize, or one you can describe",
            "You can also teleport one willing creature.",
        ),
    ),
    "misty-step": Row(
        Teleport(range_ft=30),
        ("you teleport up to 30 feet to an unoccupied space you can see.",),
    ),
}

FEATURE_TELEPORTS: Final[dict[str, Row[Teleport]]] = {
    "clouds-jaunt": Row(
        Teleport(range_ft=30),
        ("you magically teleport up to 30 feet to an unoccupied space you can see.",),
    ),
}

FORCED_MOVEMENTS: Final[dict[str, Row[ForcedMovementRider]]] = {
    "thunderwave": Row(
        ForcedMovementRider(distance_ft=10, trigger="failed_save", direction="away_from_caster"),
        (
            "On a failed save, a creature takes 2d8 Thunder damage and is pushed 10 feet away "
            "from you.",
        ),
    ),
}


def record_of[R](rows: dict[str, Row[R]], slug: str) -> R | None:
    row = rows.get(slug)
    return row.record if row is not None else None
