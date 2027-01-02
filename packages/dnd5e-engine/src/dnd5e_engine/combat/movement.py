"""Walking, Opportunity Attacks and teleports."""

from __future__ import annotations

import itertools
import random
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any, cast

from dnd5e_srd_data.schema.common import AttackActivity
from dnd5e_srd_data.schema.item import Weapon, WeaponProperty
from dnd5e_srd_data.schema.monster import Monster, MonsterAction

from dnd5e_engine.activities.attack import expected_weapon_damage
from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.forced_movement import FORCED_MOVEMENT_RIDERS
from dnd5e_engine.activities.monster_actions import resolved_activities
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.combat.aiming import (
    _companion_cell,
    _synthesize_attack_from_weapon,
    _teleport_of,
    _wielded,
)
from dnd5e_engine.combat.brutal_strike import OFF_BALANCE
from dnd5e_engine.combat.context import _NO_SPELL, _enchanted_weapon, _pc_attack_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import _own_way_out
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_planning import (
    _formula_error,
    _knocked_out_unasked,
    _monster_act_refused,
    _monster_is_fleeing,
    _refuse_act,
    _scratch_context_args,
    _synthesize_attack_from_legacy_fields,
)
from dnd5e_engine.combat.names import _ADDLED_EFFECT_ID, _UNARMED_STRIKE
from dnd5e_engine.combat.pushes import push_combatant
from dnd5e_engine.combat.reactions import _drain_targeted_reactions
from dnd5e_engine.combat.riders import (
    _break_hide,
    _consume_attack_roll_grants,
    _fold_mastery_procs,
    _record_savage_attacker_spent,
    _record_sneak_attack_spent,
)
from dnd5e_engine.combat.roster import (
    BURNING,
    _current_actor,
    _current_stat_block_slug,
    _effective_speed,
    _find_combatant,
    _live_effect,
    _turned_by,
    _update_combatant,
)
from dnd5e_engine.combat.run import _fold_resolution_outcome
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.targeting import (
    _affordable_prefix,
    _areas_against,
    _cell_feared,
    _combatant_can_see,
    _condition_source_entity,
    _id_reaches,
    _in_range_with_los,
    _is_enemy,
    _movement_by_cell,
    _occupied_cells,
    _spaces_in_the_way,
    _spares_turned,
    _step_is_told,
    _walks_all,
    _weapon_melee_reach_ft,
)
from dnd5e_engine.events import (
    ActorMoved,
    CombatantMoved,
    CombatEvent,
    ConditionRemoved,
    IntentSubmitted,
    MoveFailed,
    SaveRolled,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.spatial import GridTopology, SpatialTopology, parse_cell
from dnd5e_engine.specs import PartyMemberSpec
from dnd5e_engine.types.combat import Combatant


def _apply_forced_movement_riders(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent, pre_event_count: int
) -> None:
    """After a cast resolves, apply the spell's typed forced-movement rider to
    every target whose save against the SPELL failed (trigger ``failed_save``).

    Only the FIRST ``SaveRolled`` per target in this resolution's event slice
    is the spell's own save: the damage can trigger a later one (Undead
    Fortitude's Constitution save), and a target that SAVED against the spell
    must not be shoved because of it. The save resolver always emits before
    ``DamageApplied``, so "first per target" is well defined; keying on it also
    caps each target at one push.

    Pushes happen after all saves/damage so the rider never perturbs the
    seeded roll order."""
    rider = FORCED_MOVEMENT_RIDERS.get(intent.spell_id or "")
    if rider is None or rider.trigger != "failed_save" or rider.direction != "away_from_caster":
        return
    origin_cell = live.actor_zone.get(caster.entity_id)
    if origin_cell is None:
        return
    seen: set[str] = set()
    for ev in list(live.event_log[pre_event_count:]):
        if not isinstance(ev, SaveRolled) or ev.target_id in seen:
            continue
        seen.add(ev.target_id)
        if not ev.succeeded:
            push_combatant(live, ev.target_id, origin_cell, rider.distance_ft)


def _path_total_distance(
    topology: SpatialTopology, path: Sequence[str], *, slow: Collection[str] = ()
) -> int | None:
    """Sum a shortest-path's edge distances; ``None`` if any step is missing.

    ``path`` is the cell sequence ``shortest_path`` returns (``path[0]``
    is the start). A one-element or empty path costs ``0``.
    """
    if len(path) < 2:
        return 0
    total = 0
    for a, b in itertools.pairwise(path):
        step = topology.edge_distance(a, b, slow=slow)
        if step is None:
            return None
        total += step
    return total


def _plan_flee_route(
    grid: GridTopology,
    start: str,
    threat_cells: Collection[str],
    budget_ft: int,
    *,
    enemy_cells: Collection[str],
    occupied_cells: Collection[str],
    slow_cells: Collection[str] = (),
    away_from: Collection[str] = (),
    budget_at: Callable[[str], int] | None = None,
) -> list[str] | None:
    """The route a fleeing monster standing on ``start`` walks to get as far
    from its threats as ``budget_ft`` allows (``route[0]`` is ``start``), or
    ``None`` when it holds: cornered, out of movement, or nowhere farther.
    ``away_from`` and ``budget_at`` are ``GridTopology.reachable_cells``'s.
    Monster AI, DM-adjudicated rather than SRD text; it draws no dice.

    The candidates are the cells ``GridTopology.reachable_cells`` reaches
    without entering an enemy's space, except ``start`` and any cell a
    creature stands on (SRD 5.2: "You can't willingly end a move in a space
    occupied by another creature"). A candidate scores its Chebyshev distance
    to the NEAREST threat, the same measure as reach, and only a cell that
    scores above ``start`` qualifies. The best has the highest score, then
    the cheapest route, then the lowest ``(column, row)`` compared as
    integers (the string ``"10,0"`` sorts before ``"2,0"``).
    """

    def nearest_threat_ft(cell: str) -> int:
        return min(grid.distance_ft(cell, threat) or 0 for threat in threat_cells)

    reached = grid.reachable_cells(
        start,
        budget_ft,
        avoid=enemy_cells,
        slow=slow_cells,
        away_from=away_from,
        budget_at=budget_at,
    )
    occupied = set(occupied_cells)
    baseline = nearest_threat_ft(start)
    candidates = [
        (-score, cost, parse_cell(cell), cell)
        for cell, (cost, _previous) in reached.items()
        if cell != start and cell not in occupied and (score := nearest_threat_ft(cell)) > baseline
    ]
    if not candidates:
        return None
    route = [min(candidates)[3]]
    while (previous := reached[route[-1]][1]) is not None:
        route.append(previous)
    return route[::-1]


@dataclass(frozen=True)
class _ClosingRoute:
    """A monster's planned closing walk: the cells to walk (``route[0]`` is its
    own cell; a one-cell route stays put) and, when the walk needs a Dash, the
    doubled movement budget the Dash grants."""

    route: list[str]
    dashed_budget: int | None


def _plan_closing_route(
    live: _LiveCombat, mover: Combatant, target_zone: str, range_ft: int
) -> _ClosingRoute:
    """The walk that brings ``mover`` within ``range_ft`` of ``target_zone``,
    with line of sight, on a free cell. Monster AI, DM-adjudicated; it draws no
    dice. SRD 5.2 Moving Around Other Creatures: "You can't willingly end a
    move in a space occupied by another creature." Whose spaces it
    may pass on the way is ``_spaces_in_the_way``'s.

    Two kinds of destination, tried in this order:

    1. The route stop: on the cheapest route to the target (every enemy's
       space avoided but the target's own), the first cell in range, when no
       creature stands on it. Whenever nothing is in the way this is the walk
       that ignores occupancy, cell for cell.
    2. The cheapest free cell in range by movement cost (difficult terrain
       counted), then the lowest ``(column, row)`` compared as integers.

    Each is tried first within the movement left, so a walk that reaches range without a
    Dash never takes one; then, when the Action is available and the effective Speed is
    above 0, within the movement a Dash grants (priced to the destination, not to the
    target's own cell). When neither fits, the mover walks the route as far as its
    movement goes and stops on the last free cell of it, without a Dash, its attack left
    for a later turn. Where no route leads to the target itself, and always on ground of
    different heights, that route leads to the cheapest cell in range, however far: an
    archer finds the gap it can shoot through, and a foe on a ledge can be in reach from
    its foot, with the way up to it far away or missing. A free cell comes first, then
    one that a creature stands on, which may move on. When an enemy's space bars every
    way, it comes up to that enemy; with no way at all it stays where it is. A creature
    too slow for the first free cell of its route (over a body, in a bog) Dashes there,
    or else goes round the bodies: it would stand before them for good.

    No step brings a Frightened mover nearer to what it fears (``_cell_feared``).
    """
    mover_id = mover.entity_id
    start = live.actor_zone[mover_id]
    grid = live.topology
    enemy_cells, slow = _spaces_in_the_way(live, mover_id)
    occupied = _occupied_cells(live, exclude=(mover_id,))
    movement = mover.movement_remaining
    speed = _effective_speed(mover, live)
    by_cell = _movement_by_cell(live, mover)
    dashed_by_cell = None if by_cell is None else _movement_by_cell(live, mover, dashing=True)
    feared = _cell_feared(live, mover)

    def way(avoid: Collection[str], slow: Collection[str] = ()) -> list[str]:
        return grid.shortest_path(
            start, target_zone, avoid=avoid, slow=slow, never_nearer_to=feared
        )

    def in_range(cell: str) -> bool:
        return _in_range_with_los(grid, cell, target_zone, range_ft)

    def cheapest_cell(
        budget_ft: int,
        taken: Collection[str] = occupied,
        budget_at: Callable[[str], int] | None = None,
    ) -> list[str] | None:
        reached = grid.reachable_cells(
            start,
            budget_ft,
            avoid=enemy_cells,
            slow=slow,
            away_from=() if feared is None else (feared,),
            budget_at=budget_at,
        )
        free = sorted(
            (cost, parse_cell(cell), cell)
            for cell, (cost, _previous) in reached.items()
            if cell not in taken
        )
        nearest = next((cell for _, _, cell in free if in_range(cell)), None)
        if nearest is None:
            return None
        route = [nearest]
        while (previous := reached[route[-1]][1]) is not None:
            route.append(previous)
        return route[::-1]

    path = way(enemy_cells - {target_zone}, slow)
    stop = next((i for i in range(1, len(path)) if in_range(path[i])), None)
    stop_cost = (
        _path_total_distance(grid, path[: stop + 1], slow=slow)
        if stop is not None and path[stop] not in occupied
        else None
    )
    to_stop = path[: stop + 1] if stop is not None and stop_cost is not None else None
    if to_stop is not None and _walks_all(grid, to_stop, slow, movement, by_cell):
        return _ClosingRoute(to_stop, None)
    if (route := cheapest_cell(movement, budget_at=by_cell)) is not None:
        return _ClosingRoute(route, None)
    if mover.action_available and speed > 0:
        if to_stop is not None and _walks_all(
            grid, to_stop, slow, movement + speed, dashed_by_cell
        ):
            return _ClosingRoute(to_stop, movement + speed)
        if (route := cheapest_cell(movement + speed, budget_at=dashed_by_cell)) is not None:
            return _ClosingRoute(route, movement + speed)
    if grid.has_heights or not path:
        path = (
            cheapest_cell(sys.maxsize)
            or cheapest_cell(sys.maxsize, ())
            or [*itertools.takewhile(lambda cell: cell not in enemy_cells, way(()))]
        )
    walked = _free_prefix(grid, path, movement, occupied, slow, by_cell)
    if len(walked) < 2 and len(path) > 1:
        if mover.action_available:
            dashed = _free_prefix(grid, path, movement + speed, occupied, slow, dashed_by_cell)
            if len(dashed) > 1:
                return _ClosingRoute(dashed, movement + speed)
        round_bodies = way((enemy_cells | slow) - {target_zone})
        walked = _free_prefix(grid, round_bodies, movement, occupied, slow, by_cell)
    return _ClosingRoute(walked, None)


def _free_prefix(
    grid: GridTopology,
    path: Sequence[str],
    budget_ft: int,
    occupied: Collection[str],
    slow: Collection[str],
    budget_at: Callable[[str], int] | None,
) -> list[str]:
    """``_affordable_prefix`` cut back to its last cell no creature stands on
    (``path[0]``, the mover's own cell, always qualifies). ``[]`` for an empty
    path."""
    walked = _affordable_prefix(grid, path, slow, budget_ft, budget_at) if path else []
    while len(walked) > 1 and walked[-1] in occupied:
        walked.pop()
    return walked


def _take_walk_step(live: _LiveCombat, mover_id: str, next_cell: str) -> bool:
    """One step of a monster's walk (the closing walk, the flee walk): fire the
    opportunity attacks it provokes, then pay the step out of
    ``movement_remaining``, move, and emit its own ``ActorMoved``.

    Returns ``False``, without moving, when the walk ends here instead: the
    step is illegal or no longer affordable (an opportunity attack's rider can
    cut the budget), or an opportunity attack stopped the mover
    (``_walk_must_stop``)."""
    mover = _find_combatant(live, mover_id)
    from_cell = live.actor_zone.get(mover_id)
    if mover is None or from_cell is None:
        return False
    slow = _spaces_in_the_way(live, mover_id)[1]
    step_distance = live.topology.edge_distance(from_cell, next_cell, slow=slow)
    if step_distance is None or mover.movement_remaining < step_distance:
        return False
    if _fire_opportunity_attacks_on_step(
        live, mover_id=mover_id, from_cell=from_cell, to_cell=next_cell
    ):
        return False
    mover = _find_combatant(live, mover_id)
    if mover is None or mover.movement_remaining < step_distance:
        return False
    _update_combatant(live, mover_id, movement_remaining=mover.movement_remaining - step_distance)
    live.actor_zone[mover_id] = next_cell
    upright = "prone" not in active_condition_names(mover.conditions)
    in_areas = bool(live.lasting_areas)
    _emit(
        live,
        ActorMoved(
            actor_id=mover_id, from_zone=from_cell, to_zone=next_cell, distance_ft=step_distance
        ),
    )
    return not (in_areas and _walk_must_stop(live, mover_id, upright=upright))


def _walk_path(
    live: _LiveCombat,
    mover_id: str,
    path: Sequence[str],
    *,
    goes_on: Callable[[], object] = lambda: True,
) -> None:
    """Walk ``mover_id`` along ``path`` (``path[0]`` is its own cell) one
    ``_take_walk_step`` at a time, stopping at the first step that can't be
    taken, or once ``goes_on`` no longer holds. Both monster walks use it: the flee
    route and the closing route (``_plan_closing_route``)."""
    for next_cell in path[1:]:
        if not _take_walk_step(live, mover_id, next_cell) or not goes_on():
            return


def _execute_flee_retreat(
    live: _LiveCombat, monster: Combatant, enemies: Sequence[Combatant]
) -> None:
    """A fleeing monster spends its movement getting away from ``enemies``,
    every living enemy it would otherwise attack (a charmer excluded): the
    route ``_plan_flee_route`` picks, walked by ``_walk_path``. Fleeing takes
    no Disengage or Dash, so each step out of an enemy's reach provokes its
    opportunity attack. Monster-AI plumbing (DM-adjudicated, not SRD text):
    ``_monster_is_fleeing`` decides the monster wants to get away; this gives
    that decision teeth. A monster with nowhere farther to go stays.
    """
    threat_cells = [
        cell for enemy in enemies if (cell := live.actor_zone.get(enemy.entity_id)) is not None
    ]
    if threat_cells:
        _walk_away(live, monster, threat_cells)


def _walk_away(
    live: _LiveCombat,
    monster: Combatant,
    threat_cells: Sequence[str],
    *,
    never_nearer: bool = False,
    goes_on: Callable[[], object] = lambda: True,
) -> None:
    """Spend ``monster``'s movement to get as far from ``threat_cells`` as it goes
    (``_plan_flee_route``), for as long as ``goes_on`` holds; with ``never_nearer``
    without a step that brings it closer to one of them, and never with one closer to
    what it fears."""
    start = live.actor_zone.get(monster.entity_id)
    if start is None:
        return
    barred, slow = _spaces_in_the_way(live, monster.entity_id)
    feared = _cell_feared(live, monster)
    dreaded = [*(threat_cells if never_nearer else ()), *([feared] if feared is not None else [])]
    route = _plan_flee_route(
        live.topology,
        start,
        threat_cells,
        monster.movement_remaining,
        enemy_cells=barred,
        occupied_cells=_occupied_cells(live, exclude=(monster.entity_id,)),
        slow_cells=slow,
        away_from=dreaded,
        budget_at=_movement_by_cell(live, monster),
    )
    if route is not None:
        _walk_path(live, monster.entity_id, route, goes_on=goes_on)


def _apply_monster_flee_stance(
    live: _LiveCombat, current: Combatant, enemies: Sequence[Combatant]
) -> Combatant:
    """Persist ``Combatant.has_fled`` across turns.

    A live, conscious monster over the flee threshold (``_monster_is_fleeing``)
    that is not Incapacitated (SRD 5.2: "You can't take any action, Bonus
    Action, or Reaction"; an Incapacitated monster takes no flee stance at
    all) spends its movement retreating (``_execute_flee_retreat``), first trying to
    escape what holds it (``_escape_hold``), and is marked
    ``has_fled=True`` whether or not that moved it: the flag records the monster's
    STANCE this turn. One at bay, that could get no farther from an enemy beside it,
    turns to fight and hasn't fled. A live, conscious monster that is NOT
    fleeing this turn — including one healed back above the threshold after
    an earlier flee — is marked ``has_fled=False``, so ``_derive_ended_reason``'s
    "every living foe has fled" check reflects current stance rather than a
    stale flag. Dead/unconscious monsters take no turn and are left
    untouched either way.

    Returns the (possibly replaced, per ``model_copy``) ``Combatant`` so the
    caller's ``current`` stays in sync with ``live.initiative``.
    """
    from dnd5e_engine.combat.unarmed import _escape_hold  # cycle

    if not (current.is_alive and current.hp_current > 0):
        return current
    fleeing = _monster_is_fleeing(current) and not conditions_block_actions(
        active_condition_names(current.conditions)
    )
    if fleeing:
        start = live.actor_zone.get(current.entity_id)
        hold = _own_way_out(live, current)
        # Flames hold nobody back.
        tried = hold is not None and hold.way.spell_id != BURNING and _escape_hold(live, current)
        _execute_flee_retreat(live, _find_combatant(live, current.entity_id) or current, enemies)
        current = next(c for c in live.initiative if c.entity_id == current.entity_id)
        at_bay = (
            not tried
            and _still_acting(live, current.entity_id) is not None
            and live.actor_zone.get(current.entity_id) == start
            and any(_id_reaches(live, current.entity_id, enemy.entity_id, 5) for enemy in enemies)
        )
        fleeing = not at_bay
    _update_combatant(live, current.entity_id, has_fled=fleeing)
    return _find_combatant(live, current.entity_id) or current


def _stand_monster_up(live: _LiveCombat, current: Combatant, *, turned: bool = False) -> Combatant:
    """A Prone creature the engine plays rights itself as its turn begins, when
    it can act, or is ``turned`` and runs, and has the movement
    (``_handle_stand_up`` states the rule). On
    its feet it attacks without the Disadvantage of Prone and walks as far on
    the movement left as it would have crawled on all of it. Emits
    ``ConditionRemoved`` alone: the turn's one ``IntentSubmitted`` names what it
    came to. Returns ``current`` as it is now."""
    names = active_condition_names(current.conditions)
    speed = _effective_speed(current, live)
    if (
        "prone" not in names
        or not current.is_alive
        or current.hp_current <= 0
        or (conditions_block_actions(names) and not turned)
        or speed == 0
        or current.movement_remaining < speed // 2
    ):
        return current
    _update_combatant(
        live, current.entity_id, movement_remaining=current.movement_remaining - speed // 2
    )
    _emit(live, ConditionRemoved(target_id=current.entity_id, condition="prone"))
    return _current_actor(live)


def _apply_teleport(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, activities: Sequence[Any]
) -> None:
    """Move the actor, and its companion, where ``_teleport_failure`` found that
    they can go. It costs no movement and provokes no Opportunity Attack."""
    teleport, cell = _teleport_of(intent, activities), intent.target_zone_id
    if teleport is None or cell is None:
        return
    travelers = {current.entity_id: cell}
    if teleport.takes_a_companion and intent.target_id not in (None, current.entity_id):
        companion = intent.target_id or ""
        beside = _companion_cell(live, (current.entity_id, companion), cell)
        travelers[companion] = cast(str, beside)
    left = {traveler: live.actor_zone[traveler] for traveler in travelers}
    # Both arrive before either is told of: a grapple between them holds.
    live.actor_zone.update(travelers)
    for traveler, there in travelers.items():
        _emit(
            live,
            CombatantMoved(
                actor_id=traveler,
                from_zone=left[traveler],
                to_zone=there,
                distance_ft=live.topology.distance_ft(left[traveler], there) or 0,
                forced=False,
            ),
        )


def _run_from_turners(live: _LiveCombat, creature: Combatant) -> None:
    """SRD 5.2 Turn Undead: "For that duration, it tries to move as far from you as it can
    on its turns", on its feet if it can. Frightened, it "can't willingly move closer to
    the source of fear", by no step of the way. Damage on the way, as in another cleric's
    Spirit Guardians, ends the turning and the run."""
    creature = _stand_monster_up(live, creature, turned=True)
    cells = [c for t in _turned_by(live, creature.entity_id) if (c := live.actor_zone.get(t))]
    if not cells:
        return
    _walk_away(
        live,
        creature,
        cells,
        never_nearer=True,
        goes_on=lambda: _turned_by(live, creature.entity_id),
    )


def _handle_move(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 §Movement and Position — move ``current`` to ``target_zone_id``
    along the cheapest legal route (``shortest_path``), paying each leg's
    ``edge_distance`` (difficult terrain doubles) out of ``movement_remaining``.
    An accepted move emits ``IntentSubmitted``, then one ``ActorMoved`` for each
    uninterrupted run of steps (see below). Movement does NOT end the turn.

    Rejections (``MoveFailed``, nothing mutated): ``not_adjacent`` — no
    destination / untracked position / destination is the current cell (the
    legacy reason is retained for hosts); ``occupied`` — "You can't willingly
    end a move in a space occupied by another creature"; ``blocked_path`` —
    the destination is adjacent, the direct step crosses a wall or cuts a
    blocked corner, and no route goes around (a detour that exists is walked
    and priced like any other route); ``unreachable`` — no legal route (whose spaces bar the
    way is ``_spaces_in_the_way``'s); ``insufficient_movement`` — the
    whole route costs more than the remaining budget, and nothing moves;
    ``frightened`` — SRD 5.2 Frightened: "You can't willingly move closer to
    the source of fear" (C16b): no route the mover can pay for avoids every
    step closer to the living source of its fear (``_cell_feared``).

    Every opportunity attack a step provokes, from either side, fires before
    the mover leaves its cell (``_fire_opportunity_attacks_on_step``). A step
    that provokes closes the ``ActorMoved`` run walked so far, so the attack
    lands between two events, and so does one that brings somebody into or out of
    an Emanation (``_follow_areas``). A mover an attack stops (0 HP, Speed 0, gone)
    stays on the cell it was leaving; a mover an attack pushes stops where
    the push leaves it, keeping its unspent movement.
    """
    actor_id = current.entity_id
    # SRD 5.2 "Speed 0. Your Speed is 0 and can't increase." (Grappled /
    # Restrained / Paralyzed / Petrified / Unconscious) and Exhaustion's
    # ``-5 ft x level``: a creature whose effective Speed is 0 cannot move at
    # all — distinct from ``insufficient_movement`` (budget spent this turn).
    if _effective_speed(current, live) == 0:
        _emit(live, MoveFailed(actor_id=actor_id, reason="speed_zero"))
        return
    destination = intent.target_zone_id
    start_zone = live.actor_zone.get(actor_id)
    if destination is None or start_zone is None or destination == start_zone:
        _emit(live, MoveFailed(actor_id=actor_id, reason="not_adjacent"))
        return
    # SRD §Moving Around Other Creatures — a move may not END in another
    # creature's space, ally or enemy alike.
    if destination in _occupied_cells(live, exclude=(actor_id,)):
        _emit(live, MoveFailed(actor_id=actor_id, reason="occupied"))
        return
    barred, slow = _spaces_in_the_way(live, actor_id)
    path = live.topology.shortest_path(start_zone, destination, avoid=barred, slow=slow)
    if not path:
        # Adjacency alone doesn't guarantee a legal step — a wall crossing the
        # segment or a diagonal cutting a blocked corner yields None from
        # edge_distance (SRD 5.2 "Corners"); with no way around either, the
        # refusal names the blocked step.
        blocked_step = (
            live.topology.is_adjacent(start_zone, destination)
            and live.topology.edge_distance(start_zone, destination) is None
        )
        _emit(
            live,
            MoveFailed(actor_id=actor_id, reason="blocked_path" if blocked_step else "unreachable"),
        )
        return
    # "To enter a square, you must have enough movement left to pay for
    # entering" — the whole route is priced up front so a rejection is atomic.
    harm = _areas_against(live, actor_id)
    if not harm.isdisjoint(path[1:-1]):
        # Of two ways as long, the one that comes into no Emanation.
        round_it = live.topology.shortest_path(
            start_zone, destination, avoid=barred | harm, slow=slow
        )
        cost = _path_total_distance(live.topology, path, slow=slow)
        if round_it and _path_total_distance(live.topology, round_it, slow=slow) == cost:
            path = round_it
    by_cell = _movement_by_cell(live, current)
    budget_ft = current.movement_remaining
    if not _walks_all(live.topology, path, slow, budget_ft, by_cell):
        # Where an Emanation halves its Speed, a longer way round it can be the shorter.
        path = (
            live.topology.shortest_path(
                start_zone, destination, avoid=barred, slow=slow, budget_at=by_cell
            )
            if by_cell is not None
            else []
        )
    if not path:
        _emit(live, MoveFailed(actor_id=actor_id, reason="insufficient_movement"))
        return
    # SRD 5.2 Frightened: "You can't willingly move closer to the source of
    # fear." (C16b) — checked before any budget is spent or opportunity
    # attack fires, so a rejection here is as atomic as the ones above.
    feared = _cell_feared(live, current)
    if feared is not None:
        path = live.topology.shortest_path(
            start_zone,
            destination,
            avoid=barred,
            slow=slow,
            never_nearer_to=feared,
            budget_at=by_cell,
        )
        if not path or not _walks_all(live.topology, path, slow, budget_ft, by_cell):
            _emit(live, MoveFailed(actor_id=actor_id, reason="frightened"))
            return
    # Accepted: every gate has passed. Recorded before the first step, so an
    # opportunity attack the walk provokes follows the move that provoked it.
    _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="move"))
    # SRD 5.2 Opportunity Attacks: "The attack occurs right before the
    # creature leaves your reach." One ``ActorMoved`` per uninterrupted run of
    # steps: a step that provokes first closes the run walked so far, so the
    # attack lands between the two events.
    run_start, run_ft, position = start_zone, 0, start_zone

    def tell_run() -> None:
        _emit(
            live,
            ActorMoved(
                actor_id=actor_id, from_zone=run_start, to_zone=position, distance_ft=run_ft
            ),
        )

    upright = "prone" not in active_condition_names(current.conditions)
    for next_cell in path[1:]:
        step_distance = live.topology.edge_distance(position, next_cell, slow=slow)
        if step_distance is None:  # pragma: no cover - route is legal by construction
            break
        if run_ft and _opportunity_attackers(
            live, mover_id=actor_id, from_cell=position, to_cell=next_cell
        ):
            tell_run()
            run_start, run_ft = position, 0
        if _fire_opportunity_attacks_on_step(
            live, mover_id=actor_id, from_cell=position, to_cell=next_cell
        ):
            break
        mover = _find_combatant(live, actor_id)
        if mover is None or mover.movement_remaining < step_distance:
            break
        _update_combatant(
            live, actor_id, movement_remaining=mover.movement_remaining - step_distance
        )
        live.actor_zone[actor_id] = next_cell
        position = next_cell
        run_ft += step_distance
        if _step_is_told(live, actor_id):
            tell_run()
            run_start, run_ft = position, 0
            if _walk_must_stop(live, actor_id, upright=upright):
                break
    # A summon dropped to 0 HP on the way has left the order: no ActorMoved.
    if run_ft and _find_combatant(live, actor_id) is not None:
        tell_run()
    # Turn stays live — no TurnEnded, no current_turn_index advance.


def _opportunity_attackers(
    live: _LiveCombat, *, mover_id: str, from_cell: str, to_cell: str
) -> list[str]:
    """SRD 5.2 Opportunity Attacks: "You can make an Opportunity Attack when a
    creature that you can see leaves your reach using its action, its Bonus
    Action, its Reaction, or one of its speeds." The ids of every creature the
    step ``from_cell`` -> ``to_cell`` lets make one, in initiative order.

    A reactor is a member of either side (a summon takes no reactions) that is
    the mover's enemy, alive above 0 HP, not Incapacitated, has its Reaction
    and a melee attack to make (``_opportunity_attack_of``), can see the mover
    (``_combatant_can_see``) and is not Charmed by it (SRD 5.2 Charmed: "You
    can't attack the charmer"), under a monk's Addle or a Staggering Blow, or holding back
    (``hold_opportunity_attacks``). Nobody takes it against an
    Undead that their own side turned (``_spares_turned``). The step provokes when
    ``from_cell`` is within that attack's reach, with line of sight and short of
    total cover, and ``to_cell`` is not: reach is Chebyshev, so stepping around
    inside it never provokes. A mover that took the Disengage action
    this turn provokes nothing, from either side ("Your movement doesn't
    provoke Opportunity Attacks for the rest of the turn").
    """
    mover = _find_combatant(live, mover_id)
    if mover is None or mover.disengaging_this_turn:
        return []
    reactors: list[str] = []
    for reactor in live.initiative:
        reactor_id = reactor.entity_id
        if (
            reactor_id not in live.party_ids and reactor_id not in live.encounter_ids
        ) or not _is_enemy(live, reactor_id, mover_id):
            continue
        if not reactor.is_alive or reactor.hp_current <= 0 or not reactor.reaction_available:
            continue
        if reactor.holds_opportunity_attacks or conditions_block_actions(
            active_condition_names(reactor.conditions)
        ):
            continue
        reactor_cell = live.actor_zone.get(reactor_id)
        if reactor_cell is None or not _steps_away(live.topology, reactor_cell, from_cell, to_cell):
            continue  # working out the attack is the dear part
        attack = _opportunity_attack_of(live, reactor, mover)
        if (
            attack is None
            or not _in_range_with_los(live.topology, reactor_cell, from_cell, attack.reach_ft)
            or live.topology.within_range(reactor_cell, to_cell, attack.reach_ft)
        ):
            continue
        if not _combatant_can_see(live, reactor, mover):
            continue
        if _condition_source_entity(live, reactor, "charmed") == mover_id:
            continue
        if any(_live_effect(live, reactor_id, e) for e in (_ADDLED_EFFECT_ID, OFF_BALANCE)):
            continue
        if _spares_turned(live, reactor_id, mover_id):
            continue
        reactors.append(reactor_id)
    return reactors


def _steps_away(topology: GridTopology, here: str, from_cell: str, to_cell: str) -> bool:
    """Whether a step leads farther from ``here``, as one out of anybody's reach does."""
    before, after = (topology.distance_ft(here, cell) for cell in (from_cell, to_cell))
    return before is not None and after is not None and before < after


def _walk_must_stop(live: _LiveCombat, mover_id: str, *, upright: bool = False) -> bool:
    """Whether a walk ends where its mover now stands: the mover left the
    initiative order (a summon at 0 HP), died, dropped to 0 HP, or its
    effective Speed fell to 0 (SRD 5.2 Unconscious, Grappled: "Speed 0"). One that set
    out ``upright`` and fell Prone on the way stops too: it can crawl on or stand up."""
    mover = _find_combatant(live, mover_id)
    return (
        mover is None
        or mover_id in live.dead_ids
        or mover.hp_current <= 0
        or _effective_speed(mover, live) == 0
        or (upright and "prone" in active_condition_names(mover.conditions))
    )


def _fire_opportunity_attacks_on_step(
    live: _LiveCombat, *, mover_id: str, from_cell: str, to_cell: str
) -> bool:
    """Make every opportunity attack the step ``from_cell`` -> ``to_cell``
    provokes (``_opportunity_attackers``) while the mover still stands in
    ``from_cell``: SRD 5.2 "The attack occurs right before the creature leaves
    your reach." Each reactor spends its Reaction, hit or miss, unless the engine
    can't evaluate its attack: that one is refused, reported, and costs nothing
    (``_opportunity_attack_refused``). Every walk
    calls this before each step (``_handle_move``, the closing walk, the flee
    walk); forced movement never does (``push_combatant``).

    Returns ``True`` when the walk must stop here (``_walk_must_stop``) or an
    attack pushed the mover off ``from_cell``. The reactors after that one
    attack nothing: the mover never leaves their reach.
    """
    for reactor_id in _opportunity_attackers(
        live, mover_id=mover_id, from_cell=from_cell, to_cell=to_cell
    ):
        # Re-read both: an earlier attack this step can end a concentration
        # and dismiss a summon, so the initiative order may have shifted.
        reactor = _find_combatant(live, reactor_id)
        mover = _find_combatant(live, mover_id)
        if reactor is None or mover is None:
            continue
        attack = _opportunity_attack_of(live, reactor, mover)
        if attack is None or _opportunity_attack_refused(live, reactor, mover, attack):
            continue
        _emit(
            live,
            IntentSubmitted(actor_id=reactor_id, intent_type="reaction", target_id=mover_id),
        )
        _update_combatant(live, reactor_id, reaction_available=False)
        _resolve_opportunity_attack(live, reactor, mover, attack)
        # An attack's forced movement (the Push mastery) carried the mover
        # off from_cell: the walk ends where it landed, and later reactors
        # no longer see it leave their reach.
        if _walk_must_stop(live, mover_id) or live.actor_zone.get(mover_id) != from_cell:
            return True
    return False


@dataclass(frozen=True)
class _OpportunityAttack:
    """The one melee attack a creature makes as its opportunity attack (SRD
    5.2: "one melee attack with a weapon or an Unarmed Strike"): the
    activities it resolves, the character's weapon (``None`` for a stat-block
    or legacy attack), the reach it threatens with it, the slug of the weapon
    or stat-block action (``None`` for a legacy attack) and that action."""

    activities: tuple[Any, ...]
    weapon: Weapon | None
    reach_ft: int
    source_id: str | None = None
    action: MonsterAction | None = None


def _named_opportunity_attack_weapon(pc: PartyMemberSpec) -> str | None:
    """``pc``'s ``opportunity_attack_weapon_id``.

    Raises ``ValueError`` when it names no melee weapon in the corpus: the attack
    must be a melee attack."""
    if pc.opportunity_attack_weapon_id is None:
        return None
    weapon = get_lib_loader().get_weapon(pc.opportunity_attack_weapon_id)
    if weapon is None or weapon.range.kind != "melee":
        raise ValueError(
            f"start_combat: {pc.entity_id} opportunity_attack_weapon_id "
            f"{pc.opportunity_attack_weapon_id!r} is not a melee weapon"
        )
    return weapon.slug


def _opportunity_attack_weapon(
    live: _LiveCombat, reactor: Combatant, mover: Combatant
) -> _OpportunityAttack | None:
    """The opportunity attack a character makes on ``mover``: with the weapon the
    host named for it, else with the melee weapon it carries, or the Unarmed Strike,
    that deals the most to ``mover`` on average (``expected_weapon_damage``), the
    first listed on a tie. ``None`` when the asset loader has none of them.

    SRD 5.2: "A Two-Handed weapon requires two hands when you attack with it", so the
    engine never picks one for a creature with a Shield."""
    loader = get_lib_loader()
    named = live.opportunity_attack_weapons.get(reactor.entity_id)
    slugs = (named,) if named else dict.fromkeys((*reactor.equipment, _UNARMED_STRIKE))
    held = [loader.get_weapon(slug) for slug in slugs]
    attacks = [
        _weapon_opportunity_attack(_wielded(weapon, reactor), reactor)
        for weapon in held
        if weapon is not None
        and weapon.range.kind == "melee"
        and (
            named
            or not reactor.shield_equipped
            or WeaponProperty.TWO_HANDED not in weapon.properties
        )
    ]
    if len(attacks) < 2:
        return attacks[0] if attacks else None
    payload = _build_hydration_payload(live)

    def expected(attack: _OpportunityAttack) -> float:
        weapon = cast(Weapon, _enchanted_weapon(live, reactor, attack.weapon))
        ctx = _weapon_opportunity_attack_context(
            live, reactor, mover, attack, weapon, payload, **_scratch_context_args()
        )
        return expected_weapon_damage(attack.activities[0], ctx, weapon, mover)

    try:
        return max(attacks, key=expected)
    except ValueError:
        # A bonus the engine can't evaluate: the attack itself is refused for it.
        return attacks[0]


def _weapon_opportunity_attack(weapon: Weapon, reactor: Combatant) -> _OpportunityAttack:
    attack = next((a for a in weapon.activities if isinstance(a, AttackActivity)), None)
    return _OpportunityAttack(
        activities=(attack or _synthesize_attack_from_weapon(weapon),),
        weapon=weapon,
        reach_ft=(
            reactor.melee_reach_ft
            if weapon.slug == _UNARMED_STRIKE
            else _weapon_melee_reach_ft(weapon)
        ),
        source_id=weapon.slug,
    )


def _stat_block_opportunity_attack(
    monster: Monster, melee_reach_ft: int
) -> _OpportunityAttack | None:
    """The first action on ``monster``'s stat block whose attack is not ranged,
    riders included (``resolved_activities``), or ``None``. SRD 5.2
    Reach: "Certain creatures have melee attacks with a reach greater than 5
    feet" — a melee attack's explicit ft range is its reach (a Pike's 10 ft),
    while a melee-or-thrown attack's ft range is its throw (a Spear's "reach
    5 ft. or range 20/60 ft."), so that one reaches ``melee_reach_ft``."""
    for action in monster.actions:
        attack = next((a for a in action.activities if isinstance(a, AttackActivity)), None)
        if attack is None or attack.attack.type.value == "ranged":
            continue
        reach = melee_reach_ft
        value = attack.range.value or ""
        if attack.attack.type.value == "melee" and attack.range.units == "ft" and value.isdigit():
            reach = int(value) or melee_reach_ft
        return _OpportunityAttack(
            activities=tuple(resolved_activities(action)),
            weapon=None,
            reach_ft=reach,
            source_id=action.slug,
            action=action,
        )
    return None


def _opportunity_attack_of(
    live: _LiveCombat, creature: Combatant, mover: Combatant
) -> _OpportunityAttack | None:
    """The opportunity attack ``creature`` makes on ``mover``, or ``None`` when it
    has no melee attack to make one with.

    * A creature acting from a stat block — a monster's template, or the form a
      transformed creature took — makes its first non-ranged stat-block attack
      (``_stat_block_opportunity_attack``).
    * A character swings its weapon at the weapon's reach, or makes an Unarmed
      Strike at its ``melee_reach_ft`` (``_opportunity_attack_weapon``).
    * Anyone else — a template-less foe, or a character when the asset
      loader carries neither its weapon nor ``unarmed-strike`` — swings its
      legacy ``attack_bonus`` / ``damage_dice``
      (``_synthesize_attack_from_legacy_fields``) at its ``melee_reach_ft``.
    """
    slug = _current_stat_block_slug(live, creature.entity_id)
    if slug is not None:
        monster = get_lib_loader().get_monster(slug)
        if monster is None:
            return None
        return _stat_block_opportunity_attack(monster, creature.melee_reach_ft)
    if creature.entity_type == "Character":
        attack = _opportunity_attack_weapon(live, creature, mover)
        if attack is not None:
            return attack
    synthesized = _synthesize_attack_from_legacy_fields(creature)
    if synthesized is None:
        return None
    return _OpportunityAttack(
        activities=(synthesized,), weapon=None, reach_ft=creature.melee_reach_ft
    )


def _weapon_opportunity_attack_context(
    live: _LiveCombat,
    reactor: Combatant,
    mover: Combatant,
    attack: _OpportunityAttack,
    weapon: Weapon | None,
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
) -> ActivityResolutionContext:
    """The context a character's opportunity attack with ``weapon``
    (``attack.weapon``, enchanted) resolves in."""
    targets = [mover]
    kwargs = _pc_attack_context_kwargs(
        live, reactor, targets, base_weapon=attack.weapon, weapon=weapon, payload=payload
    )
    # A melee attack on a creature still inside its reach (``_opportunity_attackers``
    # checked it) is never beyond a normal range, even an Unarmed Strike reaching
    # ``reach_ft``.
    kwargs["target_beyond_normal_range"] = {}
    return build_activity_context(
        reactor,
        targets,
        rng=rng,
        event_emitter=event_emitter,
        **_NO_SPELL,
        is_opportunity_attack=True,
        activity_source_id=attack.source_id,
        knock_out_ids=_knocked_out_unasked(live, reactor, targets),
        **kwargs,
    )


def _opportunity_attack_refused(
    live: _LiveCombat, reactor: Combatant, mover: Combatant, attack: _OpportunityAttack
) -> bool:
    """Whether the engine can't evaluate ``reactor``'s opportunity ``attack`` on
    ``mover``, reported if so (``_refuse_act``). Asked before the Reaction is
    spent."""
    slug = attack.source_id or attack.activities[0].id
    if attack.weapon is None:
        return _monster_act_refused(
            live, reactor, mover, slug, attack.activities, is_opportunity_attack=True
        )
    weapon = _enchanted_weapon(live, reactor, attack.weapon)
    error = _formula_error(
        lambda: _weapon_opportunity_attack_context(
            live,
            reactor,
            mover,
            attack,
            weapon,
            _build_hydration_payload(live),
            **_scratch_context_args(),
        ),
        attack.activities,
        weapon,
    )
    if error is not None:
        _refuse_act(live, reactor, slug, error)
    return error is not None


def _resolve_opportunity_attack(
    live: _LiveCombat, reactor: Combatant, mover: Combatant, attack: _OpportunityAttack
) -> None:
    """Resolve ``reactor``'s opportunity ``attack`` (``_opportunity_attack_of``)
    on ``mover`` through the activity context its own turn's attack uses —
    cover, Fighting Styles, Martial Arts, proficiency, enchantments, weapon
    mastery, Sneak Attack and the target's readied Shield — flagged
    ``is_opportunity_attack``. It is a Reaction, not the Attack action, so
    none of that action's own bookkeeping applies: no Cleave, no Light
    property extra attack, no Loading mark, no Bardic Inspiration die."""
    from dnd5e_engine.combat.monster_acts import _resolve_monster_attack_activities  # cycle

    if attack.weapon is None:
        _resolve_monster_attack_activities(
            live,
            reactor,
            [mover],
            [(attack.action, activity) for activity in attack.activities],
            is_opportunity_attack=True,
        )
        return
    targets = [mover]
    weapon = _enchanted_weapon(live, reactor, attack.weapon)
    # SRD Shield: "+5 bonus to AC, including against the triggering attack".
    _drain_targeted_reactions(
        live, trigger="hit_by_attack", triggering_actor_id=reactor.entity_id, targets=targets
    )
    payload = _build_hydration_payload(live)
    pre_event_count = len(live.event_log)
    actx = _weapon_opportunity_attack_context(
        live,
        reactor,
        mover,
        attack,
        weapon,
        payload,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, reactor),
    )
    for activity in attack.activities:
        resolve_activity(activity, actx, weapon=weapon)
    _consume_attack_roll_grants(live, reactor, targets, pre_event_count)
    _fold_mastery_procs(live, reactor.entity_id, actx)
    _break_hide(live, reactor.entity_id)
    _record_sneak_attack_spent(live, reactor, actx)
    _record_savage_attacker_spent(live, reactor, actx)
    _fold_resolution_outcome(live, reactor, spell=None, actx=actx, pre_event_count=pre_event_count)
    _sync_legendary_resistance(live, pre_event_count)


def _still_acting(live: _LiveCombat, monster_id: str) -> Combatant | None:
    """The monster, if it can still do something on its turn."""
    monster = _find_combatant(live, monster_id)
    if monster is None or not monster.is_alive or monster.hp_current <= 0:
        return None
    return None if conditions_block_actions(active_condition_names(monster.conditions)) else monster
