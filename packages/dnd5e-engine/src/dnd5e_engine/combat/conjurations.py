"""Constructs, summons, emanations, ground that lasts, and changes of shape."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import Any

from dnd5e_srd_data.schema.common import Activity, SaveActivity
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.areas import area_template, template_placed
from dnd5e_engine.combat.context import _monster_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import (
    _ANCHOR_FLAG,
    _anchor_identity,
    _drop_concentration,
    _emit_condition_applied,
    _emit_expiry,
    _record_effect_lifecycle_links,
)
from dnd5e_engine.combat.event_folding import _resolution_emitter
from dnd5e_engine.combat.live_state import _LastingArea, _LiveCombat
from dnd5e_engine.combat.roster import (
    _clamp_movement_budget,
    _current_movement_cap,
    _find_combatant,
    _is_wild_shaped,
    _origin_entity,
    _refit_movement,
    _transform_of,
    _update_combatant,
)
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _caught_in,
    _covered_cells,
    _ruled_by,
    _strongest_first,
    _walked_through,
)
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    CombatantMoved,
    EffectExpired,
    EffectExpiryReason,
    SaveRolled,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names
from dnd5e_engine.spellcasting import (
    emanation_halves_speed,
    ground_harm,
    lasting_emanation,
    lasting_ground,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import EffectSource

# ── Areas that last (SRD 5.2 Spirit Guardians, Web) ─────────────────────────


def _raise_emanation(
    live: _LiveCombat,
    caster: Combatant,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    spared_ids: Collection[str] | None,
) -> None:
    """Keep the Emanation a cast of ``spell`` surrounds its caster with. The save of
    those the cast was aimed at is made, and was theirs for this turn; whoever else stands
    there makes it now (a readied cast is aimed at its caster). ``spared_ids`` are the
    creatures it leaves alone, ``None`` for the caster's side; an Emanation's origin is
    never in it."""
    if spell is None or actx is None or (save := lasting_emanation(spell)) is None:
        return
    template = area_template(save)
    assert template is not None  # each of these spells has a radius
    spared = _allied_ids(live, caster.entity_id) if spared_ids is None else spared_ids
    emanation = _LastingArea(
        **_cast_as(caster, spell, actx),
        template=template,
        spared_ids=frozenset({*spared, caster.entity_id}),
        halves_speed=emanation_halves_speed(spell),
        anchor=_anchor_identity(spell.slug, caster.entity_id),
    )
    emanation.inside = _caught_in(live, emanation)
    emanation.saved = emanation.inside & {target.entity_id for target in actx.targets}
    before = _current_movement_cap(live)
    _put_area(live, emanation)
    _refit_movement(live, before)
    _force_area_save(live, emanation, _ruled_by(live, emanation, emanation.inside))


def _put_area(live: _LiveCombat, area: _LastingArea) -> None:
    """Add a new area. One that its caster concentrates on takes the place of the same
    spell's before; two that need no concentration lie there together (SRD 5.2 Grease)."""
    if area.turns_left is None:
        live.lasting_areas = [
            other
            for other in live.lasting_areas
            if (other.owner_id, other.spell_id) != (area.owner_id, area.spell_id)
        ]
    live.lasting_areas.append(area)


def _cast_as(caster: Combatant, spell: Spell, actx: ActivityResolutionContext) -> dict[str, Any]:
    """What the later saves against an area of ``spell`` need to know of its cast."""
    return {
        "owner_id": caster.entity_id,
        "spell_id": spell.slug,
        "slot_level": actx.slot_level or spell.level,
        "spellcasting_ability": actx.spellcasting_ability,
        "save_dc": actx.save_dc_override if actx.parent_chain else None,
        "damage_type_choices": dict(actx.damage_type_choices),
    }


def _lay_ground(
    live: _LiveCombat,
    caster: Combatant,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
    placed_since: int | None,
) -> None:
    """Keep the area that a cast of ``spell`` put on the ground (``lasting_ground``), where its
    ``AreaTargeted`` says. A readied cast puts it nowhere. Who made the save of the cast has
    made this turn's, and whom Sculpt Spells left out of it succeeds on the later ones too."""
    ground = lasting_ground(spell) if spell is not None else None
    since = pre_event_count if placed_since is None else placed_since
    placed = next(
        (
            e
            for e in reversed(live.event_log[since:])
            if isinstance(e, AreaTargeted) and e.actor_id == caster.entity_id
        ),
        None,
    )
    if spell is None or ground is None or actx is None or placed is None:
        return
    if spell.concentration and caster.entity_id not in live.concentration_chain:
        return  # its own area broke it
    turns = ground.turns
    if turns is not None and live.current_actor_id == caster.entity_id:
        turns += 1  # the end of this turn counts one off
    area = _LastingArea(
        **_cast_as(caster, spell, actx),
        template=template_placed(placed.shape, placed.size_ft, at_a_point=placed.direction is None),
        ground=ground,
        origin=placed.origin,
        direction=placed.direction,
        spared_ids=frozenset(placed.excluded_ids),
        turns_left=turns,
    )
    area.inside = _caught_in(live, area)
    if ground.once_a_turn:
        area.saved = {target.entity_id for target in actx.targets}
    _put_area(live, area)
    _after_failed_saves(live, area, pre_event_count)


def _area_harm(area: _LastingArea) -> Activity:
    """The save, or the damage, of whoever ``area`` catches."""
    spell = get_lib_loader().get_spell(area.spell_id)
    assert spell is not None  # it was cast
    if area.ground is not None:
        return ground_harm(spell)
    save = lasting_emanation(spell)
    assert save is not None  # ``_raise_emanation`` read it
    return save


def _follow_areas(live: _LiveCombat, moved: ActorMoved | CombatantMoved | None = None) -> None:
    """After any creature has moved or arrived, or an area has: who stands in each area now,
    what movement that leaves the current actor, and the saves of whoever is newly in one.
    SRD 5.2: "whenever the Emanation enters a creature's space and whenever a creature
    enters the Emanation"."""
    if not live.lasting_areas:
        return
    before = _current_movement_cap(live)
    due: list[tuple[_LastingArea, set[str]]] = []
    for area in _strongest_first(live):
        now = _caught_in(live, area)
        caught = now - area.inside if area.ground is None or "enter" in area.ground.caught else ()
        area.inside = now
        if moved is not None and _walked_through(area, moved):
            caught = {moved.actor_id}
        due.append((area, _ruled_by(live, area, caught)))
    _refit_movement(live, before)
    for area, those in due:
        _force_area_save(live, area, those, entering=True)


def _hook_area_saves(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook. SRD 5.2 Spirit Guardians: "or ends its turn there". Then what
    lasts for a number of its caster's turns is a turn nearer to its end."""
    if actor_id is None:
        return
    due = [
        area
        for area in _strongest_first(live)
        if (area.ground is None or "end" in area.ground.caught)
        and _ruled_by(live, area, {actor_id})
    ]
    for area in due:
        _force_area_save(live, area, {actor_id})
    for area in list(live.lasting_areas):
        if area.turns_left is not None and area.owner_id == actor_id:
            area.turns_left -= 1
            if area.turns_left <= 0:
                live.lasting_areas.remove(area)


def _hook_ground_at_turn_start(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 Cloudkill: "The Sphere moves 10 feet away from you at the
    start of each of your turns"; Web: "or starts its turn there"."""
    if actor_id is None:
        return
    for area in _strongest_first(live):
        here = live.actor_zone.get(area.owner_id)
        if area.ground is None or area.origin is None or here is None:
            continue
        if area.ground.drifts_ft and area.owner_id == actor_id:
            drift = live.topology.push_path(here, area.origin, area.ground.drifts_ft)
            if drift:
                area.origin = drift[-1]
                _follow_areas(live)
    due = [
        area
        for area in _strongest_first(live)
        if area.ground is not None
        and "start" in area.ground.caught
        and _ruled_by(live, area, {actor_id})
    ]
    for area in due:
        _force_area_save(live, area, {actor_id})


def _force_area_save(
    live: _LiveCombat, area: _LastingArea, caught: Collection[str], *, entering: bool = False
) -> None:
    """The save of those among ``caught`` that have not made it this turn, and its damage,
    rolled as at the cast: once for all of them, with the caster's own DC and the slot
    the spell was cast with."""
    ground = area.ground
    owner = _find_combatant(live, area.owner_id)
    spell = get_lib_loader().get_spell(area.spell_id)
    if area not in live.lasting_areas or owner is None or spell is None:
        return  # the saves of another one ended it
    limited = ground is None or ground.once_a_turn or (entering and ground.once_entering)
    targets = [
        c
        for c in live.initiative
        if c.entity_id in caught
        and c.is_alive
        and not (limited and _has_saved(live, area, c.entity_id))
    ]
    if limited:
        area.saved |= {c.entity_id for c in targets}
    harm = _area_harm(area)
    held = {c.entity_id for c in targets if _held_by_spell(live, c.entity_id, area)}
    if held and isinstance(harm, SaveActivity):
        # What holds a creature already can't hold it twice, and may still hurt it.
        again = harm.model_copy(update={"effects": []})
        hurt = [c for c in targets if c.entity_id in held] if harm.damage.parts else []
        _resolve_area_harm(live, owner, area, spell, again, hurt)
        targets = [c for c in targets if c.entity_id not in held]
    _resolve_area_harm(live, owner, area, spell, harm, targets)


def _has_saved(live: _LiveCombat, area: _LastingArea, entity_id: str) -> bool:
    """Whether the creature has made the save of ``area`` this turn, or that of another casting
    of its spell that lies where it stands. One that lies elsewhere is a spell of its own."""
    here = live.actor_zone.get(entity_id)
    return any(
        entity_id in other.saved
        and (
            other is area
            or (other.spell_id == area.spell_id and here in _covered_cells(live, other))
        )
        for other in live.lasting_areas
    )


def _held_by_spell(live: _LiveCombat, entity_id: str, area: _LastingArea) -> bool:
    """Whether an effect of the spell that made ``area``, by the same caster, is on this
    creature."""
    return area.ground is not None and any(
        effect.source is not None
        and effect.source.id == area.spell_id
        and _origin_entity(effect.origin) == area.owner_id
        and not effect.flags.get(_ANCHOR_FLAG)
        for effect in live.active_effects.get(entity_id, [])
    )


def _resolve_area_harm(
    live: _LiveCombat,
    owner: Combatant,
    area: _LastingArea,
    spell: Spell,
    harm: Activity,
    targets: list[Combatant],
) -> None:
    if not targets:
        return
    payload = _build_hydration_payload(live)
    pre_event_count = len(live.event_log)
    ctx = build_activity_context(
        owner,
        targets,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        slot_level=area.slot_level,
        base_spell_level=spell.level,
        spellcasting_ability=area.spellcasting_ability,
        concentration=area.ground is not None and spell.concentration,
        source_passive_effects=[] if area.ground is None else spell.passive_effects,
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        spell_book={},
        damage_type_choices=area.damage_type_choices,
        # As at the cast: cover counts from where the area is, wherever its caster went.
        **_monster_context_kwargs(live, owner, targets, payload, origin_cell=area.origin),
    )
    if area.save_dc is not None:
        ctx = replace(ctx, save_dc_override=area.save_dc)
    resolve_activity(harm, ctx)
    if area.ground is not None:
        _record_effect_lifecycle_links(live, owner, pre_event_count, actx=ctx, goes_on=True)
        _after_failed_saves(live, area, pre_event_count)
    _sync_legendary_resistance(live, pre_event_count)


def _after_failed_saves(live: _LiveCombat, area: _LastingArea, pre_event_count: int) -> None:
    """What a failed save against ``area`` does that its spell's data has as text alone. SRD
    5.2 Sleet Storm: "have the Prone condition and lose Concentration"."""
    ground = area.ground
    if ground is None or not ground.knocks_prone:
        return
    for event in live.event_log[pre_event_count:]:
        if (
            not isinstance(event, SaveRolled)
            or event.succeeded
            or event.source_id != area.spell_id
            or (target := _find_combatant(live, event.target_id)) is None
        ):
            continue
        if "prone" not in active_condition_names(target.conditions):
            _emit_condition_applied(live, target, "prone")
        if ground.breaks_concentration:
            _drop_concentration(live, target.entity_id)


def _end_transform(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s transformation, if any, through its effect: a
    transformation its caster concentrates on (Polymorph) ends that
    concentration, the one path C13 cascades; any other (Wild Shape) expires
    its effect directly. Either way ``_revert_transform_on_expiry`` reverts it."""
    transform = live.transforms.get(entity_id)
    if transform is None:
        return
    identity = (entity_id, transform.effect_id, transform.origin)
    caster_id = transform.origin.split(":", 2)[-1]
    if identity in live.concentration_chain.get(caster_id, []):
        _drop_concentration(live, caster_id, reason=reason)
        return
    _emit_expiry(live, (entity_id, transform.effect_id, transform.origin), reason)


def _revert_transform_on_expiry(live: _LiveCombat, event: EffectExpired) -> None:
    """Revert the creature whose transformation effect just expired: restore
    every stashed field and the monster's own actions, re-clamp its movement,
    and — for Polymorph's own grant — empty its Temporary Hit Points ("These
    Temporary Hit Points vanish if any remain when the spell ends"). Wild
    Shape's Temporary Hit Points stay."""
    transform = live.transforms.get(event.target_id)
    if transform is None or (transform.effect_id, transform.origin) != (
        event.effect_id,
        event.origin,
    ):
        return
    del live.transforms[event.target_id]
    _update_combatant(live, event.target_id, **transform.stash)
    if transform.original_monster_slug is None:
        live.monster_slug_by_entity.pop(event.target_id, None)
    else:
        live.monster_slug_by_entity[event.target_id] = transform.original_monster_slug
    if transform.original_action_uses is None:
        live.monster_action_uses_by_entity.pop(event.target_id, None)
    else:
        live.monster_action_uses_by_entity[event.target_id] = transform.original_action_uses
    _clamp_movement_budget(live, event.target_id)
    if transform.clears_temp_hp_on_end:
        live.tracked_temp_hp[event.target_id] = 0
        _update_combatant(live, event.target_id, temp_hp=0)


def _end_wild_shape(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s Wild Shape form, if it is in one. SRD 5.2: "You stay
    in that form ... until you use Wild Shape again, have the Incapacitated
    condition, or die. You can also leave the form early as a Bonus Action."
    A Polymorph form is its spell's to end."""
    if _is_wild_shaped(live, entity_id):
        _end_transform(live, entity_id, reason)


def _end_polymorph_on_depletion(live: _LiveCombat, target_id: str) -> None:
    """SRD 5.2 Polymorph: "The spell ends early on the target if it has no
    Temporary Hit Points left." The damage fold calls this after Temporary Hit
    Points absorb a hit and before it writes Hit Points, so the rest of that
    hit lands on the creature's own Hit Points. A Wild Shape form is kept: it
    does not end with its Temporary Hit Points."""
    transform = _transform_of(live, target_id)
    if (
        transform is not None
        and transform.source == "polymorph"
        and live.tracked_temp_hp.get(target_id, 0) == 0
    ):
        _end_transform(live, target_id, "temp_hp_depleted")
