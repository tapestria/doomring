"""Who gets which picture on the page of a fight.

A creature's picture doesn't name what it really is when neither its name nor its description
does: an NPC's stat block, and the monster that a homebrew one is based on, stay with the game
master. Humanoids are the exception: whoever looks like a person is drawn as one, with what they
wear and carry."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from glitnir_mcp import likeness, monsters, srd
from glitnir_mcp.actions import stat_block_of
from glitnir_mcp.battle import Battle
from glitnir_mcp.campaign import Campaign, Character

# The damage a Dragonborn resists -> the color of its scales.
_ANCESTRIES = {
    "acid": "black",
    "cold": "white",
    "fire": "red",
    "lightning": "blue",
    "poison": "green",
}


@dataclass(frozen=True)
class Face:
    # The size category.
    size: str
    # The recipe of the picture, or None where the creature keeps its letter.
    token: str | None


@dataclass(frozen=True)
class _Played:
    size: str
    token: str | None
    # What the picture is of: the slug of an SRD monster, or a word, or nothing.
    drawn: str | None


class Faces:
    """The faces of the creatures of one fight."""

    def __init__(self, campaign: Campaign, battle: Battle) -> None:
        self._campaign = campaign
        self._battle = battle
        fight = campaign.fight
        self._foes = (
            {}
            if fight is None
            else {foe.entity_id: foe.monster_template_slug for foe in fight.foes}
        )
        self._heroes: Mapping[str, str | None] | None = None

    def of(self, entity_id: str) -> Face:
        """``entity_id``: of a creature that the heroes can see."""
        # A shape or a summoned creature is what it looks like, whoever it is.
        if form := stat_block_of(self._battle.view, entity_id):
            return Face(_size(form), likeness.of_monster(form))
        if entity_id in self._battle.characters:
            return Face("medium", self._hero(entity_id))
        if (played := self._played(entity_id)) is None:
            return Face("medium", None)
        return Face(played.size, played.token)

    def remains(self, entity_id: str, form: str | None) -> str:
        """What a creature that was badly hurt leaves on the ground, from the type of what its
        picture shows: whoever's picture doesn't tell its type bleeds like anybody. ``form``:
        the stat block whose shape it had then."""
        if form:
            return _remains(form)
        if entity_id in self._battle.characters:
            return "blood"
        played = self._played(entity_id)
        return "blood" if played is None else _remains(played.drawn)

    def _played(self, entity_id: str) -> _Played | None:
        """What shows of one whom the server plays, or None where nothing may."""
        slug = self._foes.get(entity_id)
        if slug is None:
            return None
        npc = next((n for n in self._campaign.npcs if n.id == entity_id), None)
        own = next((m for m in self._campaign.monsters if m.slug == slug), None)
        if own is not None and monsters.lost(own) is None:
            block = monsters.build(own)
            look = monsters.looks(own)
            base = srd.library().get_monster(own.based_on)
            if base is not None and not _tells_no_more(
                own.name, own.description, str(block.creature_type), look.drawn, base.name
            ):
                look = monsters.looks_by_name(own)
            drawn, token, called = look.drawn, look.token, own.name
        elif (found := srd.library().get_monster(slug)) is not None:
            block, drawn, token, called = found, slug, likeness.of_monster(slug), found.name
        else:
            return None
        if npc is not None and not _tells_no_more(
            npc.name, npc.description, str(block.creature_type), drawn, called
        ):
            # Nor its size, which the bar and the list would tell. Never from the secrets.
            return None
        return _Played(str(block.creature_size), token, drawn)

    def _hero(self, entity_id: str) -> str | None:
        if self._heroes is None:
            self._heroes = portraits(self._campaign)
        return self._heroes.get(entity_id)


# Of the undead and the elementals, and of those of a type that doesn't bleed, what is left of
# each. Every other creature bleeds.
_REMAINS = {
    "bone": "avatar-of-death lich minotaur-skeleton skeleton warhorse-skeleton",
    "dust": "air-elemental djinni dust-mephit ghost invisible-stalker mummy mummy-lord shadow "
    "specter will-o-wisp wraith",
    "embers": "azer-sentinel efreeti fire-elemental magma-mephit magmin salamander",
    "water": "ice-mephit steam-mephit water-elemental",
    "rubble": "earth-elemental gargoyle xorn",
}
_OF_A_TYPE = {"construct": "rubble", "ooze": "slime", "plant": "leaves"}


def _remains(slug: str | None) -> str:
    for left, those in _REMAINS.items():
        if slug in those.split():
            return left
    block = None if slug is None else srd.library().get_monster(slug)
    return "blood" if block is None else _OF_A_TYPE.get(str(block.creature_type), "blood")


def _size(slug: str) -> str:
    block = srd.library().get_monster(slug)
    return "medium" if block is None else str(block.creature_size)


def _tells_no_more(
    name: str, description: str, creature_type: str, drawn: str | None, block: str
) -> bool:
    """Whether the picture of the stat block ``block`` gives nothing away about somebody called
    ``name``: a vampire called Old Tom must stay Old Tom. A humanoid drawn as a person says
    nothing; else what is told of them has to name the creature."""
    if creature_type == "humanoid" and likeness.is_person(drawn):
        return True
    # A name in another script is left empty, which would be found anywhere.
    sought = likeness.plain(block)
    return bool(sought) and f" {sought} " in f" {likeness.plain(f'{name} . {description}')} "


def portraits(campaign: Campaign) -> dict[str, str | None]:
    """The token of each hero. All of them at once, in the order they joined, so that no two look
    alike and nobody's look changes when another arrives."""
    bases = {item.slug: item.base for item in campaign.items}
    sheets = tuple(sheet_of(c, bases) for c in campaign.characters)
    ids = [c.id for c in campaign.characters]
    return dict(zip(ids, likeness.party(sheets), strict=True))


def sheet_of(character: Character, bases: Mapping[str, str | None]) -> likeness.Sheet:
    """What shows of a character. ``bases``: homebrew item to the SRD item it is an example of."""
    build = character.build
    classes = build.classes or {}
    choices = (*build.selected_choices, *character.picks)
    resisted = [c.removeprefix("dr:") for c in choices if c.startswith("dr:")]
    ancestry = next((_ANCESTRIES[d] for d in resisted if d in _ANCESTRIES), None)
    armor: str | None = None
    shield = False
    weapons = []
    for slug in dict.fromkeys(build.equipment):
        entry: Any = srd.lookup("items", bases.get(slug) or slug)
        if entry is None:
            continue
        if entry.item_kind == "weapon":
            weapons.append(str(entry.base_weapon or entry.name))
        elif entry.item_kind == "armor" and str(entry.armor_category) == "shield":
            shield = True
        elif entry.item_kind == "armor":
            armor = likeness.armor_of(entry.name, entry.base_ac)
    return likeness.Sheet(
        name=character.name,
        species=build.species_slug or "human",
        class_=max(classes, key=classes.__getitem__) if classes else build.class_slug,
        ancestry=ancestry,
        armor=armor,
        shield=shield,
        weapons=tuple(weapons),
    )


__all__ = ["Face", "Faces", "sheet_of"]
