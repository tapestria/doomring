"""Forced movement."""

from __future__ import annotations

from dnd5e_srd_data.schema.monster import CreatureSize

from dnd5e_engine.combat.aiming import _repels
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import _find_combatant, _size_of
from dnd5e_engine.combat.targeting import _occupied_cells, _step_is_told
from dnd5e_engine.events import AttackRolled, CombatantMoved
from dnd5e_engine.types.combat import Combatant


def _push_large_or_smaller(live: _LiveCombat, target_id: str, attacker_cell: str | None) -> None:
    """SRD 5.2 Push and Repelling Blast: "you can push the creature up to 10 feet straight
    away", "if it is Large or smaller"."""
    target = _find_combatant(live, target_id)
    if (
        attacker_cell is not None
        and target is not None
        and _size_of(live, target) not in (CreatureSize.HUGE, CreatureSize.GARGANTUAN)
    ):
        push_combatant(live, target_id, attacker_cell, 10)


def _repel(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent, pre_event_count: int
) -> None:
    """SRD 5.2 Repelling Blast: "When you hit a Large or smaller creature with that cantrip,
    you can push the creature". Every beam that hit does, once all are rolled, but for whom
    ``excluded_target_ids`` names."""
    if not _repels(live, caster, intent):
        return
    held_back = intent.excluded_target_ids or ()
    for event in live.event_log[pre_event_count:]:
        if (
            isinstance(event, AttackRolled)
            and event.attacker_id == caster.entity_id
            and event.is_hit
            and event.target_id not in held_back
        ):
            _push_large_or_smaller(live, event.target_id, live.actor_zone.get(caster.entity_id))


def push_combatant(live: _LiveCombat, target_id: str, origin_cell: str, distance_ft: int) -> None:
    """Forced movement primitive — move ``target_id`` up to ``distance_ft``
    straight away from ``origin_cell`` and emit ``CombatantMoved(forced=True)``
    for the distance actually covered. Consumes no movement budget and
    provokes no opportunity attack (SRD 5.2 §Opportunity Attacks). A dead or
    untracked target is never moved, and a target sharing ``origin_cell`` with
    the pusher has no direction to be pushed along: no move and no event. The
    event is split where the way leads into or out of an Emanation that lasts,
    and a target that dies there lies there."""
    topology = live.topology
    target_cell = live.actor_zone.get(target_id)
    if target_cell is None or target_id in live.dead_ids:
        return
    occupied = _occupied_cells(live, exclude=(target_id,))
    path = topology.push_path(origin_cell, target_cell, distance_ft, occupied_cells=occupied)
    if not path:
        return
    start, pushed_ft = target_cell, 0
    for cell in path:
        live.actor_zone[target_id] = cell
        pushed_ft += topology.cell_size_ft
        if cell != path[-1] and not _step_is_told(live, target_id):
            continue
        _emit(
            live,
            CombatantMoved(
                actor_id=target_id,
                from_zone=start,
                to_zone=cell,
                distance_ft=pushed_ft,
                forced=True,
            ),
        )
        start, pushed_ft = cell, 0
        target = _find_combatant(live, target_id)
        if target is None or not target.is_alive:
            return
