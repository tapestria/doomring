"""From a resolved Activity to the events of the fight."""

from __future__ import annotations

from collections.abc import Collection

from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.combat.aiming import _asked_level, _spell_cast_by
from dnd5e_engine.combat.conjurations import (
    _apply_construct_requests,
    _apply_summon_requests,
    _apply_transform_requests,
    _apply_transform_riders,
    _end_superseded_enchantments,
    _lay_ground,
    _raise_emanation,
)
from dnd5e_engine.combat.effects import _apply_concentration_anchor, _record_effect_lifecycle_links
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.events import SpellCast
from dnd5e_engine.spellcasting import spell_component_metadata
from dnd5e_engine.types.combat import Combatant


def _fold_resolution_outcome(
    live: _LiveCombat,
    caster: Combatant,
    *,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
    concentration_max_rounds: int | None = None,
    spared_ids: Collection[str] | None = None,
    placed_since: int | None = None,
) -> None:
    """Fold one resolution into live state, the same way at every cast site
    (on-turn, monster, readied). The anchor comes first so C13's lifecycle
    links see it like any concentration effect: they record the
    chain and end a different concentration the caster held before this
    resolution. ``actx`` is the resolution's context, ``None`` when nothing
    resolved. ``spared_ids`` is ``_raise_emanation``'s. ``placed_since`` counts the events
    before its area was placed, where that came before ``pre_event_count``."""
    _apply_transform_requests(live, caster, actx)
    _apply_transform_riders(live, caster, actx, pre_event_count)
    _end_superseded_enchantments(live, caster, actx, pre_event_count)
    _apply_concentration_anchor(live, caster, spell, pre_event_count)
    _apply_construct_requests(live, caster, actx)
    _raise_emanation(live, caster, spell, actx, spared_ids)
    _apply_summon_requests(live, caster, actx)
    _record_effect_lifecycle_links(
        live,
        caster,
        pre_event_count,
        actx=actx,
        concentration_max_rounds=concentration_max_rounds,
    )
    _lay_ground(live, caster, spell, actx, pre_event_count, placed_since)


def _emit_spell_cast(live: _LiveCombat, caster_id: str, spell: Spell, slot_level: int) -> None:
    """C17 — ``SpellCast`` with component metadata (SRD §Components; never enforced).

    Normalises ``slot_level`` to ``None`` for a cantrip (``spell.level == 0``)
    regardless of what the caller computed — ``events.py`` declares
    ``SpellCast.slot_level: int | None  # None for a cantrip`` and every call
    site (on-turn cast, readied-reaction resolve, Counterspell's own cast)
    shares this single normalisation point rather than each re-deriving it.
    """
    normalized_slot_level = None if spell.level == 0 else slot_level
    comps, material, consumed, cost = spell_component_metadata(spell)
    _emit(
        live,
        SpellCast(
            actor_id=caster_id,
            spell_id=spell.slug,
            slot_level=normalized_slot_level,
            ritual=bool(spell.ritual),
            components=list(comps),
            material=material,
            material_consumed=consumed,
            material_cost_gp=cost,
        ),
    )


def _emit_spell_cast_for_on_turn_intent(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> None:
    """C17 — the on-turn ``SpellCast`` call site: fetch the spell the intent just
    successfully cast (the slot gate has already passed by the time the caller
    reaches this) and emit its component metadata. No-op for non-cast intents
    or an unknown ``spell_id`` (mirrors every other lib-loader miss in this
    module — silently skip rather than raise)."""
    spell = _spell_cast_by(intent)
    if spell is None:
        return
    slot_level = _asked_level(intent, spell)
    _emit_spell_cast(live, actor_id, spell, slot_level)
