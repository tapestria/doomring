"""An act of a fight: who does what to whom, what it costs, and why it is refused."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal

from dnd5e_srd_data.schema.common import Activity
from dnd5e_srd_data.schema.item import Weapon
from dnd5e_srd_data.schema.monster import MonsterAction

from dnd5e_engine.areas import AreaAim
from dnd5e_engine.combat.intents import (
    BrutalStrikeEffect,
    GrantedDie,
    OfferTrigger,
    PlayerIntent,
)
from dnd5e_engine.combat.live_state import LastingArea
from dnd5e_engine.combat.roster import Hold
from dnd5e_engine.creature.resources import SlotPool
from dnd5e_engine.events import ConditionType, DamageType

# ── Refusals ────────────────────────────────────────────────────────────────


class RefusalReason(StrEnum):
    """Every reason of ``IntentRejectedError``, ``CastFailed``, ``AttackFailed``
    and ``MoveFailed``."""

    ACTION_UNAVAILABLE = "action_unavailable"
    ACTIVITY_NOT_SELECTED = "activity_not_selected"
    ACTOR_DEAD = "actor_dead"
    ACTOR_INCAPACITATED = "actor_incapacitated"
    ACTOR_NOT_IN_INITIATIVE = "actor_not_in_initiative"
    ALREADY_MOVED = "already_moved"
    BLOCKED_PATH = "blocked_path"
    COMBAT_ENDED = "combat_ended"
    COMPONENTS_MISSING = "components_missing"
    CONCENTRATION_BLOCKED = "concentration_blocked"
    COUNTERED = "countered"
    FEATURE_NOT_GRANTED = "feature_not_granted"
    FRIGHTENED = "frightened"
    INSUFFICIENT_MOVEMENT = "insufficient_movement"
    INVALID_CHARGE_SPEND = "invalid_charge_spend"
    INVALID_DAMAGE_TYPE = "invalid_damage_type"
    INVALID_FORM = "invalid_form"
    INVALID_SLOT_LEVEL = "invalid_slot_level"
    INVALID_WEAPON = "invalid_weapon"
    KNOCK_OUT_NOT_MELEE = "knock_out_not_melee"
    LEVELED_SPELL_CAST = "leveled_spell_cast"
    NO_ACTION_ECONOMY = "no_action_economy"
    NO_ATTACK = "no_attack"
    NO_ATTACK_ACTION = "no_attack_action"
    NO_CHARGES_REMAINING = "no_charges_remaining"
    NO_FEATURE_ACTIVITY = "no_feature_activity"
    NO_GRANTED_DIE = "no_granted_die"
    NO_LEGENDARY_ACTION = "no_legendary_action"
    NO_LEGENDARY_RESISTANCE = "no_legendary_resistance"
    NO_QUALIFYING_HIT = "no_qualifying_hit"
    NO_SLOT = "no_slot"
    NO_SPELLCASTING = "no_spellcasting"
    NO_STRENGTH_ATTACK = "no_strength_attack"
    NO_USES_REMAINING = "no_uses_remaining"
    NOT_ACTOR_TURN = "not_actor_turn"
    NOT_ADJACENT = "not_adjacent"
    NOT_AN_ACTION_SPELL = "not_an_action_spell"
    NOT_ATTUNED = "not_attuned"
    NOT_FIRST_ATTACK = "not_first_attack"
    NOT_IN_COMBAT = "not_in_combat"
    NOT_RECKLESS = "not_reckless"
    NOTHING_TO_REGAIN = "nothing_to_regain"
    OCCUPIED = "occupied"
    ONE_EFFECT = "one_effect"
    OUT_OF_RANGE = "out_of_range"
    QUICKENED_THIS_TURN = "quickened_this_turn"
    RITUAL_IN_COMBAT = "ritual_in_combat"
    SHIELD_UNAVAILABLE = "shield_unavailable"
    SLOT_SPENT_THIS_TURN = "slot_spent_this_turn"
    SPEED_ZERO = "speed_zero"
    SPELL_NOT_PREPARED = "spell_not_prepared"
    TARGET_INVALID = "target_invalid"
    TARGET_IS_CHARMER = "target_is_charmer"
    TRIGGER_INVALID = "trigger_invalid"
    UNKNOWN_CONTENT = "unknown_content"
    UNREACHABLE = "unreachable"
    UNSUPPORTED_ACTIVITY = "unsupported_activity"
    USED_THIS_TURN = "used_this_turn"
    WEAPON_ALREADY_FIRED = "weapon_already_fired"


class Prerequisite(StrEnum):
    """What has to happen first."""

    ATTACK_ACTION = "attack_action"
    QUALIFYING_HIT = "qualifying_hit"
    RECKLESS_ATTACK = "reckless_attack"


@dataclass(frozen=True)
class Pool:
    pool: SlotPool | str  # a string is the slug of the feature, item or spell with the uses
    needed: int
    left: int


@dataclass(frozen=True)
class Count:
    given: int
    most: int


@dataclass(frozen=True)
class CreatureType:
    found: str | None
    allowed: frozenset[str]


@dataclass(frozen=True)
class Distance:
    feet: int | None  # None: no distance is known
    limit: int


@dataclass(frozen=True)
class Sight:
    """The actor can't see the target, or its cover is total."""

    target_id: str


@dataclass(frozen=True)
class Held:
    condition: ConditionType


@dataclass(frozen=True)
class NeedsFirst:
    needed: Prerequisite


@dataclass(frozen=True)
class UsedThisTurn:
    used: TurnMark | str  # a string is the slug of a feature or weapon that has no mark


@dataclass(frozen=True)
class Form:
    form_id: str | None


type RefusalCause = (
    Pool | Count | CreatureType | Distance | Sight | Held | NeedsFirst | UsedThisTurn | Form
)


@dataclass(frozen=True)
class Refusal:
    reason: RefusalReason
    cause: RefusalCause | None = None


# ── What an act is made of ──────────────────────────────────────────────────


@dataclass(frozen=True)
class WeaponSource:
    weapon_id: str  # or the Unarmed Strike


@dataclass(frozen=True)
class SpellSource:
    spell_id: str
    slot_level: int | None = None  # None: at the spell's own level
    # Set for a cast from a stat block: the action, and its cast activity.
    action_slug: str | None = None
    cast_activity_id: str | None = None


@dataclass(frozen=True)
class ItemSource:
    item_id: str
    activity_id: str | None = None


@dataclass(frozen=True)
class FeatureSource:
    feature_id: str
    activity_id: str | None = None
    slot_level: int | None = None  # the slot that Font of Magic makes or converts


@dataclass(frozen=True)
class StatBlockSource:
    # None where the parts are of several actions, or of none.
    action_slug: str | None = None


@dataclass(frozen=True)
class ConstructSource:
    construct_id: str
    spell_id: str
    slot_level: int


@dataclass(frozen=True)
class AreaSource:
    # The fight's own object: two areas of one spell and one caster can differ in the DC.
    area: LastingArea


type Source = (
    WeaponSource
    | SpellSource
    | ItemSource
    | FeatureSource
    | StatBlockSource
    | ConstructSource
    | AreaSource
)


@dataclass(frozen=True)
class Part:
    """Activities that resolve in one context: one attack of a Multiattack."""

    activities: tuple[Activity, ...]
    action: MonsterAction | None = None  # the stat-block action they are from
    weapon: Weapon | None = None  # as it is wielded, enchantments included


@dataclass(frozen=True)
class Targets:
    """Whom or where an act is aimed, as asked: not yet whom it affects."""

    target_id: str | None = None
    target_ids: tuple[str, ...] | None = None  # in order; a repeat is another dart or beam
    cell: str | None = None
    direction: tuple[int, int] | None = None
    # None spares whom the area's kind spares by default; () spares nobody.
    excluded_ids: tuple[str, ...] | None = None
    willing_ids: tuple[str, ...] = ()
    aim: AreaAim | None = None  # an area the engine has already placed


@dataclass(frozen=True)
class Choices:
    """What the actor chose that the source, the targets and the cost don't say. An act that
    the engine makes has the defaults."""

    rider: str | None = None  # the feature that rides an attack or a cast
    weapon_id: str | None = None  # the weapon that a spell or a feature is used with
    two_handed: bool = False
    knock_out: bool = False
    brutal_strike: tuple[BrutalStrikeEffect, ...] = ()
    redeem_granted_die: GrantedDie | None = None
    damage_type: DamageType | None = None
    spell_option_id: str | None = None  # of ``cast_options``, for a cast and an item's cast
    as_ritual: bool = False
    form_id: str | None = None
    # As asked, before it is judged; the cost says what is paid.
    charges_to_spend: int | None = None
    pool_points: int | None = None


# ── What it costs ───────────────────────────────────────────────────────────


class ActionPayment(StrEnum):
    ACTION = "action"  # the Action, or an extra action
    BONUS_ACTION = "bonus_action"
    REACTION = "reaction"
    ATTACK = "attack"  # one attack of the Attack action
    FLURRY_STRIKE = "flurry_strike"
    NONE = "none"


@dataclass(frozen=True)
class SlotPayment:
    level: int
    pool: SlotPool | None = None  # None: whichever pool has one, Spellcasting first


class UseKind(StrEnum):
    FEATURE = "feature"  # key: the feature whose pool is spent
    ITEM_CHARGES = "item_charges"  # key: the item
    ITEM_ACTIVITY = "item_activity"  # key: "<item>:<activity>", uses of its own
    SLOTLESS_CAST = "slotless_cast"  # key: the spell
    STAT_BLOCK_SPELL = "stat_block_spell"  # key: "<action>:<activity>"


@dataclass(frozen=True)
class UsePayment:
    kind: UseKind
    key: str
    amount: int = 1


class TurnMark(StrEnum):
    """A mark that paying sets; each value is the ``Combatant`` field."""

    SPENT_SLOT = "spent_slot_this_turn"
    CAST_LEVELED_SPELL = "cast_leveled_spell_this_turn"
    QUICKENED = "quickened_this_turn"
    OFFHAND_ATTACK = "offhand_attack_spent"
    STUNNING_STRIKE = "stunning_strike_used_this_turn"
    ACTION_SURGE = "action_surge_used_this_turn"


@dataclass(frozen=True)
class Cost:
    action: ActionPayment
    movement_ft: int = 0
    slot: SlotPayment | None = None
    uses: tuple[UsePayment, ...] = ()
    marks: tuple[TurnMark, ...] = ()
    # The slug of the feature or item that takes the place of the attack paid for.
    replaces_attack: str | None = None
    # The uses that stay spent when the cast is countered.
    lost_if_countered: tuple[UsePayment, ...] = ()


# ── Acts ────────────────────────────────────────────────────────────────────


class ResolutionPath(StrEnum):
    PLAYER_ACT = "player_act"
    ITEM_CAST = "item_cast"  # any use of an item
    BEAST_FORM_ACTION = "beast_form_action"
    CONSTRUCT_ATTACK = "construct_attack"
    MONSTER_ATTACK = "monster_attack"
    MONSTER_CAST = "monster_cast"
    WEAPON_OPPORTUNITY_ATTACK = "weapon_opportunity_attack"
    REACTION_CAST = "reaction_cast"  # Counterspell, readied or chosen
    READIED_CAST = "readied_cast"  # a Reaction spell on its caster (Shield), readied or chosen
    FOLD_AREA_HARM = "fold_area_harm"
    FOLD_THROW_BACK = "fold_throw_back"  # what a feature does when its bearer is damaged
    FOLD_REPEATED_HURT = "fold_repeated_hurt"
    PLAIN_DAMAGE = "plain_damage"  # damage that no attack, spell or activity deals
    OUTSIDE = "outside"


#: Besides what a host is asked about: a creature leaves the actor's reach (an Opportunity
#: Attack), or the actor itself has hit (Divine Smite).
AnsweredTrigger = OfferTrigger | Literal["leaves_reach", "own_hit"]


@dataclass(frozen=True)
class Answered:
    """What an act answers."""

    trigger: AnsweredTrigger
    by_id: str  # the other creature: the attacker, the caster, who leaves or was hit
    use: str | None  # slug of the answered spell or action
    attack_total: int | None
    critical: bool
    die_floor: int | None


@dataclass(frozen=True)
class Act:
    actor_id: str
    source: Source
    parts: tuple[Part, ...]
    targets: Targets
    cost: Cost
    path: ResolutionPath  # read only to look up ``PATH_DIFFERENCES``
    choices: Choices = Choices()
    # Whether the act is a Reaction is told by ``cost.action``: Divine Smite answers a hit with
    # a Bonus Action, and a Reaction spell can be cast on its caster's turn to answer nothing.
    trigger: Answered | None = None


class SimpleKind(StrEnum):
    """The intents that resolve no activity, each value an ``IntentType``."""

    MOVE = "move"
    DASH = "dash"
    DISENGAGE = "disengage"
    HIDE = "hide"
    STAND_UP = "stand_up"
    DROP_CONCENTRATION = "drop_concentration"
    MOVE_MARK = "move_mark"
    DON_SHIELD = "don_shield"
    DOFF_SHIELD = "doff_shield"
    DODGE = "dodge"
    HELP = "help"
    GRAPPLE = "grapple"
    SHOVE = "shove"
    ESCAPE_GRAPPLE = "escape_grapple"
    READY = "ready"
    PASS = "pass"  # nosec B105
    REACTION = "reaction"


@dataclass(frozen=True)
class SimpleAct:
    actor_id: str
    kind: SimpleKind
    intent: PlayerIntent
    # What ``escape_grapple``, or a helper's ``help``, frees from.
    hold: Hold | None = None


# ── Where the resolution paths differ ───────────────────────────────────────


class Difference(StrEnum):
    """What one path does, or leaves out, that the others don't."""

    SPELLCAST_BEFORE_SHIELD = "spellcast_before_shield"
    NO_SPELLCAST_EVENT = "no_spellcast_event"
    NO_SUNLIGHT_SENSITIVITY = "no_sunlight_sensitivity"
    # The effects on the attacker give its attack rolls no Advantage or Disadvantage.
    NO_OWN_EFFECTS = "no_own_effects"
    NO_PUSH_OR_DRAIN = "no_push_or_drain"
    SHIELD_IGNORED_BY_MISSILES = "shield_ignored_by_missiles"
    NO_RECHARGE_GATE = "no_recharge_gate"
    # No other damage, favoured target or ``only_against``.
    NO_STAT_BLOCK_EXTRAS = "no_stat_block_extras"
    NO_CHOSEN_SHIELD = "no_chosen_shield"
    NO_FOLD = "no_fold"
    # The fold learns of no spell but one with a lasting area: no Concentration on a spell that
    # gave no effect, and no timed end for any.
    FOLD_WITHOUT_THE_SPELL = "fold_without_the_spell"
    HIDE_BREAKS_IN_THE_WRAPPER = "hide_breaks_in_the_wrapper"
    # The fold records the effects' lifecycle links and nothing else.
    LINKS_ONLY_FOLD = "links_only_fold"
    ONE_DART = "one_dart"
    # A readied Shield isn't asked about the attack roll of a spell or an item.
    NO_READIED_SHIELD = "no_readied_shield"
    # A Concentration it starts has no timed end.
    NO_TIME_LIMIT = "no_time_limit"
    NO_HIDE_BREAK = "no_hide_break"
    # Also for an act without an attack roll.
    HIDE_ALWAYS_BREAKS = "hide_always_breaks"
    # The events the followers and the fold read include its own ``SpellCast``.
    SLICE_HOLDS_THE_CAST = "slice_holds_the_cast"
    NO_CLEAVE_LIGHT_LOADING_DIE = "no_cleave_light_loading_die"
    HIDE_BREAKS_BEFORE_THE_RESOLUTION = "hide_breaks_before_the_resolution"
    NO_COUNTERSPELL_WINDOW = "no_counterspell_window"
    NO_COVER_OR_SIGHT = "no_cover_or_sight"
    NO_MAGIC_RESISTANCE = "no_magic_resistance"
    # Nothing that only an attack roll reads of its targets and its maker: marks, wards,
    # duplicates, Dodge, Help, Pack Tactics, Vex, Sap, a foe in reach.
    NO_ATTACK_ROLL_FACTS = "no_attack_roll_facts"
    # The Grappler feat gives no Advantage.
    NO_GRAPPLER = "no_grappler"
    # No ``@scale`` or class level for a formula to read.
    NO_CLASS_NUMBERS = "no_class_numbers"
    # A transformed or summoned actor keeps its own numbers, not its stat block's.
    NO_FORM_NUMBERS = "no_form_numbers"
    # No level for a summon stat block that was seated with no summoner.
    NO_SUMMON_LEVEL = "no_summon_level"
    # An attack knocks a creature out only when its maker chose to.
    NO_UNASKED_KNOCK_OUT = "no_unasked_knock_out"
    # The text of the spell settles no target's save before it is rolled.
    NO_SETTLED_SAVES = "no_settled_saves"
    # No Reaction answers the damage.
    NO_DAMAGE_REACTION = "no_damage_reaction"


#: Each cell is behaviour kept until a change of play ends it, or it is found right by the rules;
#: the table is to end empty and go. A path has all of its cells here, and none by way of another.
PATH_DIFFERENCES: Final[Mapping[ResolutionPath, frozenset[Difference]]] = MappingProxyType(
    {
        ResolutionPath.PLAYER_ACT: frozenset(
            {
                Difference.SPELLCAST_BEFORE_SHIELD,
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_READIED_SHIELD,
                Difference.NO_FORM_NUMBERS,
                Difference.NO_UNASKED_KNOCK_OUT,
            }
        ),
        ResolutionPath.ITEM_CAST: frozenset(
            {
                Difference.NO_SPELLCAST_EVENT,
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_PUSH_OR_DRAIN,
                Difference.SHIELD_IGNORED_BY_MISSILES,
                Difference.NO_READIED_SHIELD,
                Difference.NO_COUNTERSPELL_WINDOW,
                Difference.NO_HIDE_BREAK,
                Difference.FOLD_WITHOUT_THE_SPELL,
                Difference.NO_FORM_NUMBERS,
                Difference.NO_UNASKED_KNOCK_OUT,
            }
        ),
        ResolutionPath.BEAST_FORM_ACTION: frozenset(
            {
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_RECHARGE_GATE,
                Difference.NO_STAT_BLOCK_EXTRAS,
                Difference.NO_SUMMON_LEVEL,
                Difference.NO_UNASKED_KNOCK_OUT,
            }
        ),
        ResolutionPath.CONSTRUCT_ATTACK: frozenset(
            {
                Difference.NO_CHOSEN_SHIELD,
                Difference.NO_FOLD,
                Difference.HIDE_BREAKS_IN_THE_WRAPPER,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_GRAPPLER,
                Difference.NO_UNASKED_KNOCK_OUT,
            }
        ),
        ResolutionPath.MONSTER_ATTACK: frozenset(
            {
                Difference.NO_OWN_EFFECTS,
                Difference.HIDE_ALWAYS_BREAKS,
                Difference.LINKS_ONLY_FOLD,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_GRAPPLER,
            }
        ),
        ResolutionPath.MONSTER_CAST: frozenset(
            {
                Difference.NO_OWN_EFFECTS,
                Difference.ONE_DART,
                Difference.NO_PUSH_OR_DRAIN,
                Difference.NO_READIED_SHIELD,
                Difference.NO_TIME_LIMIT,
                Difference.NO_HIDE_BREAK,
                Difference.SLICE_HOLDS_THE_CAST,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_UNASKED_KNOCK_OUT,
            }
        ),
        ResolutionPath.WEAPON_OPPORTUNITY_ATTACK: frozenset(
            {
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_CHOSEN_SHIELD,
                Difference.NO_CLEAVE_LIGHT_LOADING_DIE,
            }
        ),
        ResolutionPath.REACTION_CAST: frozenset(
            {
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_OWN_EFFECTS,
                Difference.HIDE_BREAKS_BEFORE_THE_RESOLUTION,
                Difference.NO_COUNTERSPELL_WINDOW,
                Difference.NO_COVER_OR_SIGHT,
                Difference.NO_FOLD,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_SETTLED_SAVES,
            }
        ),
        ResolutionPath.READIED_CAST: frozenset(
            {
                Difference.NO_SUNLIGHT_SENSITIVITY,
                Difference.NO_OWN_EFFECTS,
                Difference.HIDE_BREAKS_BEFORE_THE_RESOLUTION,
                Difference.NO_COUNTERSPELL_WINDOW,
                Difference.NO_COVER_OR_SIGHT,
                Difference.NO_ATTACK_ROLL_FACTS,
                Difference.NO_GRAPPLER,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_UNASKED_KNOCK_OUT,
                Difference.NO_SETTLED_SAVES,
            }
        ),
        ResolutionPath.FOLD_AREA_HARM: frozenset(
            {Difference.NO_CLASS_NUMBERS, Difference.NO_SETTLED_SAVES}
        ),
        ResolutionPath.FOLD_THROW_BACK: frozenset(),
        ResolutionPath.FOLD_REPEATED_HURT: frozenset(
            {
                Difference.NO_MAGIC_RESISTANCE,
                Difference.NO_CLASS_NUMBERS,
                Difference.NO_FORM_NUMBERS,
            }
        ),
        ResolutionPath.PLAIN_DAMAGE: frozenset(
            {Difference.NO_DAMAGE_REACTION, Difference.NO_FORM_NUMBERS}
        ),
        ResolutionPath.OUTSIDE: frozenset(),
    }
)
