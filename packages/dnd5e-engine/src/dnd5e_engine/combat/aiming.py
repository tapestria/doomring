"""Which Activities an act has, how far it reaches, and whom or what it aims at."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from dnd5e_srd_data.schema.common import ActivationBlock, AttackActivity, AttackBlock
from dnd5e_srd_data.schema.item import ArmorCategory, Weapon
from dnd5e_srd_data.schema.monster import Monster, MonsterAction
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.activities.cast import delegate_cast
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.monster_actions import resolved_activities
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS, Teleport
from dnd5e_engine.combat.area_aiming import (
    _activities_affect_self,
    _activities_bear_effects,
    _activities_target_self,
    _area_plan,
    _area_source_id,
    _AreaPlan,
    _delegated_cast,
    _placed_area,
    _spell_is_self_or_targetless,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.feature_damage import CANTRIP_OF_THE_INVOCATIONS
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat, _PendingReaction
from dnd5e_engine.combat.names import _CARRIED_OUT_HERE, _FeatureInvocation
from dnd5e_engine.combat.roster import (
    _attuned_to,
    _class_levels,
    _features_in_force,
    _find_combatant,
    _granted_feature_slugs,
    _makes_death_saves,
    can_use_mastery,
)
from dnd5e_engine.combat.targeting import _occupied_cells, _within_5_ft
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import Ability, AreaTargeted
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import GridTopology, cell_id, parse_cell
from dnd5e_engine.spell_clauses import can_affect
from dnd5e_engine.spellcasting import (
    attack_count,
    cast_activities,
    cast_options,
    counted_activity,
    creatures_affected,
    damage_choices,
    lasting_emanation,
    lasting_ground,
    resistance_choices,
)
from dnd5e_engine.types.combat import Combatant, WornArmor
from dnd5e_engine.types.effects import EffectSource

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _repels(live: _LiveCombat, caster: Combatant, intent: PlayerIntent) -> bool:
    return (
        intent.intent_type == "cast_spell"
        and intent.spell_id == CANTRIP_OF_THE_INVOCATIONS
        and "repelling-blast" in _features_in_force(live, caster)
    )


def _synthesize_attack_from_weapon(weapon: Weapon) -> AttackActivity:
    """Build a base-weapon ``AttackActivity`` for a weapon with no
    activities of its own.

    A handful of magic weapons (frost-brand, flame-tongue, …) ship empty
    ``activities`` because their attack rides the base mundane weapon they
    enchant. A bare ``AttackActivity`` (empty ``attack.ability`` ⇒ the
    resolver picks the weapon's SRD default ability; empty ``damage.parts``
    with ``include_base=True`` ⇒ the handler rolls ``weapon.damage_parts``)
    is one melee/ranged swing dealing the weapon's own dice plus the
    governing-ability mod.
    """
    return AttackActivity(
        id=f"synth:{weapon.slug}",
        activation=ActivationBlock(type="action", value=1),
    )


def _wielded(weapon: Weapon, wielder: Combatant) -> Weapon:
    """``weapon`` as ``wielder`` swings it. SRD 5.2 Attunement: "Without
    becoming attuned to an item that requires Attunement, you gain only its
    nonmagical benefits". Unattuned, the weapon is the mundane weapon it is
    made from: no ``magical_bonus``, not magical, only the first of its own
    ``damage_parts`` (a part past the first is the item's magic), and its attacks
    keep their range and ability but lose their extra damage parts, attack bonus,
    critical overrides and riders; an activity that is not an attack (a rider the
    hit triggers, an ability the wielder activates) is dropped. A weapon left
    with no attack swings its base damage (``_synthesize_attack_from_weapon``).
    Its mastery property stays only if the wielder can use it
    (``can_use_mastery``)."""
    if weapon.mastery is not None and not can_use_mastery(wielder, weapon):
        weapon = weapon.model_copy(update={"mastery": None})
    if _attuned_to(weapon, wielder):
        return weapon
    attacks = [
        AttackActivity(
            id=activity.id,
            activation=ActivationBlock(type="action", value=1),
            range=activity.range,
            target=activity.target,
            attack=AttackBlock(ability=activity.attack.ability, type=activity.attack.type),
        )
        for activity in weapon.activities
        if isinstance(activity, AttackActivity)
    ]
    return weapon.model_copy(
        update={
            "magical_bonus": 0,
            "magical": False,
            "damage_parts": weapon.damage_parts[:1],
            "activities": attacks,
            "passive_effects": [],
        }
    )


def _help_stabilizes(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """SRD 5.2 Stabilizing a Character: "You can take the Help action to try to
    stabilize a creature with 0 Hit Points, which requires a successful DC 10 Wisdom
    (Medicine) check." The hand is laid on: within 5 feet, as for an attack."""
    return (
        intent.spell_id is None
        and _is_dying(live, intent.target_id)
        and _within_5_ft(live, actor_id, intent.target_id)
    )


# SRD 5.2 armor categories a creature can wear; a Shield is tracked
# separately (``Combatant.shield_equipped``). Keyed off the dataset's
# ``ArmorCategory`` so an unhandled category surfaces as a KeyError rather
# than a silently-dropped armor slug.
_BODY_ARMOR: Final[dict[ArmorCategory, WornArmor]] = {
    ArmorCategory.LIGHT: "light",
    ArmorCategory.MEDIUM: "medium",
    ArmorCategory.HEAVY: "heavy",
}
_MARTIAL_ARTS: Final = "martial-arts"


def _worn_armor(equipment: Sequence[str]) -> tuple[WornArmor | None, bool]:
    """Body armor category and Shield among ``equipment``: armor and Shields a
    host lists there are worn (the ``derive_sheet`` convention)."""
    loader = get_lib_loader()
    body: WornArmor | None = None
    shield = False
    for slug in equipment:
        armor = loader.get_armor(slug)
        if armor is None:
            continue
        if armor.armor_category == ArmorCategory.SHIELD:
            shield = True
        else:
            body = _BODY_ARMOR[armor.armor_category]
    return body, shield


def _martial_arts_active(c: Combatant) -> bool:
    """SRD 5.2 Martial Arts: "You gain the following benefits while you are
    unarmed or wielding only Monk weapons and you aren't wearing armor or
    wielding a Shield." The weapon half is checked per attack (``attack.py``);
    what the other hand holds is not modelled."""
    return (
        c.worn_armor is None
        and not c.shield_equipped
        and _MARTIAL_ARTS in _granted_feature_slugs(c)
    )


def _area_targets(
    live: _LiveCombat, actor: Combatant, intent: PlayerIntent, plan: _AreaPlan
) -> list[Combatant]:
    """The creatures an intent's area affects (SRD 5.2 §Areas of Effect).

    A template the engine can place is placed (``_placed_area``) and reported
    in an ``AreaTargeted``. A counted area whose creatures the intent names
    affects exactly those. A template the engine can't place (a ``wall``, a
    formula size) affects the named target only. An area that harms nobody before a
    later moment is reported, and nobody resolves it now.
    """
    alive = [c for c in live.initiative if c.is_alive]
    excluded = intent.excluded_target_ids or ()
    if plan.template is None:
        _LOGGER.warning(
            "aoe_template_unsupported type=%s size=%r — falling back to the named target",
            plan.activity.target.template.type,
            plan.activity.target.template.size,
        )
        return [c for c in alive if c.entity_id == intent.target_id and c.entity_id not in excluded]
    by_id = {c.entity_id: c for c in alive}
    if not plan.places_template:
        return [by_id[i] for i in plan.named_ids if i in by_id and i not in excluded]
    area = _placed_area(live, actor, intent, plan, plan.template)
    _emit(
        live,
        AreaTargeted(
            actor_id=actor.entity_id,
            source_id=_area_source_id(intent),
            shape=area.shape,
            size_ft=area.size_ft,
            origin=area.origin,
            direction=area.direction,
            affected_ids=list(area.affected_ids),
            excluded_ids=list(area.spared_ids),
        ),
    )
    return [] if plan.harms_later else [by_id[i] for i in area.affected_ids]


# ── Teleporting (SRD 5.2 Teleportation) ─────────────────────────────────────


def _teleport_of(intent: PlayerIntent, activities: Sequence[Any]) -> Teleport | None:
    """The teleport an intent makes: a spell's own, that of the spell an item
    casts (Cape of the Mountebank), or a feature's."""
    if intent.intent_type == "use_feature":
        return TELEPORT_FEATURES.get(intent.feature_id or "")
    if intent.intent_type == "cast_spell":
        return TELEPORT_SPELLS.get(intent.spell_id or "")
    delegated = _delegated_cast(intent, activities)
    return TELEPORT_SPELLS.get(delegated[0].slug) if delegated is not None else None


def _companion_cell(live: _LiveCombat, travelers: Collection[str], destination: str) -> str | None:
    """The space next to ``destination`` a companion arrives in: the first free
    one in a fixed order."""
    taken = {destination, *_occupied_cells(live, exclude=travelers)}
    near = _grid_cells_by_distance(live.topology, destination, 5)
    return next((cell for cell in near if cell not in taken), None)


def _activity_item_use_cost(item_slug: str, activity: Any) -> int:
    """Positive literal ``itemUses`` cost of ONE activity.

    Symbolic or negative targets (``-3d4``, ``-@item.uses.spent``,
    ``@item.uses.max``) are recharge/whole-pool semantics, not a spend
    cost — skipped, never coerced.
    """
    cost = 0
    for target in activity.consumption.targets:
        if target.type != "itemUses":
            continue
        try:
            value = int(str(target.value).strip())
        except ValueError:
            _LOGGER.info("item_charge_target_symbolic slug=%s value=%r", item_slug, target.value)
            continue
        if value > 0:
            cost += value
    return cost


def _literal_int(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _item_charge_activity(item: Any, activity_id: str | None) -> Any | None:
    """The activity ``_item_charge_cost`` prices for this intent: the
    explicitly selected activity, else the first consuming activity
    (Foundry activities are alternative invocations, never a batch).

    Shared with charge-scaling validation so the cost and the scaling
    ceiling are always evaluated against the SAME activity.
    """
    if activity_id:
        for activity in item.activities:
            if activity.id == activity_id:
                return activity
        return None
    consuming = [
        activity for activity in item.activities if _activity_item_use_cost(item.slug, activity) > 0
    ]
    if len(consuming) > 1:
        _LOGGER.warning(
            "item_charge_ambiguous_activity slug=%s charging_first_of=%d",
            item.slug,
            len(consuming),
        )
    return consuming[0] if consuming else None


def _grid_cells_by_distance(topology: GridTopology, origin: str, radius_ft: int) -> list[str]:
    """Every valid cell within ``radius_ft`` of ``origin`` (Chebyshev), nearest
    first, ties broken by row, then column: a fixed scan order, so the same
    combat always places a summon in the same space."""
    col, row = parse_cell(origin)
    reach = radius_ft // topology.cell_size_ft
    ranked = sorted(
        (distance, r, c)
        for r in range(row - reach, row + reach + 1)
        for c in range(col - reach, col + reach + 1)
        if topology.is_valid_cell(cid := cell_id(c, r))
        and (distance := topology.distance_ft(origin, cid) or 0) <= radius_ft
    )
    return [cell_id(c, r) for _, r, c in ranked]


def _stat_block_action(
    stat_block_slug: str | None, action_id: str | None
) -> tuple[Monster, MonsterAction] | None:
    """Stat block ``stat_block_slug`` and its action ``action_id``, or ``None``
    when either is missing."""
    if not stat_block_slug or not action_id:
        return None
    monster = get_lib_loader().get_monster(stat_block_slug)
    if monster is None:
        return None
    action = next((a for a in monster.actions if a.slug == action_id), None)
    return None if action is None else (monster, action)


def _cast_or_item_activities(intent: PlayerIntent, spell: Spell) -> list[Any]:
    """The activities of ``spell`` a cast resolves, or the item's that casts it."""
    if intent.intent_type == "cast_spell":
        return list(cast_activities(spell, intent.activity_id))
    item = get_lib_loader().get_item(intent.item_id or "")
    return _item_activities(item, intent.activity_id) if item is not None else []


def _item_reach_ft(item: Any, activity: Any) -> int | None:
    """How far a use of ``item`` reaches; ``None`` where its data gives no distance. SRD
    5.2 Potions: "administer it to another creature within 5 feet"; a weapon's further
    power goes with a hit."""
    template = getattr(activity.target, "template", None)
    if activity.range.units == "ft":
        return _literal_int(str(activity.range.value or ""))
    if template is not None and template.type:
        return None
    used_up = item.uses is not None and item.uses.auto_destroy
    on_another = activity.range.units == "self" and (used_up or item.item_kind == "weapon")
    return 5 if activity.range.units == "touch" or on_another else None


def _is_dying(live: _LiveCombat, entity_id: str | None) -> bool:
    """Whether somebody can be made Stable: a creature that makes death saves, with 0 Hit
    Points, neither dead nor Stable. Any other dies at 0 Hit Points."""
    target = _find_combatant(live, entity_id) if entity_id else None
    return (
        target is not None
        and _makes_death_saves(target)
        and target.is_alive
        and live.tracked_hp.get(target.entity_id, target.hp_current) <= 0
        and not DeathSaveState.from_dict(target.death_saves or {}).is_stable
    )


def _stabilizes(intent: PlayerIntent) -> bool:
    """SRD 5.2 Spare the Dying: "Choose a creature within range that has 0 Hit Points
    and isn't dead. The creature becomes Stable"; Healer's Kit: "you can expend one of
    its uses to stabilize an Unconscious creature that has 0 Hit Points"."""
    return (intent.intent_type == "cast_spell" and intent.spell_id == "spare-the-dying") or (
        intent.intent_type == "use_item" and intent.item_id == "healers-kit"
    )


def _spell_cast_by(intent: PlayerIntent) -> Spell | None:
    """The spell a ``cast_spell`` intent names; ``None`` for any other intent and
    for an id nothing has."""
    if intent.intent_type != "cast_spell":
        return None
    return get_lib_loader().get_spell(intent.spell_id or "")


def _spell_from_item(intent: PlayerIntent) -> Spell | None:
    """The spell a ``use_item`` casts (``_delegated_cast``); ``None`` for any other intent
    and for an item that casts none."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    if item is None:
        return None
    delegated = _delegated_cast(intent, _item_activities(item, intent.activity_id))
    return delegated[0] if delegated is not None else None


# What an item's text leaves of a spell's options, by name. SRD 5.2 Potion of
# Diminution: "you gain the 'reduce' effect of the Enlarge/Reduce spell".
_ITEM_SPELL_OPTIONS: Final = {
    "potion-of-diminution": "Reduced",
    "potion-of-growth": "Enlarged",
}


def _spell_option_of(intent: PlayerIntent) -> str | None:
    """Which of ``cast_options`` a cast takes, by the caster or from an item."""
    if intent.intent_type == "cast_spell":
        return intent.activity_id
    fixed = _ITEM_SPELL_OPTIONS.get(intent.item_id or "")
    spell = _spell_from_item(intent) if fixed else None
    if spell is None:
        return intent.spell_option_id
    return next(option.id for option in cast_options(spell) if option.name == fixed)


def _with_the_resistance_chosen(activity: Any, intent: PlayerIntent) -> Any:
    """The activity without the Resistances that weren't asked for."""
    resistances = _resistances_offered(intent)
    others = {effect for kind, effect in resistances.items() if kind != intent.damage_type}
    if not others:
        return activity
    kept = [ref for ref in activity.effects if ref.id not in others]
    return activity.model_copy(update={"effects": kept})


def _resistances_offered(intent: PlayerIntent) -> dict[str, str]:
    """``resistance_choices`` of the item a ``use_item`` names."""
    item = get_lib_loader().get_item(intent.item_id or "")
    return resistance_choices(item) if intent.intent_type == "use_item" and item else {}


def _chosen_spell_damage(intent: PlayerIntent) -> dict[str, str]:
    """``ActivityResolutionContext.damage_type_choices`` for a spell whose caster chooses
    the type (``damage_choices``)."""
    spell = _spell_cast_by(intent) or _spell_from_item(intent)
    if spell is None or intent.damage_type is None or not damage_choices(spell):
        return {}
    return {activity.id: str(intent.damage_type) for activity in spell.activities}


def _asked_level(asked: PlayerIntent | _PendingReaction, spell: Spell) -> int:
    """The level to cast ``spell`` at: the one asked for, else its own."""
    return asked.slot_level if asked.slot_level is not None else spell.level


@dataclass
class _ResolvedActivities:
    """The typed-entity fetch result for an intent: the activities the resolver
    will walk, plus the ancillary carriers (cast spell, weapon, spellcasting
    ability, the owner's passive effects) the context builder needs."""

    activities: list[Any]
    cast_spell: Spell | None
    fetched_weapon: Weapon | None
    spellcasting_ability: str | None
    source_passive_effects: list[Any]
    # The entity ``source_passive_effects`` belong to.
    effect_source: EffectSource | None = None
    # A Character's item use: every spellcasting ability the user has
    # (``build_activity_context``'s ``item_user_abilities``). None otherwise.
    item_user_abilities: tuple[str, ...] | None = None
    # Any creature's item use: ``_item_spell_modifier``. None otherwise.
    item_spell_modifier: int | None = None


def _resolve_caster_spellcasting_ability(caster: Combatant) -> str | None:
    """SRD 5.2 §Spellcasting — the ability that governs a caster's spell
    attacks and save DCs is a per-CLASS mapping (cleric -> wis, wizard -> int,
    druid -> wis, ...), read from the class doc's ``spellcasting.ability``:
    ``class_slug``'s, else the first of its other classes that has one (a
    Rogue 3 / Cleric 2 casts with Wisdom). Returns ``None`` when no class of
    the caster's is known to the lib and has a spellcasting ability — callers
    fall back to the legacy flat approximation in that case, and a spell that
    reads the modifier itself is refused (``_unresolvable_formula_failure``)."""
    loader = get_lib_loader()
    for class_slug in (caster.class_slug, *_class_levels(caster)):
        cls = loader.get_class(class_slug) if class_slug else None
        if cls is not None and cls.spellcasting.ability:
            return cls.spellcasting.ability
    return None


def _spellcasting_ability_for(caster: Combatant, spell_slug: str) -> str | None:
    """The ability ``caster`` casts ``spell_slug`` with: its own entry in
    ``Combatant.spell_abilities`` (SRD 5.2 Magic Initiate: "Intelligence,
    Wisdom, or Charisma is your spellcasting ability for this feat's spells";
    a species' lineage or legacy spells say the same), else its class's
    (``_resolve_caster_spellcasting_ability``)."""
    return caster.spell_abilities.get(spell_slug) or _resolve_caster_spellcasting_ability(caster)


def _spellcasting_abilities_of(user: Combatant) -> tuple[str, ...]:
    """Every spellcasting ability ``user`` has, each once: each class's, in the
    order the classes were taken, then each feat spell's (``spell_abilities``).
    SRD 5.2 Spells Cast from Items reads the user's spellcasting ability for a
    spell an item casts."""
    loader = get_lib_loader()
    found: list[str] = []
    for class_slug in _class_levels(user):
        cls = loader.get_class(class_slug)
        if cls is not None and cls.spellcasting.ability:
            found.append(cls.spellcasting.ability)
    found.extend(user.spell_abilities.values())
    return tuple(dict.fromkeys(found))


def _item_spell_modifier(user: Combatant) -> int:
    """The spellcasting ability modifier ``user`` adds to a spell an item
    casts. SRD 5.2 Spells Cast from Items: "If the user doesn't have a
    spellcasting ability, their spellcasting ability modifier is +0 for the
    item". The best of a character's (``_spellcasting_abilities_of``), or a
    monster's own."""
    abilities = (
        _spellcasting_abilities_of(user)
        if user.entity_type == "Character"
        else (user.spellcasting_ability,)
    )
    return max((ability_modifier_of(user, cast("Ability", a)) for a in abilities if a), default=0)


# What the data ships with no activation and a swing never fires, as (weapon, Foundry
# activity id): follow-ups of an action of their own. SRD 5.2 Staff of Power and Staff
# of the Magi, Retributive Strike: "You can take a Magic action to break the staff over
# your knee or against a solid surface"; Thunderous Greatclub, Earthquake: "As a Magic
# action, you can strike the weapon against the ground".
_NOT_SWING_RIDERS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("staff-of-power", "3CrTUVjWDAG17HYK"),
        ("staff-of-the-magi", "214FXhkTH9yenAGw"),
        ("thunderous-greatclub", "4bCa4M3YWvFBx4Hz"),
        ("thunderous-greatclub", "hCBV3X0BsH2JPEJr"),
        ("thunderous-greatclub", "yLcHX3mcjhGVnbPj"),
    }
)
# SRD 5.2 Mace of Disruption: "When you hit a Fiend or an Undead with this magic weapon".
_RIDES_ON_ONLY: Final = {"mace-of-disruption": frozenset({"fiend", "undead"})}


def _rides_the_swing(weapon: Weapon, activity: Any, target_type: str | None) -> bool:
    """Whether an ``attack`` with this activity's weapon fires it. SRD 5.2
    §Making an Attack: the swing fires the weapon's attack and what every hit
    brings about, which carries no activation of its own (a Mace of
    Disruption's save). Any other activity the wielder activates (a Trident of
    Fish Command's Dominate Beast, a Mace of Terror's Wave of Terror) is a use
    of the item, priced and charged through ``use_item``; so is what a hit
    lets the wielder spend a charge or a daily use on (Staff of Withering: "you
    can expend 1 charge"), and so are the ``_NOT_SWING_RIDERS``."""
    if (weapon.slug, activity.id) in _NOT_SWING_RIDERS:
        return False
    only = _RIDES_ON_ONLY.get(weapon.slug)
    if only is not None and activity.kind != "attack" and (target_type or "").lower() not in only:
        return False
    return activity.kind == "attack" or not (
        activity.activation.type or activity.consumption.targets
    )


# Which attack a swing makes with a weapon of several, by name; every other weapon's
# first. SRD 5.2 Mace of Smiting: "The bonus increases to +3 when you use the weapon to
# attack a Construct"; Dwarven Thrower: "When you hit with a ranged attack using this
# weapon".
_ATTACK_ON_A_CONSTRUCT: Final = {"mace-of-smiting": "Attack Construct"}
_THROWN_ATTACK: Final = {"dwarven-thrower": "Throw"}


def _swung_activities(weapon: Weapon, target_type: str | None, *, thrown: bool) -> list[Any]:
    """What one swing of ``weapon`` resolves: one attack, since the attacks of a weapon
    with several are alternatives (the Rod of Lordly Might's buttons), and what rides on
    it (``_rides_the_swing``)."""
    riding = [a for a in weapon.activities if _rides_the_swing(weapon, a, target_type)]
    attacks = [a for a in riding if a.kind == "attack"]
    wanted = _THROWN_ATTACK.get(weapon.slug) if thrown else None
    if (target_type or "").lower() == "construct":
        wanted = _ATTACK_ON_A_CONSTRUCT.get(weapon.slug)
    chosen = next((a for a in attacks if a.name == wanted), attacks[0] if attacks else None)
    return [a for a in riding if a.kind != "attack" or a is chosen]


def _item_activities(item: Any, activity_id: str | None) -> list[Any]:
    """The activities a ``use_item`` of ``item`` resolves: the one
    ``activity_id`` selects, else the one ``_item_charge_activity`` charges,
    so no activity fires that was never paid for (a Wand of Binding's Hold
    Person beside the Hold Monster its charges bought). An item with no
    charge-consuming activity resolves all of them."""
    if activity_id:
        return [a for a in item.activities if a.id == activity_id]
    charged = _item_charge_activity(item, None)
    return [charged] if charged is not None else list(item.activities)


def _resolve_intent_activities(
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
    caster: Combatant,
    *,
    stat_block_slug: str | None = None,
    target_type: str | None = None,
    thrown: bool = False,
) -> _ResolvedActivities:
    """Fetch the typed entity for the intent's kind from the lib loader and
    collect the activities the resolver will walk.
    ``stat_block_slug`` is the stat block an ``attack`` naming
    ``stat_block_action_id`` swings from (``_current_stat_block_slug``);
    ``target_type`` the creature type of a cast's or a swing's target, once it is known;
    ``thrown`` says that the target is beyond a swing's reach."""
    cast_spell: Spell | None = None
    fetched_weapon: Weapon | None = None
    activities: list[Any] = []
    spellcasting_ability: str | None = None
    # The owner entity's PassiveEffect definitions, threaded into the context so
    # an activity's effect riders (``activity.effects[].id``) resolve to a runtime
    # ActiveEffect: Foundry's ``AppliedEffectField`` id points into the parent
    # document's ``effects``, so a spell, an item and a feature (Rage) each supply
    # their own. Empty for kinds with no rider source.
    source_passive_effects: list[Any] = []
    effect_source: EffectSource | None = None
    item_user_abilities: tuple[str, ...] | None = None
    item_spell_modifier: int | None = None
    if intent.intent_type == "attack" and intent.weapon_id:
        fetched_weapon = get_lib_loader().get_weapon(intent.weapon_id)
        if fetched_weapon is not None:
            fetched_weapon = _wielded(fetched_weapon, caster)
            activities = _swung_activities(fetched_weapon, target_type, thrown=thrown)
            # SRD §Weapon Attacks — most mundane weapons ship the AttackActivity
            # on ``Weapon.activities``; a handful of magic weapons whose attack
            # rides their base weapon ship empty activities. Synthesize one from
            # the weapon's ``damage_parts`` so a swing still resolves.
            if not fetched_weapon.activities:
                activities = [_synthesize_attack_from_weapon(fetched_weapon)]
    elif intent.intent_type == "attack" and intent.stat_block_action_id:
        # A stat-block command (C21): one swing of an action on the actor's current
        # stat block, riders included, as a monster's own turn resolves it
        # (``_stat_block_attack_failure`` has already vetted the action).
        found = _stat_block_action(stat_block_slug, intent.stat_block_action_id)
        activities = resolved_activities(found[1]) if found is not None else []
    elif intent.intent_type == "cast_spell" and intent.spell_id:
        cast_spell = get_lib_loader().get_spell(intent.spell_id)
        if cast_spell is not None:
            activities = cast_activities(cast_spell, intent.activity_id, target_type=target_type)
            source_passive_effects = list(cast_spell.passive_effects)
            effect_source = EffectSource(kind="spell", id=cast_spell.slug, name=cast_spell.name)
            # SRD 5.2 §Spellcasting — the real class->ability mapping
            # (cleric -> wis, wizard -> int, ...), read off the caster's own
            # class doc, unless the spell has its own (Magic Initiate). ``None``
            # (unknown class / non-caster class) falls back to the legacy flat
            # approximation in ``build_context.py``.
            spellcasting_ability = _spellcasting_ability_for(caster, intent.spell_id)
    elif intent.intent_type == "use_item" and intent.item_id:
        # An item (potion, scroll, wand) may carry its own activities — most often a
        # ``CastActivity`` that delegates to a referenced spell. Fetch the
        # typed item and resolve its activities directly. ``get_item`` spans
        # Item/Weapon/Armor/MagicItem, all of which inherit ``activities``.
        fetched_item = get_lib_loader().get_item(intent.item_id)
        if fetched_item is not None:
            source_passive_effects = list(fetched_item.passive_effects)
            effect_source = EffectSource(kind="item", id=fetched_item.slug, name=fetched_item.name)
            activities = [
                _with_the_resistance_chosen(activity, intent)
                for activity in _item_activities(fetched_item, intent.activity_id)
            ]
            item_spell_modifier = _item_spell_modifier(caster)
            # SRD 5.2 Spells Cast from Items: a spell the item casts uses the
            # user's spellcasting ability. A monster's or an NPC's item use
            # keeps its stat-block-derived numbers.
            if caster.entity_type == "Character":
                item_user_abilities = _spellcasting_abilities_of(caster)
    elif intent.feature_id:
        # USE_FEATURE — the feature was already resolved to its single concrete
        # activity (repertoire gate + single-activity validation) above, BEFORE
        # any action-economy budget was consumed. A rejected / no-op feature
        # returned early there; reaching here means ``feature_invocation`` holds
        # the resolved activity + its PassiveEffect riders.
        assert feature_invocation is not None
        # A Rage extension or a Wild Shape leave resolves nothing: the Rage it
        # extends is already on the caster, and the form's end is committed. Nor
        # does what the orchestrator carries out itself (``_CARRIED_OUT_HERE``).
        activities = (
            []
            if feature_invocation.extends_rage
            or feature_invocation.leaves_form
            or (intent.feature_id, feature_invocation.activities[0].id) in _CARRIED_OUT_HERE
            else feature_invocation.activities
        )
        source_passive_effects = feature_invocation.passive_effects
        effect_source = feature_invocation.effect_source
        spellcasting_ability = feature_invocation.spellcasting_ability
    return _ResolvedActivities(
        activities=activities,
        cast_spell=cast_spell,
        fetched_weapon=fetched_weapon,
        spellcasting_ability=spellcasting_ability,
        source_passive_effects=source_passive_effects,
        effect_source=effect_source,
        item_user_abilities=item_user_abilities,
        item_spell_modifier=item_spell_modifier,
    )


def _cast_or_item_request(intent: PlayerIntent) -> PlayerIntent | None:
    """``intent`` when it casts a spell or uses an item, a readied spell as the
    cast it holds (SRD 5.2 Ready: "you cast it as normal"); ``None`` for every
    other intent."""
    if intent.intent_type == "ready" and intent.spell_id:
        return intent.model_copy(update={"intent_type": "cast_spell"})
    return intent if intent.intent_type in ("cast_spell", "use_item") else None


def _swings_a_weapon(activity: Any) -> bool:
    """Whether a spell's activity is an attack whose damage is the weapon's own.
    SRD 5.2 True Strike: "you make one attack with the weapon used in the
    spell's casting"; resolved without one it would hit for nothing."""
    return (
        isinstance(activity, AttackActivity)
        and activity.damage.include_base
        and not activity.damage.parts
    )


def _item_cast_level_override(intent: PlayerIntent) -> int | None:
    """The forced cast level a ``use_item`` charges_to_spend request implies
    for the ``cast`` activity being charged, or ``None`` when no override
    applies (no charges_to_spend, or the charged activity doesn't delegate a
    cast).

    SRD §Casting a Spell at a Higher Level — the extra charges spent above
    the wrapper's own base cost fund a level bump: ``base_level + (requested
    - base_cost)``. ``base_level`` is the wrapper's own ``spell.level``
    override (never the referenced spell's base level — a scroll/wand casts
    AT its own printed level by default); ``base_cost`` is the SAME
    itemUses cost ``_item_charge_gate`` priced this invocation against.

    C2/M2: reuses ``_item_charge_activity`` directly (via a fresh
    ``get_lib_loader().get_item`` lookup) instead of a private
    re-implementation of its selection rule, so the level override and the
    charge gate can never disagree on which activity is being charged.
    """
    if intent.intent_type != "use_item" or intent.charges_to_spend is None or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    if item is None:
        return None
    activity = _item_charge_activity(item, intent.activity_id)
    if activity is None or getattr(activity, "kind", "") != "cast":
        return None
    base_level = activity.spell.level
    if base_level is None:
        return None
    # M2: no ``or 1`` fallback — after I1/I3 this path only ever reaches a
    # "cast" kind activity with a positive itemUses cost, so
    # ``_activity_item_use_cost``'s value is used as-is and can never
    # disagree with what ``_resolve_charge_request`` priced.
    base_cost = _activity_item_use_cost(item.slug, activity)
    return int(base_level) + (intent.charges_to_spend - base_cost)


def _what_was_cast(
    intent: PlayerIntent,
    activities: Sequence[Any],
    cast_spell: Spell | None,
    actx: ActivityResolutionContext | None,
) -> tuple[Spell | None, ActivityResolutionContext | None]:
    """``cast_spell`` and its context, or the spell with an area that lasts (Spirit
    Guardians, Web) that the item used casts, in the item's: its level and its DC."""
    delegated = _delegated_cast(intent, activities)
    if delegated is None or actx is None:
        return cast_spell, actx
    if lasting_emanation(delegated[0]) is None and lasting_ground(delegated[0]) is None:
        return cast_spell, actx
    return delegate_cast(activities[0], actx) or (cast_spell, actx)


def _counted_cast(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> tuple[Any, int] | None:
    """The count-bearing activity (``spellcasting.counted_activity``) a cast
    resolves and how many creatures it affects, or ``None`` when there is none.

    A ``cast_spell`` reads ``activities`` at its slot level, else the spell's
    own. An item's one ``cast`` (``_delegated_cast``) reads the delegated
    spell's activities at the level ``resolve_cast`` casts it: the level its
    extra charges buy (``_item_cast_level_override``), else the item's printed
    level, else the spell's own."""
    cast = _spell_and_level(intent, activities, cast_spell)
    if cast is None:
        return None
    spell, cast_level = cast
    direct = intent.intent_type == "cast_spell"
    activity = counted_activity(spell, activities if direct else spell.activities)
    if activity is None:
        return None
    return activity, creatures_affected(spell, activity, cast_level=cast_level)


def _spell_and_level(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> tuple[Spell, int] | None:
    """The spell an intent casts and the level it is cast at
    (``_counted_cast``), or ``None``."""
    if intent.intent_type == "cast_spell" and cast_spell is not None:
        return cast_spell, _asked_level(intent, cast_spell)
    delegated = _delegated_cast(intent, activities)
    if delegated is None:
        return None
    spell, printed_level = delegated
    override = _item_cast_level_override(intent)
    if override is not None:
        return spell, override
    return spell, printed_level if printed_level is not None else spell.level


def _attacks_of_cast(
    caster: Combatant, intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> int | None:
    """How many attack rolls the cast makes, for a spell of several beams or
    rays (``spellcasting.attack_count``)."""
    cast = _spell_and_level(intent, activities, cast_spell)
    if cast is None:
        return None
    spell, cast_level = cast
    return attack_count(spell, cast_level=cast_level, caster_level=caster.character_level)


def _strikes_simultaneously(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> bool:
    """Whether a cast is a volley whose darts all land at once. SRD 5.2 Magic
    Missile: "The darts all strike simultaneously, and you can direct them to
    hit one creature or several."

    The dataset holds that sentence as text only. What it does hold is the
    shape: a count that grows with the cast level on a ``damage`` activity,
    which rolls no attack and lands on every target with one shared roll. Of the
    bundled spells only Magic Missile has it, cast from a slot or an item."""
    counted = _counted_cast(intent, activities, cast_spell)
    return counted is not None and counted[0].kind == "damage"


def _count_scaled_targets(
    live: _LiveCombat,
    caster: Combatant,
    intent: PlayerIntent,
    activities: list[Any],
    cast_spell: Spell | None,
) -> list[Combatant] | None:
    """Expand the target list for a cast whose resolving activity carries a
    ``target.affects.count`` (Foundry roll-data, ``@item.level`` = cast level;
    SRD 5.2 Magic Missile: "The spell creates one more dart for each spell slot
    level above 1.").

    The validation half (named ids exist, count doesn't exceed the resolved N)
    already ran in ``_over_count_targets_failure`` BEFORE the slot gate — this is a
    pure expander with NO rejection branch. Returns ``None`` when not applicable
    (not a cast / no count-bearing activity / not a creature count) so the caller
    falls through to the plain ``target_id`` lookup. An item that casts a
    count-bearing spell expands the same way (``_counted_cast``).

    A spell of several beams or rays aims them in the order the targets are
    named, starting over when there are more of them. SRD 5.2 Scorching Ray:
    "You can hurl them at one target within range or at several."
    """
    attacks = _attacks_of_cast(caster, intent, activities, cast_spell)
    if attacks is not None:
        aimed = _named_targets(live, intent)
        return [aimed[i % len(aimed)] for i in range(attacks)] if aimed else []
    counted = _counted_cast(intent, activities, cast_spell)
    if counted is None:
        return None
    activity, n = counted
    targets = _named_targets(live, intent)
    # Magic Missile's darts go round the named creatures in turn until none is left, as
    # beams do: one shared damage roll, applied once per dart.
    if targets and activity.kind == "damage":
        return [targets[i % len(targets)] for i in range(n)]
    return targets


def _named_ids(intent: PlayerIntent) -> list[str]:
    if intent.target_ids:
        return list(intent.target_ids)
    return [intent.target_id] if intent.target_id else []


def _named_targets(live: _LiveCombat, intent: PlayerIntent) -> list[Combatant]:
    by_id = {c.entity_id: c for c in live.initiative}
    return [by_id[i] for i in _named_ids(intent) if i in by_id]


def _resolve_targets(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    activities: list[Any],
    cast_spell: Spell | None,
) -> list[Combatant]:
    """SRD §Areas of Effect / §Range: Self — resolve the target list. An
    intent whose activities carry an area resolves through ``_area_targets``
    (the creatures in the template's cells with line of effect from its point
    of origin that the area affects; the named target for a template it
    cannot place). Otherwise the named target is used, defaulting to the
    caster for an effect-bearing self/targetless buff or a self-targeting
    feature. A count-bearing activity (Magic Missile darts) expands via
    ``_count_scaled_targets`` in place of the plain ``target_id`` lookup."""
    targets: list[Combatant]
    plan = _area_plan(intent, activities)
    if plan is not None:
        targets = _area_targets(live, current, intent, plan)
    else:
        expanded = _count_scaled_targets(live, current, intent, activities, cast_spell)
        targets = (
            expanded
            if expanded is not None
            else [c for c in live.initiative if c.entity_id == intent.target_id]
        )
        # A feature activity whose own text names no other creature (Second
        # Wind: "you ... regain Hit Points") affects its user, whatever
        # ``target_id`` names.
        if intent.feature_id and activities and _activities_target_self(activities):
            targets = [current]
        # So does what an item does to its user alone: a Periapt of Health's Hit Points,
        # Boots of Levitation, a Staff of Power's Retributive Strike ("you take Force
        # damage").
        if intent.intent_type == "use_item" and _activities_affect_self(activities):
            targets = [current]
        # SRD §Range: Self — an effect-bearing self/targetless buff (Shield,
        # Mirror Image, Disguise Self) names no foe, so the named-target filter
        # above yields []. Its riders would then apply to nobody and the buff
        # would silently do nothing. Default the target to the caster. AoE
        # (handled above) and single-target casts (target_id present) are
        # untouched.
        if (
            not targets
            and intent.intent_type == "cast_spell"
            and _activities_bear_effects(activities)
            and _spell_is_self_or_targetless(cast_spell, intent.target_id)
        ):
            targets = [current]
        # A spell with range Self that has no area heals or guards its caster, from an
        # item too (False Life, Shield).
        cast = cast_spell or _spell_from_item(intent)
        if (
            not targets
            and cast is not None
            and cast.range.units == "self"
            and not any(a.kind in ("attack", "damage", "save") for a in cast.activities)
        ):
            targets = [current]
    # SRD 5.2 Calm Emotions: "Each Humanoid in a 20-foot-radius Sphere".
    return [target for target in targets if can_affect(_whose_text(intent), target)]


def _whose_text(intent: PlayerIntent) -> str:
    """The slug of the spell or item whose text says whom ``intent`` can affect."""
    spell = _spell_cast_by(intent) or _spell_from_item(intent)
    return spell.slug if spell is not None else intent.item_id or ""


def _willing_ids(
    intent: PlayerIntent, current: Combatant, activities: Sequence[Any]
) -> frozenset[str]:
    """Who chooses to fail the saves of ``intent``: those it names, and the caster of a
    spell that hurts nobody on itself alone. SRD 5.2 Potion of Growth: "you gain the
    'enlarge' effect", no save asked."""
    spell = _spell_cast_by(intent) or _spell_from_item(intent)
    itself = (
        spell is not None
        and set(_named_ids(intent)) <= {current.entity_id}
        and _area_plan(intent, activities) is None
        and not any(getattr(getattr(a, "damage", None), "parts", None) for a in spell.activities)
    )
    return frozenset(intent.willing_target_ids) | ({current.entity_id} if itself else set())


def _leveled_spell_of(current: Combatant, intent: PlayerIntent) -> bool:
    """Whether ``intent`` casts a spell of level 1 or higher."""
    loader = get_lib_loader()
    if intent.intent_type == "ready":
        spell = loader.get_spell(intent.spell_id or "")
    elif intent.intent_type == "cast_spell":
        spell = _resolve_intent_activities(intent, None, current).cast_spell
    elif intent.intent_type == "use_item":
        # An item holds its spell in a ``cast`` activity, at its own printed level.
        for activity in _resolve_intent_activities(intent, None, current).activities:
            if activity.kind == "cast":
                held = loader.get_spell_by_uuid(activity.spell.uuid)
                if held is not None and (activity.spell.level or held.level) > 0:
                    return True
        return False
    else:
        return False
    return spell is not None and spell.level > 0
