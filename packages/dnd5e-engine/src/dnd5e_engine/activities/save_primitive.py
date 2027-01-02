"""The single saving-throw primitive shared by the ``save`` kind and weapon mastery.

A saving throw is one concept: short-circuit to failure if the target auto-fails
this ability (``ctx.passive_save_auto_fail`` — no d20 drawn), else roll a natural
d20 (honoring the ``force_save_d20`` test seam for the first target only, plus
target-side advantage/disadvantage from ``ctx.passive_save_adv`` /
``passive_save_dis``), add the target's RESOLVED per-ability save modifier off
``ctx.passive_save_modifiers`` and the rolled ``ctx.passive_save_bonus`` dice
(Bless/Bane), and compare ``total >= dc``. Both ``activities/save.py`` (per-target
loop) and ``activities/mastery.py`` (a single topple Con save) used to
re-implement this independently; this module owns it once.

The caller still constructs and emits ``SaveRolled`` because the two sites carry
different surrounding context — ``save.py`` emits per target inside its loop with
the activity's save ability, while ``mastery.py`` emits a single ``con`` save
before applying ``prone``. The shared piece is the ROLL + MODIFIER + COMPARISON,
not the event shape, so the primitive returns a ``SaveRoll`` envelope (total,
success, kept natural, flat modifier, advantage sources) and the caller decides
what event to emit.

* the natural d20 honors ``ctx.variables["force_save_d20"]`` for the FIRST target
  (``target_index == 0``) only — every other target rolls live off ``ctx.rng`` so
  a forced value never silently reuses one kept d20 across a multi-target save.
* the target modifier is the RESOLVED per-ability integer off the per-target
  sidecar (``ctx.passive_save_modifiers[entity_id][ability]``), NOT rebuilt from
  ability score + proficiency; an absent target / ability contributes +0.
* auto-fail / advantage / disadvantage / save-bonus are sourced from the same
  per-target sidecar shape; empty
  sidecars reproduce the prior single-d20 + per-ability-mod behavior exactly.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.d20 import (
    HALFLING_LUCK,
    AdvantageSources,
    D20Result,
    roll_d20_test,
)
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.events import AdvantageMode, AdvantageSource
from dnd5e_engine.rules.conditions import AUTO_FAIL_STR_DEX
from dnd5e_engine.spatial import CoverDegree, cover_bonus

if TYPE_CHECKING:
    from dnd5e_engine.types.combat import Combatant

    from .context import ActivityResolutionContext

# Test-determinism seam for the natural save d20 (otherwise drawn from the
# seeded ctx.rng). Scoped to the first target.
FORCE_SAVE_D20: Final = "force_save_d20"


@dataclass(frozen=True)
class SaveRoll:
    """The resolved outcome of one saving throw, with its D20 Test provenance.

    A named envelope rather than a bare tuple, because the callers now
    forward the roll breakdown onto ``SaveRolled``.

    * ``natural`` is the KEPT die (post advantage/disadvantage), or ``None``
      when the save auto-failed and no die was drawn.
    * ``modifier`` is the FLAT, deterministic part of the total — the resolved
      per-ability save modifier plus any Dexterity cover bonus. It EXCLUDES the
      ``passive_save_bonus`` dice (SRD §Bless / §Bane), which must be rolled
      AFTER the d20 to keep the seeded draw ORDER intact; mirrors the
      ``AttackRolled.modifier`` convention. So ``total == natural + modifier``
      holds only when no Bless/Bane-style sidecar is active on the target.
    * ``mode`` is the resolved SRD 5.2 D20 Test mode (advantage and
      disadvantage cancel to ``"normal"``); an auto-failed save reports
      ``"normal"`` since no die was rolled.
    * ``sources`` is the advantage/disadvantage provenance actually applied.
    """

    total: int
    succeeded: bool
    natural: int | None
    modifier: int
    mode: AdvantageMode
    sources: tuple[AdvantageSource, ...]
    # C18 §Monster action economy — SRD 5.2 Legendary Resistance. Set to the
    # saving entity's REMAINING pool (post-decrement) iff this save FAILED but
    # was converted to a success by a pre-armed Legendary Resistance use;
    # ``None`` otherwise (not armed, or the save succeeded on its own — SRD:
    # "If the monster fails a saving throw" only). The caller emits
    # ``SaveRolled`` (already carrying the converted ``succeeded=True``) and
    # THEN, when this is not ``None``, ``LegendaryResistanceUsed`` — so a host
    # always sees the roll before the narration of the resistance spend.
    legendary_resistance_remaining: int | None = None
    # Every d20 drawn, in draw order (``D20Result.dice``); empty when none was.
    dice: tuple[int, ...] = ()
    # What gave the Advantage or Disadvantage, by name (``D20Result.causes``).
    causes: tuple[str, ...] = ()
    # The cover whose bonus ``modifier`` holds.
    cover: CoverDegree = "none"


def roll_save(
    ctx: ActivityResolutionContext,
    out: ActOutput,
    target: Combatant,
    ability: str,
    dc: int,
    *,
    target_index: int = 0,
    ignore_cover: bool = False,
    avoids: Collection[str] = (),
) -> SaveRoll:
    """Roll ``target``'s ``ability`` save vs ``dc``; return the ``SaveRoll`` envelope.

    Consumes the full target-side save sidecar:

    * ``ctx.passive_save_auto_fail[id]`` — if ``ability`` (upper-case) is listed
      (Paralyzed / Stunned / Petrified / Unconscious auto-fail STR + DEX), the
      save short-circuits to a failed ``SaveRoll`` with NO d20 draw, so the
      deterministic rng stream is not perturbed (matches ``conditions.py``).
    * ``ctx.willing_ids`` — a creature that chose to fail does so with no draw.
    * ``ctx.settled_saves`` — the text of the spell settles it with no draw.
    * ``ctx.passive_save_adv[id]`` / ``ctx.passive_save_dis[id]`` — advantage /
      disadvantage on the d20, fed to the shared ``roll_d20_test`` primitive
      (F2c); an ability present in both cancels to normal (SRD 5.2 §Advantage
      and Disadvantage).
    * ``ctx.passive_save_modifiers[id][ability]`` — the resolved per-ability
      integer modifier (absent → +0).
    * ``ctx.d20_test_penalty[id]`` — SRD 5.2 Exhaustion's flat ``-2 x level``
      on every D20 Test, folded into the modifier (absent → +0; a flat
      modifier draws no dice, so an unexhausted stream is unmoved).
    * ``ctx.passive_save_bonus[id]`` — a signed dice-expression string (Bless
      ``"+1d4"`` / Bane ``"-1d4"``), rolled through ``ctx.rng`` (absent → +0).
    * ``ctx.target_cover[id]`` — SRD 5.2 §Cover: half (+2) / three-quarters
      (+5) cover adds directly to a **Dexterity** save's total (a bonus to
      the covered creature's OWN roll, not a DC adjustment — "a bonus to AC
      AND Dexterity saving throws"). Inert for any other ability.
    * ``ctx.save_adv_against[id]`` — Advantage when one of the conditions the save
      ``avoids`` is listed (SRD 5.2 Dwarven Resilience, Brave, Fey Ancestry).
    * ``ignore_cover`` — SRD 5.2 Sacred Flame: the Half/Three-Quarters bonus is
      skipped (data field ``SaveBlock.ignore_cover``, C22).

    The natural d20 honors ``ctx.variables["force_save_d20"]`` for the first
    target (``target_index == 0``) only. Success is ``total >= dc``, subject to
    the C18 Legendary Resistance conversion below. The caller emits
    ``SaveRolled`` (the event field set differs per call site). Empty
    sidecars reproduce the prior single-d20 + per-ability-mod behavior exactly.
    """
    unrolled = SaveRoll(
        total=0, succeeded=False, natural=None, modifier=0, mode="normal", sources=()
    )
    if target.entity_id in ctx.willing_ids:
        return unrolled
    if target.entity_id in ctx.settled_saves:
        succeeds, cause = ctx.settled_saves[target.entity_id]
        settled = replace(unrolled, succeeded=succeeds, causes=(cause,))
        return _convert_if_legendary_resistance_armed(ctx, out, target, settled)
    if _is_auto_fail(ctx, target, ability):
        held = {c.condition for c in target.conditions} & AUTO_FAIL_STR_DEX
        why = tuple(sorted(condition.capitalize() for condition in held))
        return _convert_if_legendary_resistance_armed(
            ctx, out, target, replace(unrolled, causes=why)
        )
    modifier = _target_save_modifier(ctx, target, ability)
    # SRD 5.2 Exhaustion — flat ``-2 x level`` on every D20 Test.
    modifier += ctx.d20_test_penalty.get(target.entity_id, 0)
    cover: CoverDegree = "none"
    if ability == "dex" and not ignore_cover:
        cover = ctx.target_cover.get(target.entity_id, "none")
        modifier += cover_bonus(cover)
    # Draw ORDER matters for determinism: the d20 first, the Bless/Bane bonus
    # dice after (folding those dice into the primitive's flat modifier would
    # mean rolling them BEFORE the d20 and would shift the seeded stream).
    roll = _roll_save_d20(ctx, target, ability, modifier, target_index=target_index, avoids=avoids)
    total = roll.total + roll_passive_save_bonus(ctx, target)
    return _convert_if_legendary_resistance_armed(
        ctx,
        out,
        target,
        SaveRoll(
            total=total,
            succeeded=total >= dc,
            natural=roll.kept,
            modifier=roll.modifier,
            mode=roll.mode,
            sources=roll.sources,
            dice=roll.dice,
            causes=roll.causes,
            cover=cover,
        ),
    )


def _convert_if_legendary_resistance_armed(
    ctx: ActivityResolutionContext, out: ActOutput, target: Combatant, roll: SaveRoll
) -> SaveRoll:
    """SRD 5.2 Legendary Resistance — "If the monster fails a saving throw,
    it can choose to succeed instead."

    A no-op unless ``roll.succeeded`` is ``False`` AND the target has an
    armed use pending (``out.carried.legendary_resistance_armed``) AND at least one
    use remains (``out.carried.legendary_resistances_remaining_by_entity``) — a
    successful save never spends a use (the SRD sentence only triggers on a
    FAILURE), and an armed-but-exhausted pool (a resolution that already
    burned every remaining use earlier in the same hydration payload's
    lifetime) converts nothing further. Both sidecar dicts are decremented in
    lockstep here; the orchestrator reconciles the authoritative ``Combatant``
    pool afterward via ``sync_legendary_resistance`` (the "read the events"
    pattern the reaction drains already use). Draws no dice.
    """
    if roll.succeeded:
        return roll
    entity_id = target.entity_id
    armed = out.carried.legendary_resistance_armed.get(entity_id, 0)
    remaining = out.carried.legendary_resistances_remaining_by_entity.get(entity_id, 0)
    if armed <= 0 or remaining <= 0:
        return roll
    out.carried.legendary_resistance_armed[entity_id] = armed - 1
    new_remaining = remaining - 1
    out.carried.legendary_resistances_remaining_by_entity[entity_id] = new_remaining
    return replace(roll, succeeded=True, legendary_resistance_remaining=new_remaining)


def _is_auto_fail(ctx: ActivityResolutionContext, target: Combatant, ability: str) -> bool:
    """True when ``target`` auto-fails the ``ability`` save (no d20).

    SRD §Conditions: Paralyzed / Stunned / Petrified / Unconscious creatures
    auto-fail STR + DEX saves. The sidecar lists ability codes UPPER-case
    (``conditions.py``); normalize the activity's lower-case ability to match.
    """
    auto_fail = ctx.passive_save_auto_fail.get(target.entity_id, [])
    return ability.upper() in auto_fail


def _roll_save_d20(
    ctx: ActivityResolutionContext,
    target: Combatant,
    ability: str,
    modifier: int,
    *,
    target_index: int,
    avoids: Collection[str],
) -> D20Result:
    """The save's D20 Test, honoring ``variables["force_save_d20"]`` + adv/dis.

    Delegates to the shared ``activities/d20.py::roll_d20_test`` primitive (F2c)
    so every d20 in the engine resolves advantage in ONE place. ``modifier`` is
    the flat, deterministic part of the save total (see ``SaveRoll.modifier``).

    Draw discipline is unchanged by the delegation: normal mode consumes exactly
    one ``rng.randint(1, 20)``, advantage/disadvantage exactly two, a forced
    value zero.

    The forced value is a TEST seam scoped to the FIRST target only
    (``target_index == 0``), mirroring ``activities/attack.py``'s ``force_d20``
    discipline: every other target rolls live off ``ctx.rng`` so a forced value
    never silently reuses one kept d20 across a multi-target save. A forced value
    bypasses adv/dis (the test pins the kept natural directly).

    Advantage / disadvantage are sourced from ``ctx.passive_save_adv`` /
    ``ctx.passive_save_dis`` (UPPER-case ability codes); an ability present in
    both cancels to normal (SRD 5.2 §Advantage and Disadvantage — the primitive
    owns that reconciliation now). Both sidecars are typed as the
    ``"condition:target"`` ``AdvantageSource``: their sole in-engine producer is
    ``rules/conditions.py::project_passive_save_modifiers`` (SRD §Conditions —
    Restrained ⇒ disadvantage on DEX saves, and so on), i.e. always a condition
    on the SAVING creature. ``_fold_active_effect_changes`` never writes these
    keys, so an ``"effect"`` tag would be wrong for every entry the engine
    itself hydrates. A host hand-building the sidecar from a non-condition
    source is the only way to make the tag inexact.
    """
    forced = ctx.variables.get(FORCE_SAVE_D20)
    forced_natural = int(forced) if forced is not None and target_index == 0 else None

    ability_upper = ability.upper()
    has_adv = ability_upper in ctx.passive_save_adv.get(target.entity_id, [])
    has_dis = ability_upper in ctx.passive_save_dis.get(target.entity_id, [])
    # SRD 5.2 stat-block trait "Magic Resistance": "has Advantage on saving
    # throws against spells and other magical effects". ``base_spell_level``
    # is set by every spell-cast path (cantrips included, level 0) and is
    # ``None`` for weapon attacks and features — the engine's "this save is
    # spell-sourced" signal. Adds a draw ONLY when the trait is present.
    causes = [*ctx.save_mode_causes.get(target.entity_id, {}).get(ability_upper, ())]
    advantage: tuple[AdvantageSource, ...] = ("condition:target",) if has_adv else ()
    if (
        ctx.base_spell_level is not None
        and MonsterTraitMechanic.MAGIC_RESISTANCE in target.trait_mechanics
    ):
        advantage = (*advantage, "trait")
        causes.append("Magic Resistance")
    if avoided := set(avoids).intersection(ctx.save_adv_against.get(target.entity_id, ())):
        advantage = (*advantage, "trait")
        causes += [f"to avoid {condition.title()}" for condition in sorted(avoided)]
    sources = AdvantageSources(
        advantage=advantage,
        disadvantage=("condition:target",) if has_dis else (),
        causes=tuple(causes),
    )
    lucky = ctx.has_feature(target, HALFLING_LUCK)
    return roll_d20_test(ctx.rng, modifier, sources, forced_natural=forced_natural, lucky=lucky)


def roll_passive_save_bonus(ctx: ActivityResolutionContext, target: Combatant) -> int:
    """Roll ``target``'s ``passive_save_bonus`` dice expression (Bless/Bane).

    The sidecar carries a
    signed dice-expression string (``"+1d4"`` Bless, ``"-1d4"`` Bane; stacked
    sources pre-joined as ``"a + b"``). Evaluated through ``ctx.rng`` so the
    bonus dice land in the same seed stream as the save d20. Absent / empty → +0.
    """
    expr = ctx.passive_save_bonus.get(target.entity_id)
    if not expr:
        return 0
    try:
        return roll_expr(expr, ctx.rng)
    except ValueError as exc:
        raise ValueError(f"Can't roll passive_save_bonus {expr!r}: {exc}") from exc


def _target_save_modifier(ctx: ActivityResolutionContext, target: Combatant, ability: str) -> int:
    """The target's resolved save modifier for ``ability``.

    Read the RESOLVED per-ability integer off the per-target sidecar, never
    rebuilt from ability score + proficiency. ``Combatant`` carries no
    per-ability save table, so the value comes from
    ``ctx.passive_save_modifiers[entity_id][ability]``; an absent target or
    ability contributes +0.
    """
    return ctx.passive_save_modifiers.get(target.entity_id, {}).get(ability, 0)
