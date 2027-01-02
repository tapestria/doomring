"""From a resolved Activity to the events of the fight."""

from __future__ import annotations

from collections.abc import Collection

from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.combat.aiming import asked_level, spell_cast_by
from dnd5e_engine.combat.conjurations import (
    apply_construct_requests,
    apply_summon_requests,
    apply_transform_requests,
    apply_transform_riders,
    end_superseded_enchantments,
    lay_ground,
    raise_emanation,
)
from dnd5e_engine.combat.effects import apply_concentration_anchor, record_effect_lifecycle_links
from dnd5e_engine.combat.event_folding import emit_event
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.events import SpellCast
from dnd5e_engine.spellcasting import spell_component_metadata
from dnd5e_engine.types.combat import Combatant


def fold_resolution_outcome(
    live: LiveCombat,
    caster: Combatant,
    *,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    out: ActOutput,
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
    resolved, and ``out``
    what it gave back. ``spared_ids`` is ``raise_emanation``'s. ``placed_since`` counts the events
    before its area was placed, where that came before ``pre_event_count``."""
    apply_transform_requests(live, caster, actx, out)
    apply_transform_riders(live, caster, actx, pre_event_count)
    end_superseded_enchantments(live, caster, actx, pre_event_count)
    apply_concentration_anchor(live, caster, spell, pre_event_count)
    apply_construct_requests(live, caster, out)
    raise_emanation(live, caster, spell, actx, spared_ids)
    apply_summon_requests(live, caster, out)
    record_effect_lifecycle_links(
        live,
        caster,
        pre_event_count,
        actx=actx,
        concentration_max_rounds=concentration_max_rounds,
    )
    lay_ground(live, caster, spell, actx, pre_event_count, placed_since)


def emit_spell_cast(live: LiveCombat, caster_id: str, spell: Spell, slot_level: int) -> None:
    """C17 — ``SpellCast`` with component metadata (SRD §Components; never enforced).

    Normalises ``slot_level`` to ``None`` for a cantrip (``spell.level == 0``)
    regardless of what the caller computed — ``events.py`` declares
    ``SpellCast.slot_level: int | None  # None for a cantrip`` and every call
    site (on-turn cast, readied-reaction resolve, Counterspell's own cast)
    shares this single normalisation point rather than each re-deriving it.
    """
    normalized_slot_level = None if spell.level == 0 else slot_level
    comps, material, consumed, cost = spell_component_metadata(spell)
    emit_event(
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


def emit_spell_cast_for_on_turn_intent(
    live: LiveCombat, actor_id: str, intent: PlayerIntent
) -> None:
    """C17 — the on-turn ``SpellCast`` call site: fetch the spell the intent just
    successfully cast (the slot gate has already passed by the time the caller
    reaches this) and emit its component metadata. No-op for non-cast intents
    or an unknown ``spell_id`` (mirrors every other lib-loader miss in this
    module — silently skip rather than raise)."""
    spell = spell_cast_by(intent)
    if spell is None:
        return
    slot_level = asked_level(intent, spell)
    emit_spell_cast(live, actor_id, spell, slot_level)
