"""``attack`` kind handler for the Activity resolver.

A Foundry ``AttackActivity`` (``attack-data.mjs``) rolls a d20 attack vs the
target's AC; on a hit it rolls the weapon's base damage (when
``damage.include_base``) plus the activity's own ``damage.parts``, doubling the
dice and adding ``damage.critical.bonus`` on a crit. Canonical SRD 5.2 examples:
Fire Bolt (a ranged spell attack, single ``1d10`` fire activity part, no base
weapon), the Longsword (base ``1d8`` slashing, no activity parts), and the Mace
of Smiting (+1 weapon, base ``1d6`` bludgeoning, ``damage.critical.bonus == "7"``).

* The natural-d20 roll goes through the single SRD 5.2 D20 Test primitive
  ``activities/d20.py::roll_d20_test``, honoring ``ctx.variables["force_d20"]``
  (the test seam, first target only) as ``forced_natural``. Advantage /
  disadvantage is LIVE (F2b): the mode is resolved from two typed source
  families — the attacker's own ``flags.advantage.attack`` /
  ``flags.disadvantage.attack`` effect changes (``attacker_advantage_flags`` →
  source ``"flag"``) and the condition-derived half
  (``rules/conditions.py::conditions_grant_advantage_on_attack``, called once
  per side over ``ctx.attacker_conditions`` / ``ctx.target_conditions[target]``
  so the emitted source names the side that produced it — ``"condition:attacker"``
  / ``"condition:target"``; both sides can produce either direction). Any advantage plus any
  disadvantage cancel to ``normal`` (SRD §Advantage and Disadvantage). A mode is
  only ever active when a source exists, so a combat with no advantage
  producer still consumes exactly ONE d20 draw per target and its seeded stream
  is unchanged. The resolved mode additionally GATES the SRD §Sneak Attack trigger
  below. Prone (distance-aware via ``ctx.target_distance_ft``) and Grappled (via
  ``ctx.attacker_grappler_id``) are live since C12; unseen / long-range sources
  are C15/C16b.
* Hit / crit / miss: natural
  20 → auto crit+hit, natural 1 → auto miss, else ``total >= AC`` (SRD §Rolling
  1 or 20 / §Making an Attack). The crit threshold is ``attack.critical.threshold
  or 20``.
* Crit dice doubling + the modifier-once rule run through
  ``dice.rolled_damage_part(crit=...)`` (SRD §Critical Hits). The activity-level
  ``damage.critical.bonus`` is a flat formula added ONCE on a crit, assigned to
  the first resolved damage type, as in ``activities/damage.py``.

Attack-bonus model (Foundry-structural / SRD-2024 ground truth):

* ``attack.flat`` True → the parsed ``attack.bonus`` formula ALONE — no ability
  mod, no proficiency, no weapon bonus (Foundry's flat-attack escape hatch).
* Otherwise → governing ability mod + proficiency (when ``ctx.is_proficient_attack``)
  + parsed ``attack.bonus`` formula + the weapon's ``magical_bonus`` (a +N weapon
  adds N to the attack roll). The governing ability is ``attack.ability`` when set;
  else the weapon's SRD default (melee non-finesse → STR, ranged → DEX, finesse →
  the better of STR/DEX) when a weapon is supplied; else the caster's spellcasting
  ability for a spell attack (Foundry stores ``""`` and resolves the default at
  runtime — see ``attack_governing_ability`` / ``_weapon_default_ability``).

Base weapon damage (``damage.include_base`` with a weapon supplied): each
``Weapon.damage_parts`` entry is rolled (crit-doubled on a crit) keyed by its
``damage_type``; the governing ability mod AND the weapon's ``magical_bonus`` are
added to the FIRST weapon damage part (Foundry folds ``@mod`` into the first
weapon damage term, and a +N weapon adds N to damage as well as to-hit — SRD
§Magic Weapons). The weapon ``DamagePart.dice`` is a bare ``"1d8"`` with no mod
baked in, so the mod is added here, not double-counted.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Final

from dnd5e_srd_data.schema.item import WeaponProperty
from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.apply import apply_damage, damage_share
from dnd5e_engine.activities.d20 import HALFLING_LUCK, AdvantageSources, roll_d20_test
from dnd5e_engine.activities.dice import (
    RolledDice,
    roll_expr,
    rolled_by_type,
    rolled_damage_part,
    rolled_expr,
)
from dnd5e_engine.activities.effects import apply_activity_effects
from dnd5e_engine.activities.formula import (
    feature_damage,
    part_damage_type,
    resolve_damage_block,
    resolve_roll_data,
    rolled_formula,
)
from dnd5e_engine.activities.mastery import apply_mastery_on_hit, apply_mastery_on_miss
from dnd5e_engine.activities.output import ActOutput, Proc
from dnd5e_engine.events import AdvantageMode, AdvantageSource, AttackRolled
from dnd5e_engine.rules.conditions import (
    active_condition_names,
    conditions_auto_crit_within_5ft,
    conditions_block_actions,
    conditions_grant_advantage_on_attack,
)
from dnd5e_engine.spatial import cover_bonus

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import AttackActivity, DamagePart, DamagePartBlock
    from dnd5e_srd_data.schema.item import Weapon

    from dnd5e_engine.types.combat import Combatant

    from .context import ActivityResolutionContext, AttackKind

# SRD 5.2 Archery: "You gain a +2 bonus to attack rolls you make with Ranged weapons."
_ARCHERY_BONUS: Final = 2

# SRD 5.2 feat slugs the attack resolver applies (``Combatant.feats``).
_GRAPPLER: Final = "grappler"
_SAVAGE_ATTACKER: Final = "savage-attacker"
# SRD 5.2 Unarmed Strike: "Instead of using a weapon to make a melee attack,
# you can use a punch, kick, head-butt, or similar forceful blow" — the corpus
# files it as a Simple Melee weapon, but it is not a weapon.
_UNARMED_STRIKE: Final = "unarmed-strike"

# Features the attack resolver applies (``ActivityResolutionContext.features``).
STUDIED_ATTACKS: Final = "studied-attacks"
_ELUSIVE: Final = "elusive"
_PRECISE_HUNTER: Final = "precise-hunter"
_CRITICAL_ON: Final = {"improved-critical": 19, "superior-critical": 18}


def _fighting_style_attack_bonus(ctx: ActivityResolutionContext, weapon: Weapon | None) -> int:
    """Archery's +2 on a Ranged weapon's attack roll. It stacks on a host-pinned
    to-hit bonus, like the engine's other situational bonuses (Bless, a magic
    weapon's sidecar): the pin is the character's base bonus, not a total."""
    if "archery" in ctx.caster.fighting_styles and _is_ranged_weapon(weapon):
        return _ARCHERY_BONUS
    return 0


def passive_to_hit_expr(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> str | None:
    """The signed dice expression the attacker's active effects add to this
    attack roll, or ``None``. Rolled once per attack through ``ctx.rng`` in one
    ``roll_expr`` call, so each swing draws a fresh Bless / Bane d4 (mirrors
    save_primitive's ``passive_save_bonus``).

    It joins the bonus to any attack, the bonus to this attack's own category
    (``_attack_category``), and, with a weapon in hand, a magic weapon's bonus:
    SRD §Making an Attack / §Magic Items apply that one to both the attack roll
    and the damage roll, never to a spell attack."""
    attacker_id = ctx.caster.entity_id
    ranged, spell = _attack_category(activity, ctx, weapon)
    if spell:
        by_category = (
            ctx.passive_ranged_spell_attack_bonus
            if ranged
            else ctx.passive_melee_spell_attack_bonus
        )
    else:
        by_category = ctx.passive_ranged_attack_bonus if ranged else ctx.passive_melee_attack_bonus
    sidecars = [ctx.passive_attack_bonus, by_category]
    if weapon is not None:
        sidecars.append(ctx.passive_weapon_attack_bonus)
    return " + ".join(s[attacker_id] for s in sidecars if s.get(attacker_id)) or None


def _attack_category(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> tuple[bool, bool]:
    """Which of the four attack categories this attack roll is, as
    ``(is ranged, is a spell attack)``. Every attack has exactly one.

    With a weapon it is that weapon's, the scope its category damage bonus uses:
    a melee weapon stays melee when thrown. Without one (a spell, a stat-block
    action, a synthesized swing) the activity's own ``attack.type`` says, and
    where that is blank, an attack made resolving a spell is a spell attack, any
    other is a weapon attack, and it is melee unless marked ranged."""
    if weapon is not None:
        return _is_ranged_weapon(weapon), False
    attack_type = activity.attack.type
    spell = (
        attack_type.classification == "spell"
        if attack_type.classification
        else ctx.base_spell_level is not None
    )
    return attack_type.value == "ranged", spell


def resolve_attack(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    out: ActOutput | None = None,
    *,
    weapon: Weapon | None = None,
) -> None:
    """Roll an attack vs each target and apply on-hit damage.

    For each target: compute the attack bonus once (it does not vary per target),
    roll the natural d20, derive hit/crit, emit ``AttackRolled``, and on a hit roll
    + apply the base weapon damage and the activity damage parts (crit-doubled, with
    the activity crit bonus on a crit), then fire the activity's effect riders
    (``EffectApplied`` then ``ConditionApplied``). Foundry applies attack riders on
    a HIT only — a miss applies no rider.
    """
    if out is None:
        out = ActOutput()
    governing_ability = attack_governing_ability(activity, ctx, weapon)
    # SRD 5.2 Exhaustion — an attack roll is a D20 Test, so the flat
    # ``-2 x level`` penalty rides on the attack bonus (no extra draw).
    attack_bonus = (
        to_hit_bonus(activity, ctx, weapon, governing_ability)
        + ctx.d20_test_penalty.get(ctx.caster.entity_id, 0)
        + _fighting_style_attack_bonus(ctx, weapon)
        + ctx.weapon_enchantment_to_hit
    )
    cast_level = ctx.slot_level or ctx.base_spell_level or 0
    attack_bonus_expr = passive_to_hit_expr(activity, ctx, weapon)

    # SRD §Advantage and Disadvantage — the attacker's own
    # ``flags.advantage.attack`` / ``flags.disadvantage.attack`` override
    # changes, two of the sources of the d20 mode below (F2b).
    attacker_has_advantage, attacker_has_disadvantage = attacker_advantage_flags(ctx)
    # SRD 5.2 Heavy — ability-score-invariant per attack (see docstring);
    # computed once, outside the per-target loop, like the flag half above.
    heavy_disadvantage = _weapon_heavy_disadvantage(weapon, ctx.caster)

    threshold = _critical_threshold(activity, ctx, weapon)
    lucky = ctx.has_feature(ctx.caster, HALFLING_LUCK)

    # SRD 5.2 §Weapon Mastery — Cleave: "You can make this
    # extra attack only once per turn." ``ctx.cleave_available`` already
    # carries the per-turn cap from the orchestrator; this local flag caps
    # the chain to once per RESOLUTION as well (a multi-target attack
    # activity must not chain off every hit).
    cleave_fired = False

    for index, target in enumerate(ctx.targets):
        distance_ft = ctx.target_distance_ft.get(target.entity_id)
        sources = _attack_roll_sources(
            activity,
            ctx,
            out,
            target,
            weapon,
            distance_ft=distance_ft,
            target_conditions=ctx.target_conditions.get(target.entity_id, []),
            attacker_has_advantage=attacker_has_advantage,
            attacker_has_disadvantage=attacker_has_disadvantage,
            heavy_disadvantage=heavy_disadvantage,
        )
        to_hit = attack_bonus + _sundered_bonus(target, ctx, out)
        roll = roll_d20_test(
            ctx.rng, to_hit, sources, forced_natural=_forced_d20(ctx, index), lucky=lucky
        )
        mode: AdvantageMode = roll.mode
        natural, total = roll.kept, roll.total
        if attack_bonus_expr:
            total += roll_expr(attack_bonus_expr, ctx.rng)
        # SRD 5.2 §Cover — half (+2) / three-quarters (+5) cover raises the
        # target's EFFECTIVE AC for this attack only; total cover is filtered
        # upstream (the target is never reachable as a resolver target at all).
        # SRD Shield — "+5 bonus to AC, including against the triggering
        # attack" a pre-armed reaction can land an AC-bonus active
        # effect on the target between the trigger and this comparison; the
        # natural roll itself is never touched, only this comparison.
        effective_ac = (
            target.ac
            + cover_bonus(ctx.target_cover.get(target.entity_id, "none"))
            + out.carried.passive_ac_bonus.get(target.entity_id, 0)
        )
        auto_crit = (
            distance_ft is not None
            and distance_ft <= 5
            and conditions_auto_crit_within_5ft(ctx.target_conditions.get(target.entity_id, []))
        )
        is_crit, is_hit = _resolve_hit_outcome(
            natural, total, effective_ac, threshold, auto_crit_on_hit=auto_crit
        )
        if weapon is None:
            # Each beam or ray is an attack roll of its own, and what helps or
            # hinders "the next attack roll" is spent on the first of them.
            out.carried.target_help_advantage.pop(target.entity_id, None)
            out.carried.attacker_vex_advantage.pop(target.entity_id, None)
            ctx = ctx.sap_spent()

        # SRD 5.2 Bardic Inspiration: "Once within the next hour when the
        # creature fails a D20 Test, the creature can roll the Bardic
        # Inspiration die and add the number rolled to the d20, potentially
        # turning the failure into a success." Drawn after the d20 and the
        # Bless-style dice, only on a miss the die could turn — a natural 1
        # "misses regardless of any modifiers or the target's AC" — and once
        # ("A Bardic Inspiration die is expended when it's rolled").
        if ctx.granted_die and not is_hit and natural != 1 and not out.granted:
            inspiration = roll_expr(ctx.granted_die, ctx.rng)
            out.granted.append(inspiration)
            total += inspiration
            is_crit, is_hit = _resolve_hit_outcome(
                natural, total, effective_ac, threshold, auto_crit_on_hit=auto_crit
            )

        duplicate_dice = _duplicate_dice(ctx, out, target) if is_hit else []
        hit_duplicate = _takes_the_hit(duplicate_dice)
        if hit_duplicate:
            is_crit = is_hit = False

        if is_hit and ctx.hit_reaction is not None:

            def hits(ac: int, natural: int = natural, total: int = total) -> bool:
                return _resolve_hit_outcome(natural, total, ac, threshold)[1]

            if bonus := ctx.hit_reaction(target, total, effective_ac, hits):
                out.carried.passive_ac_bonus[target.entity_id] = (
                    out.carried.passive_ac_bonus.get(target.entity_id, 0) + bonus
                )
                is_hit = hits(effective_ac + bonus)
                is_crit = is_crit and is_hit

        rolled = AttackRolled(
            attacker_id=ctx.caster.entity_id,
            target_id=target.entity_id,
            roll_total=total,
            advantage=mode,
            is_crit=is_crit,
            is_hit=is_hit,
            is_opportunity_attack=ctx.is_opportunity_attack,
            target_cover=ctx.target_cover.get(target.entity_id, "none"),
            weapon_id=weapon.slug if weapon is not None else None,
            thrown=weapon is not None
            and WeaponProperty.THROWN in weapon.properties
            and _attack_is_effectively_ranged(
                activity, weapon, ctx.target_distance_ft.get(target.entity_id)
            ),
            natural=roll.kept,
            modifier=to_hit,
            sources=list(roll.sources),
            dice=list(roll.dice),
            advantage_sources=list(sources.advantage),
            disadvantage_sources=list(sources.disadvantage),
            causes=list(roll.causes),
            duplicate_dice=duplicate_dice,
            hit_duplicate=hit_duplicate,
        )
        ctx.event_emitter(rolled)
        if is_hit:
            out.hits.append(rolled)

        if hit_duplicate:
            continue
        if is_hit:
            damage_dealt = _apply_on_hit_damage(
                _with_its_damage(activity, ctx, mode),
                ctx,
                out,
                target,
                weapon,
                governing_ability,
                is_crit=is_crit,
                mode=mode,
            )
            apply_mastery_on_hit(
                weapon, ctx, out, target, governing_ability, damage_dealt=damage_dealt
            )
            apply_activity_effects(
                activity, ctx, target, save_succeeded=None, cast_level=cast_level
            )
            # SRD 5.2 §Weapon Mastery — Cleave: "If you hit a
            # creature with a melee attack roll using this weapon, you can
            # make a melee attack roll with the weapon against a second
            # creature ...". Gate + candidate are orchestrator-precomputed
            # (``ctx.cleave_available`` / ``ctx.cleave_candidate``); the
            # chain draws dice ONLY when it actually fires.
            if (
                ctx.cleave_available
                and ctx.cleave_candidate is not None
                and weapon is not None
                and not cleave_fired
            ):
                cleave_fired = True
                _resolve_cleave_chain(
                    activity,
                    # A Brutal Strike was the roll against the creature that was named.
                    ctx.without_brutal_dice(),
                    out,
                    weapon,
                    ctx.cleave_candidate,
                    governing_ability,
                    attack_bonus,
                    attack_bonus_expr,
                    attacker_has_advantage=attacker_has_advantage,
                    attacker_has_disadvantage=attacker_has_disadvantage,
                    heavy_disadvantage=heavy_disadvantage,
                )
        else:
            apply_mastery_on_miss(
                weapon,
                ctx,
                out,
                target,
                governing_ability,
                knock_out=_pulls_blow(activity, ctx, weapon, target),
            )
            # SRD 5.2 Studied Attacks: "If you make an attack roll against a creature
            # and miss, you have Advantage on your next attack roll against that
            # creature before the end of your next turn."
            if ctx.has_feature(ctx.caster, STUDIED_ATTACKS):
                out.procs.append(Proc(STUDIED_ATTACKS, target.entity_id))
            if ctx.potent_cantrip:
                _apply_on_hit_damage(
                    activity,
                    ctx,
                    out,
                    target,
                    weapon,
                    governing_ability,
                    is_crit=False,
                    mode=mode,
                    half_on_miss=True,
                )


def _resolve_cleave_chain(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    out: ActOutput,
    weapon: Weapon,
    candidate: Combatant,
    governing_ability: str | None,
    attack_bonus: int,
    attack_bonus_expr: str | None,
    *,
    attacker_has_advantage: bool,
    attacker_has_disadvantage: bool,
    heavy_disadvantage: bool,
) -> None:
    """SRD 5.2 §Weapon Mastery — Cleave: roll the ONE chained melee attack
    against ``candidate`` (the orchestrator's deterministic pick) and, on a hit, apply
    "the weapon's damage, but don't add your ability modifier to that damage
    unless that modifier is negative".

    * To-hit is the FULL main-swing bonus (ability + proficiency + parsed
      ``attack.bonus`` + magical bonus, plus the same Bless/Bane + magic-
      weapon dice sidecar), with a FRESH d20 through ``ctx.rng`` — never the
      ``force_d20`` test seam (that is scoped to the first main target).
      Advantage geometry goes through ``_attack_roll_sources`` exactly like
      a main swing with the candidate's FULL per-target geometry: the
      orchestrator builds every per-target sidecar (visibility, cover,
      distance, range tier, Dodge, Help, Vex, conditions) over the primary
      targets PLUS the candidate, while ``ctx.targets`` stays
      the primary list. A Help or Vex grant held against the candidate is
      therefore honored on — and consumed by — the chained roll ("the next
      attack roll against that creature"). The ``active_condition_names``
      fallback only covers a hand-built context that omitted the candidate.
    * Damage reuses ``_apply_on_hit_damage`` under a LOCAL
      copy of the context ``without_ability_damage`` (the Light-property
      mechanic, same wording) — the shared ``ctx`` is never flipped. The
      shallow copy shares ``rng`` / ``variables`` / ``event_emitter``, and the
      chain fills the same ``ActOutput``. Attribution is ``source_id="mastery:cleave"``.
    * NO re-proc: this chain never calls ``apply_mastery_on_hit`` /
      ``apply_mastery_on_miss`` or ``apply_activity_effects`` — a chained
      hit cannot cleave again (or vex/sap/slow/push/topple), by construction.
    * The ``("cleave", candidate_id)`` marker is appended to
      ``out.procs`` whenever the chain ROLLS (hit or miss — "you can
      make this extra attack only once per turn" caps the attack, not the
      hit); the orchestrator folds it into ``cleave_spent_this_turn``.
    """
    cid = candidate.entity_id
    distance_ft = ctx.target_distance_ft.get(cid)
    candidate_conditions = ctx.target_conditions.get(cid) or active_condition_names(
        candidate.conditions
    )
    sources = _attack_roll_sources(
        activity,
        ctx,
        out,
        candidate,
        weapon,
        distance_ft=distance_ft,
        target_conditions=candidate_conditions,
        attacker_has_advantage=attacker_has_advantage,
        attacker_has_disadvantage=attacker_has_disadvantage,
        heavy_disadvantage=heavy_disadvantage,
    )
    lucky = ctx.has_feature(ctx.caster, HALFLING_LUCK)
    to_hit = attack_bonus + _sundered_bonus(candidate, ctx, out)
    roll = roll_d20_test(ctx.rng, to_hit, sources, lucky=lucky)
    total = roll.total
    if attack_bonus_expr:
        total += roll_expr(attack_bonus_expr, ctx.rng)
    effective_ac = (
        candidate.ac
        + cover_bonus(ctx.target_cover.get(cid, "none"))
        + out.carried.passive_ac_bonus.get(cid, 0)
    )
    auto_crit = (
        distance_ft is not None
        and distance_ft <= 5
        and conditions_auto_crit_within_5ft(candidate_conditions)
    )
    is_crit, is_hit = _resolve_hit_outcome(
        roll.kept,
        total,
        effective_ac,
        _critical_threshold(activity, ctx, weapon),
        auto_crit_on_hit=auto_crit,
    )
    duplicate_dice = _duplicate_dice(ctx, out, candidate) if is_hit else []
    hit_duplicate = _takes_the_hit(duplicate_dice)
    if hit_duplicate:
        is_crit = is_hit = False
    rolled = AttackRolled(
        attacker_id=ctx.caster.entity_id,
        target_id=cid,
        roll_total=total,
        advantage=roll.mode,
        is_crit=is_crit,
        is_hit=is_hit,
        is_opportunity_attack=ctx.is_opportunity_attack,
        target_cover=ctx.target_cover.get(cid, "none"),
        weapon_id=weapon.slug if weapon is not None else None,
        cleave=True,
        natural=roll.kept,
        modifier=to_hit,
        sources=list(roll.sources),
        dice=list(roll.dice),
        advantage_sources=list(sources.advantage),
        disadvantage_sources=list(sources.disadvantage),
        causes=list(roll.causes),
        duplicate_dice=duplicate_dice,
        hit_duplicate=hit_duplicate,
    )
    ctx.event_emitter(rolled)
    if is_hit:
        out.hits.append(rolled)
    out.procs.append(Proc("cleave", cid))
    if not is_hit:
        return
    chain_ctx = ctx.without_ability_damage()
    _apply_on_hit_damage(
        activity,
        chain_ctx,
        out,
        candidate,
        weapon,
        governing_ability,
        is_crit=is_crit,
        mode=roll.mode,
        source_id_override="mastery:cleave",
    )


def _duplicate_dice(ctx: ActivityResolutionContext, out: ActOutput, target: Combatant) -> list[int]:
    """SRD 5.2 Mirror Image: "Each time a creature hits you with an attack roll ..., roll a d6
    for each of your remaining duplicates." """
    left = out.carried.duplicates.get(target.entity_id, 0)
    dice = [ctx.rng.randint(1, 6) for _ in range(left)]
    if _takes_the_hit(dice):
        out.carried.duplicates[target.entity_id] = left - 1
    return dice


def _takes_the_hit(dice: list[int]) -> bool:
    """ "If any of the d6s rolls a 3 or higher, one of the duplicates is hit instead of you, and
    the duplicate is destroyed." """
    return max(dice, default=0) >= 3


def _attack_roll_sources(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    out: ActOutput,
    target: Combatant,
    weapon: Weapon | None,
    *,
    distance_ft: int | None,
    target_conditions: Sequence[str],
    attacker_has_advantage: bool,
    attacker_has_disadvantage: bool,
    heavy_disadvantage: bool,
) -> AdvantageSources:
    """Collect every advantage / disadvantage source for ONE attack roll by
    ``ctx.caster`` against ``target`` — the per-target half of
    ``resolve_attack`` (source ORDER is load-bearing: it is the order
    ``AttackRolled.sources`` reports). Split out so the Cleave chain rolls
    its second attack through the exact same source geometry — for the
    chain's candidate the per-target maps (cover / help / vex / dodge /
    range) simply hold no entry, and its conditions are read off the
    ``Combatant`` directly by the caller.
    """
    # Condition-derived half. The helper is called once PER SIDE (the other
    # side's list empty) purely so the emitted source can name which side
    # produced it: neither direction is one-way any more — an Invisible
    # attacker grants itself advantage while an Invisible TARGET imposes
    # disadvantage, and a Restrained attacker takes disadvantage while a
    # Restrained TARGET grants advantage. Every row in the helper reads
    # exactly one of its two arguments, so the split is exact.
    attacker_rows = partial(
        conditions_grant_advantage_on_attack,
        target_conditions=[],
        grappler_id=ctx.attacker_grappler_id,
        target_id=target.entity_id,
        # C16b — SRD 5.2 Invisible "can somehow see you" carve-out: does THIS
        # target's own Blindsight/Truesight pierce the attacker's Invisible
        # condition (``invisibility_pierced_maps`` via the orchestrator)?
        attacker_invisibility_pierced=ctx.attacker_invisibility_pierced_by.get(
            target.entity_id, False
        ),
        # C16b — SRD 5.2 Frightened line-of-sight gate: does the attacker's
        # own fear source stay in sight (``sees_source_of_fear`` via the
        # orchestrator)? Not per-target — a property of the attacker's own
        # perception.
        fear_source_in_sight=ctx.attacker_fear_source_in_sight,
    )
    attacker_cond_adv, attacker_cond_dis = attacker_rows(ctx.attacker_conditions)
    target_rows = partial(
        conditions_grant_advantage_on_attack,
        [],
        distance_ft=distance_ft,
        # C16b — the reverse: does the ATTACKER's own Blindsight/Truesight
        # pierce THIS target's Invisible condition?
        target_invisibility_pierced=ctx.target_invisibility_pierced.get(target.entity_id, False),
    )
    target_cond_adv, target_cond_dis = target_rows(target_conditions)
    adv_sources: list[AdvantageSource] = []
    dis_sources: list[AdvantageSource] = []
    # The same by name (``AttackRolled.causes``).
    causes: list[str] = []
    if attacker_has_advantage or attacker_has_disadvantage:
        causes += _attack_mode_effects(ctx)
    causes += [
        f"attacker {condition.title()}"
        for condition in ctx.attacker_conditions
        if any(attacker_rows([condition]))
    ]
    causes += [
        f"target {condition.title()}"
        for condition in target_conditions
        if any(target_rows([condition]))
    ]
    if attacker_has_advantage:
        adv_sources.append("flag")
    if attacker_cond_adv:
        adv_sources.append("condition:attacker")
    if target_cond_adv:
        adv_sources.append("condition:target")
    if attacker_has_disadvantage:
        dis_sources.append("flag")
    if attacker_cond_dis:
        dis_sources.append("condition:attacker")
    if target_cond_dis:
        dis_sources.append("condition:target")
    # C16b — SRD 5.2 "Unseen Attackers and Targets": "When you make an
    # attack roll against a target you can't see, you have Disadvantage";
    # "When a creature can't see you, you have Advantage on attack rolls
    # against it." Both present cancel to normal in ``resolve_mode``.
    if ctx.attacker_unseen_by.get(target.entity_id):
        adv_sources.append("unseen")
        causes.append("attacker unseen")
    if ctx.target_unseen.get(target.entity_id):
        dis_sources.append("unseen")
        causes.append("target unseen")
    # SRD 5.2 §Actions in Combat — Dodge: "any attack roll made against
    # you has Disadvantage if you can see the attacker". The "can see
    # the attacker" conjunct now lives in ``target_dodging`` itself —
    # the orchestrator ANDs ``dodge_benefit_active`` (SRD loss clause:
    # Incapacitated / Speed 0) with ``combatant_can_see(live, target,
    # attacker)`` before this resolver ever sees the flag (C16b).
    if ctx.target_dodging.get(target.entity_id):
        dis_sources.append("dodge")
        causes.append("Dodge")
    # SRD 5.2 §Range — "Your attack roll has Disadvantage when your
    # target is beyond normal range" (a target beyond a weapon's LONG
    # range is illegal and never reaches this resolver at all — gated
    # upstream, ``_pc_attack_out_of_range``). Pre-resolved per-target by
    # the orchestrator (``target_beyond_normal_range_map``).
    if ctx.target_beyond_normal_range.get(target.entity_id):
        dis_sources.append("range:long")
        causes.append("long range")
    # SRD 5.2 "Ranged Attacks in Close Combat": "you have
    # Disadvantage on the roll if you are within 5 feet of an enemy who
    # can see you and doesn't have the Incapacitated condition." The
    # spatial/incapacitated/vision predicate is pre-resolved orchestrator
    # -side (``hostile_adjacent_to_attacker``) into the per-ATTACKER
    # ``ctx.attacker_ranged_in_melee`` flag; this pure resolver only
    # gates it on the attack itself being effectively ranged (a melee
    # swing, even with a hostile adjacent, is never penalized).
    if ctx.attacker_ranged_in_melee and _attack_is_effectively_ranged(
        activity, weapon, distance_ft
    ):
        dis_sources.append("ranged_in_melee")
        causes.append("ranged attack next to an enemy")
    # SRD 5.2 Heavy — no dedicated ``AdvantageSource`` exists, so it
    # reuses ``"trait"``. Ability-invariant
    # per attack, computed once above.
    if heavy_disadvantage:
        dis_sources.append("trait")
        causes.append("Heavy weapon")
    # SRD 5.2 Steady Aim: "Advantage on your next attack roll on the current
    # turn". Collecting the sources is followed by the roll, which uses it up.
    if ctx.caster.steady_aim and "steady_aim" not in out.spent:
        out.spent.add("steady_aim")
        adv_sources.append("trait")
        causes.append("Steady Aim")
    opened = _what_opened(target, ctx, out)
    adv_sources += ["trait"] * len(opened)
    causes += opened
    # SRD 5.2 Reckless Attack: "Advantage on attack rolls using Strength until
    # the start of your next turn, but attack rolls against you have Advantage
    # during that time."
    swings = ctx.caster.reckless and attack_governing_ability(activity, ctx, weapon) == "str"
    if swings or target.reckless:
        adv_sources.append("trait")
        causes.append("Reckless Attack")
    # SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll: "giving
    # Advantage to the next attack roll by one of your allies against
    # that enemy". ``target_help_advantage`` is already gated to an
    # ally-of-this-attacker grant (orchestrator-side); the one-use pop
    # happens after resolution regardless of hit/miss/cancellation — see
    # ``target_help_advantage`` docstring.
    if out.carried.target_help_advantage.get(target.entity_id):
        adv_sources.append("help")
        causes.append("Help")
    # SRD 5.2 §Weapon Mastery — Vex: "you have Advantage on
    # your next attack roll against that creature". No dedicated
    # ``AdvantageSource`` exists for mastery riders (the same "trait"
    # reuse as Heavy's) — the Literal is closed.
    if out.carried.attacker_vex_advantage.get(target.entity_id):
        adv_sources.append("trait")
        causes.append(out.carried.attacker_vex_advantage[target.entity_id])
    # SRD 5.2 §Weapon Mastery — Sap: "that creature has
    # Disadvantage on its next attack roll". Per-ATTACKER (the acting
    # caster may itself be sapped); reuses the SAME "trait" token.
    if ctx.attacker_sapped:
        dis_sources.append("trait")
        causes.append("Sap")
    hinders = _what_hinders(target, ctx, out)
    dis_sources += ["trait"] * len(hinders)
    causes += hinders
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Pack
    # Tactics": "Advantage on an attack roll against a creature if at
    # least one of the [monster]'s allies is within 5 feet of the
    # creature and the ally doesn't have the Incapacitated condition."
    # The geometry/Incapacitated predicate is PRE-RESOLVED per-target by
    # the orchestrator (``pack_tactics_map``); this pure resolver only
    # gates it on the attacker actually carrying the trait. Reuses the
    # SAME "trait" token as Heavy/Sap/Vex (no dedicated
    # ``AdvantageSource`` for mastery/trait riders).
    if (
        MonsterTraitMechanic.PACK_TACTICS in ctx.caster.trait_mechanics
        and ctx.pack_tactics_ally_adjacent.get(target.entity_id)
    ):
        adv_sources.append("trait")
        causes.append("Pack Tactics")
    # SRD 5.2 Grappler: "You have Advantage on attack rolls against a creature
    # Grappled by you." Who grapples the target is PRE-RESOLVED in
    # ``combat/context.py`` (``target_grappled_by_attacker``); the feat gates it
    # here.
    # Reuses the SAME "trait" token (the ``AdvantageSource`` Literal is closed).
    if _GRAPPLER in ctx.caster.feats and ctx.target_grappled_by_attacker.get(target.entity_id):
        adv_sources.append("trait")
        causes.append("Grappler")
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Sunlight
    # Sensitivity" (bundled corpus text): "While in sunlight, the monster
    # has Disadvantage on ability checks and attack rolls." This is the
    # attack-roll half (ability checks are not modelled — BACKLOG). Scene-
    # wide flag PRE-RESOLVED by the orchestrator (``live.scene_sunlight``);
    # gated on the attacker actually carrying the trait.
    if (
        MonsterTraitMechanic.SUNLIGHT_SENSITIVITY in ctx.caster.trait_mechanics
        and ctx.attacker_in_sunlight
    ):
        dis_sources.append("trait")
        causes.append("Sunlight Sensitivity")
    brutal = swings and not dis_sources and _is_the_brutal_strike(ctx, out)
    # SRD 5.2 Elusive: "No attack roll can have Advantage against you unless you have the
    # Incapacitated condition."
    if brutal or (adv_sources and _is_elusive(target, ctx, target_conditions)):
        adv_sources = []
        causes = ["Brutal Strike"] if brutal else [*causes, "Elusive"]
    # F3 — Heavy and Sap (and, on the advantage side, Vex) all reuse the
    # SAME "trait" token (no dedicated ``AdvantageSource`` exists for any
    # of the three). When two of them are simultaneously active on one
    # attack roll, "trait" would otherwise be appended twice; dedupe here
    # (order-preserving) so ``AttackRolled.sources`` stays set-like, as its
    # docstring promises.
    return AdvantageSources(
        advantage=tuple(_dedupe_preserve_order(adv_sources)),
        disadvantage=tuple(_dedupe_preserve_order(dis_sources)),
        causes=tuple(causes),
    )


def _is_the_brutal_strike(ctx: ActivityResolutionContext, out: ActOutput) -> bool:
    """SRD 5.2 Brutal Strike: "you can forgo any Advantage on one Strength-based attack roll of
    your choice on your turn. The chosen attack roll mustn't have Disadvantage." """
    if not ctx.brutal_dice or "brutal_roll" in out.spent:
        return False
    out.spent.add("brutal_roll")
    return True


def _dedupe_preserve_order(sources: list[AdvantageSource]) -> list[AdvantageSource]:
    """Drop repeated entries from ``sources`` while preserving first-seen
    order (F3) — used because multiple advantage/disadvantage causes can
    share the same closed ``AdvantageSource`` token (e.g. Heavy and Sap
    both reuse ``"trait"``)."""
    seen: set[AdvantageSource] = set()
    deduped: list[AdvantageSource] = []
    for source in sources:
        if source not in seen:
            seen.add(source)
            deduped.append(source)
    return deduped


# ── attacker advantage / Sneak Attack production ─────────────────────────────


def _is_elusive(
    target: Combatant, ctx: ActivityResolutionContext, target_conditions: Sequence[str]
) -> bool:
    return ctx.has_feature(target, _ELUSIVE) and not conditions_block_actions(target_conditions)


def _what_opened(target: Combatant, ctx: ActivityResolutionContext, out: ActOutput) -> list[str]:
    """What about ``target`` gives this attack roll Advantage, by name. The roll that
    follows uses up what is good for "the next attack roll" alone."""
    # SRD 5.2 Stunning Strike, on a save: "the next attack roll made against the
    # target before then has Advantage".
    opened = {f"open:{target.entity_id}": "Stunning Strike"} if target.open_to_attack_by else {}
    # SRD 5.2 Guiding Bolt: "the next attack roll made against it before the end of your
    # next turn has Advantage."
    if target.lit_by_guiding_bolt:
        opened[f"lit:{target.entity_id}"] = "Guiding Bolt"
    now = [name for key, name in opened.items() if key not in out.spent]
    # SRD 5.2 Precise Hunter: "You have Advantage on attack rolls against the creature
    # currently marked by your Hunter's Mark." No roll uses that up.
    if target.entity_id in ctx.hunted_ids and ctx.has_feature(ctx.caster, _PRECISE_HUNTER):
        now.append("Precise Hunter")
    now += [
        by[target.entity_id]
        for by in (ctx.shown_up_by, ctx.favored_by_text)
        if target.entity_id in by
    ]
    out.spent.update(opened)
    return now


def _what_hinders(target: Combatant, ctx: ActivityResolutionContext, out: ActOutput) -> list[str]:
    """The spells that give this attack roll Disadvantage, by name. The roll that follows uses
    up what is for "the next attack roll" alone."""
    hinders = [] if "spoiled" in out.spent else [*ctx.next_attack_spoiled_by]
    out.spent.add("spoiled")
    if target.entity_id in ctx.blurred_ids:
        hinders.append("Blur")
    if target.entity_id in ctx.warded_ids:
        hinders.append("Protection from Evil and Good")
    return hinders


def _sundered_bonus(target: Combatant, ctx: ActivityResolutionContext, out: ActOutput) -> int:
    """SRD 5.2 Sundering Blow: "the next attack roll made by another creature against the target
    gains a +5 bonus to the roll. An attack roll can gain only one Sundering Blow bonus." """
    used = f"sundered:{target.entity_id}"
    if used in out.spent or not {*target.sundered_by} - {ctx.caster.entity_id}:
        return 0
    out.spent.add(used)
    return 5


def attacker_advantage_flags(ctx: ActivityResolutionContext) -> tuple[bool, bool]:
    """Read the attacker's ``flags.advantage/disadvantage.attack`` override changes.

    SRD §Advantage and Disadvantage. Mirrors the attacker-flag half of
    ``rules/combat.py``'s reconciliation: an ``override``-mode change with value
    ``True`` on an effect the CASTER carries flips the corresponding flag. Only
    the caster's own effects count here (target-side Faerie-Fire production is
    deferred — see the migration note); an absent/empty ``active_effects`` yields
    ``(False, False)`` (``normal``), byte-identical to the prior hardcode.

    Both present are both returned: they cancel only once every source of the
    roll is known (``resolve_mode``). SRD 5.2 Advantage/Disadvantage: "This is
    true even if multiple circumstances impose Disadvantage and only one grants
    Advantage or vice versa."
    """
    has_advantage = False
    has_disadvantage = False
    for eff in ctx.active_effects:
        if eff.target_id != ctx.caster.entity_id:
            continue
        for ch in eff.changes:
            if ch.mode != "override" or ch.value is not True:
                continue
            if ch.key == "flags.advantage.attack":
                has_advantage = True
            elif ch.key == "flags.disadvantage.attack":
                has_disadvantage = True
    return has_advantage, has_disadvantage


def _attack_mode_effects(ctx: ActivityResolutionContext) -> list[str]:
    """The names of the effects ``attacker_advantage_flags`` reads."""
    keys = {"flags.advantage.attack", "flags.disadvantage.attack"}
    return [
        effect.name
        for effect in ctx.active_effects
        if effect.target_id == ctx.caster.entity_id
        and any(
            change.key in keys and change.mode == "override" and change.value is True
            for change in effect.changes
        )
    ]


def sneak_attack_dice(ctx: ActivityResolutionContext) -> str | None:
    """The caster's Sneak Attack extra-damage dice expression, if granted.

    SRD §Sneak Attack (Rogue): the feature's ``damage.parts[0]`` formula is
    ``@scale.<class>.sneak-attack`` (``"3d6"`` at Rogue level 5). The
    orchestrator pre-resolves that ``@scale`` token into ``ctx.scale_values``
    at the build-party seam (loader access there); this pure resolver reads the
    already-resolved dice STRING keyed ``"<class>.sneak-attack"``. Absent ⇒ the
    caster has no Sneak Attack (``None``, no rider).
    """
    for key, value in ctx.scale_values.items():
        if key.endswith(".sneak-attack") and isinstance(value, str) and value:
            return value
    return None


def sneak_attack_triggers(
    ctx: ActivityResolutionContext,
    weapon: Weapon | None,
    target: Combatant,
    *,
    mode: AdvantageMode,
) -> bool:
    """SRD §Sneak Attack trigger: a Finesse-or-Ranged weapon hit made with
    Advantage, OR (the ally-adjacent alternative) an ally within 5 ft of the
    target who is not Incapacitated while the attacker is not at Disadvantage.

    ``mode`` is the attack roll's own resolved mode, so every source of
    Advantage and Disadvantage counts, and a roll whose sources cancel out has
    neither.

    The ally-adjacent spatial predicate is evaluated orchestrator-side (a new
    consumer of ``spatial.py``) and delivered as the per-target
    ``ctx.sneak_attack_ally_adjacent`` flag; this pure resolver only reads it.
    A spell attack (no weapon) never qualifies.
    """
    if weapon is None:
        return False
    is_finesse = WeaponProperty.FINESSE in weapon.properties
    is_ranged = weapon.weapon_category in _RANGED_CATEGORIES
    if not (is_finesse or is_ranged):
        return False
    if mode == "advantage":
        return True
    # Ally-adjacent alternative: an adjacent, non-Incapacitated ally (computed
    # orchestrator-side) while the attacker is not at Disadvantage.
    ally_adjacent = bool(ctx.sneak_attack_ally_adjacent.get(target.entity_id))
    return ally_adjacent and mode != "disadvantage"


# ── attack-bonus resolution ──────────────────────────────────────────────────


def is_monk_weapon(weapon: Weapon | None) -> bool:
    """SRD 5.2 Martial Arts — "Monk weapons, which are the following: Simple
    Melee weapons; Martial Melee weapons that have the Light property". The
    corpus files the Unarmed Strike as a Simple Melee weapon."""
    if weapon is None:
        return False
    if weapon.weapon_category == "simple_melee":
        return True
    return weapon.weapon_category == "martial_melee" and WeaponProperty.LIGHT in weapon.properties


def _martial_arts_applies(ctx: ActivityResolutionContext, weapon: Weapon | None) -> bool:
    return ctx.martial_arts and is_monk_weapon(weapon)


def attack_governing_ability(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> str | None:
    """The ability that governs the attack roll and base weapon damage.

    Resolution order (Foundry stores ``""`` and resolves the default at runtime):

    0. Martial Arts (Dexterous Attacks) active for an Unarmed Strike or a Monk
       weapon → the better of STR/DEX, ties keeping STR (as for Finesse).
    1. ``attack.ability`` when set (non-empty) → use it verbatim.
    2. else if a ``weapon`` is supplied → the weapon's SRD default ability
       (``_weapon_default_ability``): a melee non-finesse weapon uses STR, a
       ranged weapon uses DEX, and a finesse weapon uses whichever of STR/DEX
       has the higher modifier.
    A wielder attacking recklessly takes Strength wherever there is that choice.
    3. else for a stat block's own attack (``_is_stat_block_attack``) → DEX for
       a ranged attack, STR otherwise;
    4. else (a spell attack with no weapon) → the caster's spellcasting ability.

    ``None`` only when neither a weapon nor a spellcasting ability is available
    (a flat attack needs no ability and simply contributes a +0 mod).
    """
    if _martial_arts_applies(ctx, weapon):
        # Dexterous Attacks: DEX instead of STR — the Unarmed Strike's own
        # ``attack.ability`` is "str"; ties keep STR, as for Finesse.
        if ctx.caster.reckless:
            return "str"  # the choice Reckless Attack's Advantage needs
        return "dex" if ctx.ability_mod("dex") > ctx.ability_mod("str") else "str"
    if activity.attack.ability:
        return activity.attack.ability
    if weapon is not None:
        return _weapon_default_ability(weapon, ctx)
    if _is_stat_block_attack(activity, ctx):
        # Foundry gives an attack with no ability of its own the weapon's
        # default: DEX for a ranged attack, STR otherwise.
        return "dex" if activity.attack.type.value == "ranged" else "str"
    return ctx.spellcasting_ability


def _is_stat_block_attack(activity: AttackActivity, ctx: ActivityResolutionContext) -> bool:
    """Whether an attack made with no ``Weapon`` is a stat block's own.

    It is under a stat-block carrier (``ctx.stat_block_magnitudes``, C21: a
    transformed creature's form, a summon), and for any other Monster or NPC
    that isn't casting a spell or rolling an attack marked as a spell attack (a
    Draconic Spirit seated as a foe: its Rend adds ``@mod`` and names no
    ability). A character's weaponless attack is a spell's or an item's."""
    if ctx.stat_block_magnitudes is not None:
        return True
    return (
        ctx.caster.entity_type != "Character"
        and ctx.spellcasting_ability is None
        and ctx.base_spell_level is None
        and activity.attack.type.classification != "spell"
    )


# Foundry ``weapon_category`` values that are ranged (DEX-governed by default).
_RANGED_CATEGORIES = frozenset({"simple_ranged", "martial_ranged"})


def _is_melee_weapon(weapon: Weapon | None) -> bool:
    """True iff ``weapon`` is a melee weapon (Foundry mwak scope).

    A melee weapon attack is the scope of ``system.bonuses.mwak.damage`` (Rage's
    Rage Damage). A spell attack (no weapon) and a ranged weapon are excluded.
    """
    return weapon is not None and weapon.weapon_category not in _RANGED_CATEGORIES


def _is_ranged_weapon(weapon: Weapon | None) -> bool:
    """True iff ``weapon`` is a ranged weapon (Foundry rwak scope).

    The ranged analog of ``_is_melee_weapon`` — the scope of
    ``system.bonuses.rwak.damage``.
    """
    return weapon is not None and weapon.weapon_category in _RANGED_CATEGORIES


def _attack_is_effectively_ranged(
    activity: AttackActivity, weapon: Weapon | None, distance_ft: int | None
) -> bool:
    """SRD 5.2 "Ranged Attacks in Close Combat" — is THIS attack, against
    THIS target, a ranged attack?

    A ranged-category weapon (bow/crossbow) always qualifies. A melee
    weapon carrying the Thrown property becomes a ranged attack only once
    it's actually being THROWN — i.e. the target is beyond the weapon's
    melee reach (5 ft, or 10 ft with the Reach property) — mirroring the
    orchestrator's range-tier split (``weapon_attack_range_ft``): within
    reach it's an ordinary melee swing (never penalized here), beyond reach
    it's a thrown ranged attack. An ordinary melee-only weapon (no Thrown)
    is never ranged. A spell or a stat block's attack has no weapon and says
    itself what it is; "Melee or Ranged" in a stat block, which the dataset
    leaves without a type, is ranged beyond its reach.
    """
    if weapon is None:
        kind = activity.attack.type.value
        if kind != "":
            return kind == "ranged"
        reach = int(activity.range.reach or 5)
        return distance_ft is not None and distance_ft > reach
    if weapon.weapon_category in _RANGED_CATEGORIES:
        return True
    if WeaponProperty.THROWN not in weapon.properties:
        return False
    reach = 10 if WeaponProperty.REACH in weapon.properties else 5
    return distance_ft is not None and distance_ft > reach


def _pulls_blow(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    weapon: Weapon | None,
    target: Combatant,
) -> bool:
    """SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0
    Hit Points with a melee attack, you can instead reduce the creature to 1
    Hit Point." True when the attacker chose that (``ctx.knock_out``, or for this
    target ``ctx.knock_out_ids``) and this
    attack against ``target`` is a melee attack: a melee attack activity whose
    weapon is not a ranged weapon and not a Thrown weapon thrown beyond its
    reach (``_attack_is_effectively_ranged``)."""
    chosen = ctx.knock_out or target.entity_id in ctx.knock_out_ids
    return chosen and is_melee_attack(
        activity, weapon, ctx.target_distance_ft.get(target.entity_id)
    )


def _attack_kind(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    target: Combatant,
    weapon: Weapon | None,
) -> AttackKind:
    distance_ft = ctx.target_distance_ft.get(target.entity_id)
    return "melee" if is_melee_attack(activity, weapon, distance_ft) else "ranged"


def is_melee_attack(
    activity: AttackActivity, weapon: Weapon | None, distance_ft: int | None
) -> bool:
    """Is this attack, at ``distance_ft`` from its target, a melee attack? A
    melee attack activity whose weapon is not a ranged weapon and not a Thrown
    weapon thrown beyond its reach. An activity that names no attack type (the
    Javelin, several magic weapons) is classified by its weapon
    (``_is_melee_weapon``); with no weapon either, a stat block's "Melee or
    Ranged" attack, it is one within its reach. The orchestrator refuses a knock-out
    choice before anything is spent unless every attack of the intent passes
    this rule; a save-based rider after the hit is not pulled."""
    attack_type = activity.attack.type.value
    if attack_type != "":
        melee = attack_type == "melee"
    else:
        melee = distance_ft is not None if weapon is None else _is_melee_weapon(weapon)
    return melee and not _attack_is_effectively_ranged(activity, weapon, distance_ft)


def _weapon_heavy_disadvantage(weapon: Weapon | None, caster: Combatant) -> bool:
    """SRD 5.2 Heavy: "You have Disadvantage on attack rolls with a Heavy
    weapon if it's a Melee weapon and your Strength score isn't at least 13
    or if it's a Ranged weapon and your Dexterity score isn't at least 13."

    Ability-score-invariant per attack (unlike ``_attack_is_effectively_
    ranged``, this does not vary per target): a melee weapon with Thrown
    stays STR-gated even when thrown at range (SRD §Thrown — same ability
    as a melee attack with that weapon). No dedicated ``AdvantageSource``
    exists for Heavy, so the caller
    appends the existing ``"trait"`` source.
    """
    if weapon is None or WeaponProperty.HEAVY not in weapon.properties:
        return False
    governing_score = (
        caster.dexterity if weapon.weapon_category in _RANGED_CATEGORIES else caster.strength
    )
    return governing_score < 13


def _is_melee_spell_attack(activity: AttackActivity, weapon: Weapon | None) -> bool:
    """True iff this is a melee SPELL attack (Foundry msak scope: no weapon,
    ``attack.type.value == "melee"`` — e.g. Shocking Grasp)."""
    return weapon is None and activity.attack.type.value == "melee"


def _is_ranged_spell_attack(activity: AttackActivity, weapon: Weapon | None) -> bool:
    """True iff this is a ranged SPELL attack (Foundry rsak scope: no weapon,
    ``attack.type.value == "ranged"`` — e.g. Fire Bolt)."""
    return weapon is None and activity.attack.type.value == "ranged"


def _weapon_default_ability(weapon: Weapon, ctx: ActivityResolutionContext) -> str:
    """SRD default attack/damage ability for a weapon with no explicit ability.

    * finesse weapon (the ``finesse`` ``WeaponProperty``) → the better of the
      caster's STR/DEX modifier (SRD §Finesse: the wielder chooses), a Dart too,
      which is ranged.
    * any other ranged weapon (``weapon_category`` in the ranged set) → DEX.
    * otherwise (melee non-finesse) → STR.
    """
    if not can_take_strength(weapon):
        return "dex"
    # SRD 5.2 Reckless Attack's Advantage is for Strength.
    if WeaponProperty.FINESSE in weapon.properties and not ctx.caster.reckless:
        return "str" if ctx.ability_mod("str") >= ctx.ability_mod("dex") else "dex"
    return "str"


def can_take_strength(weapon: Weapon) -> bool:
    """Whether an attack with ``weapon`` is Strength-based, or can be by its wielder's choice."""
    return (
        WeaponProperty.FINESSE in weapon.properties
        or weapon.weapon_category not in _RANGED_CATEGORIES
    )


def to_hit_bonus(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    weapon: Weapon | None,
    governing_ability: str | None,
) -> int:
    """Compute the to-hit modifier added to the natural d20.

    Flat attacks use the parsed ``attack.bonus`` formula alone. Otherwise the
    governing ability mod, proficiency (when proficient), the parsed
    ``attack.bonus`` formula, and the weapon's ``magical_bonus`` are summed.

    A cast wrapper's fixed challenge override (``ctx.attack_bonus_override``)
    bypasses all of that — a scroll/item to-hit (Circlet of Blasting +5) is used
    verbatim, since the item carries its own attack bonus, not the wielder's.
    """
    if ctx.attack_bonus_override is not None:
        return ctx.attack_bonus_override
    flat_formula = _resolve_flat_bonus(activity, ctx, governing_ability)
    if activity.attack.flat:
        return flat_formula

    bonus = flat_formula
    if governing_ability is not None:
        bonus += ctx.ability_mod(governing_ability)
    if ctx.is_proficient_attack:
        bonus += ctx.caster_proficiency_bonus
    if weapon is not None:
        bonus += weapon.magical_bonus
    return bonus


def _resolve_flat_bonus(
    activity: AttackActivity, ctx: ActivityResolutionContext, governing_ability: str | None
) -> int:
    """Resolve roll-data tokens in ``attack.bonus`` and fold it to an int.

    The bonus is a flat formula (canonical attacks ship it empty; magic weapons
    like the Mace of Smiting ship ``"2"``). It may carry ``@``-tokens, resolved
    against the governing ability before the seeded eval.
    """
    formula = activity.attack.bonus
    if not formula:
        return 0
    resolved = resolve_roll_data(formula, ctx, ability=governing_ability)
    return roll_expr(resolved, ctx.rng)


# ── natural d20 + hit/crit/miss ──────────────────────────────────────────────


def _forced_d20(ctx: ActivityResolutionContext, target_index: int) -> int | None:
    """The ``variables["force_d20"]`` determinism seam, or ``None``.

    A TEST hook scoped to the FIRST target only (``target_index == 0``); every
    other target rolls live off ``ctx.rng`` so a forced value never silently
    reuses one kept d20 across a multi-target attack.
    """
    forced = ctx.variables.get("force_d20")
    if forced is not None and target_index == 0:
        return int(forced)
    return None


def _resolve_hit_outcome(
    natural: int,
    total: int,
    target_ac: int,
    critical_threshold: int,
    *,
    auto_crit_on_hit: bool = False,
) -> tuple[bool, bool]:
    """Derive ``(is_crit, is_hit)`` per SRD §Rolling 1 or 20 / §Making an Attack.

    Precedence: a natural 1 is ALWAYS an auto-miss (and never a crit), even when a
    degenerate ``critical.threshold`` of 1 would otherwise classify it as a crit —
    the SRD nat-1 rule wins. A 20 always hits and is a crit. Else ``total >= AC``
    hits, and is a crit from ``critical_threshold`` on or when ``auto_crit_on_hit``
    (SRD 5.2 Paralyzed / Unconscious: "Any attack roll that hits you is a Critical
    Hit if the attacker is within 5 feet of you").
    """
    if natural == 1:
        return False, False
    if natural == 20:
        return True, True
    is_hit = total >= target_ac
    return is_hit and (auto_crit_on_hit or natural >= critical_threshold), is_hit


def _critical_threshold(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> int:
    """The lowest d20 with which this attack can be a Critical Hit. SRD 5.2 Improved
    Critical and Superior Critical: "Your attack rolls with weapons and Unarmed Strikes"."""
    of_features = [
        lowest
        for slug, lowest in _CRITICAL_ON.items()
        if weapon is not None and ctx.has_feature(ctx.caster, slug)
    ]
    return min([activity.attack.critical.threshold or 20, *of_features])


# ── on-hit damage ────────────────────────────────────────────────────────────

# SRD 5.2 Great Weapon Fighting: "you can treat any 1 or 2 on a damage die as a 3".
_GREAT_WEAPON_FIGHTING_FLOOR: Final = 3


def _great_weapon_fighting_floor(
    ctx: ActivityResolutionContext, weapon: Weapon | None
) -> int | None:
    """The damage-die floor for this swing, or ``None``. SRD 5.2 Great Weapon
    Fighting: "When you roll damage for an attack you make with a Melee weapon
    that you are holding with two hands ... The weapon must have the Two-Handed
    or Versatile property to gain this benefit." A Versatile weapon counts only
    under the declared two-handed melee grip (``ctx.use_versatile_damage``). A
    Shield occupies a hand, so no weapon is held with two while one is
    equipped."""
    if (
        weapon is None
        or "great-weapon-fighting" not in ctx.caster.fighting_styles
        or not _is_melee_weapon(weapon)
        or ctx.caster.shield_equipped
    ):
        return None
    two_hands = WeaponProperty.TWO_HANDED in weapon.properties or (
        WeaponProperty.VERSATILE in weapon.properties and ctx.use_versatile_damage
    )
    return _GREAT_WEAPON_FIGHTING_FLOOR if two_hands else None


def _with_its_damage(
    activity: AttackActivity, ctx: ActivityResolutionContext, mode: AdvantageMode
) -> AttackActivity:
    """The attack whose damage this hit deals (``ctx.other_damage``)."""
    if ctx.other_damage is None:
        return activity
    other, only_with_advantage = ctx.other_damage
    return activity if only_with_advantage and mode != "advantage" else other


def _apply_on_hit_damage(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    out: ActOutput,
    target: Combatant,
    weapon: Weapon | None,
    governing_ability: str | None,
    *,
    is_crit: bool,
    mode: AdvantageMode,
    source_id_override: str | None = None,
    half_on_miss: bool = False,
) -> int:
    """Roll base weapon damage + activity parts for one hit target and apply.

    ``half_on_miss`` is Potent Cantrip's miss: half of each type's roll, without
    what only a hit adds (Sneak Attack, a Hunter's Mark).

    ``mode`` is the attack roll's resolved mode, which Sneak Attack asks for.

    ``source_id_override`` replaces the default attribution below
    — the Cleave chain passes ``"mastery:cleave"`` so its ``DamageApplied``
    is distinguishable from the main weapon hit.

    Returns the total (post-modifier) damage actually dealt to ``target``
    (``apply_damage``'s return) — Vex needs this to gate its
    on-hit proc on damage actually landing, not merely a hit.
    """
    die_floor = _great_weapon_fighting_floor(ctx, weapon)
    by_type: dict[str, RolledDice] = defaultdict(RolledDice)
    first_type: str | None = None

    if activity.damage.include_base and weapon is not None:
        first_type = roll_base_weapon_damage(
            weapon, ctx, out, by_type, governing_ability, is_crit=is_crit, die_floor=die_floor
        )

    for part in stat_block_damage_parts(activity, ctx, weapon):
        damage_type = part_damage_type(part, activity.id, ctx)
        if damage_type is None:
            continue
        if first_type is None:
            first_type = damage_type
        resolved = resolve_damage_block(part, ctx, ability=governing_ability)
        by_type[damage_type] += rolled_damage_part(
            resolved,
            ctx.rng,
            crit=is_crit,
            die_floor=die_floor,
            character_level=ctx.caster_level,
            slot_level=ctx.slot_level,
            base_level=ctx.base_spell_level,
        )

    if is_crit and activity.damage.critical.bonus and first_type is not None:
        by_type[first_type] += rolled_formula(
            activity.damage.critical.bonus, ctx, ability=governing_ability
        )

    # Rolled through ``ctx.rng`` so a dice-valued bonus lands in the same
    # seed stream (numeric bonuses are seed-inert).
    if first_type is not None:
        for kind, bonus in passive_damage(
            activity,
            ctx,
            weapon,
            governing_ability,
            is_crit=is_crit,
            die_floor=die_floor,
        ):
            by_type[kind or first_type] += bonus

    # SRD §Sneak Attack (Rogue) — once per turn, on a qualifying hit (Finesse
    # or Ranged weapon, made with Advantage OR the ally-adjacent alternative,
    # rider unspent this turn), add the feature's extra dice. Folded into the
    # FIRST damage type ("the extra damage's type is the same as the
    # weapon's"). Rolled through ``ctx.rng`` (via ``rolled_expr``, matching the
    # passive-bonus fold pattern) so the dice land in the same seed stream.
    # On a crit the rider dice DOUBLE — SRD 5.2 §Critical Hit ("Roll all of
    # the attack's damage dice twice and add them together",
    # 09_rules_glossary.md; the rider is part of the attack's damage dice) —
    # via the SAME ``_double_dice`` count-doubling idiom the base-weapon
    # crit path (``rolled_damage_part(crit=...)``) uses.
    # The once-per-turn cap gates the FOLD itself (``Carried.sneak_attack_spent``)
    # and is marked here, so a Cleave's second hit sees it; the orchestrator
    # copies the mark to a per-turn ``Combatant`` flag cleared at
    # ``TurnStarted``.
    sneak_attack_type: str | None = None
    if (
        first_type is not None
        and weapon is not None
        and not half_on_miss
        and not out.carried.sneak_attack_spent.get(ctx.caster.entity_id)
        and sneak_attack_triggers(ctx, weapon, target, mode=mode)
    ):
        sneak_dice = sneak_attack_dice(ctx)
        if sneak_dice:
            by_type[first_type] += rolled_expr(
                sneak_dice, ctx.rng, crit=is_crit, die_floor=die_floor
            )
            sneak_attack_type = first_type
            out.carried.sneak_attack_spent[ctx.caster.entity_id] = True

    # SRD 5.2 Frenzy: "If you use Reckless Attack while your Rage is active,
    # you deal extra damage to the first target you hit on your turn with a
    # Strength-based attack", as many d6s as the Rage Damage bonus, of the
    # weapon's type.
    frenzy_type: str | None = None
    if (
        first_type is not None
        and weapon is not None
        and not half_on_miss
        and governing_ability == "str"
        and ctx.caster.frenzy_ready
        and not ctx.is_opportunity_attack
        and "frenzy" not in out.spent
    ):
        dice = f"{ctx.scale_values['barbarian.rage-damage']}d6"
        by_type[first_type] += rolled_expr(dice, ctx.rng, crit=is_crit, die_floor=die_floor)
        frenzy_type = first_type
        out.spent.add("frenzy")

    brutal_type: str | None = None
    if (
        first_type is not None
        and ctx.brutal_dice
        and not half_on_miss
        and "brutal_roll" in out.spent
        and "brutal_hit" not in out.spent
    ):
        by_type[first_type] += rolled_expr(
            ctx.brutal_dice, ctx.rng, crit=is_crit, die_floor=die_floor
        )
        brutal_type = first_type
        out.spent.add("brutal_hit")

    for kind, more in feature_damage(ctx, out, first_type, tuple(by_type)):
        by_type[kind] += more
    if ctx.strike is not None and not half_on_miss and "strike" not in out.spent:
        dice, damage_type = ctx.strike
        by_type[damage_type] += rolled_expr(dice, ctx.rng, crit=is_crit, die_floor=die_floor)
        out.spent.add("strike")

    on_hit = () if half_on_miss else ctx.on_hit_extra_damage.get(target.entity_id, ())
    for part in on_hit:
        by_type[part.types[0]] += rolled_damage_part(
            part, ctx.rng, crit=is_crit, die_floor=die_floor
        )

    # spell-delivered attack rolls are magical too (spells are magical effects)
    return apply_damage(
        target,
        {
            damage_type: rolled.total // 2 if half_on_miss else rolled.total
            for damage_type, rolled in by_type.items()
        },
        ctx,
        out=out,
        magical=(weapon is not None and weapon.magical) or ctx.base_spell_level is not None,
        source_id=_damage_source_id(activity, weapon, source_id_override),
        is_crit=is_crit,
        knock_out=_pulls_blow(activity, ctx, weapon, target),
        rolls=by_type,
        sneak_attack_type=sneak_attack_type,
        frenzy_type=frenzy_type,
        brutal_type=brutal_type,
        attack=None if half_on_miss else _attack_kind(activity, ctx, target, weapon),
        potent_cantrip=half_on_miss,
    )


def passive_damage(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    weapon: Weapon | None,
    governing_ability: str | None,
    *,
    is_crit: bool = False,
    die_floor: int | None = None,
) -> list[tuple[str | None, RolledDice]]:
    """What the attacker's active effects add to a hit with this attack, each with its
    damage type. Extra damage with a type of its own (Divine Favor's 1d4 Radiant) is among
    the attack's damage dice, which a Critical Hit doubles. A bonus without one (``None``)
    joins the attack's first type, as it is on any hit."""
    return [
        part
        for expr in _passive_damage_exprs(activity, ctx, weapon, governing_ability)
        for part in rolled_by_type(expr, ctx.rng, crit=is_crit, die_floor=die_floor)
    ]


def _passive_damage_exprs(
    activity: AttackActivity,
    ctx: ActivityResolutionContext,
    weapon: Weapon | None,
    governing_ability: str | None,
) -> list[str]:
    """The damage bonuses the attacker's active effects add to a hit with this
    attack, as signed dice expressions in the order they are rolled:

    * SRD §Rage / Foundry ``system.bonuses.mwak.damage``: a melee weapon attack's
      but for Divine Favor's, which no Unarmed Strike has, and Rage's, which
      only "an attack using Strength" has, and ``rwak.damage``, its ranged analog;
    * ``system.bonuses.msak.damage`` / ``rsak.damage``: a melee / ranged SPELL
      attack's (Shocking Grasp / Fire Bolt), which has no weapon and is told by
      the activity's own classification;
    * SRD §Making an Attack / §Magic Items: a magic weapon's bonus applies to both
      the attack roll and the damage roll made with it, whatever the weapon,
      never to a spell attack;
    * an untagged ``damage.bonus``, which like its to-hit sibling
      (``passive_attack_bonus``) rides every attack, weapon or spell.
    """
    sidecars = [
        (_is_melee_weapon(weapon), ctx.passive_melee_damage_bonus),
        (governing_ability == "str", ctx.passive_strength_damage_bonus),
        (
            weapon is not None and weapon.slug != _UNARMED_STRIKE and _is_melee_weapon(weapon),
            ctx.passive_held_melee_damage_bonus,
        ),
        (_is_ranged_weapon(weapon), ctx.passive_ranged_damage_bonus),
        (_is_melee_spell_attack(activity, weapon), ctx.passive_melee_spell_damage_bonus),
        (_is_ranged_spell_attack(activity, weapon), ctx.passive_ranged_spell_damage_bonus),
        (weapon is not None, ctx.passive_weapon_damage_bonus),
        (True, ctx.passive_damage_bonus),
    ]
    attacker_id = ctx.caster.entity_id
    return [
        bonuses[attacker_id]
        for applies, bonuses in sidecars
        if applies and bonuses.get(attacker_id)
    ]


def stat_block_damage_parts(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> list[DamagePartBlock]:
    """The damage parts a hit rolls: the stat block's implicit ``@mod``
    (``_implicit_mod_damage_parts``), then a summoner's flat damage bonus
    (``_with_attack_damage_bonus``). Every attack without a stat-block carrier
    rolls its parts as shipped."""
    magnitudes = ctx.stat_block_magnitudes
    return _with_attack_damage_bonus(
        _implicit_mod_damage_parts(activity, ctx, weapon),
        magnitudes.attack_damage_bonus if magnitudes is not None else 0,
    )


def _with_attack_damage_bonus(parts: list[DamagePartBlock], bonus: int) -> list[DamagePartBlock]:
    """``parts`` with ``bonus`` added to the first part's flat bonus. SRD 5.2
    Draconic Spirit, Rend: "Hit: 1d6 + 4 + the spell's level Piercing damage"
    (Foundry ``bonuses.attackDamage``). A flat bonus is never doubled on a
    Critical Hit: only dice are. ``parts`` itself for a zero bonus or no part."""
    if not bonus or not parts:
        return parts
    first = parts[0]
    text = f"{first.bonus} + {bonus}" if first.bonus else str(bonus)
    return [first.model_copy(update={"bonus": text}), *parts[1:]]


def _implicit_mod_damage_parts(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> list[DamagePartBlock]:
    """The damage parts with a stat block's implicit ability modifier.

    Foundry adds the ability modifier to a weapon's base damage as it rolls it
    (``AttackActivityData._processDamagePart``: "Ensure `@mod` is present in
    damage unless it is positive and an off-hand attack or damage is a flat
    value"), and the dataset folds a stat-block attack's base damage into
    ``parts[0]`` without that ``@mod``. Under a stat-block carrier (C21: a
    transformed creature's form, a summon) the modifier comes back — for an
    ``include_base`` attack with no weapon, a first part that rolls dice, and
    no part already carrying ``@mod`` — so the Wolf's Bite is 1d6 + 2. Every
    other attack rolls its parts as shipped.
    """
    parts = list(activity.damage.parts)
    first = parts[0] if parts else None
    if (
        ctx.stat_block_magnitudes is None
        or weapon is not None
        or not activity.damage.include_base
        or first is None
        or not (first.number and first.denomination)
        or any("@mod" in part.bonus or "@mod" in part.custom.formula for part in parts)
    ):
        return parts
    bonus = f"{first.bonus} + @mod" if first.bonus else "@mod"
    return [first.model_copy(update={"bonus": bonus}), *parts[1:]]


def _damage_source_id(
    activity: AttackActivity, weapon: Weapon | None, override: str | None
) -> str | None:
    """C15 — damage-source attribution (``DamageApplied.source_id``): an
    explicit ``override`` (the Cleave chain's ``"mastery:cleave"``) wins;
    else base weapon damage attributes to the weapon's slug; a synthesized
    legacy-fixture swing (no weapon, see
    ``combat.monster_planning.synthesize_attack_from_legacy_fields``) attributes to its
    synthesized activity id instead. A non-weapon, non-synthesized attack
    (e.g. a spell attack) yields ``None`` — cast attribution is a
    C17+ seam.
    """
    if override is not None:
        return override
    if weapon is not None:
        return weapon.slug
    if activity.id.startswith("synth:"):
        return activity.id
    return None


_SINGLE_DIE_RE = re.compile(r"^(\d*)d(\d+)$")


def _average_damage(dice: str) -> float | None:
    """Mean of a flat number or one ``NdM`` term; ``None`` for anything else."""
    if dice.isdigit():
        return float(dice)
    match = _SINGLE_DIE_RE.match(dice)
    if match is None:
        return None
    return int(match.group(1) or 1) * (int(match.group(2)) + 1) / 2


def expected_weapon_damage(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon, target: Combatant
) -> float:
    """What one attack with ``weapon`` deals on average to ``target``: the chance to hit
    its AC times the weapon's own dice, ability modifier and magic bonus, each type of
    damage as its Resistance, Vulnerability or Immunity leaves it. What only some hits
    add (a Giant Slayer's dice against a Giant) is not in it."""
    ability = attack_governing_ability(activity, ctx, weapon)
    to_hit = to_hit_bonus(activity, ctx, weapon, ability) + ctx.weapon_enchantment_to_hit
    hits = min(max(21 + to_hit - target.ac, 1), 19) / 20
    if _weapon_heavy_disadvantage(weapon, ctx.caster):
        hits *= hits
    parts = weapon.damage_parts
    if _martial_arts_applies(ctx, weapon):
        parts = _martial_arts_parts(parts, ctx.scale_values.get("monk.die"))
    # The bonuses are damage of the weapon's own type, the first.
    bonus = weapon.magical_bonus + (ctx.ability_mod(ability) if ability is not None else 0)
    damage = 0.0
    for part in parts:
        dealt = max((_average_damage(part.dice) or 0) + bonus, 0)
        damage += dealt * damage_share(target, ctx, part.damage_type, magical=weapon.magical)
        bonus = 0
    return hits * damage


def _martial_arts_parts(parts: list[DamagePart], die: int | str | None) -> list[DamagePart]:
    """SRD 5.2 Martial Arts Die: "You can roll 1d6 in place of the normal damage
    of your Unarmed Strike or Monk weapons" — taken only when it beats the
    weapon's own damage on average (the Unarmed Strike's flat 1 always loses)."""
    if not parts or not isinstance(die, str):
        return parts
    martial_die = f"1{die}" if die.startswith("d") else die
    martial, own = _average_damage(martial_die), _average_damage(parts[0].dice)
    if martial is None or own is None or martial <= own:
        return parts
    return [parts[0].model_copy(update={"dice": martial_die}), *parts[1:]]


def _savage_attacker_applies(
    ctx: ActivityResolutionContext, out: ActOutput, weapon: Weapon
) -> bool:
    """SRD 5.2 Savage Attacker: "Once per turn when you hit a target with a
    weapon, you can roll the weapon's damage dice twice and use either roll
    against the target." The attacker has the feat and has not used it this
    turn (``out.carried.savage_attacker_spent``), and the hit is a weapon's — an
    Unarmed Strike is not a weapon."""
    return (
        _SAVAGE_ATTACKER in ctx.caster.feats
        and weapon.slug != _UNARMED_STRIKE
        and not out.carried.savage_attacker_spent.get(ctx.caster.entity_id, False)
    )


def _roll_weapon_dice(
    parts: list[DamagePart],
    ctx: ActivityResolutionContext,
    *,
    is_crit: bool,
    die_floor: int | None,
) -> list[RolledDice]:
    """One roll of each base damage part's dice, in part order."""
    return [rolled_damage_part(part, ctx.rng, crit=is_crit, die_floor=die_floor) for part in parts]


def roll_base_weapon_damage(
    weapon: Weapon,
    ctx: ActivityResolutionContext,
    out: ActOutput,
    by_type: dict[str, RolledDice],
    governing_ability: str | None,
    *,
    is_crit: bool,
    die_floor: int | None = None,
) -> str | None:
    """Roll the weapon's base ``damage_parts`` into ``by_type``; return first type.

    Each part's bare ``.dice`` is rolled (crit-doubled). The governing ability mod
    and the weapon's ``magical_bonus`` are added once, to the FIRST part — Foundry
    folds ``@mod`` into the first weapon damage term, and a +N weapon adds N to
    damage (SRD §Magic Weapons). The weapon dice carry no mod, so adding here does
    not double-count.

    SRD 5.2 Versatile property — "The weapon deals that damage when used with
    two hands to make a melee attack." When ``ctx.use_versatile_damage`` is set
    (the orchestrator has already confirmed a two-handed grip + VERSATILE +
    melee swing) AND the weapon carries ``versatile_damage``, that single part
    is rolled INSTEAD OF ``damage_parts`` — crit doubling and the ability-mod
    fold apply identically to either die.

    ``die_floor`` (from ``_great_weapon_fighting_floor``) raises every rolled
    face on these dice to at least that value; ``None`` for every swing without
    the feat, keeping today's rolls byte-identical.

    SRD 5.2 Martial Arts — when it applies to this swing (``_martial_arts_
    applies``), the FIRST part's dice are swapped for the caster's Martial
    Arts die via ``_martial_arts_parts`` (only when that die rolls higher on
    average; the Unarmed Strike's flat 1 always loses to it).

    SRD 5.2 Savage Attacker (``_savage_attacker_applies``) rolls these dice a
    second time, the same way, and keeps the higher total — the engine takes
    the better roll for the attacker, as it does for every option it applies
    automatically — then marks the feat used for this turn. The modifier and
    the magic bonus are added once, to the roll it keeps (the first on a tie).
    Skipped when the weapon's own damage part(s) roll no dice (e.g. the
    Blowgun's flat ``"1"``) — spending the once-per-turn second roll there
    would deny it to a later weapon hit this turn that actually rolls dice.
    """
    first_type: str | None = None
    flat_addition = weapon.magical_bonus
    if governing_ability is not None:
        mod = ctx.ability_mod(governing_ability)
        # SRD 5.2 Light property: "you don't add your ability modifier to the
        # extra attack's damage unless that modifier is negative."
        if ctx.suppress_positive_ability_damage_mod and mod > 0:
            mod = 0
        flat_addition += mod

    parts = weapon.damage_parts
    if ctx.use_versatile_damage and weapon.versatile_damage is not None:
        parts = [weapon.versatile_damage]

    if _martial_arts_applies(ctx, weapon):
        parts = _martial_arts_parts(parts, ctx.scale_values.get("monk.die"))

    if ctx.weapon_damage_type is not None:
        # The first part is the weapon's normal damage; what follows is extra.
        parts = [parts[0].model_copy(update={"damage_type": ctx.weapon_damage_type}), *parts[1:]]

    rolls = _roll_weapon_dice(parts, ctx, is_crit=is_crit, die_floor=die_floor)
    if _savage_attacker_applies(ctx, out, weapon) and any("d" in part.dice for part in parts):
        out.carried.savage_attacker_spent[ctx.caster.entity_id] = True
        again = _roll_weapon_dice(parts, ctx, is_crit=is_crit, die_floor=die_floor)
        # Both rolls are reported, in draw order; the one not kept adds nothing.
        if sum(roll.total for roll in again) > sum(roll.total for roll in rolls):
            rolls = [
                first.unused("dropped") + second for first, second in zip(rolls, again, strict=True)
            ]
        else:
            rolls = [
                first + second.unused("dropped") for first, second in zip(rolls, again, strict=True)
            ]
    for index, (part, rolled) in enumerate(zip(parts, rolls, strict=True)):
        if index == 0:
            rolled += RolledDice(flat_bonus=flat_addition)
            first_type = part.damage_type
        by_type[part.damage_type] += rolled
    return first_type


__all__ = ["is_monk_weapon"]
