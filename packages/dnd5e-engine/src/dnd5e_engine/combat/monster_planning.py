"""What a monster does with its turn: the acts its stat block allows, what each is worth, and
whom it goes for."""

from __future__ import annotations

import functools
import logging
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal

from dnd5e_srd_data.schema.common import (
    ActivationBlock,
    AttackActivity,
    AttackDamageBlock,
    CastActivity,
    DamageActivity,
    DamagePartBlock,
    RangeBlock,
    SaveActivity,
)
from dnd5e_srd_data.schema.item import Weapon
from dnd5e_srd_data.schema.monster import ActionSave, Monster, MonsterAction, MonsterActionKind
from dnd5e_srd_data.schema.spell import Spell, SpellRangeUnits

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.effects import WARDED_CONDITIONS, is_condition_immune
from dnd5e_engine.activities.formula import MissingSpellcastingAbilityError
from dnd5e_engine.activities.monster_actions import (
    MULTIATTACK_SLUG,
    Multiattack,
    Option,
    Step,
    is_offensive,
    is_spellcasting,
    read_multiattack,
    resolved_activities,
)
from dnd5e_engine.activities.monster_choice import (
    CONDITION_TURNS,
    OTHER_EFFECT_TURNS,
    SAVE_FAILS,
    Act,
    Use,
    best_act,
    chance,
    condition_turns,
    turn_damage,
)
from dnd5e_engine.activities.preflight import average_damage, unresolvable_formula
from dnd5e_engine.areas import (
    AreaAim,
    AreaTemplate,
    area_activity,
    area_cells,
    area_template,
    best_aim,
    creature_count,
    is_choice,
    is_harmful,
    select_affected,
)
from dnd5e_engine.combat.effect_projection import (
    _build_hydration_payload,
    _is_warded,
    _settled_saves,
)
from dnd5e_engine.combat.event_folding import (
    _NO_SPELL,
    _SIZES,
    _SPARED_FROM_FLAG,
    _emit,
    _monster_context_kwargs,
)
from dnd5e_engine.combat.intents import IntentRejectedError
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import (
    _condition_names,
    _current_stat_block_slug,
    _fell,
    _find_combatant,
    _origin_entity,
    _own_attack_magnitudes_of,
    _size_of,
)
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _cell_feared,
    _combatant_can_see,
    _condition_source_entities,
    _condition_source_entity,
    _hostile_adjacent_to_attacker,
    _id_reaches,
    _in_range_with_los,
    _is_enemy,
    _monster_attack_range_ft,
    _movement_by_cell,
    _occupied_cells,
    _range_ft,
    _spaces_in_the_way,
    _spares_turned,
)
from dnd5e_engine.events import ActionOutcomeText, CastFailed, CombatEvent
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import Condition, is_condition_active
from dnd5e_engine.spell_clauses import can_affect, creature_type_of
from dnd5e_engine.spellcasting import attack_count, cast_activities, lasting_emanation
from dnd5e_engine.types.combat import BehaviorProfile, Combatant
from dnd5e_engine.types.effects import EffectSource

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


#: SRD 5.2 Adult Red Dragon, Fiery Rays: "The dragon can't take this action again
#: until the start of its next turn." Some records look up the time ("until the start
#: of the …"); no action says another one.
_ONCE_A_ROUND: Final = "can't take this action again"
#: SRD 5.2 Kraken, Toxic Ink: "originating from the kraken while it is underwater". The
#: grid has no water, so nothing is.
_UNDERWATER: Final = "while it is underwater"


def _monster_is_fleeing(monster: Combatant) -> bool:
    """Replicate the legacy behavior-based flee / low-HP gate.

    Faithful port of ``monster_ai.select_monster_action`` (monster_ai.py:163-171):
    an AGGRESSIVE monster passes below 10% HP, a RANGED one below 25%; DEFENSIVE
    monsters never flee. Asked before an act is chosen.
    """
    try:
        profile = BehaviorProfile(monster.behavior_profile)
    except ValueError:
        profile = BehaviorProfile.AGGRESSIVE
    hp_ratio = monster.hp_current / monster.hp_max if monster.hp_max > 0 else 0.0
    flee_threshold = 0.25 if profile == BehaviorProfile.RANGED else 0.10
    return profile != BehaviorProfile.DEFENSIVE and hp_ratio < flee_threshold


def _has_a_way(
    live: _LiveCombat,
    mover_id: str,
    target_id: str,
    range_ft: int | None,
    *,
    past_enemies: bool = False,
) -> bool:
    """Whether ``mover_id`` can walk to a cell from which ``range_ft`` reaches
    ``target_id``, however many turns it takes. An enemy who stands in the only way
    closes it, unless the question is asked ``past_enemies``; an ally there may move
    on. The walk is looked for from ``mover_id`` outward and ends at the first such
    cell, so a yes costs little. No step brings it nearer to what it fears."""
    grid = live.topology
    start, target_zone = live.actor_zone.get(mover_id), live.actor_zone.get(target_id)
    if range_ft is None or start is None or target_zone is None:
        return True
    closed = set() if past_enemies else _spaces_in_the_way(live, mover_id)[0]
    mover = _find_combatant(live, mover_id)
    feared = _cell_feared(live, mover) if mover is not None else None
    return any(
        _in_range_with_los(grid, cell, target_zone, range_ft)
        for cell in grid.cells_from(start, avoid=closed, never_nearer_to=feared)
    )


_LEGACY_DICE_RE = re.compile(r"(\d+)d(\d+)([+-]\d+)?$")


def _synthesize_attack_from_legacy_fields(current: Combatant) -> AttackActivity | None:
    """Legacy-fixture fallback (SRD §Attack Rolls / §Damage Rolls): one typed
    ``AttackActivity`` built from the spec-supplied ``attack_bonus`` /
    ``damage_dice`` / ``damage_type`` for a monster with no
    ``monster_template_slug``. ``specs.py`` has always documented this
    fallback on the field; without it, template-less foes would silently
    no-op every turn. The synthesized
    activity flows through the normal gambit (movement, range gate,
    condition rows, concentration checks): to-hit magnitude comes from
    ``build_activity_context``'s Monster branch (``attack_bonus``), damage
    from the parsed dice parts. ``None`` when ``damage_dice`` doesn't parse
    — the turn stays the pre-existing no-op pass.
    """
    # The whitespace strip is deliberate: host-supplied damage_dice strings
    # are tolerated in loosely-spaced forms too (e.g. "2 d 6", "2d6 +3"),
    # not just the canonical "2d6+3".
    m = _LEGACY_DICE_RE.match((current.damage_dice or "").replace(" ", ""))
    if m is None:
        return None
    return AttackActivity(
        id="synth:legacy-swing",
        activation=ActivationBlock(type="action", value=1),
        damage=AttackDamageBlock(
            include_base=False,
            parts=[
                DamagePartBlock(
                    number=int(m.group(1)),
                    denomination=int(m.group(2)),
                    bonus=m.group(3) or "",
                    types=[current.damage_type or "bludgeoning"],
                )
            ],
        ),
    )


# ── Monster areas of effect ─────────────────────────────────────────────────

#: One activity a monster's turn resolves, with the stat-block action it comes
#: from (``None`` for a legacy fixture's synthesized attack).
_MonsterPart = tuple[MonsterAction | None, Any]

# SRD 5.2 stat blocks name "which creatures make the save" ("each creature in a
# 60-foot Cone", "each enemy in a 20-foot-radius Sphere"), and a monster places
# its own area: the built-in AI aims it where it affects the most enemies minus
# allies (``areas.best_aim``), never on itself, and only when it affects an
# enemy — else that action or spell is not an option this turn, and the monster
# takes its next one. The same holds for a stat-block action, a monster's spell
# and a legendary action.


def _monster_area(
    activities: Sequence[Any], spell: Spell | None = None
) -> tuple[Any, AreaTemplate] | None:
    """The area a monster's activities place, as its area activity and grid
    template; ``None`` when they resolve against the turn's one target: no
    templated save, damage or heal; an attack among them (an attack roll
    targets one creature); a template the grid can't place (a ``wall``, a
    formula size); or "one creature" (a count of one keeps that one target).
    ``spell`` is the one whose activities they are."""
    if any(a.kind == "attack" for a in activities):
        return None
    activity = area_activity(activities)
    if activity is None:
        return None
    reach = _range_ft(activity.range if spell is None else spell.range)
    template = area_template(activity, at_a_point=reach is not None)
    if template is None or creature_count(activity) == 1:
        return None
    return activity, template


def _spell_reach_ft(spell: Spell, caster: Combatant, *, touch_ft: int = 5) -> int | None:
    """How far from ``caster`` a creature may be for ``spell`` to be on it, in feet;
    ``None`` for one that sets no distance. A spell with a Range of Self that harms
    others says in its text how near they are: "a 15-foot Emanation" (Spirit
    Guardians), "one creature within reach" (Vampiric Touch). Its area, if it has one,
    has its own size."""
    if spell.slug == "spare-the-dying":
        # "The range doubles when you reach levels 5 (30 feet), 11 (60 feet), and 17
        # (120 feet)": the data gives the first of them.
        return 15 << sum(caster.character_level >= level for level in (5, 11, 17))
    if spell.range.units == SpellRangeUnits.TOUCH:
        return touch_ft
    if spell.range.units != SpellRangeUnits.SELF:
        return _range_ft(spell.range)
    reaches = [
        _range_ft(activity.range) or (touch_ft if activity.kind == "attack" else 0)
        for activity in cast_activities(spell)
        if activity.kind in ("attack", "damage", "save") and not activity.target.template.type
    ]
    return max(reaches, default=0) or None


def _monster_aim(
    live: _LiveCombat,
    monster: Combatant,
    activity: Any,
    template: AreaTemplate,
    range_ft: int | None,
) -> AreaAim | None:
    """Where ``monster`` places ``activity``'s area, and whom it then affects.

    ``areas.best_aim`` scores each candidate placement against ``monster``'s
    own targets (``_select_monster_targets``: living, above 0 Hit Points, a
    charmer excepted) — a Sphere or Cylinder centres on one it can see
    within ``range_ft`` — and picks the aim with the most of those targets
    minus allies, never the monster itself, requiring at least one of them
    among the affected. An area that harms is never placed where it affects a
    character on the monster's own side, down or not, or an Undead that side has
    turned (``_spares_turned``): that is an ally's judgment, not a rule. That
    scored selection is valid only for the population it was scored against: once
    an origin and direction are chosen this way, whom the area actually affects
    is recomputed at that placement against every living creature it catches there, 0 Hit Points
    included (SRD 5.2: a creature at 0 Hit Points in an area still makes its
    save or takes its damage). There an enemy is any creature on the other
    side; a charmer is spared only where the monster chooses whom the area
    affects (a choice or counted area)."""
    actor_cell = live.actor_zone[monster.entity_id]
    enemies = _select_monster_targets(live, monster)
    target_cells = [
        cell
        for enemy in enemies
        if range_ft is not None
        and (cell := live.actor_zone.get(enemy.entity_id)) is not None
        and live.topology.within_range(actor_cell, cell, range_ft)
        and _combatant_can_see(live, monster, enemy)
    ]
    creatures = [
        (c.entity_id, cell)
        for c in live.initiative
        if c.is_alive and (cell := live.actor_zone.get(c.entity_id)) is not None
    ]
    enemy_ids = {c.entity_id for c in enemies}
    allies = _allied_ids(live, monster.entity_id)
    spared = {
        c.entity_id
        for c in live.initiative
        if (c.entity_type == "Character" and c.entity_id in allies)
        or _spares_turned(live, monster.entity_id, c.entity_id)
    }
    aim = best_aim(
        live.topology,
        activity,
        template,
        actor_id=monster.entity_id,
        actor_cell=actor_cell,
        target_cells=target_cells,
        creatures=creatures,
        is_enemy=enemy_ids.__contains__,
        is_ally=allies.__contains__,
        never=spared if is_harmful([activity]) else (),
    )
    if aim is None:
        return None
    charmer_id = (
        _condition_source_entity(live, monster, "charmed")
        if is_choice(activity) or creature_count(activity) is not None
        else None
    )

    def affected_is_enemy(other_id: str) -> bool:
        return _is_enemy(live, monster.entity_id, other_id) and other_id != charmer_id

    standing = [cell for _, cell in creatures]
    cells = area_cells(live.topology, template, aim.origin, aim.direction, among=standing)
    selection = select_affected(
        [entity_id for entity_id, cell in creatures if cell in cells],
        affects_type=activity.target.affects.type,
        choice=is_choice(activity),
        count=creature_count(activity),
        harmful=is_harmful([activity]),
        excluded_ids=None,
        is_enemy=affected_is_enemy,
        is_ally=allies.__contains__,
    )
    return AreaAim(aim.origin, aim.direction, selection)


def _action_area_aim(
    live: _LiveCombat, monster: Combatant, area: tuple[Any, AreaTemplate]
) -> AreaAim | None:
    """``_monster_aim`` for a stat-block or legendary action's area, within
    its area activity's own range."""
    activity, template = area
    return _monster_aim(live, monster, activity, template, _range_ft(activity.range))


def _still_aimed(
    live: _LiveCombat, actor: Combatant, target: Combatant, parts: list[_MonsterPart]
) -> tuple[Combatant, list[_MonsterPart]] | None:
    """Whom ``actor`` goes on to with ``parts``, and which of them it can use there:
    ``target`` as it is now, and once that is down or dead another enemy within
    their range. The SRD leaves a monster's choice of target to the GM; here it
    never picks one who is down (``_select_monster_targets``), in the middle of a
    Multiattack either. Nobody, once ``actor`` itself is down."""
    if not parts or _fell(live, actor):
        return None
    now = _find_combatant(live, target.entity_id)
    if now is not None and now.hp_current > 0:
        return now, parts

    def reaching(other: Combatant) -> list[_MonsterPart]:
        return [
            part
            for part in parts
            if (feet := _part_range_ft(actor, part)) is None or _reaches(live, actor, other, feet)
        ]

    others = [(c, use) for c in _select_monster_targets(live, actor) if (use := reaching(c))]
    return min(others, key=lambda each: each[0].hp_current, default=None)


def _part_range_ft(actor: Combatant, part: _MonsterPart) -> int | None:
    action, activity = part
    if isinstance(activity, CastActivity):
        spell = _build_cast_spell_book([activity])[activity.spell.uuid]
        return _spell_reach_ft(spell, actor, touch_ft=actor.melee_reach_ft)
    if action is None:
        return _monster_attack_range_ft([activity], actor.melee_reach_ft)
    return _monster_use_range_ft(action, [activity], actor.melee_reach_ft)


# ── Monster action selection, casts and legendary actions ───────────────────


def _cast_key(action: MonsterAction, activity: CastActivity) -> str:
    """How one spell of a stat-block action is told apart: the key of its
    per-day use, and of its refusal this turn."""
    return f"{action.slug}:{activity.id}"


def _uses_left(live: _LiveCombat, current: Combatant, slug: str, key: str) -> int | None:
    """How often ``current`` can still use ``key`` of its action ``slug`` today;
    ``None`` for what isn't counted."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(slug)
    return entry.uses_remaining.get(key) if entry is not None else None


def _monster_action_spent(live: _LiveCombat, current: Combatant, action: MonsterAction) -> bool:
    """SRD 5.2 "Recharge X-Y", used and not yet rolled back in; "N/Day", all used;
    a Legendary Action it "can't take again until the start of its next turn"."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    if entry is not None and entry.recharge_spent:
        return True
    return _uses_left(live, current, action.slug, action.slug) == 0


def _mark_monster_action_used(live: _LiveCombat, current: Combatant, action: MonsterAction) -> None:
    """Spend what ``action`` itself is limited by (``_monster_action_spent``). A
    spell's own uses are spent as it is cast (``_resolve_monster_cast``)."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    if entry is None:
        return
    if action.recharge or _ONCE_A_ROUND in action.description:
        entry.recharge_spent = True
    if action.slug in entry.uses_remaining:
        entry.uses_remaining[action.slug] = max(0, entry.uses_remaining[action.slug] - 1)


def _select_monster_targets(
    live: _LiveCombat, current: Combatant, *, turned_too: bool = False
) -> list[Combatant]:
    """Target pool for ``current``'s attack/legendary action: every living
    enemy of ``current`` — the party's members and the summons they own
    (C21: "The creature is an ally to you and your allies") — minus a
    knocked-out creature and a
    charmer (SRD 5.2 Charmed — "You can't attack the charmer"), and, unless
    ``turned_too``, an Undead its own side turned (``_spares_turned``). Extracted
    from the main-turn targeting block so a legendary action can share it
    byte-for-byte.
    """
    enemies = [
        c
        for c in live.initiative
        if _is_enemy(live, current.entity_id, c.entity_id)
        and c.is_alive
        and c.hp_current > 0
        # SRD 5.2 Knocking Out a Creature: out of the fight until it wakes.
        and c.entity_id not in live.knocked_out_ids
        and (turned_too or not _spares_turned(live, current.entity_id, c.entity_id))
    ]
    charmer_id = _condition_source_entity(live, current, "charmed")
    if charmer_id is not None:
        enemies = [c for c in enemies if c.entity_id != charmer_id]
    return enemies


def _lowest_hp_target(enemies: list[Combatant]) -> Combatant | None:
    """SRD 5.2 monster gambit targeting — lowest current HP among ``enemies``,
    or ``None`` when the list is empty."""
    return min(enemies, key=lambda c: c.hp_current) if enemies else None


def _validated_monster_target(
    live: _LiveCombat, actor: Combatant, target_id: str | None
) -> Combatant | None:
    """The creature a host named for ``actor``'s attack or cast, or ``None``
    when it named none. Legal means in ``actor``'s own target pool
    (``_select_monster_targets``), a turned Undead included; a summon's turn
    never takes one (SRD 5.2 Summon Dragon: uncommanded, "it takes the Dodge
    action"). Callers run
    this before anything is rolled or emitted, so a refusal spends nothing.
    """
    if target_id is None:
        return None
    if actor.entity_id not in live.summons:
        for c in _select_monster_targets(live, actor, turned_too=True):
            if c.entity_id == target_id:
                return c
    raise IntentRejectedError(
        "target_invalid", f"target_id={target_id!r} is not a legal target for {actor.entity_id!r}"
    )


def _scratch_context_args() -> dict[str, Any]:
    """The stream and emitter of a context built only to ask whether an act can
    be evaluated: neither the combat's dice nor its events."""
    return {
        "rng": random.Random(0),  # nosec B311 - never the combat's stream
        "event_emitter": lambda _event: None,
    }


def _formula_error(
    build: Callable[[], ActivityResolutionContext],
    activities: Sequence[Any],
    weapon: Weapon | None = None,
) -> ValueError | None:
    """The error an act would raise: from projecting its context (``build``, a
    malformed bonus an effect carries) or from its own formulas."""
    try:
        ctx = build()
    except ValueError as exc:
        return exc
    return unresolvable_formula(activities, ctx, weapon=weapon)


def _refuse_act(
    live: _LiveCombat,
    actor: Combatant,
    action_slug: str,
    error: ValueError,
    spell: Spell | None = None,
) -> None:
    """Report that ``actor``'s own act can't be evaluated, before anything is
    spent on it, once a fight. The reasons are those of a submitted intent
    (``_unresolvable_formula_failure``)."""
    spell_id = spell.slug if spell is not None else ""
    if any(
        isinstance(event, CastFailed)
        and (event.actor_id, event.action_slug, event.spell_id)
        == (actor.entity_id, action_slug, spell_id)
        for event in live.event_log
    ):
        return
    _LOGGER.warning(
        "activity_formula_unresolvable actor=%s action=%s spell=%s error=%s",
        actor.entity_id,
        action_slug,
        spell.slug if spell is not None else None,
        error,
    )
    no_ability = spell is not None and isinstance(error, MissingSpellcastingAbilityError)
    _emit(
        live,
        CastFailed(
            actor_id=actor.entity_id,
            spell_id=spell_id,
            reason="no_spellcasting" if no_ability else "unsupported_activity",
            action_slug=action_slug,
        ),
    )


def _monster_act_refused(
    live: _LiveCombat,
    actor: Combatant,
    target: Combatant,
    action_slug: str,
    activities: Sequence[Any],
    *,
    is_opportunity_attack: bool = False,
) -> bool:
    """Whether the engine can't evaluate ``actor``'s stat-block act, reported if
    so (``_refuse_act``). An act that places an area is asked against every
    creature in the combat: whom it catches isn't settled yet."""
    area = _monster_area(activities)
    targets = [target] if area is None else [c for c in live.initiative if c.is_alive]
    error = _formula_error(
        lambda: _monster_attack_context(
            live,
            actor,
            targets,
            _build_hydration_payload(live),
            is_opportunity_attack=is_opportunity_attack,
            **_scratch_context_args(),
        ),
        activities,
    )
    if error is not None:
        _refuse_act(live, actor, action_slug, error)
    return error is not None


@dataclass(frozen=True)
class _MonsterPlan:
    """What a monster does with its turn's action (``_plan_monster_act``)."""

    parts: list[_MonsterPart]
    #: How near it must be to its target, or ``None`` when that doesn't matter.
    reach_ft: int | None
    #: How near it would rather be, for an act worth more than this one.
    rather_ft: int | None = None
    #: Whether it does the target any harm (``Act.gains``).
    gains: bool = True
    #: Whether attacks of its Multiattack don't reach the target (``Act.leaves_out``).
    leaves_out: bool = False


#: When a monster would act on a target: from where it stands; this turn, after a walk
#: without a Dash if it needs one; on a later turn, once it has walked there; or once
#: the enemies who bar every way are gone.
_When = Literal["here", "this_turn", "later", "past_enemies"]


_Cast = tuple[CastActivity, Spell] | tuple[None, None]


@dataclass(frozen=True)
class _FromHere:
    """What is the same whichever enemy a creature means, found once as it weighs them
    from where it stands."""

    #: Where it would place each of its areas, by what places it.
    aims: dict[str, AreaAim | None] = field(default_factory=dict)
    #: What it can cast through each of its actions (``_castable``).
    casts: dict[str, list[_Cast]] = field(default_factory=dict)
    #: Everybody's modifiers (``_build_hydration_payload``). To weigh an act changes none.
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _Options:
    """What a creature could do to one target with its action, near or far."""

    uses: Sequence[Use] = ()
    multiattack: Multiattack | None = None
    #: What an act is measured in (``monster_choice.turn_damage``).
    unit: float = 1.0
    #: The attack of a creature without a stat block.
    swing: AttackActivity | None = None


def _options_against(
    live: _LiveCombat, current: Combatant, target: Combatant, from_here: _FromHere
) -> _Options:
    slug = live.monster_slug_by_entity.get(current.entity_id)
    if slug is None:
        # Legacy-fixture fallback — see _synthesize_attack_from_legacy_fields.
        swing = _synthesize_attack_from_legacy_fields(current)
        if swing is None or _monster_act_refused(live, current, target, swing.id, [swing]):
            return _Options()
        return _Options(swing=swing)
    monster = get_lib_loader().get_monster(slug)
    if monster is None:
        # Slug absent from the lib — no action this turn. Loud, never
        # silent; the turn still advances through the pass shape.
        _LOGGER.warning("monster_unresolved slug=%s", slug)
        return _Options()
    uses = _measure_uses(
        live, current, target, monster.actions, MonsterActionKind.ACTION, from_here
    )
    multiattack = _multiattack_of(monster)
    return _Options(uses, multiattack, turn_damage(uses, multiattack))


def _plan_monster_act(
    live: _LiveCombat, current: Combatant, target: Combatant, options: _Options, when: _When
) -> _MonsterPlan | None:
    """The act ``current`` takes against ``target``: the best of its ``options``
    (``monster_choice``) that it can use ``when`` asked, or ``None``.

    A creature with the ``RANGED`` profile doesn't walk when it can act from here."""

    @functools.cache
    def in_time(reach_ft: int | None) -> bool:
        if reach_ft is None or _reaches(live, current, target, reach_ft):
            return True
        if when == "here":
            return False
        if when == "this_turn":
            return _walks_into_reach(live, current, target, reach_ft)
        return _has_a_way(
            live,
            current.entity_id,
            target.entity_id,
            reach_ft,
            past_enemies=when == "past_enemies",
        )

    if options.swing is not None:
        reach_ft = _monster_attack_range_ft([options.swing], current.melee_reach_ft)
        return _MonsterPlan([(None, options.swing)], reach_ft) if in_time(reach_ft) else None
    stays = when == "this_turn" and current.behavior_profile == "RANGED"
    act = _best_option(options, _in_reach) if stays else None
    if act is None or not act.gains:
        act = _best_option(options, lambda use: in_time(use.reach_ft))
    if act is None:
        return None
    _LOGGER.debug(
        "monster_act monster=%s when=%s act=%s uses=%s",
        current.entity_id,
        when,
        [use.action.slug for use in act.uses],
        options.uses,
    )
    rather_ft = None
    if when in ("here", "this_turn") and current.behavior_profile != "RANGED":
        rather_ft = _rather_ft(live, current, target, options, act)
    return _MonsterPlan(
        _parts_of(act), act.reach_ft, rather_ft, gains=act.gains, leaves_out=act.leaves_out
    )


def _best_option(options: _Options, usable: Callable[[Use], bool]) -> Act | None:
    return best_act(options.uses, options.multiattack, options.unit, usable)


def _rather_ft(
    live: _LiveCombat, current: Combatant, target: Combatant, options: _Options, act: Act
) -> int | None:
    """How near ``current`` comes to ``target`` with the movement left over from
    ``act``: for an act worth more, once it has walked there."""

    @functools.cache
    def has_a_way(reach_ft: int | None) -> bool:
        return _has_a_way(live, current.entity_id, target.entity_id, reach_ft)

    best = _best_option(options, lambda use: True)
    if best is None or best.worth <= act.worth:
        return None
    best = _best_option(options, lambda use: has_a_way(use.reach_ft))
    return best.reach_ft if best is not None and best.worth > act.worth else None


def _choose_monster_act(
    live: _LiveCombat,
    current: Combatant,
    enemies: Sequence[Combatant],
    whens: Sequence[_When] = ("this_turn", "later", "past_enemies"),
) -> tuple[Combatant | None, _MonsterPlan | None]:
    """The target of ``current``'s turn and its act. Monster AI, DM-adjudicated:

    1. of the enemies it can harm this turn, the one with the fewest Hit Points. An
       enemy it can harm now comes before a weaker one it can't: who stands in the only
       door, holds it in a Grapple or is simply nearer is fought. So does one that all of
       its Multiattack reaches before a weaker one that only a part does (SRD 5.2 Mummy:
       "two Rotting Fist attacks and uses Dreadful Glare", which reaches 60 feet);
    2. else the one with the fewest Hit Points that it can walk to in time;
    3. else the one whom only other enemies' spaces keep it from.

    What would do nothing new to anybody (``Act.gains``) comes after all of them: a
    spider rather walks to a hero in its webs than spins another.

    ``enemies`` is the one creature a host named, or its whole pool
    (``_select_monster_targets``)."""
    foes = sorted(enemies, key=lambda c: c.hp_current)
    from_here = _FromHere()
    options: dict[str, _Options] = {}
    useless = None
    for when in whens:
        second_best = None
        for foe in foes:
            if foe.entity_id not in options:
                options[foe.entity_id] = _options_against(live, current, foe, from_here)
            plan = _plan_monster_act(live, current, foe, options[foe.entity_id], when)
            if plan is None:
                continue
            if plan.gains and not plan.leaves_out:
                return foe, plan
            if plan.gains:
                second_best = second_best or (foe, plan)
            else:
                useless = useless or (foe, plan)
        if second_best is not None:
            return second_best
    return useless or (foes[0] if foes else None, None)


def _parts_of(act: Act) -> list[_MonsterPart]:
    return [(use.action, activity) for use in act.uses for activity in use.activities]


def _walks_into_reach(
    live: _LiveCombat, current: Combatant, target: Combatant, range_ft: int
) -> bool:
    """Whether ``current`` gets within ``range_ft`` of ``target`` this turn without
    a Dash."""
    here, target_zone = (live.actor_zone.get(c.entity_id) for c in (current, target))
    if here is None or target_zone is None:
        return True
    # No step brings it nearer by more than it costs, so most enemies on a large map
    # need no look at the ways there.
    by_cell = _movement_by_cell(live, current)
    if by_cell is None and not live.topology.within_range(
        here, target_zone, range_ft + current.movement_remaining
    ):
        return False
    barred, slow = _spaces_in_the_way(live, current.entity_id)
    occupied = _occupied_cells(live, exclude=(current.entity_id,))
    feared = _cell_feared(live, current)
    return any(
        cell not in occupied and _in_range_with_los(live.topology, cell, target_zone, range_ft)
        for cell in live.topology.reachable_cells(
            here,
            current.movement_remaining,
            avoid=barred,
            slow=slow,
            away_from=() if feared is None else (feared,),
            budget_at=by_cell,
        )
    )


def _measure_uses(
    live: _LiveCombat,
    actor: Combatant,
    target: Combatant,
    actions: Sequence[MonsterAction],
    kind: MonsterActionKind,
    from_here: _FromHere,
) -> list[Use]:
    """What ``actor`` could do now with ``actions``, measured for
    ``monster_choice``: each action that attacks, forces a save or deals damage,
    and each harmful spell of a spellcasting one, that isn't spent and whose area
    affects an enemy from where it stands (``_monster_aim``).

    ``kind`` is the kind it takes one of; the others are there for a Multiattack
    that uses them. What the engine can't evaluate is left out and reported once a
    fight (``_refuse_act``)."""
    if not from_here.payload:
        from_here.payload.update(_build_hydration_payload(live))
    payload = from_here.payload
    in_close_combat = _hostile_adjacent_to_attacker(live, actor)

    swings: dict[tuple[str, ...], ActivityResolutionContext] = {}

    def context(
        caught: list[Combatant], cast: CastActivity | None, spell: Spell | None
    ) -> ActivityResolutionContext:
        if cast is not None and spell is not None:
            return _monster_cast_context(
                live, actor, caught, cast, spell, payload, **_scratch_context_args()
            )
        ids = tuple(c.entity_id for c in caught)
        if ids not in swings:
            swings[ids] = _monster_attack_context(
                live, actor, caught, payload, **_scratch_context_args()
            )
        return swings[ids]

    def measure(
        action: MonsterAction, cast: CastActivity | None, spell: Spell | None
    ) -> Use | None:
        if spell is not None and cast is not None:
            activities = cast_activities(spell)
            reach = _spell_reach_ft(spell, actor, touch_ft=actor.melee_reach_ft)
            area = _monster_area(activities, spell)
        else:
            activities = resolved_activities(action)
            reach = _monster_use_range_ft(action, activities, actor.melee_reach_ft)
            area = _monster_area(action.activities)
        caught, allies = [target], 0
        if area is not None:
            placed_by = _cast_key(action, cast) if cast is not None else action.slug
            if placed_by not in from_here.aims:
                feet = _range_ft((spell or area[0]).range)
                from_here.aims[placed_by] = _monster_aim(live, actor, *area, feet)
            aim = from_here.aims[placed_by]
            if aim is None:
                return None
            # Who is down can be caught, but isn't a reason to use it.
            hit = [
                c
                for c in live.initiative
                if c.entity_id in aim.selection.affected_ids and c.hp_current > 0
            ]
            caught = [c for c in hit if _is_enemy(live, actor.entity_id, c.entity_id)]
            if not caught:
                return None
            allies, reach = len(hit) - len(caught), None
        try:
            ctx = context(caught, cast, spell)
            damage = _volley(actor, cast, spell) * sum(
                average_damage(activity, ctx) * chance(activity, close_combat=in_close_combat)
                for activity in activities
            )
        except ValueError as error:
            _refuse_act(live, actor, action.slug, error, spell)
            return None
        effects = (
            _spell_effects(live, actor, caught, activities, spell, close_combat=in_close_combat)
            if spell is not None
            else _action_effects(live, actor, caught, action, close_combat=in_close_combat)
        )
        limited = action.recharge is not None or action.uses_per_day is not None
        if cast is not None:
            limited = limited or cast.uses.max.strip().isdigit()
        applies = _may_be_used_on(live, actor, target, action) and (
            spell is None or can_affect(spell.slug, target)
        )
        # An ally caught costs what an enemy caught is worth.
        net = len(caught) - allies if applies else 0
        return Use(
            action=action,
            activities=[cast] if cast is not None else activities,
            spell=spell,
            damage=damage * net,
            effects={name: turns * net / len(caught) for name, turns in effects.items()},
            limited=limited,
            alone=applies
            and action.kind == kind
            # Damage without a roll is part of something else (the Remorhaz's Heat
            # Aura), unless a Multiattack uses it.
            and (spell is not None or any(not isinstance(a, DamageActivity) for a in activities)),
            reach_ft=reach,
            in_reach=reach is None or _reaches(live, actor, target, reach),
            on_target=any(c.entity_id == target.entity_id for c in caught),
        )

    def casts(action: MonsterAction) -> list[_Cast]:
        if action.slug not in from_here.casts:
            from_here.casts[action.slug] = _castable(live, actor, action)
        return from_here.casts[action.slug]

    measured = [
        measure(action, cast, spell)
        for action in actions
        if not _monster_action_spent(live, actor, action) and _UNDERWATER not in action.description
        for cast, spell in casts(action)
    ]
    return [use for use in measured if use is not None]


def _monster_use_range_ft(
    action: MonsterAction, activities: Sequence[Any], melee_reach_ft: int
) -> int | None:
    """How near an action that aims at one creature needs it: what its attack or save
    says ("one creature the aboleth can see within 30 feet"), and its reach for one
    that says no distance ("one creature in the swarm's space"). ``None`` for one on a
    creature it already holds: the grapple says how near that is."""
    reach = _monster_attack_range_ft(activities, melee_reach_ft)
    if reach is not None:
        return reach
    for activity in activities:
        within = _range_ft(activity.range) or _range_ft(
            RangeBlock(value=activity.target.template.size, units="ft")
        )
        if within is not None:
            return within
    held = action.only_against is not None and action.only_against.from_it
    return None if held else melee_reach_ft


def _volley(actor: Combatant, cast: CastActivity | None, spell: Spell | None) -> int:
    """How often a spell's attack is made (Scorching Ray); 1 for anything else."""
    if cast is None or spell is None:
        return 1
    level = _monster_cast_level(cast, spell)
    return attack_count(spell, cast_level=level, caster_level=actor.character_level) or 1


def _reaches(live: _LiveCombat, actor: Combatant, target: Combatant, range_ft: int) -> bool:
    return _id_reaches(live, actor.entity_id, target.entity_id, range_ft)


def _castable(live: _LiveCombat, actor: Combatant, action: MonsterAction) -> list[_Cast]:
    """The spells ``actor`` can harm an enemy with through ``action`` now: with a use
    left, cast in a turn, and not one that would end its Concentration on another.
    ``(None, None)`` for an action that is no spellcasting."""
    if not is_spellcasting(action):
        return [(None, None)] if is_offensive(action.activities) else []
    found: list[_Cast] = []
    for activity in action.activities:
        if not isinstance(activity, CastActivity):  # pragma: no cover - is_spellcasting
            continue
        if _uses_left(live, actor, action.slug, _cast_key(action, activity)) == 0:
            continue
        spell = _build_cast_spell_book([activity]).get(activity.spell.uuid)
        if spell is None:
            _LOGGER.warning("cast_spell_unresolved uuid=%s", activity.spell.uuid)
            continue
        concentrating = spell.concentration and live.concentration_chain.get(actor.entity_id)
        if (
            spell.casting_time.unit in ("action", "bonus")
            and is_offensive(cast_activities(spell))
            and not concentrating
        ):
            found.append((activity, spell))
    return found


def _action_effects(
    live: _LiveCombat,
    actor: Combatant,
    targets: Sequence[Combatant],
    action: MonsterAction,
    *,
    close_combat: bool,
) -> dict[str, float]:
    """What ``action`` does to ``targets`` beyond its damage (``MonsterAction.
    outcome``), in turns, by condition: to those that lack it and can have it. So does
    its text, which the host applies, and for whom it hasn't been handed over yet."""
    outcome = action.outcome
    if outcome is None:
        return {}
    primary = next((a for a in action.activities if a.kind in ("attack", "save")), None)
    if primary is None:
        hits = 1.0
    elif isinstance(primary, SaveActivity):
        hits = SAVE_FAILS
    else:
        hits = chance(primary, close_combat=close_combat)
        if outcome.save is not None:
            hits *= SAVE_FAILS
    subjects = [t for t in targets if outcome.save is None or _is_subject(t, outcome.save)]
    effects: dict[str, float] = {}
    for given in outcome.conditions:
        statuses = [given.condition, *given.with_it]
        gain = sum(
            condition_turns(_lacking(live, actor, target, statuses))
            for target in subjects
            if given.max_size is None
            or _SIZES.index(_size_of(live, target)) <= _SIZES.index(given.max_size)
        )
        if gain:
            effects[given.condition] = hits * gain
    if outcome.text and not outcome.conditions:
        had = {
            target_id
            for event in live.event_log
            if isinstance(event, ActionOutcomeText)
            and (event.actor_id, event.action_slug) == (actor.entity_id, action.slug)
            for target_id in event.target_ids
        }
        named = [str(c) for c in _conditions_at_stake(action) if c in CONDITION_TURNS]
        gain = sum(
            condition_turns(_lacking(live, actor, target, named)) if named else OTHER_EFFECT_TURNS
            for target in subjects
            if target.entity_id not in had and not _ward_stops(live, actor, target, action)
        )
        if gain:
            effects[action.slug] = hits * gain
    return effects


def _spell_effects(
    live: _LiveCombat,
    actor: Combatant,
    targets: Sequence[Combatant],
    activities: Sequence[Any],
    spell: Spell,
    *,
    close_combat: bool,
) -> dict[str, float]:
    """``_action_effects`` for a spell: the conditions of the effects it puts on a
    target, and an effect without one that the target doesn't have from it."""
    by_id = {effect.id: effect for effect in spell.passive_effects}
    effects: dict[str, float] = {}
    if lasting_emanation(spell) is not None:
        # Half the Speed now, and the damage again on later turns.
        effects[spell.slug] = SAVE_FAILS * OTHER_EFFECT_TURNS * len(targets)
    for activity in activities:
        hits = (
            SAVE_FAILS
            if isinstance(activity, SaveActivity)
            else chance(activity, close_combat=close_combat)
        )
        for ref in getattr(activity, "effects", ()):
            effect = by_id.get(ref.id)
            if effect is None:
                continue
            statuses = [str(status) for status in effect.statuses]
            gain = sum(
                condition_turns(_lacking(live, actor, target, statuses))
                if statuses
                else OTHER_EFFECT_TURNS
                for target in targets
                if (statuses or effect.changes)
                and not any(
                    e.source is not None and e.source.id == spell.slug
                    for e in live.active_effects.get(target.entity_id, [])
                )
            )
            if gain:
                name = statuses[0] if statuses else spell.slug
                effects[name] = max(effects.get(name, 0.0), hits * gain)
    return effects


def _lacking(
    live: _LiveCombat, actor: Combatant, target: Combatant, statuses: Sequence[str]
) -> list[str]:
    """Those of ``statuses`` that count, which ``target`` lacks and can have from ``actor``."""
    has = _condition_names(target)
    warded = _is_warded(live, target, actor)
    return [
        status
        for status in statuses
        if status in CONDITION_TURNS
        and not is_condition_active(Condition(status), has)
        and not is_condition_immune(target, status, imposed=statuses, warded=warded)
    ]


def _monster_attack_context(
    live: _LiveCombat,
    actor: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    is_opportunity_attack: bool = False,
    cover_origin: str | None = None,
) -> ActivityResolutionContext:
    """The context a stat-block action's activities resolve in.

    A creature with a stat block rolls with that block's numbers
    (``_own_attack_magnitudes_of``). Without one, the uniform magnitudes (save
    DC = 8 + attack_bonus, mod = attack_bonus) are reproduced by
    ``build_activity_context``'s ``entity_type == "Monster"`` branch.
    No per-call slot/spell parameters apply to a mundane monster attack. SRD
    5.2 §Weapon Proficiency — "A monster is proficient with any weapon in its
    stat block": left on the default (True) — a monster's
    ``Combatant.weapon_proficiencies`` is never explicitly set (the unset
    sentinel), so it would resolve to True via ``_is_proficient_with_weapon``
    anyway; the SRD rule makes the gate a no-op for every monster."""
    return build_activity_context(
        actor,
        target_list,
        rng=rng,
        event_emitter=event_emitter,
        # Monster/reaction paths don't delegate casts yet — PC-path
        # delegation lives in _build_cast_spell_book; extending it here
        # is a recorded follow-up.
        **_NO_SPELL,
        is_opportunity_attack=is_opportunity_attack,
        knock_out_ids=_knocked_out_unasked(live, actor, target_list),
        **(
            _monster_context_kwargs(live, actor, target_list, payload, origin_cell=cover_origin)
            | {"stat_block_magnitudes": _own_attack_magnitudes_of(live, actor)}
        ),
    )


def _monster_cast_level(activity: CastActivity, spell: Spell) -> int:
    """The level a stat block casts ``spell`` at: its own printed one
    (``activity.spell.level``, the mage's Fireball at level 4), else the
    spell's."""
    return activity.spell.level if activity.spell.level is not None else spell.level


def _damage_by_alignment(spell: Spell | None, *, evil: bool) -> dict[str, str]:
    """``damage_type_choices`` of a spell whose damage its caster's alignment
    decides. SRD 5.2 Spirit Guardians: "3d8 Radiant damage (if you are good or
    neutral) or 3d8 Necrotic damage (if you are evil)"."""
    if spell is None or spell.slug != "spirit-guardians":
        return {}
    return {a.id: "necrotic" if evil else "radiant" for a in spell.activities}


def _is_evil(live: _LiveCombat, creature: Combatant) -> bool:
    """By the alignment in its stat block."""
    slug = _current_stat_block_slug(live, creature.entity_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    return template is not None and "evil" in (template.alignment or "").casefold()


def _monster_cast_context(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    activity: CastActivity,
    spell: Spell,
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    cover_origin: str | None = None,
) -> ActivityResolutionContext:
    """The context a stat-block spellcast's activities resolve in
    (``_resolve_monster_cast``)."""
    return build_activity_context(
        current,
        target_list,
        rng=rng,
        event_emitter=event_emitter,
        slot_level=_monster_cast_level(activity, spell),
        base_spell_level=spell.level,
        spellcasting_ability=activity.spell.ability or current.spellcasting_ability,
        concentration=spell.concentration,
        source_passive_effects=list(spell.passive_effects),
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        settled_saves=_settled_saves(
            live, current, spell.slug, target_list, payload["save_modifiers"]
        ),
        spell_book=_build_cast_spell_book(spell.activities),
        damage_type_choices=_damage_by_alignment(spell, evil=_is_evil(live, current)),
        **_monster_context_kwargs(live, current, target_list, payload, origin_cell=cover_origin),
    )


#: A condition in the dataset's markup: "&amp;Reference[Charmed apply=false]".
_NAMED_CONDITION_RE: Final = re.compile(r"Reference\[(\w+)")


def _conditions_at_stake(action: MonsterAction | None) -> frozenset[str]:
    """The conditions a save against ``action`` avoids: those its outcome gives,
    and those its text names where one save is all it asks for (the Aboleth's
    Dominate Mind; the Sphinx of Valor's Roar has three)."""
    if action is None or action.outcome is None:
        return frozenset()
    given = {c for each in action.outcome.conditions for c in (each.condition, *each.with_it)}
    if sum(isinstance(activity, SaveActivity) for activity in action.activities) == 1:
        named = _NAMED_CONDITION_RE.findall(" ".join(action.outcome.text))
        given.update(name.lower() for name in named)
    return frozenset(given)


def _ward_stops(
    live: _LiveCombat, actor: Combatant, target: Combatant, action: MonsterAction
) -> bool:
    """Whether Protection from Evil and Good keeps ``target`` from all that the text of
    ``action`` gives: SRD 5.2 "can't be possessed by or gain the Charmed or Frightened conditions
    from them"."""
    if action.outcome is None or not _is_warded(live, target, actor):
        return False
    text = " ".join(action.outcome.text)
    named = {name.lower() for name in _NAMED_CONDITION_RE.findall(text)}
    return "is possessed by" in text or (bool(named) and named <= WARDED_CONDITIONS)


def _too_frail_for_damage(
    live: _LiveCombat, action: MonsterAction | None, targets: Sequence[Combatant]
) -> frozenset[str]:
    """Whom a failed save against ``action`` does something else to than damage
    (``ActionOutcome.hp_at_most``)."""
    most = action.outcome.hp_at_most if action is not None and action.outcome is not None else None
    if most is None:
        return frozenset()
    now = [_find_combatant(live, target.entity_id) for target in targets]
    return frozenset(c.entity_id for c in now if c is not None and c.hp_current <= most)


def _may_be_used_on(
    live: _LiveCombat, actor: Combatant, target: Combatant, action: MonsterAction
) -> bool:
    """Whether ``target`` is in the state ``action`` asks for (SRD 5.2 Behir,
    Swallow: "one Large or smaller creature Grappled by the behir"), and not held
    by ``actor`` in a way that spares it (Giant Crocodile, Bite: "can't be targeted
    by the giant crocodile's Tail")."""
    asked = action.only_against
    now = _find_combatant(live, target.entity_id)
    if now is None:
        return True
    if any(
        effect.flags.get(_SPARED_FROM_FLAG) == action.slug
        and _origin_entity(effect.origin) == actor.entity_id
        for effect in live.active_effects.get(target.entity_id, [])
    ):
        return False
    if asked is None:
        return True
    if asked.at_zero_hp:
        return now.is_alive and now.hp_current == 0
    return any(
        is_condition_active(Condition(condition), _condition_names(now))
        and (
            not asked.from_it or actor.entity_id in _condition_source_entities(live, now, condition)
        )
        for condition in asked.has_any
    )


def _is_subject(target: Combatant, save: ActionSave) -> bool:
    """Whether a hit forces ``save`` on ``target``: SRD 5.2 Ghoul, Claw, "If the
    target is a creature that isn't an Undead or elf"."""
    creature_type = creature_type_of(target)
    if save.only_types and creature_type not in save.only_types:
        return False
    if creature_type in save.except_types:
        return False
    return (target.species_slug or "").partition("-")[0] not in save.except_species


def _best_legendary_act(
    live: _LiveCombat,
    monster: Combatant,
    template: Monster,
    target: Combatant,
    from_here: _FromHere,
) -> tuple[MonsterAction, Act] | None:
    """The entry of ``template``'s legendary actions worth most against ``target``
    from where ``monster`` stands, and what it does with it."""
    own = [
        action
        for action in template.legendary_actions
        if action.legendary_cost in (None, 1) and not _monster_action_spent(live, monster, action)
    ]
    turn = _measure_uses(
        live, monster, target, template.actions, MonsterActionKind.ACTION, from_here
    )
    unit = turn_damage(turn, _multiattack_of(template))
    uses = [
        replace(use, alone=False)
        for use in (
            *_measure_uses(live, monster, target, own, MonsterActionKind.LEGENDARY, from_here),
            *turn,
        )
    ]
    acts: list[tuple[MonsterAction, Act]] = []
    for action in own:
        entry = (
            read_multiattack(template, action)
            if all(activity.kind == "utility" for activity in action.activities)
            else Multiattack(((Step((Option(action.slug),), 1, False),),))
        )
        act = best_act(uses, entry, unit, _in_reach)
        if act is not None:
            acts.append((action, act))
    return max(acts, key=lambda each: round(each[1].worth, 6), default=None)


def _in_reach(use: Use) -> bool:
    return use.in_reach


def _multiattack_of(monster: Monster) -> Multiattack | None:
    action = next((a for a in monster.actions if a.slug == MULTIATTACK_SLUG), None)
    return read_multiattack(monster, action) if action is not None else None


def _knocked_out_unasked(
    live: _LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> frozenset[str]:
    """Whom an attack that the engine decides by itself knocks out if it can: a hostile
    treated like a character, attacked from the party's side. One immune to Unconscious
    would only stay up at 1 Hit Point."""
    if attacker.entity_id not in live.party_ids:
        return frozenset()
    return frozenset(
        target.entity_id
        for target in targets
        if target.like_a_character
        and target.entity_id in live.encounter_ids
        and not is_condition_immune(target, "unconscious")
    )


def _build_cast_spell_book(activities: Sequence[Any]) -> dict[str, Spell]:
    """uuid -> Spell map for the ``cast`` activities among the resolved
    intent's activities — the delegation seam a scroll/wand's ``CastActivity``
    (``activities/cast.py``) looks its referenced spell up in. A miss (an
    absent uuid, or one the lib can't resolve) stays out of the book; it is
    never silent — ``resolve_cast`` logs ``cast_spell_unresolved`` on a
    lookup failure."""
    book: dict[str, Spell] = {}
    loader = get_lib_loader()
    for activity in activities:
        uuid = getattr(getattr(activity, "spell", None), "uuid", "")
        if not uuid or uuid in book:
            continue
        spell = loader.get_spell_by_uuid(uuid)
        if spell is not None:
            book[uuid] = spell
    return book


def _healing_casts(
    live: _LiveCombat, healer: Combatant
) -> list[tuple[MonsterAction, CastActivity, Spell]]:
    """The spells with a use left that ``healer``'s stat block casts as a Bonus Action
    and that heal one creature."""
    slug = live.monster_slug_by_entity.get(healer.entity_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    if template is None or not healer.bonus_action_available:
        return []
    return [
        (action, activity, spell)
        for action in template.actions
        if action.kind == MonsterActionKind.BONUS_ACTION
        and not _monster_action_spent(live, healer, action)
        for activity in action.activities
        if isinstance(activity, CastActivity)
        and _uses_left(live, healer, action.slug, _cast_key(action, activity)) != 0
        and (spell := _build_cast_spell_book([activity]).get(activity.spell.uuid)) is not None
        and any(each.kind == "heal" for each in cast_activities(spell))
        and _monster_area(cast_activities(spell), spell) is None
    ]
