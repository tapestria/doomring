"""What a creature has left between two things that happen to it: one state for a
character, a named creature and a stat block.

The state is what changes in play. What the creature *is* (its maximum Hit Points,
the size of its pools) comes from its sheet or stat block and is not copied here.
A pool names what is left, written out: an empty one holds nothing, and never
stands for a full one. ``uses_spent`` counts the other way, so that a use nobody
has spent needs no entry.

A host keeps these models in its saved records, so they ignore a field they don't
know: a record written by a newer release still loads.
"""

from __future__ import annotations

from collections.abc import Mapping

from dnd5e_srd_data.schema.monster import Monster
from pydantic import BaseModel, ConfigDict

from dnd5e_engine.build_spec import DerivedSheet

_SAVED = ConfigDict(frozen=True, extra="ignore")


class DeathSaves(BaseModel):
    """The Death Saving Throws of a creature at 0 Hit Points, and whether it is Stable."""

    model_config = _SAVED

    successes: int = 0
    failures: int = 0
    stable: bool = False


class LastingSpell(BaseModel):
    """A spell that goes on after the fight, or the moment, it was cast in.

    It holds the cast and no effect, so the effect is built from the dataset as it
    is now, whenever the spell is played.
    """

    model_config = _SAVED

    spell: str
    caster_id: str
    slot_level: int
    # What the caster chose for the spell, such as a damage type.
    option: str | None = None
    hours_left: int


class CreatureState(BaseModel):
    """What one creature has left."""

    model_config = _SAVED

    hp: int
    temp_hp: int = 0
    exhaustion: int = 0
    dead: bool = False
    # At 1 Hit Point and Unconscious.
    knocked_out: bool = False
    # ``None`` for a creature that is not at 0 Hit Points, or whose throws nobody kept.
    death_saves: DeathSaves | None = None
    # Spell slots left, by level.
    spell_slots: dict[int, int]
    # Pact Magic slots left, by level.
    pact_slots: dict[int, int]
    # Hit Point Dice left, by die size.
    hit_dice: dict[int, int]
    # Uses spent, by the keys the engine counts them under.
    uses_spent: dict[str, int]
    lasting: tuple[LastingSpell, ...] = ()
    # A spell it concentrates on for somebody who is not there to show it.
    holding: LastingSpell | None = None


def fresh_state(creature: DerivedSheet | Monster) -> CreatureState:
    """The state with nothing lost and nothing spent.

    A stat block has no spell slots to count (its spells are counted as uses), and
    the engine spends no Hit Point Dice for it, so its pools are empty.
    """
    if isinstance(creature, Monster):
        return CreatureState(
            hp=creature.hp, spell_slots={}, pact_slots={}, hit_dice={}, uses_spent={}
        )
    return CreatureState(
        hp=creature.hp_max,
        spell_slots=dict(creature.spell_slots),
        pact_slots=dict(creature.pact_slots),
        hit_dice=dict(creature.hit_dice),
        uses_spent={},
    )


def carry_state(state: CreatureState, before: DerivedSheet, after: DerivedSheet) -> CreatureState:
    """``state`` of a creature whose sheet changes from ``before`` to ``after``, as
    with a new level or another item: wounds and spent things stay, and only what is
    new comes on top. Derive both sheets the same way, so that a difference between
    them is a change of the creature.

    Hit Points follow the maximum up and down, which keeps the points lost. SRD 5.2
    Gaining a Level: "When your Constitution modifier increases by 1, your Hit Point
    maximum increases by 1 for each level you have attained"; it does not say what
    becomes of the current Hit Points, so this is the engine's reading. A change of
    sheet neither downs a creature nor raises one: above 0 stays above 0, and 0
    stays 0.

    ``uses_spent`` stays whole, also for a feature or an item that ``after`` lacks.
    """
    hp = max(1, state.hp + after.hp_max - before.hp_max) if state.hp > 0 else state.hp
    # Pact Magic slots all change their level together, the spent ones too.
    pact_spent = sum(before.pact_slots.values()) - sum(state.pact_slots.values())
    return state.model_copy(
        update={
            "hp": hp,
            "spell_slots": _carried(state.spell_slots, before.spell_slots, after.spell_slots),
            "pact_slots": {
                level: max(0, total - pact_spent) for level, total in after.pact_slots.items()
            },
            "hit_dice": _carried(state.hit_dice, before.hit_dice, after.hit_dice),
            "uses_spent": dict(state.uses_spent),
        }
    )


def _carried(
    left: Mapping[int, int], before: Mapping[int, int], after: Mapping[int, int]
) -> dict[int, int]:
    return {
        size: max(0, left.get(size, 0) + total - before.get(size, 0))
        for size, total in after.items()
    }


__all__ = ["CreatureState", "DeathSaves", "LastingSpell", "carry_state", "fresh_state"]
