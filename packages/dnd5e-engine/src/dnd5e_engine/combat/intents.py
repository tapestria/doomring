"""What a host hands to a combat and what it gets back: the intent, the handle, the Reaction
it is asked about, and the exceptions of a refused call."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from dnd5e_engine.events import DamageType, IntentType

# SRD §Reactions — the closed set of trigger conditions the pre-armed reaction
# queue recognizes. Typed-semantics rule: a field over
# a closed set is a Literal, never bare str. These three are the exact values
# ``PlayerIntent.reaction_trigger``'s own docstring already named as its
# intended examples.
ReactionTrigger = Literal["cast_spell", "hit_by_attack", "targeted_by_magic_missile"]
# What a feature's Reaction answers besides: an attack that hit is about to deal its
# damage (Deflect Attacks, Uncanny Dodge), any damage is (Stone's Endurance, Superior
# Hunter's Defense), and a deflected attack has none left and can be thrown back.
OfferTrigger = ReactionTrigger | Literal["damaged_by_attack", "damaged", "attack_deflected"]


@dataclass(frozen=True)
class ReactionOffer:
    """A Reaction a creature could take now: what ``start_combat``'s
    ``choose_reaction`` is asked about.

    It is a spell (``spell_id``) or a feature (``feature_id``), never both.
    ``slot_level`` is the lowest slot that pays for the spell, ``None`` for a cast
    without one. ``attack_total`` and ``armor_class`` are set for
    ``"hit_by_attack"``, the attack total having hit that Armor Class (cover
    included); ``triggering_spell_id`` for ``"cast_spell"`` and
    ``"targeted_by_magic_missile"``.

    ``damage`` is what each damage type is about to deal, before the reactor's
    Resistance, for ``"damaged_by_attack"`` (Deflect Attacks, Uncanny Dodge) and
    ``"damaged"`` (Stone's Endurance). For Superior Hunter's Defense it is the one type
    that the Resistance would be to: of several without it, the one that deals the most.
    ``"attack_deflected"`` asks whether to spend a Focus Point on
    throwing the attack back, and ``target_ids`` are the creatures it can be thrown at:
    the attacker first, if it is one, then the reactor's enemies, the nearest first and
    an Undead that its side has turned last.
    ``uses_left`` is what is left of what it costs, before it is paid: uses of Stone's
    Endurance, or Focus Points for ``"attack_deflected"``.
    """

    reactor_id: str
    spell_id: str | None
    slot_level: int | None
    trigger: OfferTrigger
    triggering_actor_id: str
    attack_total: int | None = None
    armor_class: int | None = None
    triggering_spell_id: str | None = None
    feature_id: str | None = None
    damage: Mapping[str, int] | None = None
    target_ids: tuple[str, ...] = ()
    uses_left: int | None = None


#: Answers a ``ReactionOffer``: does the creature take that Reaction? One of its
#: ``target_ids`` is a yes that chooses that creature; a plain yes chooses the first.
type ReactionChoice = Callable[[ReactionOffer], bool | str]

# SRD 5.2 granted dice a creature spends on its own roll. One today: "That
# creature gains one of your Bardic Inspiration dice."
GrantedDie = Literal["feature_grant:bardic-inspiration"]

# SRD 5.2 Brutal Strike and Improved Brutal Strike: "Brutal Strike effect of your choice".
BrutalStrikeEffect = Literal["forceful-blow", "hamstring-blow", "staggering-blow", "sundering-blow"]


class Defenses(BaseModel):
    """What a character's sheet says once a Shield is on, or off: the same numbers as in
    ``PartyMemberSpec``, which ``derive_sheet`` gives for the equipment it then wears."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ac: int
    ac_on_top: int | None = None
    base_speed: int


class PlayerIntent(BaseModel):
    """A PC's submitted intent for the current turn.

    The seam carries the union of optional asset references the intent-
    to-IR resolver consumes. The orchestrator chooses the right slot by
    ``intent_type`` (e.g. ``"attack"`` consumes ``weapon_id``;
    ``"cast_spell"`` consumes ``spell_id``; ``"use_item"`` consumes
    ``item_id``); ``feature_id`` rides alongside for class-feature
    activations (``"use_feature"``).
    """

    model_config = ConfigDict(extra="forbid")

    intent_type: IntentType
    # On an ``escape_grapple`` or a ``help``: which hold the action ends, as the
    # ``WayOut.spell_id`` of ``LiveCombatView.ways_out_by_entity`` names it (``"web"``,
    # ``BURNING``). ``None`` takes the first, a grapple before any other, and for
    # ``help`` on somebody dying the check that makes them Stable.
    spell_id: str | None = None
    target_id: str | None = None
    # C17 — SRD 5.2 "one creature or several": per-instance targets for a spell
    # whose activity carries a ``target.affects.count`` formula (Magic Missile
    # darts, Hold Person's extra Humanoids; duplicates = several darts on one
    # creature), or the creatures an area of "up to N creatures" affects (Slow,
    # Mass Cure Wounds: at most N, no repeats). Ignored (with ``target_id`` used)
    # for activities without a count.
    target_ids: tuple[str, ...] | None = None
    item_id: str | None = None
    weapon_id: str | None = None
    feature_id: str | None = None
    # SRD §Channel Divinity — the specific activity to resolve when a
    # USE_FEATURE names a multi-activity feature that is a repertoire of
    # ALTERNATIVES (Channel Divinity: Divine Spark Heal vs Save vs Turn Undead;
    # Cunning Strike's four options). Names one of the feature's activity ids.
    # ``None`` (the common case) leaves single-activity features unchanged and
    # keeps the safe no-op reject for a multi-activity feature (never guess).
    # On a ``cast_spell``: which of ``spellcasting.cast_options`` the caster
    # picks (Hex's ability, Enlarge or Reduce, a wall or a ring); ``None`` picks
    # the first.
    activity_id: str | None = None
    # On a ``use_item`` whose item casts a spell: which of that spell's
    # ``spellcasting.cast_options`` the user picks, ``activity_id`` being the
    # item's own activity. ``None`` picks what the item's text says (a Potion of
    # Diminution reduces), else the first. Ignored by other intents.
    spell_option_id: str | None = None
    slot_level: int | None = None
    # Charges to spend on a variable-cost item invocation (wand upcast).
    # Validated by the use_item charge gate against consumption.scaling.
    charges_to_spend: int | None = Field(default=None, ge=1)
    # SRD 5.2 Lay on Hands: "draw power from the pool of healing to restore a
    # number of Hit Points to that creature, up to the maximum amount remaining
    # in the pool." The points a ``use_feature`` draws from an activity whose
    # own-pool cost scales by amount (Foundry ``consumption.scaling``): both its
    # ``@scaling`` value and what it spends. Omitted → 1. Refused with
    # ``CastFailed(reason="invalid_charge_spend")`` on an activity that doesn't
    # scale by amount, or above the points left. Ignored by other intent types.
    pool_points: int | None = Field(default=None, ge=1)
    # SRD 5.2 Bardic Inspiration: "Once within the next hour when the creature
    # fails a D20 Test, the creature can roll the Bardic Inspiration die and add
    # the number rolled to the d20, potentially turning the failure into a
    # success." On an ``attack``: roll the die the attacker holds if the attack
    # roll misses — a hit or a natural 1 keeps it banked. No die to roll →
    # ``AttackFailed(reason="no_granted_die")`` before anything is spent.
    # Ignored by other intent types (saves and checks carry no such choice).
    redeem_granted_die: GrantedDie | None = None
    # SRD §Reactions — the trigger condition a ``"ready"`` intent pre-arms
    # 's pending-reaction queue). Consumed by
    # ``_pop_pending_reaction`` / ``_drain_targeted_reactions`` when a
    # matching triggering intent is later submitted by any combatant.
    reaction_trigger: ReactionTrigger | None = None
    # SRD §Movement — the destination cell id (``cell_id(col, row)``) of a
    # ``"move"``; also the space a conjuration names (Spiritual Weapon's force,
    # Summon Dragon's spirit), where a teleport leads (Misty Step), and the point
    # of an area: where a Sphere, a Cylinder or a Cube within range is placed, or
    # what a Cone, a Line or a Cube that starts at the actor is aimed through. An
    # area's cell counts before ``target_id``.
    target_zone_id: str | None = None
    # C16 — SRD 5.2 §Areas of Effect: a Cone / Line / Cube "extends … in a
    # direction its creator chooses". Grid offset vector ``(dcol, drow)``; only
    # the sign of each component matters (one of the 8 grid directions). When
    # omitted for a directional template the orchestrator picks the direction that
    # covers ``target_zone_id`` or ``target_id``. A Cube within range is placed at
    # that point; given a direction and no ``target_zone_id``, it extends from the
    # actor's own space. Ignored for sphere / cylinder and non-AoE intents.
    direction: tuple[int, int] | None = None
    # SRD 5.2 "Each creature of your choice in a 5-foot-radius Sphere" — the
    # creatures an area of your choice spares. ``None`` (the default) spares
    # the actor's allies and the actor itself when the area harms (a save or
    # damage), and its enemies when it helps; ``()`` spares nobody, so the
    # actor opts itself in. Also whom an Evoker's Sculpt Spells protects from an
    # Evocation spell's area: at most 1 plus the spell's level, creatures it can
    # see, never itself. And whom a Repelling Blast hits and doesn't push. Refused
    # with ``target_invalid`` before anything is spent when an id is not in the
    # combat, or when an attack, cast, item use or feature use resolves neither. Other
    # intents ignore it.
    excluded_target_ids: tuple[str, ...] | None = None
    # SRD 5.2 Saving Throws: "If you don't want to resist the effect, you can
    # choose to fail the save without rolling." The creatures that choose so for
    # every save this intent asks of them. An id that makes no save changes
    # nothing.
    willing_target_ids: tuple[str, ...] = ()
    # SRD §Combat — Dash / Disengage budget choice. False → Action (default).
    # True → Bonus Action: for ``dash`` and ``disengage`` only with Cunning
    # Action among the granted features (SRD 5.2 Rogue 2), else
    # ``IntentRejectedError("no_action_economy")``.
    # On an Unarmed Strike ``attack`` by an attacker whose Martial Arts is
    # active it asks for SRD 5.2's "Bonus Unarmed Strike. You can make an
    # Unarmed Strike as a Bonus Action.", before or after the Attack action
    # (which keeps the turn open for it); without Martial Arts it changes
    # nothing there (an Attack-action swing).
    use_bonus_action: bool = False
    # SRD 5.2 Unarmed Strike — Shove: "you either push it 5 feet away or
    # cause it to have the Prone condition" — the shover's pre-declared
    # choice (no player-facing choice prompt exists at this seam). False
    # (default) -> Prone; True -> a 5-ft forced push via ``push_combatant``.
    # Duck-typed hosts that never set this field keep the default Prone
    # behaviour unaffected.
    shove_push: bool = False
    # SRD 5.2 Versatile property — "The weapon deals that damage when used
    # with two hands to make a melee attack." The attacker's pre-declared
    # grip choice for THIS attack (no player-facing choice prompt exists at
    # this seam). False (default) keeps the one-handed die. Ignored unless
    # the weapon carries ``WeaponProperty.VERSATILE`` and the attack is an
    # actual melee swing (a two-handed grip declared on a thrown/ranged use
    # of the same weapon is ignored, per SRD "to make a melee attack").
    two_handed: bool = False
    # SRD 5.2 §Rituals: "To cast a spell as a Ritual, a spellcaster must have
    # it prepared" — the Ritual version "takes 10 minutes longer to cast than
    # normal, but it doesn't expend a spell slot." The turn economy has no
    # room to host that extra 10 minutes, so in combat this flag is a hard
    # reject (``CastFailed(reason="ritual_in_combat")``, slot untouched).
    # Out-of-combat rituals resolve via ``spellcasting.resolve_ritual_cast``.
    as_ritual: bool = False
    # SRD 5.2 Wild Shape: "you shape-shift into a Beast form that you have
    # learned for this feature"; Polymorph: "That form can be any Beast you
    # choose that has a Challenge Rating equal to or less than the target's".
    # The corpus monster slug of the chosen form, for a ``use_feature`` of
    # Wild Shape or a ``cast_spell`` of Polymorph; a missing or illegal form is
    # refused with ``CastFailed(reason="invalid_form")`` before anything is
    # spent. Ignored by other intents.
    form_id: str | None = None
    # SRD 5.2 Wild Shape: "Your game statistics are replaced by the Beast's
    # stat block". An action slug on the actor's current stat block (its Beast
    # form, or a monster's own): an ``attack`` that makes one attack with that
    # action instead of a weapon. An action the stat block lacks, or one that
    # makes no attack roll, is refused with
    # ``AttackFailed(reason="action_unavailable")``. Ignored by other intents.
    stat_block_action_id: str | None = None
    # SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0
    # Hit Points with a melee attack, you can instead reduce the creature to 1
    # Hit Point. The creature then has the Unconscious condition." The
    # attacker's choice for THIS attack: every melee hit it lands this intent
    # pulls the blow. Refused with ``IntentRejectedError("knock_out_not_melee")``
    # before anything is spent when any attack it resolves is not a melee
    # attack: a ranged weapon, a Thrown melee weapon at a target beyond its
    # reach, a multiattack with a ranged part. A save-based rider after the hit
    # is not pulled. Ignored by other intent types.
    knock_out: bool = False
    # SRD 5.2 Divine Spark: "the creature takes Necrotic or Radiant damage (your
    # choice)". The damage type a ``use_feature`` activity deals when its damage
    # offers several; it must be one of them, or the intent is refused with
    # ``CastFailed(reason="invalid_damage_type")`` before anything is spent.
    # ``None`` takes the first type the data lists. Breath Weapon deals "the
    # type determined by your Draconic Ancestry trait": the user's
    # ``chosen_traits`` decide it when they hold one. So does a spell cast, by the
    # caster or from an item, whose caster chooses (``spellcasting.damage_choices``:
    # Chromatic Orb). Ignored by other intents.
    damage_type: DamageType | None = None
    # SRD 5.2 Brutal Strike: "you can forgo any Advantage on one Strength-based attack roll
    # of your choice on your turn", with Reckless Attack in force or in ``feature_id`` of the
    # same ``attack``. The effects the attacker causes on a hit, two different ones with the
    # level 17 Improved Brutal Strike; naming one makes the attack a Brutal Strike. A roll that
    # turns out to have Disadvantage, or not to use Strength, is an ordinary one, and the
    # Brutal Strike is still to come. On a hit with Forceful Blow, ``target_zone_id`` is where
    # the attacker then moves "up to half your Speed straight toward the target without
    # provoking Opportunity Attacks"; it stays where it is when that isn't such a place.
    brutal_strike: tuple[BrutalStrikeEffect, ...] = ()
    # SRD 5.2 Armor: a Shield takes the Utilize action to don or doff. Required on a
    # ``don_shield`` or ``doff_shield``, whose ``item_id`` is the Shield. The host derives it,
    # as it does the Armor Class a character enters combat with: what a Shield adds hangs on
    # training, attunement and the features that a Shield rules out.
    defenses: Defenses | None = None

    @field_validator("brutal_strike")
    @classmethod
    def _blows_differ(cls, value: tuple[BrutalStrikeEffect, ...]) -> tuple[BrutalStrikeEffect, ...]:
        if len(set(value)) != len(value):
            raise ValueError("brutal_strike must name different effects")
        return value

    @model_validator(mode="after")
    def _shield_named(self) -> Self:
        if self.intent_type in ("don_shield", "doff_shield") and not (
            self.item_id and self.defenses
        ):
            raise ValueError(f"{self.intent_type} needs item_id and defenses")
        return self

    @field_validator("direction")
    @classmethod
    def _direction_nonzero(cls, value: tuple[int, int] | None) -> tuple[int, int] | None:
        if value is not None and value == (0, 0):
            raise ValueError("direction must be a nonzero grid vector")
        return value

    @field_validator("excluded_target_ids")
    @classmethod
    def _excluded_ids_distinct(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is not None and ("" in value or len(set(value)) != len(value)):
            raise ValueError("excluded_target_ids must be distinct, non-empty ids")
        return value


# ── Public handle ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CombatHandle:
    """Opaque handle to a running combat (registry key)."""

    handle_id: str


# ── Typed seam exceptions ───────────────────────────────────────────────────


class CombatSeamError(Exception):
    """Base class for typed errors raised by the public combat seam."""


class UnknownHandleError(CombatSeamError):
    """Raised when a seam call references a handle not in the registry."""


class IntentRejectedError(CombatSeamError):
    """Raised when ``submit_player_intent`` rejects an intent.

    Carries a typed ``reason`` so callers can branch on the rejection
    cause without re-parsing the error message.
    """

    RejectionReason = Literal[
        "actor_not_in_initiative",
        "not_actor_turn",
        "combat_ended",
        "no_action_economy",
        "actor_incapacitated",
        # The actor is dead (``Combatant.is_alive`` False, so in
        # ``LiveCombatView.dead_ids``): its turn takes ``pass`` and nothing
        # else. A dying character is alive and Unconscious, which is
        # ``actor_incapacitated``.
        "actor_dead",
        "target_invalid",
        # A ``ready`` whose spell nothing would ever fire (``_reject_ready_that_never_fires``).
        "trigger_invalid",
        # SRD 5.2 Unarmed Strike — Grapple/Shove: the target must be within
        # reach (5 ft). Mirrors ``CastFailedReason``'s "out_of_range" but as
        # a direct raise (like Help's "target_invalid") since neither option
        # has a dedicated ``...Failed`` event.
        "out_of_range",
        # SRD 5.2 Prone, Restricted Movement — ``stand_up`` has no dedicated
        # ``...Failed`` event (like Grapple/Help above), so its two failure
        # modes raise directly. Mirrors ``MoveFailed.reason``'s identically
        # named members (a separate Literal on the move-intent event) —
        # same SRD rule, different seam.
        "speed_zero",
        "insufficient_movement",
        # C18 §Monster action economy — ``advance_monster_turn(legendary=True)``
        # when no encounter member currently qualifies (see
        # ``_eligible_legendary_actor``).
        "no_legendary_action",
        # C18 §Monster action economy — ``resolve_legendary_resistance``
        # when ``entity_id`` is not an encounter member with the Legendary
        # Resistance trait, or has no unarmed use left in its per-day pool.
        "no_legendary_resistance",
        # SRD 5.2 Knocking Out a Creature — ``PlayerIntent.knock_out`` on an
        # ``attack`` that is not a melee attack (a ranged weapon, a Thrown
        # weapon beyond its reach, or a spell's own attack).
        "knock_out_not_melee",
        # A ``don_shield`` or ``doff_shield`` that can't be: no Shield of that slug is on,
        # one is on already, or the creature is in another form.
        "shield_unavailable",
    ]

    def __init__(self, reason: RejectionReason, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
