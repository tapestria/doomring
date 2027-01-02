"""Constructs, summons, emanations, ground that lasts, and changes of shape."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import Any

from dnd5e_srd_data.schema.common import Activity, SaveActivity
from dnd5e_srd_data.schema.monster import Monster
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.actor_stats import ABILITY_CODES, proficiency_bonus_of, skill_ability
from dnd5e_engine.activities.build_context import build_activity_context, spell_attack_magnitudes
from dnd5e_engine.activities.conjuration import (
    CONJURATION_ALLOWLIST,
    ENCHANTED_WEAPON_FLAG,
    SUMMONS,
    TRANSFORM_FORM_FLAG,
    TRANSFORM_RIDERS,
    ConjurationCarrier,
    StatBlockMagnitudes,
    SummonRequest,
    SummonRollData,
    TransformSource,
    evaluate_summon_formula,
    summon_attack_count,
    summon_magnitudes,
    uses_summon_roll_data,
)
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.monster_actions import multiattack_count
from dnd5e_engine.activities.passive_stats import CombatantMovementModes, CombatantSenses
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.areas import area_template, template_placed
from dnd5e_engine.combat.aiming import _grid_cells_by_distance, _spellcasting_ability_for
from dnd5e_engine.combat.area_aiming import _is_map_cell
from dnd5e_engine.combat.context import _monster_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import (
    _ANCHOR_FLAG,
    _anchor_identity,
    _drop_concentration,
    _emit_condition_applied,
    _emit_expiry,
    _expire_effect,
    _record_effect_lifecycle_links,
)
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import (
    _Construct,
    _LastingArea,
    _LiveCombat,
    _Summon,
    _Transform,
)
from dnd5e_engine.combat.names import _WILD_SHAPE_EFFECT_ID, _WILD_SHAPE_FEATURE
from dnd5e_engine.combat.resources import (
    _hydrate_monster_action_uses,
    _legendary_action_uses_max,
    _legendary_resistance_max,
)
from dnd5e_engine.combat.roster import (
    _clamp_movement_budget,
    _class_levels,
    _current_movement_cap,
    _find_combatant,
    _insert_into_roster,
    _is_wild_shaped,
    _origin_entity,
    _own_attacks_per_action,
    _refit_movement,
    _transform_of,
    _update_combatant,
)
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _blindsight_reaches_zone,
    _caught_in,
    _covered_cells,
    _in_range_with_los,
    _occupied_cells,
    _range_ft,
    _ruled_by,
    _strongest_first,
    _walked_through,
)
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    CastFailedReason,
    CombatantJoined,
    CombatantMoved,
    EffectApplied,
    EffectExpired,
    EffectExpiryReason,
    SaveRolled,
    TempHpApplied,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import Condition, active_condition_names, is_condition_active
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.spellcasting import (
    emanation_halves_speed,
    ground_harm,
    lasting_emanation,
    lasting_ground,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect, EffectSource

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


def _conjuration_carrier(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> ConjurationCarrier | None:
    """The pre-validated inputs an allowlisted conjuration resolves with, or
    ``None`` for every other intent (its activities stay narrative). Echoes
    what ``_conjuration_gate_failure`` already accepted."""
    source = (
        intent.spell_id
        if intent.intent_type == "cast_spell"
        else intent.feature_id
        if intent.intent_type == "use_feature"
        else None
    ) or ""
    kind = CONJURATION_ALLOWLIST.get(source)
    if kind == "enchant":
        return ConjurationCarrier(source_slug=source, weapon_slug=intent.weapon_id)
    if kind == "construct":
        return ConjurationCarrier(source_slug=source, cell=_construct_cell(live, current, intent))
    if kind == "summon":
        # SRD 5.2 Summon Dragon: the space ``_summon_cast_failure`` accepted.
        return ConjurationCarrier(
            source_slug=source, cell=_summon_placement(live, current, intent)[0]
        )
    if kind == "transform":
        # SRD 5.2 Wild Shape: the Beast form ``_wild_shape_failure`` accepted;
        # a leave names none and resolves nothing.
        return (
            ConjurationCarrier(source_slug=source, form_slug=intent.form_id)
            if intent.form_id
            else None
        )
    if kind == "transform_rider":
        # SRD 5.2 Polymorph: the Beast form ``_polymorph_form_failure`` accepted;
        # fold step 2 applies it on a failed save.
        return ConjurationCarrier(source_slug=source, form_slug=intent.form_id)
    return None


def _end_superseded_enchantments(
    live: _LiveCombat,
    caster: Combatant,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
) -> None:
    """SRD 5.2 Magic Weapon: "The spell ends early if you cast it again." After
    an enchant cast, every other live enchantment this caster made ends
    (``remove_ieffect``), whichever weapon or creature it is on. A recast at
    the same tier on the same creature has the same identity as the old
    effect; the expiry fold pops the first match, which is the older one."""
    if actx is None or actx.conjuration is None or actx.conjuration.weapon_slug is None:
        return
    applied_now = {
        id(ev.effect) for ev in live.event_log[pre_event_count:] if isinstance(ev, EffectApplied)
    }
    superseded = [
        effect
        for effects in live.active_effects.values()
        for effect in effects
        if ENCHANTED_WEAPON_FLAG in effect.flags
        and effect.origin.startswith("cast:")
        and effect.origin.split(":", 2)[2:] == [caster.entity_id]
        and id(effect) not in applied_now
    ]
    for effect in superseded:
        _expire_effect(live, effect, "remove_ieffect")


# ── C21 constructs (SRD 5.2 Spiritual Weapon) ─────────────────────────────


def _construct_id(owner_id: str, spell_id: str) -> str:
    """One construct per owner and spell: a recast replaces it."""
    return f"construct:{owner_id}:{spell_id}"


def _repeated_construct(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> _Construct | None:
    """The live construct an ``attack`` repeats: the one its ``spell_id`` names
    that ``current`` owns. The field names a force only to that force's owner;
    on any other attack it is not read."""
    if intent.intent_type != "attack" or not intent.spell_id:
        return None
    return live.constructs.get(_construct_id(current.entity_id, intent.spell_id))


def _construct_cell(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> str | None:
    """Where a construct cast places its force. SRD 5.2 Spiritual Weapon: "The
    force appears within range in a space of your choice" — the intent's
    ``target_zone_id``; else the named target's space (the immediate attack is
    against "one creature within 5 feet of the force"); else the caster's."""
    if intent.target_zone_id is not None:
        return intent.target_zone_id
    target_cell = live.actor_zone.get(intent.target_id) if intent.target_id else None
    return target_cell or live.actor_zone.get(current.entity_id)


def _apply_construct_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 5: seat each construct this resolution requested and make its
    immediate attack (SRD 5.2 Spiritual Weapon: "you can immediately make one
    melee spell attack against one creature within 5 feet of the force").

    Runs after the concentration anchor, so the construct records a live
    identity, and a same-spell recast's drop has already ended the old
    construct. A living named target is attacked; with none, the force waits."""
    from dnd5e_engine.combat.monster_acts import _resolve_construct_attack  # cycle

    if actx is None:
        return
    for request in actx.construct_requests:
        construct = _Construct(
            construct_id=_construct_id(request.owner_id, request.spell_id),
            owner_id=request.owner_id,
            spell_id=request.spell_id,
            cell=request.cell,
            slot_level=request.slot_level,
            anchor=_anchor_identity(request.spell_id, request.owner_id),
            cast_round=live.round_number,
        )
        live.constructs[construct.construct_id] = construct
        for target_id in request.target_ids:
            target = _find_combatant(live, target_id)
            if target is not None and target_id not in live.dead_ids:
                _resolve_construct_attack(live, caster, construct, target)


def _construct_spellcasting_ability(owner: Combatant, spell_id: str) -> str | None:
    """The ability a construct's or summon's attack uses: the owner's ability
    for ``spell_id`` (``_spellcasting_ability_for``: its own entry in
    ``spell_abilities``, else its class's), else its stat block's (a monster),
    else ``None`` (the legacy fallbacks of a classless caster)."""
    return _spellcasting_ability_for(owner, spell_id) or owner.spellcasting_ability


# ── C21 roster summons (SRD 5.2 Summon Dragon) ─────────────────────────────


def _is_free_cell(live: _LiveCombat, cell: str) -> bool:
    """SRD 5.2: "A space is unoccupied if no creatures are in it and it isn't
    completely filled by objects." """
    return _is_map_cell(live, cell) and cell not in _occupied_cells(live, exclude=())


def _sees_cell(live: _LiveCombat, creature: Combatant, cell: str, range_ft: int) -> bool:
    """ "A space that you can see within range": in line of sight, not behind total
    cover, and the creature is not Blinded (SRD 5.2: "You can't see") unless its
    Blindsight reaches there (``_blindsight_reaches_zone``)."""
    return _in_range_with_los(
        live.topology, live.actor_zone[creature.entity_id], cell, range_ft
    ) and (
        not is_condition_active(Condition.BLINDED, active_condition_names(creature.conditions))
        or _blindsight_reaches_zone(live, creature, cell)
    )


def _summon_placement(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> tuple[str | None, CastFailedReason | None]:
    """Where a summon cast seats its creature, ``(cell, None)``, or why it
    cannot, ``(None, reason)``.

    SRD 5.2 Summon Dragon: "It manifests in an unoccupied space that you can
    see within range". A space is legal when the caster can measure it, it is
    within the spell's range with line of sight and not behind total cover,
    the caster is not Blinded (SRD 5.2: "You can't see") unless its Blindsight
    reaches the space (``_blindsight_reaches_zone``), and it is one of the
    grid's own cell ids (``col,row``) that no living creature occupies. An
    explicit ``target_zone_id`` must be legal: an invalid, non-canonical or
    occupied cell is ``"target_invalid"``, one beyond range or out of sight
    ``"out_of_range"``. Without one, the first legal cell of the fixed scan
    outward from the caster. A creature ``target_id`` plays no part: the
    spell targets a space.
    """
    caster_cell = live.actor_zone.get(current.entity_id)
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    range_ft = _range_ft(spell.range) if spell is not None else None
    if caster_cell is None or range_ft is None:
        return None, "out_of_range"
    if intent.target_zone_id is not None:
        if not _is_free_cell(live, intent.target_zone_id):
            return None, "target_invalid"
        if not _sees_cell(live, current, intent.target_zone_id, range_ft):
            return None, "out_of_range"
        return intent.target_zone_id, None
    cell = next(
        (
            c
            for c in _grid_cells_by_distance(live.topology, caster_cell, range_ft)
            if _is_free_cell(live, c) and _sees_cell(live, current, c, range_ft)
        ),
        None,
    )
    return (cell, None) if cell is not None else (None, "out_of_range")


def _summon_id(live: _LiveCombat, owner_id: str, stat_block_slug: str) -> str:
    """``summon:<owner>:<stat block>:<n>``, ``n`` counting the owner's summons
    from 1: a recast or a re-summon never reuses an id."""
    count = live.summon_counts.get(owner_id, 0) + 1
    live.summon_counts[owner_id] = count
    return f"summon:{owner_id}:{stat_block_slug}:{count}"


def _summon_insert_index(live: _LiveCombat, owner_id: str) -> int:
    """The roster slot a new summon of ``owner_id`` takes: right after its
    owner and after the owner's summons already acting there. SRD 5.2 Summon
    Dragon: "the creature shares your Initiative count, but it takes its turn
    immediately after yours" — a slot, never a re-sort (the tie-break by
    Dexterity could put the creature ahead of its caster)."""
    ids = [c.entity_id for c in live.initiative]
    index = ids.index(owner_id) + 1
    while (
        index < len(ids)
        and (summon := live.summons.get(ids[index])) is not None
        and summon.owner_id == owner_id
    ):
        index += 1
    return index


def _summon_combatant(
    owner: Combatant,
    monster: Monster,
    *,
    entity_id: str,
    ac: int,
    hp: int,
    magnitudes: StatBlockMagnitudes,
) -> Combatant:
    """The summoned creature as a ``Monster`` combatant acting from
    ``monster``'s stat block at its summoner's numbers: ``ac`` and ``hp`` as
    the spell's bonuses made them, the magnitudes' Proficiency Bonus, and the
    flat to-hit on the legacy ``attack_bonus`` too. It shares its owner's
    Initiative count and enters with its full walking Speed."""
    return Combatant(
        entity_id=entity_id,
        entity_type="Monster",
        name=monster.name,
        initiative=owner.initiative,
        hp_current=hp,
        hp_max=hp,
        creature_type=monster.creature_type.value,
        attack_bonus=magnitudes.attack_bonus,
        movement_remaining=monster.movement.walk or 0,
        **(
            _stat_block_fields(monster)
            | {"ac": ac, "proficiency_bonus_override": magnitudes.proficiency_bonus}
        ),
    )


def _seat_summon(live: _LiveCombat, caster: Combatant, request: SummonRequest) -> None:
    """Seat the creature ``request`` summons and announce it with
    ``CombatantJoined``. Draws nothing.

    SRD 5.2 Summon Dragon: "Use the spell slot's level for the spell's level in
    the stat block." The spell's ``bonuses`` give the Draconic Spirit's "AC 14
    + the spell's level" and "HP 50 + 10 for each spell level above 5", and its
    ``match`` flags the summoner's spell attack and Proficiency Bonus; the
    Multiattack count reads the slot level. The creature records its caster's
    concentration anchor, so it leaves when that concentration ends."""
    monster = get_lib_loader().get_monster(SUMMONS[request.spell_id].stat_block_slug)
    # The registry test pins that every ``SUMMONS`` stat block loads with an AC.
    assert monster is not None
    assert monster.ac is not None
    ability = _construct_spellcasting_ability(caster, request.spell_id)
    spell_attack, modifier = spell_attack_magnitudes(caster, ability)
    roll_data = SummonRollData(level=request.slot_level, mod=modifier)
    ac = monster.ac + evaluate_summon_formula(request.bonuses.ac, roll_data)
    hp = monster.hp + evaluate_summon_formula(request.bonuses.hp, roll_data)
    magnitudes = summon_magnitudes(
        monster,
        request.match,
        spell_attack_bonus=spell_attack,
        proficiency_bonus=proficiency_bonus_of(caster),
        attack_damage_bonus=evaluate_summon_formula(request.bonuses.attack_damage, roll_data),
    )
    count = summon_attack_count(monster, roll_data)
    entity_id = _summon_id(live, caster.entity_id, monster.slug)
    index = _summon_insert_index(live, caster.entity_id)
    after = live.initiative[index - 1].entity_id
    _insert_into_roster(
        live,
        _summon_combatant(
            caster, monster, entity_id=entity_id, ac=ac, hp=hp, magnitudes=magnitudes
        ),
        index,
        zone_id=request.cell,
    )
    live.monster_slug_by_entity[entity_id] = monster.slug
    live.monster_action_uses_by_entity[entity_id] = _hydrate_monster_action_uses(monster)
    live.summons[entity_id] = _Summon(
        entity_id=entity_id,
        owner_id=caster.entity_id,
        spell_id=request.spell_id,
        stat_block_slug=monster.slug,
        slot_level=request.slot_level,
        anchor=_anchor_identity(request.spell_id, caster.entity_id),
        magnitudes=magnitudes,
        attacks_per_action=count if count is not None else multiattack_count(monster),
    )
    _emit(
        live,
        CombatantJoined(
            entity_id=entity_id,
            name=monster.name,
            stat_block_slug=monster.slug,
            origin_caster_id=caster.entity_id,
            spell_id=request.spell_id,
            initiative_count=caster.initiative,
            after_entity_id=after,
            zone_id=request.cell,
            hp_max=hp,
            ac=ac,
        ),
    )


def _apply_summon_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 6: seat each creature this resolution summoned. Runs after the
    concentration anchor, so the creature records a live identity, and a
    same-spell recast's drop has already dismissed the old creature."""
    if actx is None:
        return
    for request in actx.summon_requests:
        _seat_summon(live, caster, request)


# ── C21 transformations (SRD 5.2 Wild Shape, Polymorph) ────────────────────


def _printed_expertise(monster: Monster) -> list[str]:
    """The skills whose printed bonus holds the Proficiency Bonus twice (Priest: "Skills
    Medicine +7", with Wisdom +3 and a Proficiency Bonus of +2)."""

    def modifier(skill: str) -> int:
        ability = skill_ability(skill)
        assert ability is not None  # ``Monster.skills`` has the SRD's skills alone
        return ability_modifier(getattr(monster.ability_scores, ability))

    return [
        skill
        for skill, bonus in monster.skills.model_dump().items()
        if bonus is not None and bonus >= modifier(skill) + 2 * monster.proficiency_bonus
    ]


def _stat_block_fields(monster: Monster) -> dict[str, Any]:
    """The ``Combatant`` fields of a creature acting wholly from ``monster``'s
    stat block: its physical statistics (``_physical_stat_fields``) and its
    INT / WIS / CHA, Proficiency Bonus, proficiencies, spellcasting ability and
    legendary pools. A Polymorph form (SRD 5.2: "The target's game statistics
    are replaced by the stat block of the chosen Beast") and a summoned
    creature both take all of them."""
    scores = monster.ability_scores
    legendary_actions = _legendary_action_uses_max(monster)
    legendary_resistances = _legendary_resistance_max(monster)
    return _physical_stat_fields(monster) | {
        "intelligence": scores.int,
        "wisdom": scores.wis,
        "charisma": scores.cha,
        "proficiency_bonus_override": monster.proficiency_bonus,
        "save_proficiencies": [
            a for a in ABILITY_CODES if getattr(monster.saving_throws, a) is not None
        ],
        "skill_proficiencies": [k for k, v in monster.skills.model_dump().items() if v is not None],
        "skill_expertise": _printed_expertise(monster),
        "spellcasting_ability": monster.spellcasting_ability,
        "legendary_actions_max": legendary_actions,
        "legendary_actions_remaining": legendary_actions,
        "legendary_resistances_max": legendary_resistances,
        "legendary_resistances_remaining": legendary_resistances,
    }


def _monster_senses(monster: Monster) -> CombatantSenses:
    """A stat block's special senses (SRD 5.2 §Senses: Blindsight, Darkvision,
    Tremorsense, Truesight), without its Passive Perception."""
    return CombatantSenses(
        darkvision=monster.senses.darkvision,
        blindsight=monster.senses.blindsight,
        tremorsense=monster.senses.tremorsense,
        truesight=monster.senses.truesight,
    )


def _physical_stat_fields(form: Monster) -> dict[str, Any]:
    """AC, STR / DEX / CON, Speed and movement modes, senses, damage and
    condition traits, trait mechanics, and a 5-ft reach (the corpus carries no
    melee reach) — the stat block every transformation swaps in."""
    scores = form.ability_scores
    return {
        "ac": form.ac,
        # What the creature wore melds into the form, or is the form's own Armor Class.
        "ac_on_top": 0,
        "strength": scores.str,
        "dexterity": scores.dex,
        "constitution": scores.con,
        "base_speed": form.movement.walk or 0,
        "movement_modes": CombatantMovementModes(
            climb=form.movement.climb,
            swim=form.movement.swim,
            fly=form.movement.fly,
            burrow=form.movement.burrow,
        ),
        "senses": _monster_senses(form),
        "melee_reach_ft": 5,
        "damage_resistances": list(form.damage_resistances),
        "damage_immunities": list(form.damage_immunities),
        "damage_vulnerabilities": list(form.damage_vulnerabilities),
        "condition_immunities": list(form.condition_immunities),
        "physical_resistances_nonmagical_only": False,
        "trait_mechanics": [a.mechanic for a in form.special_abilities if a.mechanic is not None],
    }


def _form_stat_fields(target: Combatant, form: Monster, source: TransformSource) -> dict[str, Any]:
    """The ``Combatant`` fields a transformation into ``form`` replaces, with
    the form's values.

    Both sources swap the physical stat block: AC, STR / DEX / CON, Speed and
    movement modes, senses, damage and condition traits, trait mechanics, and a
    5-ft reach (the corpus carries no melee reach). SRD 5.2 Polymorph: "The
    target's game statistics are replaced by the stat block of the chosen
    Beast, but the target retains its alignment, personality, creature type,
    Hit Points, and Hit Point Dice" — so it also takes the form's INT / WIS /
    CHA, Proficiency Bonus, proficiencies, spellcasting ability and legendary
    pools. SRD 5.2 Wild Shape: "you retain your creature type; Hit Points; Hit
    Point Dice; Intelligence, Wisdom, and Charisma scores; class features;
    languages; and feats. You also retain your skill and saving throw
    proficiencies and use your Proficiency Bonus for them, in addition to
    gaining the proficiencies of the creature." A druid's Proficiency Bonus is
    never below a CR 1 or lower Beast's, so the union already gives "the one in
    the stat block" whenever that is higher.
    """
    if source == "polymorph":
        return _stat_block_fields(form)
    saves = [a for a in ABILITY_CODES if getattr(form.saving_throws, a) is not None]
    skills = [k for k, v in form.skills.model_dump().items() if v is not None]
    return _physical_stat_fields(form) | {
        "save_proficiencies": [
            *target.save_proficiencies,
            *(a for a in saves if a not in target.save_proficiencies),
        ],
        "skill_proficiencies": [
            *target.skill_proficiencies,
            *(k for k in skills if k not in target.skill_proficiencies),
        ],
    }


def _apply_transform(
    live: _LiveCombat,
    target_id: str,
    form: Monster,
    *,
    source: TransformSource,
    effect: ActiveEffect,
    temp_hp: int,
) -> None:
    """Shape-shift ``target_id`` into ``form`` (which has an AC: the form gates
    check it), carried by ``effect``.

    An earlier transformation of the target ends first (Wild Shape used again;
    a second Polymorph). Then the effect lands, the replaced fields are stashed
    and swapped, a monster target acts from the form's actions, and the
    creature gains ``temp_hp`` Temporary Hit Points in its one bucket.
    Polymorph's grant vanishes when the spell ends ("These Temporary Hit Points
    vanish if any remain when the spell ends"), but only a bucket the grant
    raised is the grant's. The form's Multiattack sets the Attack action's
    count; Wild Shape keeps the creature's own Extra Attack when that is more,
    since it retains its class features.
    """
    _end_transform(live, target_id, "remove_ieffect")
    target = _find_combatant(live, target_id)
    if target is None:
        return
    _emit(live, EffectApplied(effect=effect))
    fields = _form_stat_fields(target, form, source)
    is_monster = target.entity_type != "Character"
    attacks = multiattack_count(form)
    live.transforms[target_id] = _Transform(
        entity_id=target_id,
        form_slug=form.slug,
        source=source,
        effect_id=effect.id,
        origin=effect.origin,
        stash={name: getattr(target, name) for name in fields},
        original_monster_slug=live.monster_slug_by_entity.get(target_id) if is_monster else None,
        original_action_uses=(
            live.monster_action_uses_by_entity.get(target_id) if is_monster else None
        ),
        form_proficiency_bonus=form.proficiency_bonus,
        attacks_per_action=(
            max(attacks, _own_attacks_per_action(target)) if source == "wild-shape" else attacks
        ),
        clears_temp_hp_on_end=(
            source == "polymorph" and temp_hp > live.tracked_temp_hp.get(target_id, 0)
        ),
    )
    _update_combatant(live, target_id, **fields)
    if is_monster:
        live.monster_slug_by_entity[target_id] = form.slug
        live.monster_action_uses_by_entity[target_id] = _hydrate_monster_action_uses(form)
    _clamp_movement_budget(live, target_id)
    _emit(live, TempHpApplied(target_id=target_id, amount=temp_hp))


def _validated_beast_form(form_id: str | None) -> Monster | None:
    """The corpus Beast ``form_id`` names when a shape-shift can take it (C21:
    Wild Shape and Polymorph turn a creature into "a Beast form"): a Beast
    stat block with an Armor Class that is not a summon stat block. ``None``
    for an unknown slug, a non-Beast or an unusable stat block."""
    form = get_lib_loader().get_monster(form_id) if form_id else None
    if (
        form is None
        or form.creature_type != "beast"
        or form.ac is None
        or uses_summon_roll_data(form)
    ):
        return None
    return form


def _apply_transform_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 1 (C21): shape-shift every creature this resolution's
    ``transform`` activity asked for — Wild Shape, into the form
    ``_wild_shape_failure`` validated. SRD 5.2: "When you assume a Wild Shape
    form, you gain a number of Temporary Hit Points equal to your Druid
    level." The form is not concentration; ``_end_wild_shape`` ends it."""
    for request in actx.transform_requests if actx is not None else ():
        form = _validated_beast_form(request.form_slug)
        if form is None:  # validated before anything was spent
            continue
        _apply_transform(
            live,
            request.target_id,
            form,
            source=request.source,
            effect=ActiveEffect(
                id=_WILD_SHAPE_EFFECT_ID,
                name="Wild Shape",
                origin=f"cast:{_WILD_SHAPE_FEATURE}:{request.target_id}",
                target_id=request.target_id,
                flags={TRANSFORM_FORM_FLAG: request.form_slug},
                source=actx.effect_source if actx is not None else None,
            ),
            temp_hp=_class_levels(caster).get("druid", 0),
        )


def _challenge_rating_of(live: _LiveCombat, entity_id: str) -> float | None:
    """The Challenge Rating a Polymorph form is measured against. SRD 5.2: "a
    Challenge Rating equal to or less than the target's (or the target's level
    if it doesn't have a Challenge Rating)" — a Character's level; a monster's
    template CR (its own, not its form's, while it is transformed); ``None``
    for a template-less creature, which is refused rather than guessed, and
    for a summoned creature, whose stat block reads "CR None" (the Draconic
    Spirit's dataset ``cr`` of 0 cannot say so)."""
    target = _find_combatant(live, entity_id)
    if target is None or entity_id in live.summons:
        return None
    if target.entity_type == "Character":
        return float(target.character_level)
    transform = _transform_of(live, entity_id)
    slug = (
        transform.original_monster_slug
        if transform is not None
        else live.monster_slug_by_entity.get(entity_id)
    )
    monster = get_lib_loader().get_monster(slug) if slug else None
    return monster.cr if monster is not None else None


def _apply_transform_riders(
    live: _LiveCombat,
    caster: Combatant,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
) -> None:
    """Fold step 2 (C21): a ``TRANSFORM_RIDERS`` spell's failed save
    shape-shifts its target into the form ``_polymorph_form_failure``
    accepted. SRD 5.2 Polymorph: "The target must succeed on a Wisdom saving
    throw or shape-shift into a Beast form for the duration" and "gains a
    number of Temporary Hit Points equal to the Hit Points of the Beast form".
    A target's FIRST ``SaveRolled`` in the resolution is the spell's own; a
    later one is a roll the damage triggered (the
    ``_apply_forced_movement_riders`` rule). The form rides the spell's
    concentration effect (id and origin by the spell-effect convention), so
    C13 governs it; a successful save applies nothing and the concentration
    anchor follows."""
    carrier = actx.conjuration if actx is not None else None
    rider = TRANSFORM_RIDERS.get(carrier.source_slug) if carrier is not None else None
    if carrier is None or rider is None:
        return
    form = _validated_beast_form(carrier.form_slug)
    if form is None:  # validated before the slot was spent
        return
    judged: set[str] = set()
    for event in live.event_log[pre_event_count:]:
        if not isinstance(event, SaveRolled) or event.target_id in judged:
            continue
        judged.add(event.target_id)
        if event.succeeded:
            continue
        _apply_transform(
            live,
            event.target_id,
            form,
            source=rider.source,
            effect=ActiveEffect(
                id=f"effect:{carrier.source_slug}",
                name=carrier.source_slug.title(),
                origin=f"cast:{carrier.source_slug}:{caster.entity_id}",
                target_id=event.target_id,
                flags={"concentration": True, TRANSFORM_FORM_FLAG: form.slug},
                source=actx.effect_source if actx is not None else None,
            ),
            temp_hp=form.hp,
        )
