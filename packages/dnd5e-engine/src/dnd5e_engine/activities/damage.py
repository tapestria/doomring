"""``damage`` kind handler for the Activity resolver.

A Foundry ``DamageActivity`` (``damage-data.mjs``) applies its damage parts
DIRECTLY to each target — no attack roll, no save. Examples in the canonical
SRD 5.2 corpus: a single Magic Missile dart (``1d4+1`` force), or Divine Smite's
radiant burst (``2d8``/``3d8`` radiant) nested under a melee hit.

Crit rule (``DamageActivityDamageBlock.critical`` is a
``SaveDamageCriticalBlock`` — ``{allow, bonus}``): this activity crits ONLY
when ``critical.allow`` is True AND ``ctx.variables["in_crit"]`` is truthy (the
caller sets ``in_crit`` when the activity is nested under a crit attack). On crit
the dice double (``rolled_damage_part(crit=True)``) and the parsed ``critical.bonus``
is added ONCE — assigned to the first part's resolved damage type, mirroring
Foundry, where the activity-level crit bonus is extra damage of the activity's
own damage and a damage-kind activity's parts are single-type in the SRD corpus.

Per-part damage TYPE: Foundry stores ``types`` as a list, but a single part
applies as ONE type. Multi-type lists (Chromatic Orb's
``[acid, cold, fire, ...]``) model a player CHOICE of one element, not
simultaneous application. That choice is a player-intent INPUT, read from
``ctx.damage_type_choices`` keyed by activity id; absent a choice the first
listed type is used and the default is logged at INFO (explicit, not a silent
coercion). A typeless part (empty ``types`` — a DATA defect in a handful of
SRD spells; e.g. Call Lightning's 4d10 part) is logged loudly
(``damage_part_untyped``) and skipped: ``apply_damage`` keys strictly by SRD
type and has no untyped bucket, and the resolver cannot invent the SRD-correct
type. Tracked as a ``dnd5e-srd-data`` data bug in ``BACKLOG.md``.

@-token resolution runs
through ``formula.resolve_damage_block`` (governing ability = the caster's
spellcasting ability for a spell damage part), and target-side
vuln/resist/immune + the ``DamageApplied`` emission run through ``apply.py``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Final

from dnd5e_engine.activities.apply import apply_damage
from dnd5e_engine.activities.dice import RolledDice, rolled_damage_part
from dnd5e_engine.activities.effects import apply_activity_effects
from dnd5e_engine.activities.formula import (
    feature_damage,
    part_damage_type,
    resolve_damage_block,
    rolled_formula,
)
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.events import Death
from dnd5e_engine.spellcasting import count_scales_with_cast_level

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamageActivity

    from .context import ActivityResolutionContext


#: SRD 5.2 Power Word Kill: "If the target has 100 Hit Points or fewer, it dies.
#: Otherwise, it takes 12d12 Psychic damage."
_DIES_AT: Final = {"power-word-kill": 100}


def _without_those_who_die(ctx: ActivityResolutionContext) -> ActivityResolutionContext:
    """``ctx`` with the targets that are left once those the spell kills at once are dead."""
    spell = ctx.effect_source.id if ctx.effect_source is not None else ""
    if spell not in _DIES_AT:
        return ctx
    dying = [t for t in ctx.targets if t.hp_current <= _DIES_AT[spell]]
    for target in dying:
        ctx.event_emitter(Death(target_id=target.entity_id, reason="instant_kill"))
    return ctx.on_targets([t for t in ctx.targets if t not in dying])


def resolve_damage(
    activity: DamageActivity, ctx: ActivityResolutionContext, out: ActOutput | None = None
) -> None:
    """Roll ``activity.damage.parts`` ONCE and apply the shared roll to each target.

    SRD area auto-damage rolls its damage ONCE and shares that result across every
    affected target. The parts (and the crit bonus) are therefore rolled BEFORE the
    per-target loop, accumulated into a per-damage-type subtotal, and that single
    ``by_type`` map is handed to ``apply.apply_damage`` for each target (one
    ``DamageApplied`` per type, after THAT target's own vuln/resist/immune). A
    damage-kind activity has no save scaling, so every target takes the same shared
    roll. Crit doubles the dice and adds the parsed ``critical.bonus`` once when
    ``critical.allow`` and ``ctx.variables["in_crit"]`` are both truthy. After a
    target's damage is applied, its effect riders fire (``EffectApplied`` then
    ``ConditionApplied``); a damage activity has no save, so riders apply
    unconditionally per target (``save_succeeded=None``).
    """
    if out is None:
        out = ActOutput()
    ctx = _without_those_who_die(ctx)
    if not ctx.targets:
        return
    critical = activity.damage.critical
    is_crit = bool(critical.allow) and bool(ctx.variables.get("in_crit"))

    # SRD 5.2 Magic Missile: "The spell creates one more dart for
    # each spell slot level above 1", NOT more damage per dart. When the
    # activity's own ``target.affects.count`` GENUINELY encodes the upcast
    # (``count_scales_with_cast_level`` — references ``@item.level``, e.g.
    # Magic Missile's "2 + @item.level"; see ``spellcasting.resolve_target_count``),
    # the per-part ``scaling`` block would otherwise ALSO grow the dice count for
    # the same slot level, double-counting the upcast (extra darts AND bigger
    # darts). The count mechanic wins: the shared roll is computed at the
    # activity's BASE level (``slot_level=None``) so every dart is the same fixed
    # 1d4+1, no matter how many extra darts the count added. A FIXED count marker
    # like ``"1"`` (Hex, Hunter's Mark, Wall of Fire, ...) does NOT trip this —
    # those spells' damage scaling (if any) is untouched.
    affects = activity.target.affects
    count_scales_via_targets = affects.type == "creature" and count_scales_with_cast_level(
        affects.count
    )
    dice_slot_level = None if count_scales_via_targets else ctx.slot_level

    by_type: dict[str, RolledDice] = defaultdict(RolledDice)
    first_type: str | None = None
    for part in activity.damage.parts:
        damage_type = part_damage_type(part, activity.id, ctx)
        if damage_type is None:
            continue
        if first_type is None:
            first_type = damage_type
        resolved = resolve_damage_block(part, ctx, ability=ctx.spellcasting_ability)
        by_type[damage_type] += rolled_damage_part(
            resolved,
            ctx.rng,
            crit=is_crit,
            character_level=ctx.caster_level,
            slot_level=dice_slot_level,
            base_level=ctx.base_spell_level,
            die_floor=ctx.attack_die_floor,
        )

    if is_crit and critical.bonus and first_type is not None:
        by_type[first_type] += rolled_formula(critical.bonus, ctx, ability=ctx.spellcasting_ability)

    raised = dict(by_type)
    for kind, more in feature_damage(ctx, out, first_type, tuple(by_type)):
        raised[kind] += more

    cast_level = ctx.slot_level or ctx.base_spell_level or 0
    for index, target in enumerate(ctx.targets):
        # Each dart of Magic Missile has its own damage roll, and a feature raises one.
        rolls = by_type if index and count_scales_via_targets else raised
        shared = {damage_type: rolled.total for damage_type, rolled in rolls.items()}
        # cast attribution is a C17+ seam — source_id left None here.
        apply_damage(
            target, shared, ctx, out=out, magical=ctx.base_spell_level is not None, rolls=rolls
        )
        apply_activity_effects(activity, ctx, target, save_succeeded=None, cast_level=cast_level)
