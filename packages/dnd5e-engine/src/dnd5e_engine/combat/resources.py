"""What an act spends: spell slots, uses and charges."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any, Final

from dnd5e_srd_data.schema.monster import Monster, MonsterTraitMechanic
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.combat.aiming import (
    _activity_item_use_cost,
    _asked_level,
    _item_activities,
    _item_cast_level_override,
    _item_charge_activity,
    _literal_int,
    _spell_cast_by,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_planning import _ONCE_A_ROUND
from dnd5e_engine.combat.names import _POOL_OF, _FeatureInvocation
from dnd5e_engine.combat.roster import (
    _feature_use_spent,
    _find_combatant,
    _increment_feature_use,
    _update_combatant,
)
from dnd5e_engine.combat.targeting import _marks_to_move
from dnd5e_engine.events import CastFailed
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rest import ITEM_USE_COUNTER_PREFIX, SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.types.combat import Combatant, MonsterActionUses

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _recharge_threshold(notation: str) -> int:
    """``"5-6"`` -> 5, ``"6"`` -> 6 (the low end of the SRD 5.2 X–Y range)."""
    return int(notation.split("-", 1)[0])


def _hydrate_monster_action_uses(monster: Monster) -> dict[str, MonsterActionUses]:
    """Build the initial ``MonsterActionUses`` map for one monster template.

    One entry per action slug (in ``monster.actions`` / ``legendary_actions``)
    that carries a ``recharge`` notation, an N/Day of its own (keyed by the slug)
    or of an activity (``_cast_key``), or can't be taken twice in a round. Actions
    with none of these are omitted — nothing to track.
    """
    uses: dict[str, MonsterActionUses] = {}
    for action in (*monster.actions, *monster.legendary_actions):
        entry = MonsterActionUses()
        if action.uses_per_day is not None:
            entry.uses_remaining[action.slug] = action.uses_per_day
        for activity in action.activities:
            max_raw = activity.uses.max
            if max_raw.strip().isdigit():
                entry.uses_remaining[f"{action.slug}:{activity.id}"] = int(max_raw)
        if action.recharge or entry.uses_remaining or _ONCE_A_ROUND in action.description:
            uses[action.slug] = entry
    return uses


def _legendary_resistance_max(monster: Monster) -> int:
    """SRD 5.2 Legendary Resistance's "N/Day" pool size.

    Prefers the typed ``Monster.legendary_resistance_uses`` (the dataset's
    translation of Foundry ``system.resources.legres.max`` — 3 for most
    bundled bearers, 4 for the non-gold ancient dragons, Kraken, Lich, Pit
    Fiend and Solar, 6 for the Tarrasque); then a typed ``uses_per_day`` on
    the trait; then a ``"N/Day"`` match in the trait's name; and only when
    none is present (a host-supplied template without the typed count)
    defaults to 3. ``0`` when the monster has no Legendary Resistance trait.
    """
    for trait in monster.special_abilities:
        if trait.mechanic == MonsterTraitMechanic.LEGENDARY_RESISTANCE:
            if monster.legendary_resistance_uses:
                return monster.legendary_resistance_uses
            if trait.uses_per_day:
                return int(trait.uses_per_day)
            match = re.search(r"(\d+)/Day", trait.name)
            return int(match.group(1)) if match else 3
    return 0


def _legendary_action_uses_max(monster: Monster) -> int:
    """SRD 5.2 Legendary Action Uses pool size.

    Prefers the typed ``Monster.legendary_action_uses`` (Foundry
    ``system.resources.legact.max`` — 3 for every bundled legendary-action
    monster); a stat block with a non-empty ``legendary_actions`` list but
    no typed count (a host-supplied template) falls back to 3. ``0`` when
    the monster has no legendary actions.
    """
    if not monster.legendary_actions:
        return 0
    return monster.legendary_action_uses or 3


def _feature_spend_fits_cap(
    live: _LiveCombat, actor_id: str, feature_id: str, *, cap: int | None, cost: int
) -> bool:
    """True when spending ``cost`` more uses stays within ``cap`` — the one
    comparison ``_feature_uses_exhausted`` and ``_feature_pool_request_failure``
    both gate on, kept in a single place so it can't drift between them. An
    uncapped feature (``cap is None``) always fits.
    """
    return cap is None or _feature_use_spent(live, actor_id, feature_id) + cost <= cap


def _feature_uses_exhausted(
    live: _LiveCombat,
    actor_id: str,
    feature_id: str,
    feature_invocation: _FeatureInvocation,
) -> bool:
    """SRD §Limited-Use Features — True (after emitting ``CastFailed``) when a
    capped feature's per-rest uses are spent with no intervening rest.

    Emits ``CastFailed(reason="no_uses_remaining")`` — the ``no_action_economy``
    reject shape, extended from a per-turn budget to a per-rest one. Uncapped
    features (``use_cap is None``) never gate.
    """
    cost = feature_invocation.use_cost
    if cost == 0 or _feature_spend_fits_cap(
        live, actor_id, feature_id, cap=feature_invocation.use_cap, cost=cost
    ):
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="no_uses_remaining"))
    return True


def _record_capped_feature_use(
    live: _LiveCombat,
    actor_id: str,
    feature_id: str | None,
    feature_invocation: _FeatureInvocation | None,
) -> None:
    """Increment the per-rest use counter for a committed capped-feature invocation.

    No-op for a non-feature intent (``feature_id`` / ``feature_invocation`` is
    ``None``), an uncapped feature (``use_cap is None``), or a free activity
    (``use_cost == 0`` — Patient Defense's Disengage-only option) — only a
    within-cap, cost-bearing invocation reaches here past the early exhaustion
    gate.
    """
    if (
        feature_id is not None
        and feature_invocation is not None
        and feature_invocation.use_cap is not None
        and feature_invocation.use_cost > 0
    ):
        pool = feature_invocation.pool or feature_id
        _increment_feature_use(live, actor_id, pool, feature_invocation.use_cost)


def _item_use_counter_key(item_id: str) -> str:
    """The ``custom_counters`` sidecar key namespacing an item's charge tally."""
    return f"{ITEM_USE_COUNTER_PREFIX}{item_id}"


def _own_pool_targets(activity: Any) -> list[Any]:
    """The activity's ``itemUses`` consumption targets on the pool it spends: its
    own feature's (an empty ``target``), or the one of another feature it names
    (``_POOL_OF``, Stunning Strike → Monk's Focus)."""
    return [
        t
        for t in activity.consumption.targets
        if t.type == "itemUses" and (not t.target or t.target in _POOL_OF)
    ]


def _feature_activity_cost(
    activities: Sequence[Any], activity: Any, *, scaling_value: int | None
) -> int:
    """Uses one invocation of ``activity`` spends from its feature's pool.

    Foundry ``consumption.targets``: each literal ``itemUses`` value on the
    feature's own pool, plus one per step above the first when the target
    scales by amount (Lay on Hands' Heal spends the points it draws). An
    activity declaring no own-pool cost is free when a sibling activity does
    declare one — SRD 5.2 Patient Defense: "You can take the Disengage action as
    a Bonus Action. Alternatively, you can expend 1 Focus Point…" — and
    otherwise spends one use: a lone activity with no declared cost
    (Indomitable) is Foundry leaving the decrement to the player, and the SRD
    still limits the feature. A formula cost the engine can't evaluate (Font of
    Magic's slot conversion) spends one use.
    """
    own = _own_pool_targets(activity)
    if not own:
        declared_elsewhere = any(_own_pool_targets(a) for a in activities if a is not activity)
        return 0 if declared_elsewhere else 1
    cost = 0
    for target in own:
        value = _literal_int(target.value)
        if value is None:
            _LOGGER.info(
                "feature_use_cost_symbolic activity_id=%s value=%r", activity.id, target.value
            )
            return 1
        if value <= 0:
            continue
        steps = scaling_value - 1 if scaling_value and target.scaling.mode == "amount" else 0
        cost += value + steps
    return cost


def _scales_by_amount(activity: Any) -> bool:
    """True when the caster chooses how many own-pool uses to spend (Foundry
    ``consumption.scaling`` with an ``amount`` target) — Lay on Hands' Heal,
    whose ``@scaling`` is the points drawn."""
    return bool(activity.consumption.scaling.allowed) and any(
        target.scaling.mode == "amount" and _literal_int(target.value) is not None
        for target in _own_pool_targets(activity)
    )


def _item_charge_cost(item: Any, activity_id: str | None) -> int:
    """Cost of ONE invocation: the selected activity's cost, else the first
    consuming activity's (Foundry activities are alternative invocations,
    never a batch). What is used up when it is used (``uses.auto_destroy``: a Spell
    Scroll) and has no activity goes with its one use."""
    activity = _item_charge_activity(item, activity_id)
    if activity is None:
        return int(not item.activities and item.uses is not None and item.uses.auto_destroy)
    return _activity_item_use_cost(item.slug, activity)


# The highest level a spell is cast at (``activities/cast.py::delegate_cast``
# resolves nothing above it; ``spellcasting.SPELL_SLOT_TABLE`` ends there).
_MAX_SPELL_LEVEL: Final = 9

_CONSUMPTION_MAX_MIN_RE = re.compile(r"^min\(\s*([^,]+?)\s*,\s*([^)]+?)\s*\)$")


def _eval_consumption_max(expr: str, *, remaining: int, cap: int) -> int | None:
    """Evaluate the closed ``consumption.scaling.max`` grammar of the SRD item corpus."""
    text = expr.strip()
    if not text:
        return None

    def _term(tok: str) -> int | None:
        tok = tok.strip()
        if tok == "@item.uses.value":
            return remaining
        if tok == "@item.uses.max":
            return cap
        try:
            return int(tok)
        except ValueError:
            return None

    match = _CONSUMPTION_MAX_MIN_RE.match(text)
    if match:
        left, right = _term(match.group(1)), _term(match.group(2))
        if left is None or right is None:
            _LOGGER.warning("consumption_max_unparseable expr=%r", expr)
            return None
        return min(left, right)
    value = _term(text)
    if value is None:
        _LOGGER.warning("consumption_max_unparseable expr=%r", expr)
    return value


def _item_charge_cap(item: Any) -> int | None:
    """Resolve an item's charge pool cap from its typed ``uses`` block.

    ``None`` — meaning UNCAPPED, never gated — for an item with no ``uses``
    block or an unparseable ``max``. Mirrors ``_feature_use_cap``'s
    fail-open contract: a capped resource is never wrongly rejected.
    """
    uses = getattr(item, "uses", None)
    if uses is None or not uses.max:
        return None
    try:
        return int(str(uses.max).strip())
    except ValueError:
        _LOGGER.warning("item_charge_cap_unparseable slug=%s max=%r", item.slug, uses.max)
        return None


def _carried_charge_cap(live: _LiveCombat, actor_id: str, item: Any) -> int | None:
    """``_item_charge_cap`` for what ``actor_id`` carries. An item destroyed when
    it is used up (``uses.auto_destroy``: a potion, "used up when it takes
    effect") has its uses once per copy in ``Combatant.equipment``: two
    Potions of Healing are two drinks. Any other item has one pool."""
    cap = _item_charge_cap(item)
    if cap is None or not item.uses.auto_destroy:
        return cap
    actor = _find_combatant(live, actor_id)
    return cap * max(1, actor.equipment.count(item.slug) if actor is not None else 0)


def _item_charges_spent(live: _LiveCombat, entity_id: str, item_id: str) -> int:
    """Charges of ``item_id`` already spent by ``entity_id`` this rest cycle."""
    return (
        live.custom_counters_by_entity.get(entity_id, {})
        .get(_item_use_counter_key(item_id), {})
        .get("spent", 0)
    )


def _item_uses_remaining(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> int | None:
    """The uses the item a ``use_item`` names has left (``@item.uses.value``):
    its cap minus what ``actor_id`` has spent. Read before
    ``_record_item_charge_spend`` deducts this use's own charge
    (``activities/formula.py`` quotes why). ``None`` for any other intent and
    for an item with no numeric cap."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    cap = _carried_charge_cap(live, actor_id, item) if item is not None else None
    if cap is None:
        return None
    return max(0, cap - _item_charges_spent(live, actor_id, intent.item_id))


def _resolve_charge_request(
    live: _LiveCombat,
    actor_id: str,
    item_id: str,
    item: Any,
    intent: PlayerIntent,
    base_cost: int,
    cap: int,
) -> int | None:
    """Validate ``intent.charges_to_spend`` against the SAME activity
    ``_item_charge_cost`` priced. Returns the effective (requested) cost, or
    ``None`` after emitting ``CastFailed(reason="invalid_charge_spend")``
    when the activity doesn't allow scaling, the request is out of the
    evaluated bounds, or it buys a cast above spell level 9
    (``_item_cast_level_override``), which ``delegate_cast`` would resolve to
    nothing with the charges gone.

    I1: scaling is only honored on a ``kind == "cast"`` activity. Charge
    scaling on a non-cast activity (staff-of-striking's damage, ring-of-
    the-ram's attack) would need "extra dice per charge" semantics the
    resolver doesn't implement — honest reject rather than silently
    charging N and delivering the base effect.

    I3: also rejected when ``base_cost <= 0`` — an activity whose only
    ``itemUses`` targets are negative/symbolic (recharge, not spend; see
    ``_activity_item_use_cost``) has nothing for ``charges_to_spend`` to
    scale against (rope-of-climbing's scaling utility activity), so a
    request there would deduct charges for no effect. Already implied for
    most cases by the cast-only rule above (those are ``kind == "utility"``),
    but kept as an explicit guard — cheap, and a belt for host content packs
    whose "cast" activities might ship a zero/negative cost.
    """
    requested = intent.charges_to_spend
    activity = _item_charge_activity(item, intent.activity_id)
    scaling = activity.consumption.scaling if activity is not None else None
    if (
        scaling is None
        or not scaling.allowed
        or getattr(activity, "kind", "") != "cast"
        or base_cost <= 0
    ):
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
        return None
    remaining = cap - _item_charges_spent(live, actor_id, item_id)
    ceiling = _eval_consumption_max(scaling.max, remaining=remaining, cap=cap)
    upper_bound = min(ceiling, remaining) if ceiling is not None else remaining
    cast_level = _item_cast_level_override(intent)
    if (
        requested is None
        or requested < base_cost
        or requested > upper_bound
        or (cast_level is not None and cast_level > _MAX_SPELL_LEVEL)
    ):
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
        return None
    return requested


def _own_uses(intent: PlayerIntent) -> tuple[str, int] | None:
    """The counter and the most uses of what a ``use_item`` does, where that has uses of
    its own beside the item's. SRD 5.2 Staff of Thunder and Lightning: "Once one of
    these properties is used, it can't be used again until the next dawn"."""
    item = get_lib_loader().get_item(intent.item_id or "")
    used = _item_activities(item, intent.activity_id) if item is not None else []
    if item is None or len(used) != 1:
        return None
    [activity] = used
    most = _literal_int(activity.uses.max)
    if most is None or all(t.type != "activityUses" for t in activity.consumption.targets):
        return None
    return f"{_item_use_counter_key(item.slug)}:{activity.id}", most


def _record_item_charge_spend(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Commit the charge spend once every gate has passed. No-op for a non-
    ``use_item`` intent or an uncapped item — only a within-cap invocation
    reaches here past the early exhaustion gate.
    """
    if intent.intent_type != "use_item" or not intent.item_id:
        return
    if (own := _own_uses(intent)) is not None:
        counters = live.custom_counters_by_entity.setdefault(actor_id, {})
        counters.setdefault(own[0], {"spent": 0})["spent"] += 1
    item = get_lib_loader().get_item(intent.item_id)
    if item is None or _item_charge_cap(item) is None:
        return
    cost = (
        intent.charges_to_spend
        if intent.charges_to_spend is not None
        else _item_charge_cost(item, intent.activity_id)
    )
    if cost <= 0:
        return
    counters = live.custom_counters_by_entity.setdefault(actor_id, {})
    counter = counters.setdefault(_item_use_counter_key(intent.item_id), {"spent": 0})
    counter["spent"] = counter.get("spent", 0) + cost


def _slot_available(live: _LiveCombat, entity_id: str, slot_level: int) -> bool:
    """SRD §Spell Slots — does ``entity_id`` hold an unexpended slot at ``slot_level``
    in EITHER pool (Spellcasting feature or Pact Magic)? SRD §Multiclassing lets
    either pool cast either prepared spell. Whether the spell is prepared is
    ``_has_prepared``'s question, not this one's."""
    spell = live.spell_slots_by_entity.get(entity_id, {})
    pact = live.pact_slots_by_entity.get(entity_id, {})
    return int(spell.get(slot_level, 0)) > 0 or int(pact.get(slot_level, 0)) > 0


def _slotless_cast_available(
    live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int
) -> bool:
    """SRD 5.2 Magic Initiate: "You can cast it once without a spell slot, and
    you regain the ability to cast it in that way when you finish a Long
    Rest." True when ``spell``, cast at its own level, is one ``caster`` casts
    at will, or one of its slotless casts with a use left in the
    ``custom_counters`` tally: as many uses as it is named. A Hex or Hunter's
    Mark whose creature has fallen moves on without a slot, too (``_marks_to_move``)."""
    if slot_level != spell.level:
        return False
    if spell.slug in caster.at_will_casts:
        return True
    if spell.slug in _marks_to_move(live, caster.entity_id):
        return True
    counters = live.custom_counters_by_entity.get(caster.entity_id, {})
    spent = counters.get(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell.slug}", {}).get("spent", 0)
    return spent < caster.slotless_casts.count(spell.slug)


def _cast_payable(live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int) -> bool:
    """Can ``caster`` pay for a leveled ``spell`` at ``slot_level``: its
    slotless cast, else a slot (``_slot_available``)? Never below the spell's
    own level (SRD 5.2 Spell Slots: "you expend a slot of that spell's level or
    higher"), and never with a second slot in one turn, a Reaction's included (SRD 5.2:
    "On a turn, you can expend only one spell slot to cast a spell")."""
    return slot_level >= spell.level and (
        _slotless_cast_available(live, caster, spell, slot_level)
        or (not caster.spent_slot_this_turn and _slot_available(live, caster.entity_id, slot_level))
    )


def _pay_for_cast(live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int) -> bool:
    """Pay for a leveled cast: the slotless cast when one is available, else a
    slot (``_take_spell_slot``). Magic Initiate: "You can also cast the spell
    using any spell slots you have." The slotless cast goes first because a
    slot can pay for any spell and the slotless cast only for this one.
    Returns ``False`` and spends nothing when neither is available."""
    if slot_level == spell.level and spell.slug in _marks_to_move(live, caster.entity_id):
        return True
    if spell.level > 0:
        _update_combatant(live, caster.entity_id, cast_leveled_spell_this_turn=True)
    if _slotless_cast_available(live, caster, spell, slot_level):
        if spell.slug in caster.at_will_casts:
            return True
        counters = live.custom_counters_by_entity.setdefault(caster.entity_id, {})
        counter = counters.setdefault(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell.slug}", {"spent": 0})
        counter["spent"] = counter.get("spent", 0) + 1
        return True
    if not _take_spell_slot(live, caster.entity_id, slot_level):
        return False
    _update_combatant(live, caster.entity_id, spent_slot_this_turn=True)
    return True


def _spend_countered_slotless_cast(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent
) -> None:
    """SRD 5.2 Counterspell: "If that spell was cast with a spell slot, the slot
    isn't expended." Only a slot is spared: a countered spell its slotless cast
    pays for (``_pay_for_cast`` spends that before a slot) still spends it."""
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    if spell is not None and spell.level > 0:
        slot_level = _asked_level(intent, spell)
        if _slotless_cast_available(live, caster, spell, slot_level):
            _pay_for_cast(live, caster, spell, slot_level)


def _take_spell_slot(live: _LiveCombat, entity_id: str, slot_level: int) -> bool:
    """Expend one slot at ``slot_level`` — Spellcasting pool first, then Pact.
    Returns ``False`` and mutates nothing when neither pool has one."""
    for pool in (
        live.spell_slots_by_entity.get(entity_id),
        live.pact_slots_by_entity.get(entity_id),
    ):
        if pool is not None and int(pool.get(slot_level, 0)) > 0:
            pool[slot_level] = int(pool[slot_level]) - 1
            return True
    return False


def _spend_spell_slot(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> int:
    """Pay for an on-turn cast (``_pay_for_cast``) and return the level of the slot
    that took, 0 when it took none. SRD 5.2 Spell Slots: "Whenever
    a character casts a spell, they expend a slot of that spell's level or
    higher." The typed resolver walks the spell's own activities and never
    touches a slot, so this is the only place an on-turn cast is paid for.
    ``_uncastable_failure`` has refused one nothing can pay for."""
    spell = _spell_cast_by(intent)
    if spell is None or spell.level == 0:
        return 0
    slot_level = _asked_level(intent, spell)
    slotless = _slotless_cast_available(live, current, spell, slot_level)
    _pay_for_cast(live, current, spell, slot_level)
    return 0 if slotless else slot_level
