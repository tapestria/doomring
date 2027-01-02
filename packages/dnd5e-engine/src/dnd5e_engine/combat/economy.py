"""Actions, Bonus Actions, and what pays for an attack."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from dnd5e_srd_data.schema.item import Weapon, WeaponProperty
from dnd5e_srd_data.schema.spell import CastingTimeUnit, Spell

from dnd5e_engine.activities.attack import is_monk_weapon
from dnd5e_engine.combat.aiming import _item_activities, _martial_arts_active, _spell_cast_by
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.names import (
    _FLURRY_OF_BLOWS,
    _HEIGHTENED_FOCUS,
    _QUICKENED_SPELL,
    _UNARMED_STRIKE,
    _FeatureInvocation,
)
from dnd5e_engine.combat.roster import (
    _attacks_per_action,
    _current_actor,
    _find_combatant,
    _granted_feature_slugs,
    _update_combatant,
)
from dnd5e_engine.events import IntentType
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.types.combat import Combatant


def _offhand_window_open(current: Combatant) -> bool:
    """SRD 5.2 Light property — True while the "extra attack with a
    different Light weapon" is still available this turn, REGARDLESS of how
    it is funded: a Light main-hand weapon was swung and no off-hand swing
    has been spent yet. Governs whether the main-hand attack tail keeps the
    turn. Nick: a wielder whose Bonus
    Action is already spent may still make the extra attack with a Nick
    weapon ("as part of the Attack action instead of as a Bonus Action"),
    and the orchestrator cannot know which off-hand weapon the host will
    submit until the intent arrives, so the turn must stay open. The
    Bonus-Action-FUNDED window is ``_twf_window_open``."""
    return current.light_weapon_swing_slug is not None and not current.offhand_attack_spent


def _twf_window_open(current: Combatant) -> bool:
    """SRD §Two-Weapon Fighting — True while a Bonus-Action off-hand swing
    is still available this turn: the Light extra-attack window is open
    (``_offhand_window_open``) AND the Bonus Action is unspent. A NON-Nick
    off-hand weapon needs this; a Nick weapon only needs the broader
    window (``_is_offhand_attack_swing``)."""
    return _offhand_window_open(current) and current.bonus_action_available


def _attack_action_is_spent(live: _LiveCombat, current: Combatant) -> bool:
    """SRD §Extra Attack — the Attack action is fully spent (and so the
    turn should end after a main-hand attack) only when NO swings remain
    this Action, the actor gets exactly one attack per Action (multi-attack
    actors always keep the turn until their budget is exhausted), and no
    Light off-hand window is open (Bonus-Action-funded OR Nick —
    ``_offhand_window_open``). Flurry of Blows strikes still owed
    keep the turn open the same way: the Focus Point and the Bonus Action
    already paid for them."""
    return (
        current.attacks_remaining <= 0
        and _attacks_per_action(live, current) == 1
        and not _offhand_window_open(current)
        and current.flurry_strikes_remaining <= 0
    )


def _bonus_unarmed_strike_open(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, weapon: Weapon | None
) -> bool:
    """SRD 5.2 Martial Arts: "Bonus Unarmed Strike. You can make an Unarmed
    Strike as a Bonus Action." True while ``actor_id`` can still make it after
    the Attack-action ``intent`` it just resolved, so a one-attack Monk keeps
    its turn: the Bonus Action is unspent and usable, and Martial Arts is
    active — "while you are unarmed or wielding only Monk weapons and you
    aren't wearing armor or wielding a Shield". The attack itself shows what
    the Monk wields: ``weapon``, which must be a Monk weapon (the Unarmed
    Strike is filed as one), or nothing for what replaced the attack (Breath
    Weapon, a flask of Acid). An attack naming no known weapon, a stat-block
    action included, opens nothing."""
    actor = _find_combatant(live, actor_id)
    return (
        actor is not None
        and actor.is_alive
        and actor.bonus_action_available
        and not conditions_block_actions(active_condition_names(actor.conditions))
        and _martial_arts_active(actor)
        and (intent.intent_type != "attack" or is_monk_weapon(weapon))
    )


@dataclass
class _ActionCost:
    """Action-economy classification for an intent: which budget it consumes
    and whether it is a reaction cast (which additionally emits
    ``ReactionTriggered``). ``cast_spell_for_timing`` is the timing-only spell
    fetch reused by the slot gate downstream."""

    is_bonus_action: bool
    is_reaction_cast: bool
    cast_spell_for_timing: Spell | None
    # A free ``special``-activation feature (``_FeatureInvocation.is_free_action``):
    # spends nothing and keeps the turn.
    is_free_action: bool = False


def _classify_action_cost(
    intent: PlayerIntent, feature_invocation: _FeatureInvocation | None, rider: str | None = None
) -> _ActionCost:
    """SRD §Action Economy — classify an intent's action cost BEFORE emitting
    IntentSubmitted. Cast spells consult their asset's typed
    ``casting_time.unit``; a feature invocation reads its resolved cost; an
    item use reads its activities' ``activation.type``; all other intents
    are Actions."""
    cast_spell_for_timing = _spell_cast_by(intent)
    casting_unit = (
        cast_spell_for_timing.casting_time.unit if cast_spell_for_timing is not None else None
    )
    is_bonus_action = casting_unit == CastingTimeUnit.BONUS or rider == _QUICKENED_SPELL
    # SRD §Action Economy — a class feature is a Bonus Action when its (single)
    # activity's ``activation.type`` is ``"bonus"`` (Rage, Second Wind). A bonus
    # action does NOT end the turn, so the actor may rage then swing on the same
    # turn. ``feature_invocation`` is already
    # resolved (gate + single-activity validation) above; read its cost here.
    if feature_invocation is not None and feature_invocation.is_bonus_action:
        is_bonus_action = True
    # SRD 5.2 §Bonus Actions — an item whose activity activates as a Bonus
    # Action (a Potion of Healing) costs the Bonus Action, not the Action.
    # Read off the very activities the use resolves (``_item_activities``).
    if intent.intent_type == "use_item" and intent.item_id:
        item = get_lib_loader().get_item(intent.item_id)
        item_activities = _item_activities(item, intent.activity_id) if item is not None else []
        if item_activities and all(a.activation.type == "bonus" for a in item_activities):
            is_bonus_action = True
    is_reaction_cast = casting_unit == CastingTimeUnit.REACTION
    return _ActionCost(
        is_bonus_action=is_bonus_action,
        is_reaction_cast=is_reaction_cast,
        cast_spell_for_timing=cast_spell_for_timing,
        is_free_action=feature_invocation is not None and feature_invocation.is_free_action,
    )


# SRD 5.2 Magic action: "When you take the Magic action, you cast a spell that
# has a casting time of an action or use a feature or magic item that requires
# a Magic action to be activated." The corpus does not mark which features or
# items need it, so every Action-costed cast, item use and feature use counts,
# except what replaces an attack (``_economy_intent_type``).
# Of the resolved feature activities only Divine Spark costs an Action, and it
# is "a Magic action".
_MAGIC_ACTION_INTENTS: Final[frozenset[IntentType]] = frozenset(
    {"cast_spell", "use_item", "use_feature"}
)

# The Foundry trait key a damage resistance choice carries, as in the
# Dragonborn's "Damage Resistance" pool (``dr:fire``): the Draconic Ancestry.
_DAMAGE_RESISTANCE_TRAIT: Final = "dr:"

# SRD 5.2 Breath Weapon: "When you take the Attack action on your turn, you can
# replace one of your attacks with an exhalation". The exhalation is one swing
# of the Attack action: it starts that action if none is under way, and an
# Extra Attack swing remains after it. One per Attack action
# (``_second_replacement_failure``); Action Surge's extra action is another
# Attack action, which may hold one more. SRD 5.2 Acid, Alchemist's Fire, Holy
# Water, Net and Oil say the same of throwing one.
_ATTACK_REPLACING_ACTIVITIES: Final[frozenset[tuple[str, str]]] = frozenset(
    {("breath-weapon", "dxCRYmNSSGp6L2yh"), ("breath-weapon", "iyK44COq6gbdbkc2")}
)
_ATTACK_REPLACING_ITEMS: Final[Mapping[str, str]] = {
    "acid": "PnWlLChqr5JsfCJC",
    "alchemists-fire": "NVclbplLi9uFhKQE",
    "holy-water": "ArV3jMOIvfj5c5y9",
    "net": "3u15g2fvhp6MyN5O",
    "oil": "FoeoumkYcnAsGCRo",
}

_UNARMED_OPTIONS: Final[frozenset[IntentType]] = frozenset({"grapple", "shove"})


def _replaces_an_attack(intent: PlayerIntent) -> str | None:
    """The feature or the item whose use replaces one attack of the Attack action
    (``_ATTACK_REPLACING_ACTIVITIES``, ``_ATTACK_REPLACING_ITEMS``), else ``None``."""
    if (intent.feature_id, intent.activity_id) in _ATTACK_REPLACING_ACTIVITIES:
        return intent.feature_id
    slug = (intent.intent_type == "use_item" and intent.item_id) or ""
    item = get_lib_loader().get_item(slug) if slug in _ATTACK_REPLACING_ITEMS else None
    used = _item_activities(item, intent.activity_id) if item is not None else []
    return slug if [a.id for a in used] == [_ATTACK_REPLACING_ITEMS.get(slug)] else None


def _economy_intent_type(intent: PlayerIntent) -> IntentType:
    """The intent kind the action economy charges: ``attack`` for what replaces one
    attack of the Attack action (``_replaces_an_attack``) and for the two options of
    an Unarmed Strike besides damage, the intent's own kind otherwise."""
    if intent.intent_type in _UNARMED_OPTIONS or _replaces_an_attack(intent) is not None:
        return "attack"
    return intent.intent_type


def _extra_action_funds(c: Combatant, intent_type: IntentType) -> bool:
    """True when an Action Surge extra action can pay for ``intent_type`` —
    SRD 5.2: "you can take one additional action, except the Magic action".
    ``pass`` needs no action."""
    return (
        c.extra_actions_remaining > 0
        and intent_type != "pass"
        and intent_type not in _MAGIC_ACTION_INTENTS
    )


def _action_payment(c: Combatant, intent_type: IntentType) -> dict[str, Any]:
    """The initiative-slot update that pays one Action for ``intent_type``: the
    base Action while unspent, then an Action Surge extra action; empty when
    neither can pay (``pass`` once its Action is gone)."""
    if c.action_available:
        return {"action_available": False}
    if _extra_action_funds(c, intent_type):
        return {"extra_actions_remaining": c.extra_actions_remaining - 1}
    return {}


def _consume_action_budget(
    live: _LiveCombat, actor_id: str, cost: _ActionCost, intent_type: IntentType
) -> Combatant:
    """Consume the classified action-economy budget on ``actor_id``'s
    initiative slot and return the refreshed current actor. ``current`` is a
    stale snapshot; mutate via slot model_copy so subsequent reads see the
    updated state. An Action is paid by ``_action_payment`` (the base Action,
    else an Action Surge extra action); a free ``special`` activation pays nothing."""
    if cost.is_free_action:
        return _current_actor(live)
    if cost.is_bonus_action:
        payment: dict[str, Any] = {"bonus_action_available": False}
    elif cost.is_reaction_cast:
        payment = {"reaction_available": False}
    else:
        payment = _action_payment(_current_actor(live), intent_type)
    _update_combatant(live, actor_id, **payment)
    return _current_actor(live)


def _consume_attack_budget(live: _LiveCombat, actor_id: str) -> Combatant:
    """SRD §Extra Attack — soft-consume the Action for a main-hand attack:
    the Action is spent only on the FIRST swing of a multi-attack
    sequence (``attack_action_engaged`` False); a later swing this Action
    never re-pays it, and never rejects even if the Action was somehow
    already gone. Every resolved swing decrements ``attacks_remaining`` by
    one and sets ``attack_action_engaged`` True. SRD 5.2 Action Surge: once
    this Attack action's swings are spent, the next attack takes another
    Attack action on an extra action, with fresh swings. The first swing
    takes the Action's count as it stands (C21: a form adopted earlier this
    turn)."""
    c = _current_actor(live)
    if not c.attack_action_engaged or c.attacks_remaining <= 0:
        # A new Attack action: nothing has replaced an attack of it yet.
        live.attacks_replaced.pop(actor_id, None)
    if not c.attack_action_engaged:
        update: dict[str, Any] = {
            **_action_payment(c, "attack"),
            "attack_action_engaged": True,
            # The count is read as the Action is taken: a form adopted
            # earlier this turn (Wild Shape is a Bonus Action) swings
            # with the form's count.
            "attacks_remaining": _attacks_per_action(live, c) - 1,
        }
    elif c.attacks_remaining > 0:
        update = {"attacks_remaining": c.attacks_remaining - 1}
    else:
        update = {
            **_action_payment(c, "attack"),
            "attacks_remaining": _attacks_per_action(live, c) - 1,
        }
    _update_combatant(live, actor_id, **update)
    return _current_actor(live)


def _is_nick_weapon(weapon: Weapon | None) -> bool:
    """SRD 5.2 Nick: the Light property's extra attack made with ``weapon`` is
    part of the Attack action, not a Bonus Action."""
    return weapon is not None and weapon.mastery == "nick"


def _is_different_light_weapon(current: Combatant, weapon: Weapon) -> bool:
    """SRD 5.2 Light property: "That extra attack must be made with a
    different Light weapon" — True when ``weapon`` can be another weapon than
    the one ``current`` made its Light main-hand swing with. An intent names a
    kind of weapon (its slug), not a copy of it: another slug is always another
    weapon, and the same slug is one only when ``current.equipment`` holds a
    second copy. A creature with no equipment listed has no second copy."""
    if weapon.slug != current.light_weapon_swing_slug:
        return True
    return current.equipment.count(weapon.slug) >= 2


def _is_offhand_attack_swing(
    current: Combatant, intent: PlayerIntent, weapon: Weapon | None
) -> bool:
    """SRD 5.2 §Two-Weapon Fighting — True when THIS attack intent is the
    off-hand Bonus Action swing that follows a Light main-hand weapon
    attack this same turn: the actor has already engaged its Attack action,
    swung a Light weapon (``light_weapon_swing_slug``), the off-hand swing
    hasn't already fired, the Bonus Action is still available, the weapon
    now being swung is Light, and it is a different weapon than the
    main-hand swing's (``_is_different_light_weapon``: another kind of
    weapon, or a second copy of the same kind). ``weapon``
    is the intent's resolved ``Weapon`` (``None`` for a missing/non-weapon
    slug -> never Light -> never off-hand).

    MAIN-ACTION SWINGS TAKE PRIORITY: an
    Extra-Attack actor with budget left (``attacks_remaining > 0``) swinging
    a second, different Light weapon is still an ordinary Attack-action
    swing, not an automatic off-hand Bonus Action — the SRD off-hand option
    is something the wielder chooses to spend a Bonus Action on, it does
    not preempt remaining Attack-action swings. So the off-hand
    classification additionally requires EITHER the Attack-action budget is
    already exhausted (``attacks_remaining <= 0``, the common case: a
    1-attack actor, or an Extra-Attack actor who has used up its swings) OR
    the host explicitly asked for the Bonus Action swing now
    (``intent.use_bonus_action``, e.g. interleaving the off-hand attack
    before a multiattack sequence is finished).

    SRD 5.2 §Weapon Mastery — Nick: *"When
    you make the extra attack of the Light property, you can make it as
    part of the Attack action instead of as a Bonus Action."* A Nick
    off-hand weapon therefore does NOT require ``bonus_action_available``;
    the different-Light-weapon gate and the ``offhand_attack_spent``
    once-per-turn cap still apply unchanged."""
    if weapon is None or WeaponProperty.LIGHT not in weapon.properties:
        return False
    window_open = _twf_window_open(current) or (
        _is_nick_weapon(weapon) and _offhand_window_open(current)
    )
    return (
        intent.intent_type == "attack"
        and current.attack_action_engaged
        and window_open
        and _is_different_light_weapon(current, weapon)
        and (current.attacks_remaining <= 0 or intent.use_bonus_action)
    )


def _consume_offhand_attack_budget(
    live: _LiveCombat, actor_id: str, weapon: Weapon | None
) -> Combatant:
    """SRD 5.2 §Two-Weapon Fighting — the off-hand swing spends the Bonus
    Action, NOT the per-Action attack budget: ``attacks_remaining`` is left
    untouched (the main-hand swing already decremented it) and
    ``attack_action_engaged`` stays as-is. Marks ``offhand_attack_spent``
    so ``_twf_window_open`` closes and a second off-hand swing this turn
    is rejected.

    SRD 5.2 §Weapon Mastery — Nick: *"When you make the extra
    attack of the Light property, you can make it as part of the Attack
    action instead of as a Bonus Action. You can make this extra attack only
    once per turn."* When the OFF-HAND ``weapon`` (the one making the extra
    attack) carries ``nick``, the Bonus Action is left UNSPENT — the swing is
    part of the Attack action. Everything else is unchanged: the
    different-Light-weapon gate and ``bonus_action_available`` pre-condition
    in ``_is_offhand_attack_swing``, the ``offhand_attack_spent``
    once-per-turn cap (the SRD's own "only once per turn"), and the
    positive-ability-mod suppression on the swing's damage."""
    update: dict[str, bool] = {"offhand_attack_spent": True}
    if not _is_nick_weapon(weapon):
        update["bonus_action_available"] = False
    _update_combatant(live, actor_id, **update)
    return _current_actor(live)


# What pays for an ``attack`` intent's swing: the Attack action, or one of SRD
# 5.2's swings outside it — the Light property's extra attack, a Flurry of
# Blows strike, Martial Arts' Bonus Unarmed Strike, a construct's repeat
# (Spiritual Weapon: "As a Bonus Action on your later turns").
AttackFunding = Literal[
    "action", "light_offhand", "flurry", "martial_arts_bonus", "construct_bonus"
]


def _classify_attack_funding(
    current: Combatant,
    intent: PlayerIntent,
    weapon: Weapon | None,
    *,
    repeats_construct: bool = False,
) -> AttackFunding:
    """What pays for this ``attack`` intent's swing (``"action"`` for any other
    intent), in priority order:

    * ``"construct_bonus"`` — an attack repeating a live construct its actor
      owns (``repeats_construct``, from ``_repeated_construct``; the Bonus
      Action; ``_construct_attack_failure`` validates the repeat);
    * ``"light_offhand"`` — the Light property's extra attack with a different
      Light weapon (``_is_offhand_attack_swing``: the Bonus Action, or nothing
      with Nick);
    * ``"flurry"`` — an Unarmed Strike while a committed Flurry of Blows still
      owes strikes ("You can expend 1 Focus Point to make two Unarmed Strikes as
      a Bonus Action": the Focus Point and the Bonus Action already paid);
    * ``"martial_arts_bonus"`` — an Unarmed Strike with ``use_bonus_action`` by
      an attacker whose Martial Arts is active ("Bonus Unarmed Strike. You can
      make an Unarmed Strike as a Bonus Action.");
    * ``"action"`` — the Attack action.
    """
    if repeats_construct:
        return "construct_bonus"
    if _is_offhand_attack_swing(current, intent, weapon):
        return "light_offhand"
    if intent.intent_type != "attack" or intent.weapon_id != _UNARMED_STRIKE:
        return "action"
    if current.flurry_strikes_remaining > 0:
        return "flurry"
    if intent.use_bonus_action and _martial_arts_active(current):
        return "martial_arts_bonus"
    return "action"


def _consume_intent_budget(
    live: _LiveCombat,
    actor_id: str,
    current: Combatant,
    intent: PlayerIntent,
    cost: _ActionCost,
    funding: AttackFunding,
    weapon: Weapon | None,
) -> Combatant:
    """Spend what pays for ``intent`` and return the refreshed current actor
    (``current`` is a stale snapshot). A non-attack intent spends its classified
    Action / Bonus Action / Reaction; an attack, or what replaces one
    (``_economy_intent_type``), spends what ``funding`` names:
    the Attack action's soft-consume, the Light extra attack's Bonus Action
    (none with Nick), one owed Flurry strike, or the Bonus Action."""
    if _economy_intent_type(intent) != "attack":
        return _consume_action_budget(live, actor_id, cost, intent.intent_type)
    if funding == "action":
        refreshed = _consume_attack_budget(live, actor_id)
        if (replacing := _replaces_an_attack(intent)) is not None:
            live.attacks_replaced.setdefault(actor_id, set()).add(replacing)
        return refreshed
    if funding == "light_offhand":
        return _consume_offhand_attack_budget(live, actor_id, weapon)
    if funding == "flurry":
        _update_combatant(
            live, actor_id, flurry_strikes_remaining=current.flurry_strikes_remaining - 1
        )
    else:
        _update_combatant(live, actor_id, bonus_action_available=False)
    return _current_actor(live)


def _grant_flurry_strikes(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD 5.2 Monk's Focus: "Flurry of Blows. You can expend 1 Focus Point to
    make two Unarmed Strikes as a Bonus Action." Heightened Focus: "make three
    Unarmed Strikes with it instead of two." Called once the invocation is
    committed; the owed strikes are this turn's next Unarmed Strike attacks
    (``_classify_attack_funding``) and lapse at the monk's next turn start."""
    if (intent.feature_id, intent.activity_id) != _FLURRY_OF_BLOWS:
        return
    strikes = 3 if _HEIGHTENED_FOCUS in _granted_feature_slugs(_current_actor(live)) else 2
    _update_combatant(live, actor_id, flurry_strikes_remaining=strikes)


_ACTION_SURGE: Final = "action-surge"


def _grant_action_surge(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD 5.2 Action Surge: "On your turn, you can take one additional action,
    except the Magic action." Called once the invocation is committed; the
    extra action lapses at the fighter's next turn start."""
    if intent.feature_id != _ACTION_SURGE:
        return
    fighter = _current_actor(live)
    _update_combatant(
        live,
        actor_id,
        extra_actions_remaining=fighter.extra_actions_remaining + 1,
        action_surge_used_this_turn=True,
    )
