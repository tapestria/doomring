"""``save`` kind handler for the Activity resolver.

A Foundry ``SaveActivity`` (``save-data.mjs``) makes each target roll a saving
throw vs a DC; ``damage.on_save`` ("half"/"none"/"full") scales the rolled damage
on a SUCCESS. Canonical SRD 5.2 examples: Fireball (8d6 fire, Dex save, half on
save) and Flame Strike (5d6 fire + 5d6 radiant, Dex save, half on save).

CRITICAL on-save semantics: the on_save scaling is
applied PER PART, before the parts are summed into per-type buckets. A multi-
typed save spell (Flame Strike: 5d6 fire + 5d6 radiant; Ice Storm: 2d10
bludgeoning + 4d6 cold) halves EACH typed part independently — never the summed
total. Halving the summed total would mis-distribute the rounding across types.

CRITICAL roll-once semantics: a multi-target save
spell rolls its DAMAGE exactly ONCE; every affected target takes the SAME rolled
result, then scales by ITS OWN save outcome (fail → full, success → on_save). The
damage parts are therefore rolled BEFORE the per-target loop (``_roll_shared_damage``)
and the shared raw amounts are reused for every target. Only the d20 SAVE roll is
per-target — each target rolls its own save. Rerolling the damage per target was a
bug: two failed targets of one Fireball must take the IDENTICAL 8d6, not two rolls.

* DC resolution: a missing/empty DC
  raises ``ValueError`` (loud), never silently defaults. The DC calculations
  Foundry ships are ``"spellcasting"`` (``8 + prof + spellcasting-ability mod``),
  an ability code (``8 + prof + that ability's mod``, a stat block's own save
  actions) and an empty calculation carrying a formula (the parsed
  ``save.dc.formula``, like ``"flat"``); any other ``calculation`` raises.
* The natural save d20 + the per-ability modifier + the ``total >= dc``
  comparison live in the shared ``activities/save_primitive.py:roll_save`` (also
  used by weapon-mastery topple). The d20 honors ``ctx.variables["force_save_d20"]``
  (a test seam) for the FIRST target only; the modifier is the RESOLVED
  per-ability integer off the per-target sidecar ``ctx.passive_save_modifiers[id]``,
  NOT rebuilt from ability score + proficiency. ``Combatant`` carries no per-
  ability save table, so an absent target / ability contributes +0. This
  handler emits ``SaveRolled`` per target around the primitive.
* Per-part dice rolling + cantrip/upcast scaling wiring mirrors
  ``activities/damage.py`` (``character_level=ctx.caster_level``,
  ``slot_level=ctx.slot_level``, ``base_level=ctx.base_spell_level``); target-
  side vuln/resist/immune + ``DamageApplied`` emission run through ``apply.py``.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import TYPE_CHECKING, Final, get_args

from dnd5e_engine.activities.apply import apply_damage
from dnd5e_engine.activities.dice import RolledDice, rolled_damage_part
from dnd5e_engine.activities.effects import apply_activity_effects
from dnd5e_engine.activities.formula import (
    feature_damage,
    part_damage_type,
    resolve_damage_block,
    stated_dc,
)
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.activities.save_primitive import roll_save
from dnd5e_engine.events import Ability, LegendaryResistanceUsed, SaveRolled
from dnd5e_engine.rules.conditions import conditions_block_actions

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import SaveActivity

    from dnd5e_engine.types.combat import Combatant

    from .context import ActivityResolutionContext

_LOGGER = logging.getLogger(__name__)

# The closed set of SRD ability codes, sourced from the Ability Literal so the
# validation and the event field never drift.
_ABILITIES: Final[frozenset[str]] = frozenset(get_args(Ability))


def resolve_save(
    activity: SaveActivity, ctx: ActivityResolutionContext, out: ActOutput | None = None
) -> None:
    """Roll a saving throw per target, then apply on-save-scaled damage.

    DC and save ability are computed once (they do not vary per target). The
    DAMAGE roll is ALSO rolled ONCE (SRD: a multi-target save spell — Fireball,
    Flame Strike — rolls its damage once; every affected target takes the SAME
    rolled result, then scales by ITS OWN save outcome). Only the d20 SAVE roll is
    per-target. For each target: roll the natural save d20, add the target's save
    modifier, emit ``SaveRolled``, then scale each SHARED per-part raw amount by
    ``on_save`` on a success, accumulate into per-type buckets, and apply. Each
    target's effect riders fire AFTER its damage, gated on that target's own save
    outcome (``EffectApplied`` then ``ConditionApplied``).
    """
    if out is None:
        out = ActOutput()
    dc = resolve_dc(activity, ctx)
    ability = resolve_save_ability(activity)
    cast_level = ctx.slot_level or ctx.base_spell_level or 0

    # Roll the damage parts ONCE, BEFORE the per-target d20 loop. Each affected
    # target shares this single roll; per-target divergence comes only from the
    # save outcome (fail → full, success → on_save policy), never a reroll.
    shared_parts = _roll_shared_damage(activity, ctx, out)

    avoids = _conditions_given(activity, ctx)

    for index, target in enumerate(ctx.targets):
        roll = roll_save(
            ctx,
            out,
            target,
            ability,
            dc,
            target_index=index,
            # SRD 5.2 Sacred Flame: "The target gains no benefit from Half
            # Cover or Three-Quarters Cover for this save." ``SaveBlock.
            # ignore_cover`` is a shipped schema field (C22) — read directly.
            ignore_cover=bool(activity.save.ignore_cover),
            avoids=avoids,
        )
        succeeded = roll.succeeded

        ctx.event_emitter(
            SaveRolled(
                target_id=target.entity_id,
                ability=ability,
                dc=dc,
                roll_total=roll.total,
                succeeded=succeeded,
                advantage=roll.mode,
                natural=roll.natural,
                modifier=roll.modifier,
                sources=list(roll.sources),
                causes=list(roll.causes),
                target_cover=roll.cover,
                dice=list(roll.dice),
                source_entity_id=ctx.caster.entity_id,
                source_id=ctx.save_source_id,
                cause="activity",
            )
        )
        if roll.legendary_resistance_remaining is not None:
            ctx.event_emitter(
                LegendaryResistanceUsed(
                    actor_id=target.entity_id,
                    uses_remaining=roll.legendary_resistance_remaining,
                )
            )

        if succeeded or target.entity_id not in ctx.spared_failure_damage:
            _apply_save_damage(activity, ctx, out, target, shared_parts, succeeded=succeeded)
        apply_activity_effects(
            activity, ctx, target, save_succeeded=succeeded, cast_level=cast_level
        )


def deal_failed_save_damage(
    activity: SaveActivity, ctx: ActivityResolutionContext, out: ActOutput
) -> None:
    """The damage of ``activity`` on a failed save that was rolled elsewhere, dealt to
    each target (SRD 5.2 Phantasmal Killer: "it takes the Psychic damage again")."""
    shared_parts = _roll_shared_damage(activity, ctx, out)
    for target in ctx.targets:
        _apply_save_damage(activity, ctx, out, target, shared_parts, succeeded=False)


def spell_save_dc(ctx: ActivityResolutionContext) -> int:
    """The spell save DC of the caster in ``ctx``, for a spell that asks for no save as
    it is cast. SRD 5.2 Spells Cast from Items: "If the user doesn't have a spellcasting
    ability, their spellcasting ability modifier is +0 for the item"."""
    if ctx.save_dc_override is not None:
        return ctx.save_dc_override
    if ctx.spell_save_dc is not None:
        return ctx.spell_save_dc
    ability = ctx.spellcasting_ability
    return 8 + ctx.caster_proficiency_bonus + (ctx.ability_mod(ability) if ability else 0)


def _conditions_given(activity: SaveActivity, ctx: ActivityResolutionContext) -> frozenset[str]:
    """What a failed save gives and a successful one avoids."""
    on_failure = {ref.id for ref in activity.effects if not ref.on_save}
    return ctx.save_conditions.union(
        *(effect.statuses for effect in ctx.source_passive_effects if effect.id in on_failure)
    )


# ── DC + ability resolution ──────────────────────────────────────────────────


def resolve_dc(activity: SaveActivity, ctx: ActivityResolutionContext) -> int:
    """The save's DC, as ``formula.stated_dc`` reads it: a save that states none
    raises ``ValueError``.

    SRD 5.2 Saving Throw Effect Notation: a stat block's effect "provides the
    save's DC". It comes as an ability code (Giant Spider Web: 8 + DEX 3 + PB 2 =
    DC 13), a literal (Aboleth 16) or an expression (Swarm of Ravens Cacophony:
    ``8 + @prof`` = DC 10).

    A fixed ``ctx.save_dc_override`` bypasses the calculation entirely: a cast
    wrapper's challenge (a scroll/item DC, Dragon Orb 18, used verbatim) or the
    caster's spell DC on a spell's own resolution. A feature's or an item's own
    save activity gets none, so its stated DC is read here.
    """
    if ctx.save_dc_override is not None:
        return ctx.save_dc_override
    dc = stated_dc(activity.save.dc, ctx, field="save.dc")
    if dc is None:
        raise ValueError("save.dc is not resolvable: it has neither a calculation nor a formula")
    return dc


def save_governing_ability(activity: SaveActivity, ctx: ActivityResolutionContext) -> str | None:
    """The ability ``@mod`` reads in this activity's damage (Foundry's
    ``SaveActivityData.ability``): the one an ability-code DC names, else the
    caster's spellcasting ability. A stat block's own save action prints its
    damage off the ability behind its DC (Giant Constrictor Snake Constrict:
    "13 (2d8 + 4)", STR +4, DC 14)."""
    calculation = activity.save.dc.calculation
    return calculation if calculation in _ABILITIES else ctx.spellcasting_ability


def resolve_save_ability(activity: SaveActivity) -> Ability:
    """The single SRD ability the save is made against.

    SRD saves are single-ability; Foundry stores ``save.ability`` as a list. The
    first entry is used and validated against the closed Ability set. An empty
    list (ill-formed data) raises rather than defaulting.
    """
    abilities = activity.save.ability
    if not abilities:
        raise ValueError("save.ability is empty; a SaveActivity must name a saving-throw ability")
    first = abilities[0]
    if first not in _ABILITIES:
        raise ValueError(
            f"save.ability[0] {first!r} is not a valid SRD ability code "
            f"(expected one of {sorted(_ABILITIES)})"
        )
    return first  # type: ignore[return-value]


# ── on-save-scaled damage ────────────────────────────────────────────────────


def _roll_shared_damage(
    activity: SaveActivity, ctx: ActivityResolutionContext, out: ActOutput
) -> list[tuple[str, RolledDice]]:
    """Roll ``damage.parts`` ONCE into ``(damage_type, roll)`` pairs.

    Each part is rolled in declaration order off ``ctx.rng`` (cantrip/upcast
    scaling wired like ``activities/damage.py``); typeless/skipped parts are
    dropped here exactly as before. The result is the SHARED roll handed to every
    target — the SRD roll-once semantics for a multi-target save spell. Pairs (not
    a dict) preserve declaration order AND keep distinct-type parts separable so
    each target can scale per part before summing into its own per-type bucket.
    """
    parts: list[tuple[str, RolledDice]] = []
    for part in activity.damage.parts:
        damage_type = part_damage_type(part, activity.id, ctx)
        if damage_type is None:
            continue
        resolved = resolve_damage_block(part, ctx, ability=save_governing_ability(activity, ctx))
        rolled = rolled_damage_part(
            resolved,
            ctx.rng,
            crit=False,
            character_level=ctx.caster_level,
            slot_level=ctx.slot_level,
            base_level=ctx.base_spell_level,
        )
        parts.append((damage_type, rolled))
    first = parts[0][0] if parts else None
    for kind, more in feature_damage(ctx, out, first, [damage_type for damage_type, _ in parts]):
        at = next(index for index, (damage_type, _) in enumerate(parts) if damage_type == kind)
        parts[at] = (kind, parts[at][1] + more)
    return parts


def _apply_save_damage(
    activity: SaveActivity,
    ctx: ActivityResolutionContext,
    out: ActOutput,
    target: Combatant,
    shared_parts: list[tuple[str, RolledDice]],
    *,
    succeeded: bool,
) -> None:
    """Scale the SHARED per-part raw amounts by ``on_save`` for ``target``, apply.

    The parts are pre-rolled ONCE (``_roll_shared_damage``) so every target shares
    the identical base roll. On a SUCCESS each part's raw amount is scaled by
    ``on_save`` BEFORE being added to its per-type bucket: "half" → ``raw // 2``,
    "none" → 0 (half with Potent Cantrip), "full" → ``raw``. On a FAILURE every
    part is full. The scaled
    per-type buckets are then handed to ``apply.apply_damage`` (one ``DamageApplied``
    per type, after this target's own vuln/resist/immune), each with the unscaled
    roll it came from.
    """
    on_save = activity.damage.on_save
    potent = ctx.potent_cantrip and on_save == "none"
    if potent:
        on_save = "half"
    evades = on_save == "half" and _evades(activity, ctx, target)
    by_type: dict[str, int] = defaultdict(int)
    rolls: dict[str, RolledDice] = defaultdict(RolledDice)
    for damage_type, rolled in shared_parts:
        by_type[damage_type] += (
            _scale_on_save(rolled.total, "none" if succeeded else "half", succeeded=True)
            if evades
            else _scale_on_save(rolled.total, on_save, succeeded=succeeded)
        )
        rolls[damage_type] += rolled

    # cast attribution is a C17+ seam — source_id left None here.
    apply_damage(
        target,
        dict(by_type),
        ctx,
        out=out,
        magical=ctx.base_spell_level is not None,
        rolls=rolls,
        evaded=evades,
        potent_cantrip=potent and succeeded,
    )


def _evades(activity: SaveActivity, ctx: ActivityResolutionContext, target: Combatant) -> bool:
    """SRD 5.2 Evasion: "When you're subjected to an effect that allows you to make a
    Dexterity saving throw to take only half damage, you instead take no damage if you
    succeed on the saving throw and only half damage if you fail. You can't use this
    feature if you have the Incapacitated condition." """
    return (
        activity.save.ability[:1] == ["dex"]
        and ctx.has_feature(target, "evasion")
        and not conditions_block_actions(ctx.target_conditions.get(target.entity_id, []))
    )


def _scale_on_save(raw_part: int, on_save: str, *, succeeded: bool) -> int:
    """Per-part on-save scaling. Failure → full; success → on_save policy.

    "half" → ``raw // 2`` (SRD half-damage rounds down). "none" → 0. "full" →
    ``raw`` (a few SRD spells deal full damage even on a save). An unknown
    ``on_save`` is logged loudly and treated as "full" (no silent zeroing).
    """
    if not succeeded:
        return raw_part
    if on_save == "half":
        return raw_part // 2
    if on_save == "none":
        return 0
    if on_save == "full":
        return raw_part
    _LOGGER.warning("save_on_save_unknown on_save=%s; treating as full", on_save)
    return raw_part
