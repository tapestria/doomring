"""Who can reach, see and strike whom: distances, sides, cover, visibility, and the spaces and
areas in the way."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from typing import Any

from dnd5e_srd_data.schema.common import AttackActivity, SaveActivity
from dnd5e_srd_data.schema.item import Weapon, WeaponProperty

from dnd5e_engine.activities.d20 import AdvantageSources
from dnd5e_engine.activities.effects import takes_invisibility_away
from dnd5e_engine.areas import area_cells
from dnd5e_engine.combat.live_state import _LastingArea, _LiveCombat
from dnd5e_engine.combat.roster import (
    _effective_speed,
    _find_combatant,
    _has_trait,
    _origin_entity,
    _speed_outside_areas,
    _turned_by,
)
from dnd5e_engine.events import ActorMoved, CombatantMoved
from dnd5e_engine.rules.conditions import (
    Condition,
    active_condition_names,
    conditions_block_actions,
    conditions_hindering_checks,
    is_condition_active,
)
from dnd5e_engine.spatial import CoverDegree, GridTopology, SpatialTopology
from dnd5e_engine.types.combat import Combatant


def _weapon_attack_range_ft(weapon: Weapon | None) -> tuple[int, int] | None:
    """Resolve the effective attack range BANDS for a typed weapon, in feet.

    Returns ``(normal, max)`` — SRD 5.2 §Range: "Your attack roll has
    Disadvantage when your target is beyond normal range, and you can't
    attack a target beyond long range." A distance ``<= normal`` rolls
    plain; ``normal < distance <= max`` rolls with Disadvantage (a LEGAL
    attack — ``"range:long"`` in ``attack.py``); ``distance > max`` is
    illegal (``AttackFailed(reason="out_of_range")``).

    Reads the typed ``Weapon.range`` block (lib loader):

      * a melee weapon (``range.kind == "melee"``) WITHOUT the ``thrown``
        property reaches 5ft, or 10ft when it carries the ``reach``
        property (glaive/halberd/pike) — both bands equal, so an ordinary
        melee swing never rolls the disadvantage tier. ``range.value`` is
        NOT the melee reach — Foundry leaves it ``None`` for standard melee
        and reuses it for the THROWN range on thrown weapons (dagger=20,
        handaxe=20), so deriving reach from the ``reach`` property
        reproduces the old wrapper's ``reach_ft`` (5/10) faithfully;
      * a ranged weapon (crossbow/bow) carries ``range.value`` as its
        normal band and ``range.long`` as its max band (falling back to
        ``range.value`` when a weapon carries no distinct long band);
      * a MELEE weapon WITH the ``thrown`` property (dagger, handaxe) can
        also be thrown (SRD §Thrown): within melee reach it's an ordinary
        melee swing, and beyond reach out to ``range.value`` it's an
        ordinary (un-penalized) thrown attack, so its normal band is
        ``max(reach, range.value)``; the disadvantage tier then runs from
        there out to ``range.long`` (falling back to ``range.value`` — or
        ``reach`` if that too is absent). SRD §Thrown also pins the
        governing ability: "use the same ability modifier for the attack
        and damage rolls that you use for a melee attack with that
        weapon" — automatic here, since ``_weapon_default_ability`` keys
        off ``weapon_category``/``finesse``, not distance.

    Returns ``None`` when the weapon is missing or carries no usable
    range — the orchestrator skips the gate in that case.
    """
    if weapon is None:
        return None
    rng = weapon.range
    if rng.kind == "melee":
        reach = _weapon_melee_reach_ft(weapon)
        if WeaponProperty.THROWN not in weapon.properties:
            return reach, reach
        thrown_normal = rng.value if isinstance(rng.value, int) and rng.value > 0 else None
        if thrown_normal is None:
            return reach, reach
        thrown_band = max(reach, thrown_normal)
        thrown_long = rng.long if isinstance(rng.long, int) and rng.long > 0 else thrown_normal
        return thrown_band, max(thrown_band, thrown_long)
    ranged_normal = rng.value if isinstance(rng.value, int) and rng.value > 0 else None
    if ranged_normal is None:
        return None
    long_band = rng.long if isinstance(rng.long, int) and rng.long > 0 else ranged_normal
    return ranged_normal, max(ranged_normal, long_band)


def _weapon_melee_reach_ft(weapon: Weapon) -> int:
    """SRD 5.2 Reach property: "This weapon adds 5 feet to your reach when you
    attack with it" — 10 ft for a Reach weapon, 5 ft for any other."""
    return 10 if WeaponProperty.REACH in weapon.properties else 5


def _versatile_grip_applies(weapon: Weapon | None, distance_ft: int | None) -> bool:
    """SRD 5.2 Versatile — "The weapon deals that damage when used with two
    hands to make a melee attack."

    ``True`` only when ``weapon`` carries ``WeaponProperty.VERSATILE`` AND
    this particular swing is an actual melee attack, not a ranged one. A
    Versatile weapon is always melee-kind, but a handful (Spear, Trident)
    ALSO carry Thrown, so the same weapon can be thrown at range — reuses
    the reach-band classification from ``_weapon_attack_range_ft``: beyond
    melee reach (5ft, or 10ft with Reach) the swing is a thrown attack, and
    a two-handed grip declared for it is ignored (SRD "to make a melee
    attack"). ``distance_ft is None`` (an untracked position) is treated as
    within reach.
    """
    if weapon is None or WeaponProperty.VERSATILE not in weapon.properties:
        return False
    if WeaponProperty.THROWN in weapon.properties and distance_ft is not None:
        return distance_ft <= _weapon_melee_reach_ft(weapon)
    return True


def _target_beyond_normal_range_map(
    live: _LiveCombat, actor_id: str, weapon: Weapon | None, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """Per-target SRD 5.2 §Range disadvantage flag — True iff the live
    attacker→target distance is beyond the weapon's NORMAL band (but, by
    construction, never beyond its MAX band: ``_pc_attack_out_of_range``
    already rejected that case upstream, before this map is even built).
    Threaded into ``ActivityResolutionContext.target_beyond_normal_range``
    so ``attack.py`` can append the ``"range:long"`` disadvantage source
    without importing the spatial seam — mirrors ``_target_distance_map``.

    ``None`` bands (no weapon, or a weapon with no usable range) and an
    unreachable/untracked pair simply produce an empty map (the row stays
    inert), matching every other per-target sidecar in this module.
    """
    bands = _weapon_attack_range_ft(weapon)
    if bands is None:
        return {}
    normal, _max_band = bands
    return {
        target_id: distance > normal
        for target_id, distance in _target_distance_map(live, actor_id, targets).items()
    }


def _monster_attack_range_ft(activities: Sequence[Any], melee_reach_ft: int) -> int | None:
    """Resolve a monster turn's effective attack range from typed activities.

    The range gate keys off the FIRST offensive activity the turn will resolve
    (multiattack fans out to homogeneous sub-attacks, so the first activity's
    range governs the whole turn — matching the legacy single ``range_ft`` the
    loader wrapper carried). Only an explicit ``AttackActivity`` yields a
    finite reach the movement gate should honor:

      * an explicit numeric ``units == "ft"`` range (e.g. a ``"80"`` shortbow
        band) is used verbatim;
      * Foundry melee attacks ship ``units == "self"`` / no value (reach is
        implied), so they fall back to the monster's ``Combatant.melee_reach_ft``
        (5 by default, 10 for reach creatures) — reproducing the old
        ``range_ft == 5`` melee wrappers.

    A non-``AttackActivity`` offensive activity (a ``SaveActivity``)
    splits two ways:

      * a self-centered AoE (breath weapon: ``range.units == "self"`` OR a
        populated ``target.template.type``) carries NO movement reach — the
        monster resolves the save/effect from its current position, so we
        return ``None`` and the caller skips the gate (treating a self/template
        AoE as melee reach was the regression that forced dragons to close to
        5ft);
      * a ranged single-target save (giant-spider web ~60ft, mummy
        dreadful-glare ~30ft: ``range.units == "ft"`` with a real positive
        value and no measured template) is a genuine ranged gate — the monster
        must be within that range and closes the distance if it is not.

    Returns ``None`` when no offensive activity carries a usable finite reach —
    the caller then skips the movement gate (the legacy ``range_ft`` absence
    did the same).
    """
    for activity in activities:
        if not isinstance(activity, (AttackActivity, SaveActivity)):
            continue
        if not isinstance(activity, AttackActivity):
            # A non-attack offensive activity (SaveActivity). Two shapes:
            #   * self-centered AoE (breath weapon): ``range.units == "self"``
            #     OR a measured ``target.template.type`` — resolves from
            #     position, NO movement gate (return None);
            #   * ranged single-target save (giant-spider web ~60ft, mummy
            #     dreadful-glare ~30ft): ``range.units == "ft"`` with a real
            #     positive value and no measured template — a real ranged gate
            #     the monster must close to satisfy.
            rng = activity.range
            template_type = activity.target.template.type
            if rng.units == "self" or template_type:
                return None
            if rng.units == "ft" and rng.value is not None:
                try:
                    parsed = int(rng.value)
                except ValueError:
                    parsed = 0
                if parsed > 0:
                    return parsed
            return None
        rng = activity.range
        if rng.units == "ft":
            value = rng.value
            if value is not None:
                try:
                    parsed = int(value)
                except ValueError:
                    parsed = 0
                if parsed > 0:
                    return parsed
            # ``units == "ft"`` with an empty/zero value is an explicit "no
            # range" datum, not a melee attack — fall through to reach.
        # Foundry melee (``units == "self"``) or an unusable ft value: the
        # monster's reach governs.
        return melee_reach_ft if melee_reach_ft > 0 else None
    return None


def _in_range_with_los(topology: SpatialTopology, a: str, b: str, range_ft: int) -> bool:
    """True iff ``b`` is within ``range_ft`` of ``a``, ``a`` has line of sight to
    ``b``, AND ``b`` does not have total cover from ``a``.

    The single range+LoS+cover predicate every attack/cast gate routes
    through. SRD 5.2 §Cover: a target with total cover "can't be targeted
    directly" — reuses the same rejection surface (``AttackFailed(reason=
    "out_of_range")``) every other range/LoS rejection already uses. On a
    scene with no wall or cover geometry, ``has_line_of_sight`` is
    always True and ``cover_between`` is always ``"none"``, so this is
    behaviour-identical to a bare ``within_range`` (byte-for-byte preserved).
    """
    return (
        topology.within_range(a, b, range_ft)
        and topology.has_line_of_sight(a, b)
        and topology.cover_between(a, b) != "total"
    )


def _occupied_cells(live: _LiveCombat, *, exclude: Collection[str]) -> set[str]:
    """Cells currently occupied by alive combatants other than ``exclude``
    (entity ids). SRD 5.2 §Cover — "another creature" is a half-cover source;
    §Moving Around Other Creatures — an enemy's space blocks movement."""
    excluded = set(exclude)
    return {
        zone
        for c in live.initiative
        if c.is_alive
        and c.entity_id not in excluded
        and (zone := live.actor_zone.get(c.entity_id)) is not None
    }


def _movement_by_cell(
    live: _LiveCombat, mover: Combatant, *, dashing: bool = False
) -> Callable[[str], int] | None:
    """How far ``mover`` can go this turn, counted from here, by the cell it takes a step
    from; ``None`` when that is ``movement_remaining`` everywhere. A Speed halved in an
    Emanation changes on the way, and SRD 5.2 has what counts then: "subtract the
    distance already moved from the new speed". ``dashing`` adds a Dash."""
    slowed = _areas_against(live, mover.entity_id, halving=True)
    if not slowed:
        return None
    dashes = live.dashes_this_turn if mover.entity_id == live.current_actor_id else 0
    unhindered = _speed_outside_areas(mover, live)
    moved = (
        _effective_speed(mover, live) * (1 + dashes)
        - mover.movement_remaining
        + live.movement_overrun
    )

    def budget_at(cell: str) -> int:
        speed = unhindered // 2 if cell in slowed else unhindered
        return speed * (1 + dashes + dashing) - moved

    return budget_at


def _areas_against(live: _LiveCombat, mover_id: str, *, halving: bool = False) -> set[str]:
    """The cells of every area that harms ``mover_id`` there, or with ``halving``
    of those that halve its Speed."""
    return {
        cell
        for area in live.lasting_areas
        if not _is_spared(live, area, mover_id)
        and (area.halves_speed or (not halving and area.catches_who_comes))
        for cell in _covered_cells(live, area)
    }


def _walks_all(
    grid: GridTopology,
    path: Sequence[str],
    slow: Collection[str],
    budget_ft: int,
    budget_at: Callable[[str], int] | None,
) -> bool:
    """Whether the movement left pays for the whole of ``path``."""
    return len(_affordable_prefix(grid, path, slow, budget_ft, budget_at)) == len(path)


def _affordable_prefix(
    grid: GridTopology,
    path: Sequence[str],
    slow: Collection[str],
    budget_ft: int,
    budget_at: Callable[[str], int] | None,
) -> list[str]:
    """The longest start of ``path`` that ``budget_ft`` pays for, or ``budget_at`` the
    cell of each step where the movement left depends on it (``_movement_by_cell``)."""
    end, spent = 0, 0
    for i in range(1, len(path)):
        step = grid.edge_distance(path[i - 1], path[i], slow=slow)
        limit = budget_ft if budget_at is None else budget_at(path[i - 1])
        if step is None or spent + step > limit:
            break
        spent += step
        end = i
    return list(path[: end + 1])


def _spaces_in_the_way(live: _LiveCombat, mover_id: str) -> tuple[set[str], set[str]]:
    """The cells ``mover_id`` can't enter and those it enters as Difficult Terrain,
    for a spell on the ground or the creatures that stand there. SRD 5.2 Moving Around
    Other Creatures: "you can pass through the space of an ally, a creature that has
    the Incapacitated condition [...]. Another creature's space is Difficult Terrain
    for you unless that creature is Tiny or your ally." The sizes the rule also names
    aren't looked at (BACKLOG.md)."""
    allies = _allied_ids(live, mover_id)
    barred: set[str] = set()
    slow: set[str] = set()
    for area in live.lasting_areas:
        ground = area.ground
        if ground and ground.difficult and not _has_trait(live, mover_id, ground.crossed_with):
            slow |= _covered_cells(live, area)
    for other in live.initiative:
        cell = live.actor_zone.get(other.entity_id)
        if other.entity_id not in allies and other.is_alive and cell is not None:
            down = conditions_block_actions(active_condition_names(other.conditions))
            (slow if down else barred).add(cell)
    return barred, slow - barred


def _target_cover_map(
    live: _LiveCombat,
    caster_id: str,
    targets: Sequence[Combatant],
    *,
    origin_cell: str | None = None,
) -> dict[str, CoverDegree]:
    """SRD 5.2 §Cover — per-target cover degree between the point of origin and
    each target, from scene geometry AND creature occupancy (every other alive
    combatant's cell grants half cover when it lies on the line; ally or enemy
    makes no difference).

    The origin is ``caster_id``'s own cell for an attack or a single-target
    cast. For an AREA of effect the SRD measures cover from the area's point of
    origin instead — a Fireball centred forty feet away shields its victims
    from the BURST POINT, not from the wizard — so an area passes its resolved
    point of origin as ``origin_cell`` (see ``_area_cover_origin``).
    When ``origin_cell`` is given the caster is no longer assumed to stand on
    the origin, so it is no longer excluded from the occupancy sweep: a caster
    standing between the burst point and a victim grants that victim half cover
    like any other creature. ``cover_between`` skips the origin cell itself, so
    a self-origin template (cone, Thunderwave's cube) is unaffected.

    DEGENERATE CASE — the burst point coincides with the one creature it
    affects (a small sphere centred on a lone target, e.g. Acid Splash cast
    at a single foe): ``origin == target_zone``, so ``cover_between``'s line
    walk (which always excludes its own ``a`` endpoint) would see nothing at
    all and silently drop a cover tag sitting on that shared cell. SRD 5.2
    §Cover ("an object that covers at least half of the target") still
    shields a creature standing in or behind an obstruction in its own
    space, so this case reads the tag directly off that cell
    (``cover_on_cell``) instead of walking a line to itself. A genuine
    multi-target burst (the origin differs from at least one victim's cell)
    is unaffected — each OTHER target still measures cover from the true
    burst point via the ordinary line walk.

    Threaded into ``ActivityResolutionContext.target_cover`` so
    ``activities/attack.py`` (AC) and ``activities/save_primitive.py``
    (Dexterity saves) can fold the SRD +2/+5 bonus without either resolver
    importing the spatial seam directly. A caster or target with no tracked
    cell contributes no entry (no cover).
    """
    origin = origin_cell if origin_cell is not None else live.actor_zone.get(caster_id)
    if origin is None:
        return {}
    out: dict[str, CoverDegree] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        if origin_cell is not None and origin == target_zone:
            out[target.entity_id] = live.topology.cover_on_cell(target_zone)
            continue
        exclude = (target.entity_id,) if origin_cell is not None else (caster_id, target.entity_id)
        occupied = _occupied_cells(live, exclude=exclude)
        out[target.entity_id] = live.topology.cover_between(origin, target_zone, occupied)
    return out


def _target_visibility_maps(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> tuple[dict[str, bool], dict[str, bool]]:
    """SRD 5.2 "Unseen Attackers and Targets" — per target, (attacker cannot
    see target, target cannot see attacker), from ``SpatialTopology.can_see``
    with each viewer's own ``Combatant.senses``. Untracked positions ⇒ seen.

    Threaded into ``ActivityResolutionContext.target_unseen`` /
    ``.attacker_unseen_by`` so ``activities/attack.py`` can add the ``"unseen"``
    disadvantage / advantage source without importing the spatial seam. A
    scene with no lighting data yields all-False maps ⇒ ``normal``.
    """
    caster_zone = live.actor_zone.get(caster.entity_id)
    target_unseen: dict[str, bool] = {}
    attacker_unseen_by: dict[str, bool] = {}
    if caster_zone is None:
        return target_unseen, attacker_unseen_by
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        target_unseen[target.entity_id] = not live.topology.can_see(
            caster_zone, target_zone, caster.senses
        )
        attacker_unseen_by[target.entity_id] = not live.topology.can_see(
            target_zone, caster_zone, target.senses
        )
    return target_unseen, attacker_unseen_by


def _target_distance_map(
    live: _LiveCombat, caster_id: str, targets: Sequence[Combatant]
) -> dict[str, int]:
    """Per-target attacker→target distance in feet (``SpatialTopology.distance_ft``),
    threaded into ``ActivityResolutionContext.target_distance_ft`` for the
    distance-aware condition rows (SRD 5.2 Prone). A participant without a
    tracked position, or an unreachable pair, is simply absent (the rows stay
    inert) — mirrors ``_target_cover_map``.
    """
    caster_zone = live.actor_zone.get(caster_id)
    if caster_zone is None:
        return {}
    out: dict[str, int] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        distance = live.topology.distance_ft(caster_zone, target_zone)
        if distance is not None:
            out[target.entity_id] = distance
    return out


def _side_of(live: _LiveCombat, entity_id: str) -> set[str] | None:
    """The side (``live.party_ids`` or ``live.encounter_ids``) ``entity_id``
    belongs to, or ``None`` for an unregistered id. A summon fights on its
    owner's side without joining its side set (C21). SRD 5.2 Summon Dragon:
    "The creature is an ally to you and your allies."
    """
    summon = live.summons.get(entity_id)
    if summon is not None:
        return _side_of(live, summon.owner_id)
    if entity_id in live.party_ids:
        return live.party_ids
    if entity_id in live.encounter_ids:
        return live.encounter_ids
    return None


def _allied_ids(live: _LiveCombat, entity_id: str) -> set[str]:
    """Every combatant in the initiative order on ``entity_id``'s side, itself
    included: its side set's members and the summons they own (C21). Empty
    for an unregistered id. Without summons it is exactly the side set."""
    side = _side_of(live, entity_id)
    if side is None:
        return set()
    return {c.entity_id for c in live.initiative if _side_of(live, c.entity_id) is side}


def _is_enemy(live: _LiveCombat, entity_id: str, other_id: str) -> bool:
    """``other_id`` fights on the other side from ``entity_id``
    (``live.party_ids`` / ``live.encounter_ids``)."""
    side = _side_of(live, entity_id)
    other_side = _side_of(live, other_id)
    return side is not None and other_side is not None and other_side is not side


def _target_help_advantage_map(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll:
    per-TARGET, does an outstanding ``live.help_grants`` entry against this
    target belong to an ALLY of ``attacker_id`` (same side: both in
    ``party_ids`` or both in ``encounter_ids``, or a summon of that side —
    ``_allied_ids``)? ``target == attacker_id``
    never qualifies — Help assists an ALLY's attack roll, not the
    helped-against target's own. Threaded into
    ``ActivityResolutionContext.target_help_advantage``; the one-use pop
    happens after resolution (``_pop_help_grant``) — this is a read-only
    projection.
    """
    allies = _allied_ids(live, attacker_id)
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        if target.entity_id == attacker_id:
            continue
        helpers = live.help_grants.get(target.entity_id)
        if helpers and any(h in allies for h in helpers):
            out[target.entity_id] = True
    return out


def _attacker_vex_advantage_map(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant]
) -> dict[str, str]:
    """SRD 5.2 §Weapon Mastery — Vex: per-TARGET, does
    ``attacker_id`` hold a live Vex grant against that target
    (``live.vex_grants[attacker_id]``), or one of Studied Attacks, and which of
    the two? Threaded into
    ``ActivityResolutionContext.attacker_vex_advantage``; the one-use pop
    happens after resolution (``_pop_vex_grants``) — this is a read-only
    projection, mirrors ``_target_help_advantage_map``.
    """
    held = {
        **dict.fromkeys(live.study_grants.get(attacker_id, ()), "Studied Attacks"),
        **dict.fromkeys(live.vex_grants.get(attacker_id, ()), "Vex"),
    }
    return {t.entity_id: held[t.entity_id] for t in targets if t.entity_id in held}


def _cleave_candidate(
    live: _LiveCombat, attacker: Combatant, weapon: Weapon | None, targets: Sequence[Combatant]
) -> Combatant | None:
    """SRD 5.2 §Weapon Mastery — Cleave: the deterministic
    "second creature within 5 feet of the first that is also within your
    reach": a LIVING hostile (opposite side of
    ``attacker``) other than the first target, within 5 ft of the FIRST
    target AND within the attacker's melee reach (5 ft, or 10 ft with the
    Reach property); among several, the one NEAREST TO THE ATTACKER, ties
    broken by ascending ``entity_id``. Never an Undead the attacker's side has
    turned (``_spares_turned``). ``None`` when the weapon is not a
    cleave weapon, positions are untracked, or nothing qualifies. A pure
    spatial read owned here so ``attack.py`` never touches the seam.
    """
    if weapon is None or weapon.mastery != "cleave" or not targets:
        return None
    allies = _allied_ids(live, attacker.entity_id)
    attacker_zone = live.actor_zone.get(attacker.entity_id)
    first = targets[0]
    first_zone = live.actor_zone.get(first.entity_id)
    if not allies or attacker_zone is None or first_zone is None:
        return None
    reach = _weapon_melee_reach_ft(weapon)
    # F4 — exclude EVERY primary target's id, not just ``first``'s: a
    # multi-target swing (should one ever exist) must never offer a
    # creature that is already being attacked directly as its own cleave
    # chain candidate.
    primary_target_ids = {t.entity_id for t in targets}
    best: tuple[int, str, Combatant] | None = None
    for other in live.initiative:
        if other.entity_id in primary_target_ids or other.entity_id in allies or not other.is_alive:
            continue
        other_zone = live.actor_zone.get(other.entity_id)
        if other_zone is None or not live.topology.within_range(first_zone, other_zone, 5):
            continue
        if _spares_turned(live, attacker.entity_id, other.entity_id):
            continue
        distance = live.topology.distance_ft(attacker_zone, other_zone)
        if distance is None or distance > reach:
            continue
        if best is None or (distance, other.entity_id) < best[:2]:
            best = (distance, other.entity_id, other)
    return None if best is None else best[2]


def _cleave_available(
    current: Combatant, weapon: Weapon | None, main_target_distance_ft: int | None
) -> bool:
    """SRD 5.2 §Weapon Mastery — Cleave gate: the swung weapon carries
    ``cleave``, the attacker has not already cleaved this turn, and the
    swing is a MELEE attack within reach ("hit a creature with a melee attack
    roll"). A cleave weapon is never Thrown in the corpus, but the reach
    check keeps a hypothetical thrown use from chaining. ``None`` distance
    (untracked) counts as within reach, mirroring ``_versatile_grip_applies``.
    """
    if weapon is None or weapon.mastery != "cleave" or current.cleave_spent_this_turn:
        return False
    if weapon.weapon_category in {"simple_ranged", "martial_ranged"}:
        return False
    return main_target_distance_ft is None or main_target_distance_ft <= _weapon_melee_reach_ft(
        weapon
    )


def _condition_source_entity(live: _LiveCombat, combatant: Combatant, condition: str) -> str | None:
    """Who imposed ``condition`` on ``combatant`` (the grappler, the charmer)?
    The first of ``_condition_source_entities``; ``None`` when unknown — every
    consumer treats unknown as "no restriction"."""
    return next(_condition_source_entities(live, combatant, condition), None)


def _condition_source_entities(
    live: _LiveCombat, combatant: Combatant, condition: str
) -> Iterator[str]:
    """Everyone known to impose ``condition`` on ``combatant``: two monsters can
    have hold of it.

    Per entry: an ``ActiveCondition.source_entity_id`` that is a real
    entity id (not an ``implied:*`` marker); else the imposing ``ActiveEffect``
    (via ``source_effect_id``) whose ``origin`` encodes its creator.
    """
    for ac in combatant.conditions:
        if ac.condition != condition:
            continue
        if not ac.source_entity_id.startswith("implied:"):
            yield ac.source_entity_id
        if ac.source_effect_id is None:
            continue
        for eff in live.active_effects.get(combatant.entity_id, []):
            if eff.id != ac.source_effect_id:
                continue
            if creator := _origin_entity(eff.origin):
                yield creator


def _condition_sources(live: _LiveCombat, combatant: Combatant) -> dict[str, str]:
    """Every condition on ``combatant`` whose imposing creature is known, mapped
    to that creature's id by ``_condition_source_entity``: the projection
    ``LiveCombatView.condition_sources_by_entity`` shows a host, so the source
    it reads is the one the rules here enforce."""
    return {
        condition: source_id
        for condition in dict.fromkeys(ac.condition for ac in combatant.conditions)
        if (source_id := _condition_source_entity(live, combatant, condition)) is not None
    }


def _sneak_ally_adjacent_map(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD §Sneak Attack (Rogue), ally-adjacent alternative — per target, is at
    least one of the caster's allies within 5 ft of that target and NOT
    Incapacitated?

    A new CONSUMER of the ``spatial.py`` distance seam (``within_range`` at 5
    ft), NOT a new spatial primitive. "Ally" = a living combatant on the
    caster's own side (party vs encounter; a summon is on its owner's —
    ``_allied_ids``) other than the caster and the target itself. The
    Incapacitated read uses the SRD condition-implication chain (Paralyzed /
    Stunned / Petrified / Unconscious all imply Incapacitated). Threaded into
    ``ActivityResolutionContext.sneak_attack_ally_adjacent`` so the pure
    resolver never touches the spatial seam. Absent cell data for the caster's
    side, a target, or every ally contributes no entry (⇒ no adjacent ally).
    """
    side = _allied_ids(live, caster.entity_id)
    if not side:
        return {}
    allies = [
        c
        for c in live.initiative
        if c.entity_id in side
        and c.entity_id != caster.entity_id
        and c.is_alive
        and not is_condition_active(Condition.INCAPACITATED, active_condition_names(c.conditions))
    ]
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        for ally in allies:
            if ally.entity_id == target.entity_id:
                continue
            ally_zone = live.actor_zone.get(ally.entity_id)
            if ally_zone is not None and live.topology.within_range(ally_zone, target_zone, 5):
                out[target.entity_id] = True
                break
    return out


def _grappled_by_map(
    live: _LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 Grappler — "a creature Grappled by you": per target, is it
    Grappled by ``attacker`` (``_condition_source_entity``)? Threaded into
    ``ActivityResolutionContext.target_grappled_by_attacker``; ``attack.py``
    applies it only to an attacker with the feat."""
    return {
        t.entity_id: True
        for t in targets
        if _condition_source_entity(live, t, "grappled") == attacker.entity_id
    }


def _pack_tactics_map(
    live: _LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 stat-block trait "Pack Tactics" — per target, is at
    least one of the ATTACKER's allies (any OTHER living combatant on its
    own side — the encounter for a monster attacker, a summon on its
    owner's) within 5 ft of that target and not Incapacitated?

    Mirrors ``_sneak_ally_adjacent_map``'s geometry (same spatial-seam
    consumer shape) with two differences: the ally gate is
    ``is_alive and hp_current > 0`` (not just ``is_alive``) plus
    ``conditions_block_actions`` (the Incapacitated helper shared with the
    rest of the engine, rather than the raw ``is_condition_active`` call),
    and the reach test is ``distance_ft(...) <= 5`` against the TARGET
    rather than ``within_range``. Threaded into
    ``ActivityResolutionContext.pack_tactics_ally_adjacent`` so the pure
    resolver never touches the spatial seam. Absent cell data for the
    attacker's side, a target, or every ally contributes no entry (⇒ no
    qualifying ally).
    """
    side = _allied_ids(live, attacker.entity_id)
    if not side:
        return {}
    allies = [
        c
        for c in live.initiative
        if c.entity_id in side
        and c.entity_id != attacker.entity_id
        and c.is_alive
        and c.hp_current > 0
        and not conditions_block_actions(active_condition_names(c.conditions))
    ]
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        for ally in allies:
            ally_zone = live.actor_zone.get(ally.entity_id)
            if ally_zone is None:
                continue
            distance = live.topology.distance_ft(ally_zone, target_zone)
            if distance is not None and distance <= 5:
                out[target.entity_id] = True
                break
    return out


def _special_sense_reaches(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """SRD 5.2 Blindsight — "you can see anything that isn't behind Total Cover
    even if you have the Blinded condition or are in Darkness. Moreover, in
    that range, you can see something has the Invisible condition." Truesight
    — "You see creatures and objects that have the Invisible condition."
    Reach test only (``within_range`` on the viewer's blindsight / truesight);
    line of sight is re-checked by ``SpatialTopology.can_see``. Untracked
    positions ⇒ False. Darkvision is NOT a special sense here (it only
    re-grades light — SRD 5.2 Darkvision)."""
    target_zone = live.actor_zone.get(target.entity_id)
    return target_zone is not None and _special_sense_reaches_zone(live, viewer, target_zone)


def _special_sense_reaches_zone(live: _LiveCombat, viewer: Combatant, zone: str) -> bool:
    """``_special_sense_reaches`` for a space rather than a creature: the
    viewer's Blindsight or Truesight range reaches ``zone``. Untracked viewer
    position ⇒ False."""
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    if viewer_zone is None:
        return False
    for range_ft in (viewer.senses.blindsight, viewer.senses.truesight):
        if range_ft and live.topology.within_range(viewer_zone, zone, range_ft):
            return True
    return False


def _blindsight_reaches_zone(live: _LiveCombat, viewer: Combatant, zone: str) -> bool:
    """The one sense that works through the Blinded condition. SRD 5.2
    Blindsight: "you can see anything that isn't behind Total Cover even if
    you have the Blinded condition"; Truesight is enhanced vision ("your
    vision pierces through" Darkness and Invisibility), and a Blinded creature
    "can't see". Untracked viewer position ⇒ False."""
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    reach = viewer.senses.blindsight
    if viewer_zone is None or not reach:
        return False
    return live.topology.within_range(viewer_zone, zone, reach)


def _combatant_can_see(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """C16b composite "can see" predicate for every SRD 5.2
    "can see" conjunct: Dodge, Ranged Attacks in Close Combat, Opportunity
    Attacks, Hide's line-of-sight gate, Frightened's line-of-sight gate.

    1. Untracked position on either side ⇒ True (a scene with no positional
       data can never impose a penalty — same convention as
       ``_target_visibility_maps``).
    2. Blinded viewer (SRD 5.2 Blinded: "You can't see") ⇒ False unless its
       Blindsight reaches (``_blindsight_reaches_zone``; Truesight is sight).
    3. Invisible target (SRD 5.2 Invisible: "If a creature can somehow see
       you, you don't gain this benefit against that creature") ⇒ False
       unless a special sense reaches or a spell outlines it (``_is_outlined``).
       A creature hidden via Hide carries the Invisible condition, so this covers it.
    4. Otherwise the scene vision model: ``SpatialTopology.can_see`` with
       the viewer's own projected senses (line of sight, light, obscurement).

    NOT used by ``_target_visibility_maps`` (the ``"unseen"`` producer) —
    Blinded / Invisible already emit their own ``condition:*`` sources.
    """
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    target_zone = live.actor_zone.get(target.entity_id)
    if viewer_zone is None or target_zone is None:
        return True
    if is_condition_active(
        Condition.BLINDED, active_condition_names(viewer.conditions)
    ) and not _blindsight_reaches_zone(live, viewer, target_zone):
        return False
    if (
        is_condition_active(Condition.INVISIBLE, active_condition_names(target.conditions))
        and not _is_outlined(live, target)
        and not _special_sense_reaches(live, viewer, target)
    ):
        return False
    return live.topology.can_see(viewer_zone, target_zone, viewer.senses)


def _fear_source_in_sight(live: _LiveCombat, combatant: Combatant) -> bool:
    """SRD 5.2 Frightened: "You have Disadvantage on ability checks and attack
    rolls while the source of fear is within line of sight." The flag both
    rows read (``conditions_grant_advantage_on_attack``,
    ``conditions_grant_disadvantage_on_ability_checks``), "within line of
    sight" read as "can see". True (penalty stays) when ``combatant`` isn't
    Frightened, when its fear source is unknown (``_condition_source_entity``
    returns ``None``), or when the source is untracked/no longer in the
    initiative order (SRD-conservative — can't prove it's out of sight).
    False only for a known, tracked source that ``_combatant_can_see`` says
    the Frightened creature cannot currently see. A dead source is read the
    same way, by whether its body is in sight: the sentence asks for line of
    sight, not for a living source.
    """
    if not is_condition_active(Condition.FRIGHTENED, active_condition_names(combatant.conditions)):
        return True
    source_id = _condition_source_entity(live, combatant, "frightened")
    if source_id is None:
        return True
    source = _find_combatant(live, source_id)
    if source is None:
        return True
    return _combatant_can_see(live, combatant, source)


def _condition_check_sources(live: _LiveCombat, actor: Combatant) -> AdvantageSources:
    """The condition rows on an ability check the engine rolls outside an
    activity (Hide's Stealth, escaping a grapple): SRD 5.2 Poisoned, "You have
    Disadvantage on attack rolls and ability checks", and Frightened, while
    the source of fear is in sight. A ``CheckActivity`` reads the same rows
    through ``project_passive_check_modifiers``."""
    hindering = conditions_hindering_checks(
        active_condition_names(actor.conditions),
        fear_source_in_sight=_fear_source_in_sight(live, actor),
    )
    if not hindering:
        return AdvantageSources()
    return AdvantageSources(
        disadvantage=("condition:attacker",), causes=tuple(name.title() for name in hindering)
    )


def _cell_feared(live: _LiveCombat, mover: Combatant) -> str | None:
    """SRD 5.2 Frightened: "You can't willingly move closer to the source of
    fear." The cell ``mover`` may not move closer to, or ``None``. Unlike the
    disadvantage sentence, this one has no line-of-sight clause, so a source
    the mover can't see still counts. An unknown, dead or untracked source
    leaves nothing to move closer to, though ``_fear_source_in_sight`` keeps
    its Disadvantage.
    """
    if not is_condition_active(Condition.FRIGHTENED, active_condition_names(mover.conditions)):
        return None
    source_id = _condition_source_entity(live, mover, "frightened")
    if source_id is None:
        return None
    source = _find_combatant(live, source_id)
    if source is None or not source.is_alive:
        return None
    return live.actor_zone.get(source_id)


def _is_outlined(live: _LiveCombat, creature: Combatant) -> bool:
    """SRD 5.2 Faerie Fire, Shining Smite and Starry Wisp: whoever they are on "can't benefit
    from the Invisible condition"."""
    return any(map(takes_invisibility_away, live.active_effects.get(creature.entity_id, ())))


# The spells whose caster can take a Bonus Action to put them on a new creature, and whether
# only on a later turn than the one its creature fell in.
_MOVING_MARKS = {"hex": True, "hunters-mark": False}


def _marks_to_move(live: _LiveCombat, caster_id: str, *, later: bool = False) -> frozenset[str]:
    """The spells ``caster_id`` can put on a new creature without a slot now, or with
    ``later`` those it can only on a later turn. SRD 5.2 Hunter's Mark: "If the target drops
    to 0 Hit Points before this spell ends, you can take a Bonus Action to move the mark to a
    new creature"; Hex: "you can take a Bonus Action on a later turn to curse a new
    creature"."""
    standing = {c.entity_id for c in live.initiative if c.is_alive and c.hp_current > 0}
    return frozenset(
        slug
        for slug, waits in _MOVING_MARKS.items()
        if (marked := _marked_by(live, caster_id, slug))
        and not marked & standing
        and later == (waits and bool(marked & live.fell_this_turn))
    )


def _marked_by(live: _LiveCombat, caster_id: str, spell_slug: str) -> frozenset[str]:
    """The creatures an effect of ``caster_id``'s own ``spell_slug`` is on."""
    return frozenset(
        target_id
        for target_id, effects in live.active_effects.items()
        for effect in effects
        if effect.source is not None
        and effect.source.id == spell_slug
        and effect.origin.split(":", 2)[2:] == [caster_id]
    )


def _pierces_invisibility(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """Does ``viewer`` pierce ``target``'s Invisible condition
    (whether or not ``target`` actually carries it — the maps below are
    computed unconditionally; the SRD row in ``rules/conditions.py`` gates on
    the condition itself)? SRD 5.2 Blindsight: "in that range, you can see
    something has the Invisible condition ... even if you have the Blinded
    condition." Truesight: "You see creatures and objects that have the
    Invisible condition" — enhanced vision, not an exemption from Blinded's
    "You can't see". So a Blinded viewer pierces only through Blindsight
    (``_blindsight_reaches_zone``); an unblinded viewer through either sense
    (``_special_sense_reaches_zone``) — the same split ``_combatant_can_see``
    applies. Either way REACH AND line of sight (``SpatialTopology.can_see``
    with the viewer's own senses) are both required — Darkvision never
    pierces (it only re-grades light). Untracked positions ⇒ False (mirrors
    ``_special_sense_reaches``; an untracked pair never grants a piercing
    benefit, unlike the "everyone seen" convention used for the raw
    visibility maps). Anybody pierces the condition of a creature that a spell
    outlines (``_is_outlined``).
    """
    return _is_outlined(live, target) or _perceives_beyond_sight(live, viewer, target)


def _perceives_beyond_sight(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """Whether ``viewer`` perceives ``target`` with Blindsight or Truesight, which neither the
    Invisible condition nor Blur deceives."""
    target_zone = live.actor_zone.get(target.entity_id)
    if target_zone is None:
        return False
    if is_condition_active(Condition.BLINDED, active_condition_names(viewer.conditions)):
        reaches = _blindsight_reaches_zone(live, viewer, target_zone)
    else:
        reaches = _special_sense_reaches_zone(live, viewer, target_zone)
    if not reaches:
        return False
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    if viewer_zone is None:
        return False
    return live.topology.can_see(viewer_zone, target_zone, viewer.senses)


def _invisibility_pierced_maps(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> tuple[dict[str, bool], dict[str, bool]]:
    """SRD 5.2 Invisible "can somehow see you" carve-out.
    Per target: (does the TARGET pierce the CASTER's Invisible condition,
    does the CASTER pierce the TARGET's Invisible condition), via
    ``_pierces_invisibility`` in each direction. Computed regardless of
    whether anyone is actually Invisible — cheap, and the SRD row in
    ``rules/conditions.py`` gates on the condition. Threaded into
    ``ActivityResolutionContext.attacker_invisibility_pierced_by`` /
    ``.target_invisibility_pierced`` so ``activities/attack.py`` can drop the
    Invisible advantage/disadvantage without importing the spatial seam.
    Untracked caster position ⇒ both maps empty (mirrors
    ``_target_visibility_maps``).
    """
    caster_zone = live.actor_zone.get(caster.entity_id)
    attacker_invisibility_pierced_by: dict[str, bool] = {}
    target_invisibility_pierced: dict[str, bool] = {}
    if caster_zone is None:
        return attacker_invisibility_pierced_by, target_invisibility_pierced
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        attacker_invisibility_pierced_by[target.entity_id] = _pierces_invisibility(
            live, target, caster
        )
        target_invisibility_pierced[target.entity_id] = _pierces_invisibility(live, caster, target)
    return attacker_invisibility_pierced_by, target_invisibility_pierced


def _hostile_adjacent_to_attacker(live: _LiveCombat, caster: Combatant) -> bool:
    """SRD 5.2 "Ranged Attacks in Close Combat": "you have Disadvantage on
    the roll if you are within 5 feet of an enemy who can see you and
    doesn't have the Incapacitated condition."

    Scans ``live.initiative`` for a LIVING hostile (any combatant outside
    ``_allied_ids(caster)``, so an allied summon never counts) within 5 ft of
    the ATTACKER's own cell. The attack's TARGET is never special-cased — if it
    happens to be adjacent it's simply one more entry in ``live.initiative``
    and counts like any other hostile (SRD: "an enemy", not "an enemy other
    than your target"). Excludes an Incapacitated hostile
    (``conditions_block_actions`` — the SRD conjunct) and one that cannot
    see the attacker (the C16b composite ``_combatant_can_see`` — a Blinded
    hostile or an Invisible attacker no longer imposes the disadvantage,
    same call shape as ``_target_visibility_maps`` otherwise). Threaded
    into ``ActivityResolutionContext.attacker_ranged_in_melee`` so
    ``activities/attack.py`` can add the ``"ranged_in_melee"`` disadvantage
    source without importing the spatial seam. An unregistered side or an
    untracked attacker position yields ``False``.
    """
    allies = _allied_ids(live, caster.entity_id)
    if not allies:
        return False
    attacker_zone = live.actor_zone.get(caster.entity_id)
    if attacker_zone is None:
        return False
    for hostile in live.initiative:
        if hostile.entity_id in allies or not hostile.is_alive:
            continue
        if conditions_block_actions(active_condition_names(hostile.conditions)):
            continue
        hostile_zone = live.actor_zone.get(hostile.entity_id)
        if hostile_zone is None:
            continue
        if not live.topology.within_range(attacker_zone, hostile_zone, 5):
            continue
        if not _combatant_can_see(live, hostile, caster):
            continue
        return True
    return False


def _range_ft(block: Any) -> int | None:
    """A range block's reach in whole feet, or ``None`` for one given in other
    units ("self", "touch") or as a formula."""
    value, unit_ft = str(block.value or ""), {"ft": 1, "mi": 5280}.get(block.units)
    if unit_ft is None or not value.isdigit() or int(value) == 0:
        return None
    return int(value) * unit_ft


def _id_reaches(live: _LiveCombat, actor_id: str, target_id: str, range_ft: int) -> bool:
    """``_in_range_with_los`` between two creatures; one with no place on the map is
    never out of range."""
    here, there = live.actor_zone.get(actor_id), live.actor_zone.get(target_id)
    if here is None or there is None:
        return True
    return _in_range_with_los(live.topology, here, there, range_ft)


def _within_5_ft(live: _LiveCombat, actor_id: str, target_id: str | None) -> bool:
    actor_zone = live.actor_zone.get(actor_id)
    target_zone = live.actor_zone.get(target_id or "")
    if actor_zone is None or target_zone is None:
        return False
    distance = live.topology.distance_ft(actor_zone, target_zone)
    return distance is not None and distance <= 5


def _spares_turned(live: _LiveCombat, entity_id: str, other_id: str) -> bool:
    """Whether ``entity_id`` leaves ``other_id`` alone because their own side turned it:
    any damage ends that. The rules allow the blow, so a creature somebody plays may still
    strike it on its turn. What the engine chooses never does."""
    turners = _turned_by(live, other_id)
    return bool(turners) and not _allied_ids(live, entity_id).isdisjoint(turners)


def _covered_cells(live: _LiveCombat, area: _LastingArea) -> frozenset[str]:
    """The cells ``area`` covers now. An Emanation covers the cell of its caster too: only
    its caster is the origin SRD 5.2 leaves out, not a creature in the same space."""
    origin = area.origin or live.actor_zone.get(area.owner_id)
    if origin is None:  # pragma: no cover - its caster is on the map
        return frozenset()
    if area.covers is None or area.covers[0] != origin:
        cells = area_cells(live.topology, area.template, origin, area.direction)
        area.covers = (origin, cells | {origin} if area.ground is None else cells)
    return area.covers[1]


def _standing_in(live: _LiveCombat, area: _LastingArea) -> set[str]:
    """The living creatures in ``area``."""
    cells = _covered_cells(live, area)
    return {
        c.entity_id
        for c in live.initiative
        if c.is_alive and live.actor_zone.get(c.entity_id) in cells
    }


def _caught_in(live: _LiveCombat, area: _LastingArea) -> set[str]:
    """The living creatures in ``area`` that it doesn't spare."""
    return {i for i in _standing_in(live, area) if not _is_spared(live, area, i)}


def _is_spared(live: _LiveCombat, area: _LastingArea, entity_id: str) -> bool:
    """Whether ``area`` harms nobody in this creature: its caster or Sculpt Spells left it
    out, or it has the trait that webs don't hold (``LastingGround.no_hold_with``)."""
    return entity_id in area.spared_ids or (
        area.ground is not None and _has_trait(live, entity_id, area.ground.no_hold_with)
    )


def _strongest_first(live: _LiveCombat) -> list[_LastingArea]:
    """The areas in the order their saves are due. Of several castings of one spell "the
    most potent effect" applies, the one of the higher slot, and "the most recent effect
    applies if the castings are equally potent" (SRD 5.2 Combining Spell Effects)."""
    return sorted(reversed(live.lasting_areas), key=lambda area: -area.slot_level)


def _ruled_by(live: _LiveCombat, area: _LastingArea, caught: Collection[str]) -> set[str]:
    """Those among ``caught`` whom ``area`` harms where they stand, and not another casting of
    its spell that lies there too: "the effects of the same spell cast multiple times don't
    combine"."""
    alike = [a for a in _strongest_first(live) if a.spell_id == area.spell_id]
    return {i for i in caught if next((a for a in alike if i in _caught_in(live, a)), None) is area}


def _walked_through(area: _LastingArea, moved: ActorMoved | CombatantMoved) -> bool:
    """Whether a step led "into or within the area" of SRD 5.2 Spike Growth. Who teleports
    there hasn't travelled, and who is pushed has."""
    return (
        area.ground is not None
        and "step" in area.ground.caught
        and moved.actor_id in area.inside
        and (isinstance(moved, ActorMoved) or moved.forced)
    )


def _step_is_told(live: _LiveCombat, mover_id: str) -> bool:
    """Whether a step just taken, not yet reported, has to be before the next one: it brought
    somebody into or out of an area, or led over ground that hurts at each step."""
    for area in live.lasting_areas:
        if not area.catches_who_comes:
            continue
        if (now := _caught_in(live, area)) != area.inside:
            return True
        if area.ground is not None and "step" in area.ground.caught and mover_id in now:
            return True
    return False


def _may_be_thrown_at(
    live: _LiveCombat, monk: Combatant, attacker_id: str, range_ft: int
) -> tuple[str, ...]:
    here = live.actor_zone[monk.entity_id]
    ours = _allied_ids(live, monk.entity_id)

    def away(creature: Combatant) -> tuple[bool, bool, int]:
        cell = live.actor_zone[creature.entity_id]
        return (
            creature.entity_id != attacker_id,
            _spares_turned(live, monk.entity_id, creature.entity_id),
            live.topology.distance_ft(here, cell) or 0,
        )

    return tuple(
        c.entity_id
        for c in sorted(live.initiative, key=away)
        if c.is_alive
        and (c.entity_id == attacker_id or (c.entity_id not in ours and c.hp_current > 0))
        and c.entity_id != monk.entity_id
        and _in_range_with_los(live.topology, here, live.actor_zone[c.entity_id], range_ft)
        and _combatant_can_see(live, monk, c)
    )
