"""What a fight leaves on the ground, gathered from the engine's events as they come.

Nothing of it is stored: a fight plays again the same from its record, and leaves the same.
Only what a hero could see when it happened gets in, so that the trail of an unseen creature
never gives it away. It is for the eye alone and changes no rules."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from dnd5e_engine import CombatEvent, LiveCombatView
from dnd5e_engine.areas import AreaTemplate, area_cells
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    CombatantJoined,
    CombatantMoved,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    Death,
    HealingApplied,
    IntentSubmitted,
    KnockedOut,
    RoundStarted,
    TempHpApplied,
    TurnStarted,
)
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import srd
from glitnir_mcp.sight import SENSELESS, sees, sees_cell

# The damage that marks the ground an area fills.
MARKING = frozenset({"acid", "cold", "fire", "lightning", "necrotic"})
# How much stays: the newest, and of the creatures' the fallen before the badly hurt.
MOST_SPOTS = 24
MOST_AREAS = 6


@dataclass(frozen=True)
class Spot:
    """Where a creature was badly hurt, or fell."""

    cell: str
    creature: str
    # The stat block it had the shape of then: a shape-shifted or summoned creature's.
    form: str | None
    fell: bool


@dataclass(frozen=True)
class Scorch:
    """The squares that an area of some damage filled."""

    damage: str
    cells: frozenset[str]
    # In which it was placed.
    round: int


@dataclass
class Moment:
    """What of the fight matters for who sees what, as it stands."""

    places: dict[str, str]
    conditions: dict[str, set[str]]
    hp: dict[str, int]
    temp: dict[str, int]
    dead: set[str]
    ours: set[str]
    forms: dict[str, str]
    creatures: dict[str, Combatant]
    round: int

    def standing(self) -> dict[str, str]:
        """The place of everyone who is in the fight and not dead."""
        return {who: self.places[who] for who in self.creatures if who not in self.dead}

    def copy(self) -> Moment:
        return Moment(
            dict(self.places),
            {who: set(has) for who, has in self.conditions.items()},
            dict(self.hp),
            dict(self.temp),
            set(self.dead),
            set(self.ours),
            dict(self.forms),
            dict(self.creatures),
            self.round,
        )

    def read(self, event: CombatEvent) -> None:
        """Take in who moved, joined, was healed or got or lost a condition."""
        match event:
            case RoundStarted():
                self.round = event.round_number
            case ActorMoved() | CombatantMoved():
                self.places[event.actor_id] = event.to_zone
            case CombatantJoined():
                self.places[event.entity_id] = event.zone_id
                self.hp[event.entity_id] = event.hp_max
            case ConditionApplied():
                self.conditions.setdefault(event.target_id, set()).add(event.condition)
            case ConditionRemoved():
                self.conditions.get(event.target_id, set()).discard(event.condition)
            case HealingApplied():
                self.hp[event.target_id] = self.hp.get(event.target_id, 0) + event.amount
            case TempHpApplied():
                self.temp[event.target_id] = event.amount


def moment(view: LiveCombatView) -> Moment:
    ids = [c.entity_id for c in view.initiative]
    owners = {who: summon.owner_id for who, summon in view.summons.items()}
    forms = {who: summon.stat_block_slug for who, summon in view.summons.items()}
    forms |= {who: shape.form_slug for who, shape in view.transformations.items()}
    return Moment(
        places=dict(view.actor_zone),
        conditions={who: set(has) for who, has in view.active_conditions.items()},
        hp=dict(view.tracked_hp),
        temp=dict(view.tracked_temp_hp),
        dead=set(view.dead_ids),
        ours={who for who in ids if owners.get(who, who) in view.party_ids},
        forms=forms,
        creatures={c.entity_id: c for c in view.initiative},
        round=view.round_number,
    )


@dataclass
class _Area:
    cells: frozenset[str]
    affected: frozenset[str]
    damage: set[str]
    round: int


@dataclass
class Trail:
    """By square, the latest last."""

    spots: dict[str, Spot] = field(default_factory=dict)
    # The oldest first. No two share a square.
    areas: list[Scorch] = field(default_factory=list)

    def follow(
        self,
        events: Iterable[CombatEvent],
        before: Moment,
        after: Moment,
        *,
        ground: GridTopology,
        heroes: Collection[str],
        blocks: Mapping[str, str],
    ) -> None:
        """Add what one step of the fight left. ``before`` and ``after``: the fight around
        ``events``. ``blocks``: the stat blocks of those whom the server plays."""
        now = before.copy()
        # Whoever joins during the step.
        now.creatures |= after.creatures
        now.forms |= {who: form for who, form in after.forms.items() if who not in before.places}
        now.ours |= {who for who in after.ours if who not in before.places}
        step = _Step(self, now, after, ground, heroes, blocks)
        for event in events:
            step.take(event)
        step.finish()

    def spot(self, new: Spot) -> None:
        old = self.spots.pop(new.cell, None)
        self.spots[new.cell] = old if old and old.fell and not new.fell else new
        while len(self.spots) > MOST_SPOTS:
            hurt = (cell for cell, spot in self.spots.items() if not spot.fell)
            del self.spots[next(hurt, next(iter(self.spots)))]

    def scorch(self, damage: str, cells: frozenset[str], placed: int) -> None:
        older = (Scorch(s.damage, s.cells - cells, s.round) for s in self.areas)
        self.areas = [*(s for s in older if s.cells), Scorch(damage, cells, placed)]
        del self.areas[:-MOST_AREAS]


@dataclass
class _Step:
    """One step of a fight, event by event. ``now``: the fight as far as it has been read."""

    trail: Trail
    now: Moment
    after: Moment
    ground: GridTopology
    heroes: Collection[str]
    blocks: Mapping[str, str]
    # The one whose damage is being dealt.
    area: _Area | None = None

    def take(self, event: CombatEvent) -> None:
        self.now.read(event)
        match event:
            case IntentSubmitted() | TurnStarted():
                self.finish()
            case AreaTargeted():
                self.finish()
                self.area = self._placed(event)
            case DamageApplied():
                self._hurt(event)
            case Death() | KnockedOut():
                if event.target_id not in self.now.dead:
                    self._spot(event.target_id, fell=True)
                if isinstance(event, Death):
                    self.now.dead.add(event.target_id)

    def finish(self) -> None:
        """Mark the ground of the last area, now that its damage is known."""
        area, self.area = self.area, None
        if area is None or not area.cells:
            return
        # Of two kinds at once, the last by name lies on top.
        for damage in sorted(area.damage & MARKING):
            self.trail.scorch(damage, area.cells, area.round)

    def _hurt(self, event: DamageApplied) -> None:
        now, who = self.now, event.target_id
        # Only of whom the page shows: a mark that came from an unseen creature's harm would
        # tell that somebody stands there.
        if self.area and who in self.area.affected and self._seen(who):
            self.area.damage.add(event.damage_type)
        creature = now.creatures.get(who)
        absorbed = min(now.temp.get(who, 0), event.amount)
        now.temp[who] = now.temp.get(who, 0) - absorbed
        real = event.amount - absorbed
        if creature is None or real <= 0:
            return
        left = now.hp[who] = max(0, now.hp.get(who, 0) - real)
        # Bloodied, or less.
        if left <= creature.hp_max // 2:
            # Some keep on their feet all the same, as with Undead Fortitude.
            self._spot(who, fell=left <= 0 and self.after.hp.get(who, 0) <= 0)

    def _spot(self, who: str, *, fell: bool) -> None:
        if self._seen(who):
            cell = self.now.places[who]
            self.trail.spot(Spot(cell, who, self.now.forms.get(who), fell))

    def _seen(self, who: str) -> bool:
        """Whether the page shows this creature at this point of the fight."""
        now = self.now
        if who not in now.places:
            return False
        if who in now.ours:
            return True
        # Unseen if it is so now or by the end of the step, whichever hides more.
        has = now.conditions.get(who, set()) | self.after.conditions.get(who, set())
        there = now.places[who]
        return any(
            sees(self.ground, eye, at, eye_has, there, has)
            for eye, at, eye_has in _eyes(now, self.heroes)
        )

    def _placed(self, event: AreaTargeted) -> _Area | None:
        """An area that some creature placed, unless nobody sees who did."""
        caster = event.actor_id
        if not self._seen(caster):
            return None
        template = AreaTemplate(
            event.shape,
            "sphere" if event.shape == "emanation" else event.shape,
            event.size_ft,
            "target",
            # A Cube that is placed around its point, and not in front of its maker, has
            # that point inside.
            includes_origin=event.shape in ("sphere", "cylinder")
            or (event.shape == "cube" and event.direction is None),
        )
        cells = area_cells(self.ground, template, event.origin, event.direction)
        eyes = _eyes(self.now, self.heroes)
        seen = frozenset(
            cell
            for cell in cells
            if any(sees_cell(self.ground, eye, at, has, cell) for eye, at, has in eyes)
        )
        block = self.now.forms.get(caster) or self.blocks.get(caster)
        maker = self.now.creatures.get(caster)
        return _Area(
            seen,
            frozenset(event.affected_ids),
            _told_by(event.source_id, block, maker.chosen_traits if maker else ()),
            self.now.round,
        )


def _eyes(now: Moment, heroes: Collection[str]) -> list[tuple[Combatant, str, set[str]]]:
    """The heroes who are alive and conscious, each with its square and conditions."""
    return [
        (creature, now.places[who], now.conditions.get(who, set()))
        for who, creature in now.creatures.items()
        if who in heroes
        and who in now.places
        and who not in now.dead
        and now.hp.get(who, 0) > 0
        and not now.conditions.get(who, set()) & SENSELESS
    ]


def _told_by(source: str, block: str | None, traits: Collection[str]) -> set[str]:
    """The damage that a spell, an item or a stat block's action is sure to deal, so that its
    mark doesn't wait for somebody to stand in it."""
    if source == "breath-weapon":
        # The type of the user's Draconic Ancestry, the first of them as the engine takes it.
        return set(sorted(t.removeprefix("dr:") for t in traits if t.startswith("dr:"))[:1])
    entries: list[Any] = [srd.lookup("spells", source), srd.lookup("items", source)]
    if block and (monster := srd.library().get_monster(block)):
        entries = [next((a for a in monster.actions if a.slug == source), None), *entries]
    entry = next((e for e in entries if e is not None), None)
    found = set()
    for activity in getattr(entry, "activities", ()):
        for part in getattr(getattr(activity, "damage", None), "parts", ()):
            # One of several is chosen as it is cast.
            if len(part.types) == 1:
                found.add(str(part.types[0]))
    return found


__all__ = ["MARKING", "MOST_AREAS", "MOST_SPOTS", "Moment", "Scorch", "Spot", "Trail", "moment"]
