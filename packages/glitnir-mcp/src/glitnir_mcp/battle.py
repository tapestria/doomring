"""Running a fight on the engine: from its stored start, to where it stands now.

A fight is its starting specs, its dice seed and the actions and rulings since; the
engine is deterministic, so playing those again gives the same fight, and a server can
stop at any point without losing one. An update that changes nothing that happened in it
loses none either: ``Battle.stands`` tells. ``kept`` spares most of that playing, and nothing
depends on it. Everything the characters don't decide (monsters' turns, Legendary
Actions, the turns of the fallen) is played here by fixed rules, and so is never stored.
"""

from __future__ import annotations

import json
import logging
import pickle  # nosec B403
import uuid
from collections.abc import AsyncIterator, Collection, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from functools import cache
from hashlib import sha256
from importlib.metadata import version
from itertools import chain, count
from pathlib import Path
from typing import Literal

import dnd5e_engine
import dnd5e_srd_data
from dnd5e_engine import (
    Adjudication,
    CombatEvent,
    CombatHandle,
    IntentRejectedError,
    LiveCombatView,
    PlayerIntent,
    ReactionOffer,
    adjudicate,
    advance_monster_turn,
    drain_pending_events,
    freeze_combat,
    get_actor_active_effects,
    get_live,
    hold_opportunity_attacks,
    release_combat,
    resolve_legendary_resistance,
    start_combat,
    submit_player_intent,
    thaw_combat,
)
from dnd5e_engine.activities.effects import takes_invisibility_away
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    ActionOutcomeText,
    AreaTargeted,
    AttackRolled,
    CombatantJoined,
    HealingApplied,
    Unconscious,
)
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.types.combat import Combatant
from nat20_bridge.encounter import sanitize_name

import glitnir_mcp
from glitnir_mcp.campaign import Command, Fight
from glitnir_mcp.kept import SHELF, Kept
from glitnir_mcp.srd import library
from glitnir_mcp.trail import Moment, Trail, moment

_LOGGER = logging.getLogger("glitnir_mcp")

# Turns nobody chose that may follow one action, before the fight counts as
# stuck: monsters and fallen characters that can no longer reach an end.
MAX_AUTOMATIC_TURNS = 200

_CANNOT_ACT = frozenset({"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"})

Decision = Literal["victory", "defeat", "stalled"]


class ReplayError(Exception):
    """A stored fight no longer plays back the way it was recorded."""


class _AskedError(Exception):
    """A Reaction nobody has answered for yet. Raised out of the engine, in the
    middle of whatever led to it."""

    def __init__(self, offer: ReactionOffer) -> None:
        super().__init__()
        self.offer = offer


@cache
def rules_version() -> str:
    """Whose rules a fight was last played by, to say why it can't go on. With a checksum of
    their files, as a server can run any commit between two versions. A running one keeps what
    it began with."""
    checksum = sha256()
    for package in (dnd5e_engine, dnd5e_srd_data, glitnir_mcp):
        for file in sorted(Path(str(package.__file__)).parent.rglob("*")):
            if file.suffix in (".py", ".json"):
                checksum.update(file.read_bytes())
    versions = map(version, ("dnd5e-engine", "dnd5e-srd-data", "glitnir-mcp"))
    return "/".join([*versions, checksum.hexdigest()[:12]])


_REFUSALS = frozenset({"cast_failed", "attack_failed", "move_failed"})

# Of what was told already, all that somebody goes back to later: a lycanthrope's curse in the
# story, and the ground that a spell fills on the page of the fight.
_LATER = (ActionOutcomeText, AreaTargeted, HealingApplied, Unconscious)


def _is_for_later(event: CombatEvent) -> bool:
    """What somebody threw is told as the fight closes."""
    return isinstance(event, _LATER) or (isinstance(event, AttackRolled) and event.thrown)


@dataclass
class _Answers:
    """The players' answers to the Reactions the fight asks about, given in order."""

    given: Sequence[bool | str]
    used: int = 0

    def __call__(self, offer: ReactionOffer) -> bool | str:
        if self.used == len(self.given):
            raise _AskedError(offer)
        self.used += 1
        return self.given[self.used - 1]


@dataclass
class Battle:
    """A fight live in the engine, for the length of one call."""

    handle: CombatHandle
    answers: _Answers
    characters: frozenset[str]
    names: dict[str, str]
    ground: GridTopology
    # The stat blocks of those whom the server plays.
    blocks: dict[str, str]
    # The fight as the last step left it, and what the steps so far left on the ground.
    moment: Moment
    trail: Trail = field(default_factory=Trail)
    # Who summoned each creature that joined, also of those that are gone.
    summoned_by: dict[str, str] = field(default_factory=dict)
    # Whether a later call may go on from here. Not from a mere look: the campaign it read can
    # be an action behind the one that is saved by now.
    keeps: bool = True
    # What the last action brought about, and what is needed later of everything before.
    events: list[CombatEvent] = field(default_factory=list)
    earlier: list[CombatEvent] = field(default_factory=list)
    stalled: bool = False
    # The fight as the last reply showed it, or None when no reply did.
    last: Moment | None = None
    # The Reaction the fight stopped to ask about. Nothing can happen in this
    # battle any more: the answer is given by playing the fight again with it.
    question: ReactionOffer | None = None
    # A reply asks for the view a hundred times, and nothing moves meanwhile.
    _seen: LiveCombatView | None = field(default=None, init=False, repr=False)

    @property
    def view(self) -> LiveCombatView:
        """The fight as it stands. Whatever moves the engine calls ``_moved`` after it."""
        if self._seen is None:
            self._seen = get_live(self.handle)
        return self._seen

    def _moved(self) -> None:
        self._seen = None

    def current(self) -> Combatant:
        view = self.view
        return view.initiative[view.current_turn_index]

    def controlled(self, view: LiveCombatView, entity_id: str) -> bool:
        """Whether the players decide this creature's turn: a character, or a
        creature a character summoned."""
        return self.summoned_by.get(entity_id, entity_id) in self.characters

    def with_the_party(self, view: LiveCombatView, entity_id: str) -> bool:
        """Whether this creature is on the players' side: a character, an ally, or what
        one of them summoned."""
        return self.summoned_by.get(entity_id, entity_id) in view.party_ids

    def stands(self) -> str:
        """A fingerprint of what the players know of the fight as it stands. After an update the
        same one means that it plays back as it was told, and can go on by the new rules. So the
        dice to come aren't in it. Whatever changes here closes every fight that is open."""
        view, asked = self.view, self.question
        everyone = [
            {
                "who": c.entity_id,
                "initiative": c.initiative,
                "hp": view.tracked_hp.get(c.entity_id),
                "temp_hp": view.tracked_temp_hp.get(c.entity_id, 0),
                "place": view.actor_zone.get(c.entity_id),
                "alive": c.is_alive,
                "death_saves": c.death_saves,
                "conditions": sorted(view.active_conditions.get(c.entity_id, ())),
                "effects": sorted(e.id for e in get_actor_active_effects(self.handle, c.entity_id)),
                "left": [c.action_available, c.bonus_action_available, c.reaction_available],
                "movement": c.movement_remaining,
                "slots": view.spell_slots_by_entity.get(c.entity_id),
                "pact_slots": view.pact_slots_by_entity.get(c.entity_id),
                "uses": view.custom_counters_by_entity.get(c.entity_id),
                "form": form.form_slug if (form := view.transformations.get(c.entity_id)) else None,
            }
            for c in view.initiative
        ]
        known = {
            "round": view.round_number,
            "turn": view.current_turn_index,
            "attacks": view.turn.attacks_remaining,
            "everyone": everyone,
            "knocked_out": sorted(view.knocked_out_ids),
            "constructs": sorted(
                [c.owner_id, c.spell_id, c.zone_id] for c in view.constructs.values()
            ),
            "grounds": [[g.owner_id, g.spell_id, g.cells] for g in view.grounds],
            "asked": asked and [asked.reactor_id, asked.trigger, asked.spell_id, asked.feature_id],
        }
        return sha256(json.dumps(known, sort_keys=True).encode()).hexdigest()

    def outlined(self, entity_id: str) -> bool:
        """Whether a spell such as Faerie Fire is on this creature, so that being Invisible
        gives it nothing."""
        return any(map(takes_invisibility_away, get_actor_active_effects(self.handle, entity_id)))

    def decision(self) -> Decision | None:
        """How the fight ended, or ``None`` while it goes on."""
        view = self.view
        out = view.dead_ids | view.knocked_out_ids
        down = [c for c in view.initiative if view.tracked_hp.get(c.entity_id, 0) <= 0]
        if view.encounter_ids <= out | {c.entity_id for c in down}:
            return "victory"
        stable = {c.entity_id for c in down if DeathSaveState.from_dict(c.death_saves).is_stable}
        if view.party_ids <= out | stable:
            return "defeat"
        return "stalled" if self.stalled else None

    def collect(self) -> list[CombatEvent]:
        """Take what the engine just reported."""
        self._moved()
        events = drain_pending_events(self.handle)
        for event in events:
            if isinstance(event, CombatantJoined):
                self.names[event.entity_id] = self._free_name(sanitize_name(event.name))
                self.summoned_by[event.entity_id] = event.origin_caster_id
        now = moment(self.view)
        self.trail.follow(
            events,
            self.moment,
            now,
            ground=self.ground,
            heroes=self.characters,
            blocks=self.blocks,
        )
        self.moment = now
        self.events += events
        return events

    def _free_name(self, name: str) -> str:
        """``name``, with a number when somebody in the fight is called so already."""
        taken = {self.names.get(creature.entity_id) for creature in self.view.initiative}
        numbered = (f"{name} {number}" for number in count(2))
        return next(one for one in chain([name], numbered) if one not in taken)

    def told(self, count: int) -> None:
        """The first ``count`` of the ``events`` are no news any more."""
        self.earlier += [event for event in self.events[:count] if _is_for_later(event)]
        del self.events[:count]

    def begin(self) -> None:
        """A new step of the fight. The last reply told all that came before."""
        self.told(len(self.events))
        self.last = self.moment

    def shows_the_same_map(self) -> bool:
        """Whether everyone who is still there stands where the last reply had them, in the same
        round. A long chat loses sight of a map that is never drawn again."""
        last, now = self.last, self.moment
        return (
            last is not None
            and last.round == now.round
            and now.standing().items() <= last.standing().items()
        )

    def nobody_fell(self) -> bool:
        """Whether everyone whom the last reply had standing in the fight still is."""
        return (
            self.last is not None and self.last.standing().keys() <= self.moment.standing().keys()
        )

    async def act(self, command: Command) -> None:
        """One action of a character, then every turn nobody has to choose.
        ``events`` holds what this one brought about."""
        self.begin()
        with self._until_asked():
            await submit_player_intent(self.handle, command.actor, command.intent)
            self.collect()
            await self._play_out()

    async def rule(self, ruling: Adjudication) -> None:
        """A change the assistant decided. It takes no turn, but may leave the
        current creature unable to go on with its own."""
        self.begin()
        with self._until_asked():
            adjudicate(self.handle, ruling)
            self.collect()
            await self._play_out()

    @contextmanager
    def _until_asked(self) -> Iterator[None]:
        try:
            yield
        except _AskedError as asked:
            self.collect()
            self.question = asked.offer
        finally:
            self._moved()

    def hold_back(self, who: Collection[str] | None) -> None:
        """Whichever characters make no Opportunity Attacks from here on; ``None`` when
        nobody said anything here."""
        for character in self.characters if who is not None else ():
            hold_opportunity_attacks(self.handle, character, hold=character in (who or ()))
        self._moved()

    async def play(self, fight: Fight, steps: range) -> None:
        """Steps the engine once accepted."""
        for place in steps:
            self.hold_back(fight.holding.get(place))
            command = fight.commands[place]
            if self.question is not None:
                raise ReplayError("a Reaction is asked about before the last action")
            if isinstance(command, Adjudication):
                await self.rule(command)
                continue
            await self.act(command)
            if self.refused():
                raise ReplayError(f"{command.intent.intent_type} is refused now")

    def keep(self, fight: Fight, steps: int) -> None:
        """Let a later call go on from here, the first ``steps`` commands of ``fight``. Not
        when it stopped in the middle of one to ask: the answer needs the state before."""
        if self.question is not None or not self.keeps:
            return
        rest = (
            *(self.names, self.summoned_by),
            *(self.events, self.earlier, self.stalled, self.trail),
        )
        try:
            frozen = pickle.dumps((freeze_combat(self.handle), rest), pickle.HIGHEST_PROTOCOL)
        except Exception as exc:  # noqa: BLE001  # pickling may raise any, and the record is enough
            _LOGGER.warning("a fight can't be kept in memory: %s", type(exc).__name__)
            return
        SHELF.keep(fight, steps, self.answers.used, frozen)

    def refused(self) -> bool:
        """Whether the engine turned the last action down with an event."""
        return bool(self.events) and all(event.type in _REFUSALS for event in self.events)

    async def _play_out(self) -> None:
        for _ in range(MAX_AUTOMATIC_TURNS):
            if self.decision() is not None:
                return
            view, actor = self.view, self.current()
            if self.controlled(view, actor.entity_id):
                if _can_act(view, actor):
                    return
                await submit_player_intent(
                    self.handle, actor.entity_id, PlayerIntent(intent_type="pass")
                )
            else:
                await advance_monster_turn(self.handle)
            self.collect()
        self.stalled = True


def _can_act(view: LiveCombatView, actor: Combatant) -> bool:
    conditions = view.active_conditions.get(actor.entity_id, set())
    return (
        actor.is_alive
        and view.tracked_hp.get(actor.entity_id, 0) > 0
        and not (conditions & _CANNOT_ACT)
    )


def _ready_legendary_resistance(battle: Battle) -> None:
    """A monster with Legendary Resistance uses it on each save it fails, while
    uses last. The engine takes that decision ahead of the save, and gives it to foes
    alone."""
    for monster_id, uses in battle.view.legendary_resistances_by_entity.items():
        if monster_id not in battle.view.encounter_ids:
            continue
        for _ in range(uses):
            resolve_legendary_resistance(battle.handle, monster_id)


@contextmanager
def _released_on_error(handle: CombatHandle) -> Iterator[None]:
    try:
        yield
    except BaseException:
        release_combat(handle)
        raise


def _seated(fight: Fight, handle: CombatHandle, answers: _Answers, *, keeps: bool) -> Battle:
    return Battle(
        handle=handle,
        answers=answers,
        characters=frozenset(member.entity_id for member in fight.party),
        names={member.entity_id: member.name for member in fight.party}
        | {foe.entity_id: foe.name for foe in fight.foes},
        ground=GridTopology(fight.scene),
        blocks={
            f.entity_id: f.monster_template_slug for f in fight.foes if f.monster_template_slug
        },
        moment=moment(get_live(handle)),
        keeps=keeps,
    )


async def _from_its_start(fight: Fight, *, keeps: bool) -> Battle:
    answers = _Answers(fight.answers)
    started = await start_combat(
        session_id=f"mcp:{uuid.uuid4().hex}",
        party=[
            member.model_copy(
                update={"ac_on_top": fight.on_top.get(member.entity_id)},
                deep=True,
            )
            for member in fight.party
        ],
        encounter=[
            foe.model_copy(
                update={
                    "like_a_character": foe.entity_id in fight.spared,
                    "uses_spent": fight.used.get(foe.entity_id, {}),
                },
                deep=True,
            )
            for foe in fight.foes
        ],
        grid_scene=fight.scene,
        rng_seed=fight.seed,
        active_effects=[effect.model_copy(deep=True) for effect in fight.effects],
        choose_reaction=answers,
        plays_legendary_actions=True,
        hide_takes_action=True,
    )
    with _released_on_error(started.handle):
        battle = _seated(fight, started.handle, answers, keeps=keeps)
        # The engine hands the opening events back and queues them as well.
        battle.collect()
        _ready_legendary_resistance(battle)
        with battle._until_asked():
            await battle._play_out()
        if fight.commands:
            # The last action may stop at a question. Its answer goes on from before it.
            last = len(fight.commands) - 1
            await battle.play(fight, range(last))
            battle.keep(fight, last)
            await battle.play(fight, range(last, last + 1))
        battle.keep(fight, len(fight.commands))
        battle.hold_back(fight.holding.get(len(fight.commands)))
    return battle


async def _from_memory(fight: Fight, kept: Kept, *, keeps: bool) -> Battle:
    answers = _Answers(fight.answers, kept.answers)
    # Bytes that ``Battle.keep`` made in this very process.
    combat, rest = pickle.loads(kept.battle)  # nosec B301
    handle = thaw_combat(combat, choose_reaction=answers)
    with _released_on_error(handle):
        battle = _seated(fight, handle, answers, keeps=keeps)
        battle.names, battle.summoned_by, *rest = rest
        battle.events, battle.earlier, battle.stalled, battle.trail = rest
        if kept.steps < len(fight.commands):
            await battle.play(fight, range(kept.steps, len(fight.commands)))
            battle.keep(fight, len(fight.commands))
        battle.hold_back(fight.holding.get(len(fight.commands)))
    return battle


async def _battle(fight: Fight, *, keeps: bool) -> Battle:
    if kept := SHELF.find(fight):
        try:
            return await _from_memory(fight, kept, keeps=keeps)
        except Exception as exc:  # noqa: BLE001  # whatever is wrong with a copy, the record is enough
            _LOGGER.warning("a fight kept in memory can't go on: %s", type(exc).__name__)
    try:
        return await _from_its_start(fight, keeps=keeps)
    except IntentRejectedError as exc:
        raise ReplayError(str(exc)) from exc
    except Exception as exc:  # what other rules recorded can break these anywhere
        if isinstance(exc, ReplayError) or fight.rules == rules_version():
            raise
        _LOGGER.warning("a fight from before an update can't go on: %s", type(exc).__name__)
        raise ReplayError(type(exc).__name__) from exc


@asynccontextmanager
async def replayed(fight: Fight, *, keeps: bool = True) -> AsyncIterator[Battle]:
    """``fight`` played up to its last stored action, open for one more. With ``keeps``, the
    next call goes on from there.

    ``Battle.events`` holds the opening of a fight with no action yet. Raises
    ``ReplayError`` when the engine refuses an action it once accepted."""
    library()  # the engine reads the same entries
    battle = await _battle(fight, keeps=keeps)
    try:
        yield battle
    finally:
        release_combat(battle.handle)


__all__ = [
    "Battle",
    "Decision",
    "ReplayError",
    "replayed",
    "rules_version",
]
