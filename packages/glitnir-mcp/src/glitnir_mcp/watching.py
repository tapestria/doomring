"""What the page of a fight tells: only what the heroes can see, and who is on their side.

``Shown`` lists all of it. Whatever isn't put in there on purpose can't get onto the page, so it
never holds a fuller picture to leave things out of."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from dnd5e_engine import GridScene, LiveCombatView
from dnd5e_engine.events import AreaTargeted
from dnd5e_engine.spellcasting import lasting_emanation, lasting_ground
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import faces, srd
from glitnir_mcp.actions import spell_cast_by
from glitnir_mcp.battle import Battle
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.fights import health_of, is_ally, letters_of
from glitnir_mcp.maps import level
from glitnir_mcp.sight import SENSELESS, sees, sees_cell, unseen

_BIG = frozenset({"large", "huge", "gargantuan"})


@dataclass(frozen=True)
class Creature:
    name: str
    letter: str
    ours: bool
    # At 0 Hit Points or knocked out is ``down``.
    state: Literal["up", "down", "dead"]
    turn: bool
    # Whether the fight waits for its answer: can it use a Reaction?
    asked: bool
    cell: str
    # The size category of what it is now: "medium", "large".
    size: str
    # The recipe of its picture, which ``tokens.picture`` draws, or None for the letter alone.
    token: str | None
    # In the words of the chat's replies.
    health: str
    # The part of its Hit Points that is left, for the players' side alone.
    left: float | None
    notes: tuple[str, ...]

    @property
    def big(self) -> bool:
        """Whether its space is more than one square. On the engine's grid each has one."""
        return self.size in _BIG


@dataclass(frozen=True)
class Magic:
    """A spell that lies on the ground, or stands on one square."""

    name: str
    cells: frozenset[str]
    # Of what lies on the ground, the number of its look, the same for as long as it goes on.
    look: int | None


@dataclass(frozen=True)
class Trace:
    """What the fight left on the ground: what a creature that was badly hurt lost, or what an
    area's damage did to the squares it filled."""

    # "blood", "bone", "leaves" and so on, or a damage type.
    kind: str
    cells: frozenset[str]
    # Whether it is of a creature that fell, which leaves more.
    fell: bool
    # Of an area's, the rounds since it was placed.
    age: int = 0


@dataclass(frozen=True)
class Shown:
    scene: GridScene
    map_name: str | None
    # How that map looks in the story, or empty.
    look: str
    round: int
    # Whose turn it is, and whose answer to a Reaction the fight waits for.
    turn: str
    # In the order of their turns.
    creatures: tuple[Creature, ...]
    magic: tuple[Magic, ...]
    # Areas first, the oldest first, then what creatures left.
    traces: tuple[Trace, ...]
    # The open squares that no hero sees now. They come from the ground and the heroes alone, so
    # they are the same wherever an unseen foe stands.
    unseen: frozenset[str]


def shown(campaign: Campaign, battle: Battle) -> Shown:
    """What of the running fight of ``campaign``, live in ``battle``, the page tells."""
    fight = campaign.fight
    assert fight is not None  # nosec B101  # the battle is of it
    view = battle.view
    eyes = _eyes(battle)
    placed = [c for c in view.initiative if c.entity_id in view.actor_zone]
    seen = [
        c
        for c in placed
        if battle.with_the_party(view, c.entity_id) or any(_sees(battle, eye, c) for eye in eyes)
    ]
    letters = letters_of(battle, seen)
    looks = faces.Faces(campaign, battle)
    return Shown(
        scene=fight.scene,
        map_name=fight.map_name,
        look=fight.look,
        round=view.round_number,
        turn=_turn(battle, seen),
        creatures=tuple(
            _creature(battle, c, letters[c.entity_id], looks.of(c.entity_id)) for c in seen
        ),
        magic=(*_on_the_ground(battle, eyes, seen), *_forces(battle, eyes, seen)),
        traces=_traces(battle, looks),
        unseen=unseen(
            fight.scene,
            battle.ground,
            [(eye, view.actor_zone[eye.entity_id], _conditions(view, eye)) for eye in eyes],
        ),
    )


def _traces(battle: Battle, looks: faces.Faces) -> tuple[Trace, ...]:
    trail = battle.trail
    now = battle.view.round_number
    areas = (Trace(s.damage, s.cells, False, now - s.round) for s in trail.areas)
    spots = (
        Trace(looks.remains(s.creature, s.form), frozenset({s.cell}), s.fell)
        for s in trail.spots.values()
    )
    return (*areas, *spots)


def _eyes(battle: Battle) -> list[Combatant]:
    """The heroes who are alive and conscious."""
    view = battle.view
    return [
        c
        for c in view.initiative
        if c.entity_id in battle.characters
        and c.is_alive
        and view.tracked_hp.get(c.entity_id, 0) > 0
        and not view.active_conditions.get(c.entity_id, set()) & SENSELESS
    ]


def _sees(battle: Battle, eye: Combatant, other: Combatant) -> bool:
    view = battle.view
    has = _conditions(view, other)
    if battle.outlined(other.entity_id):
        has = has - {"invisible"}
    return sees(
        battle.ground,
        eye,
        view.actor_zone[eye.entity_id],
        _conditions(view, eye),
        view.actor_zone[other.entity_id],
        has,
    )


def _sees_cell(battle: Battle, eye: Combatant, cell: str) -> bool:
    view = battle.view
    return sees_cell(
        battle.ground, eye, view.actor_zone[eye.entity_id], _conditions(view, eye), cell
    )


def _conditions(view: LiveCombatView, creature: Combatant) -> set[str]:
    return view.active_conditions.get(creature.entity_id, set())


def _turn(battle: Battle, seen: Sequence[Combatant]) -> str:
    actor = battle.current()
    turn = "The turn of somebody whom nobody sees."
    if actor in seen:
        turn = f"{battle.names[actor.entity_id]}'s turn."
    if battle.question is None:
        return turn
    # Only the players' side is ever asked.
    who = battle.names[battle.question.reactor_id]
    return f"{turn} The fight waits for {who}, who can use a Reaction."


def _creature(battle: Battle, creature: Combatant, letter: str, face: faces.Face) -> Creature:
    view, entity_id = battle.view, creature.entity_id
    ours = battle.with_the_party(view, entity_id)
    hp = max(0, view.tracked_hp.get(entity_id, 0))
    dead = entity_id in view.dead_ids
    out = entity_id in view.knocked_out_ids
    cell = view.actor_zone[entity_id]
    feet = battle.ground.elevation_ft(cell)
    notes = [
        *(["ally"] if is_ally(battle, entity_id) else []),
        *([level(feet)] if feet else []),
        *sorted(_conditions(view, creature)),
        *(["fleeing"] if creature.has_fled and hp else []),
        *(["knocked out"] if out else []),
    ]
    return Creature(
        name=battle.names[entity_id],
        letter=letter,
        ours=ours,
        state="dead" if dead else "down" if out or hp <= 0 else "up",
        turn=creature == battle.current(),
        asked=battle.question is not None and battle.question.reactor_id == entity_id,
        cell=cell,
        size=face.size,
        token=face.token,
        health="dead" if dead else health_of(battle, creature),
        left=min(1.0, hp / creature.hp_max) if ours else None,
        notes=() if dead else tuple(notes),
    )


def _on_the_ground(
    battle: Battle, eyes: Sequence[Combatant], seen: Sequence[Combatant]
) -> list[Magic]:
    """The ground that spells fill while they last, on the map or around their casters."""
    view, looks = battle.view, _looks(battle)
    found = []
    areas = [(e.owner_id, e.spell_id, e.cells) for e in view.emanations.values()]
    areas += [(g.owner_id, g.spell_id, g.cells) for g in view.grounds]
    for caster, spell, covers in areas:
        look = looks.get((caster, spell), len(looks))  # a readied one, which no aim told
        name, cells = _told(battle, eyes, seen, caster, spell, frozenset(covers))
        found.append(Magic(name, cells, look))
    return [magic for magic in found if magic.cells]


def _looks(battle: Battle) -> dict[tuple[str, str], int]:
    """The number of the look of each area that lasts, by its caster and spell: it keeps it
    while others come and go. The party's count up and the foes' count down, so that what a foe
    casts out of sight changes nothing of what the players see."""
    ours: dict[tuple[str, str], int] = {}
    theirs: dict[tuple[str, str], int] = {}
    for event in (*battle.earlier, *battle.events):
        if isinstance(event, AreaTargeted):
            side = ours if battle.with_the_party(battle.view, event.actor_id) else theirs
            for spell in _that_last(event.source_id):
                side.setdefault((event.actor_id, spell), len(side))
    return ours | {area: -1 - number for area, number in theirs.items()}


def _that_last(source: str) -> list[str]:
    """The spells whose area stays, among ``source`` itself or those that an item casts."""
    item = srd.lookup("items", source)
    cast = [spell_cast_by(source, a.id) for a in item.activities] if item else [source]
    spells = filter(None, (srd.library().get_spell(slug or "") for slug in cast))
    return [s.slug for s in spells if lasting_ground(s) or lasting_emanation(s)]


def _forces(battle: Battle, eyes: Sequence[Combatant], seen: Sequence[Combatant]) -> list[Magic]:
    """What spells have put on the map that isn't a creature, such as a Spiritual Weapon."""
    found = []
    for force in battle.view.constructs.values():
        square = frozenset({force.zone_id})
        name, cells = _told(battle, eyes, seen, force.owner_id, force.spell_id, square)
        found.append(Magic(f"{name}, at {force.zone_id}", cells, None))
    return [magic for magic in found if magic.cells]


def _told(
    battle: Battle,
    eyes: Sequence[Combatant],
    seen: Sequence[Combatant],
    caster: str,
    spell: str,
    cells: frozenset[str],
) -> tuple[str, frozenset[str]]:
    """A spell's name, with its caster's if they are seen, and its squares. Of a foe's, only
    those in sight: the rest would tell where the foe is."""
    name = srd.name_of("spells", spell)
    if any(c.entity_id == caster for c in seen):
        name = f"{name} of {battle.names[caster]}"
    if not battle.with_the_party(battle.view, caster):
        cells = frozenset(c for c in cells if any(_sees_cell(battle, eye, c) for eye in eyes))
    return name, cells


__all__ = ["Creature", "Magic", "Shown", "Trace", "shown"]
