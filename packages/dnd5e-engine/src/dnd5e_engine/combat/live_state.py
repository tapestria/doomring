"""The state of a running combat. Hosts read it through ``LiveCombatView``."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import Any

from dnd5e_engine.activities.conjuration import StatBlockMagnitudes, TransformSource
from dnd5e_engine.areas import AreaTemplate
from dnd5e_engine.combat.intents import PlayerIntent, ReactionChoice, ReactionTrigger
from dnd5e_engine.events import CombatEvent
from dnd5e_engine.outcome import CombatOutcome, DeathRecord, KnockOutRecord
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import LastingGround
from dnd5e_engine.turn_lifecycle import TurnLifecycle
from dnd5e_engine.types.combat import Combatant, MonsterActionUses
from dnd5e_engine.types.effects import ActiveEffect


@dataclass
class _Volley:
    """A volley whose darts all strike at once, while it resolves
    (``_simultaneous_volley``)."""

    #: The events of each creature's drop to 0 Hit Points, not yet reported.
    #: One entry per creature hit, in the order they were first hit.
    held: dict[str, list[CombatEvent]] = field(default_factory=dict)
    #: The creature whose drop is being folded now: what ``_publish`` holds.
    dropping_id: str | None = None


@dataclass
class _OpenHit:
    """The damage one hit has dealt so far, while its ``DamageApplied`` events
    (one per damage type) are folded."""

    #: The target's Hit Points before the hit.
    hp_before: int
    #: Damage taken, and the part of it Temporary Hit Points did not absorb.
    damage: int = 0
    damage_after_temp: int = 0
    #: SRD 5.2 Knocking Out a Creature: the hit would have dropped the creature
    #: and was pulled.
    pulled: bool = False


@dataclass
class _LiveCombat:
    """Per-combat state held by the orchestrator.

    In-memory only: keeping it here lets the boundary surface be exercised
    standalone, without coupling to a host's storage.
    """

    handle_id: str
    session_id: str
    initiative: list[Combatant]
    # The two sides. ``party_ids`` holds the characters and every encounter
    # member seated with ``side="party"``; a rule meant for characters only
    # tests ``entity_type == "Character"`` instead.
    party_ids: set[str]
    encounter_ids: set[str]
    topology: GridTopology
    rng: random.Random
    event_queue: asyncio.Queue[CombatEvent | None]
    scene_location_id: str
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Sunlight
    # Sensitivity": whole-scene sunlight flag, projected from
    # ``GridScene.sunlight`` at ``start_combat``. Read by ``_monster_context_
    # kwargs`` into ``ActivityResolutionContext.attacker_in_sunlight``.
    scene_sunlight: bool = False
    current_turn_index: int = 0
    round_number: int = 1
    ended: bool = False
    final_outcome: CombatOutcome | None = None
    # each combatant's cell, per entity_id (read through ``topology``)
    actor_zone: dict[str, str] = field(default_factory=dict)
    # SRD 5.2 Opportunity Attacks: the weapon slug the host named for a
    # character's opportunity attacks; one absent from it uses the best it
    # carries (``_opportunity_attack_weapon``).
    opportunity_attack_weapons: dict[str, str] = field(default_factory=dict)
    # monster-template slug, per entity_id (drives gambit lookup in
    # ``advance_monster_turn``). Absent for PCs and slug-less NPCs.
    monster_slug_by_entity: dict[str, str] = field(default_factory=dict)
    # SRD §Encounter XP — monster.xp_value per encounter member, indexed by
    # entity_id. Used by ``end_combat`` to compute total XP awarded.
    xp_value_by_entity: dict[str, int] = field(default_factory=dict)
    # Outcome-population running state (Agent 03). The event listener wired in
    # ``_emit`` mutates these as each ``CombatEvent`` flows through, so
    # ``end_combat`` can project a populated outcome from a single source of
    # truth. Per-effect handlers do NOT mutate ``Combatant.hp_current`` /
    # ``temp_hp`` / ``is_alive`` directly — the orchestrator owns end-state
    # derivation from the event stream.
    event_log: list[CombatEvent] = field(default_factory=list)
    tracked_hp: dict[str, int] = field(default_factory=dict)
    tracked_temp_hp: dict[str, int] = field(default_factory=dict)
    # C18 §Monster action economy — SRD 5.2 stat-block trait
    # "Undead Fortitude" live write-back handshake (see
    # ``ActivityResolutionContext.undead_fortitude_holds`` for the full
    # contract). THE SAME dict object is threaded into every
    # ``build_activity_context`` call (never a disposable per-resolution
    # copy) so ``activities/apply.py`` mutating it from inside a resolution
    # is visible here; ``_emit_apply_damage`` pops the entry at the end of the
    # hit the save fired for. Private — never surfaced on a public event or view.
    undead_fortitude_holds: dict[str, bool] = field(default_factory=dict)
    # The hit being folded, between its first ``DamageApplied`` and its last
    # (``DamageApplied.hit_continues``).
    open_hit: _OpenHit | None = None
    # active condition set per target_id; final outcome lifts permanent ones.
    active_conditions: dict[str, set[str]] = field(default_factory=dict)
    # active effect: target_id → list of full ActiveEffect documents.
    # Foundry-shaped: identity is (target_id, effect.id, effect.origin),
    # so two PCs both casting Bless on the same target produce two
    # entries (distinct origins) rather than collapsing into one record.
    active_effects: dict[str, list[ActiveEffect]] = field(default_factory=dict)
    # Every effect that left ``active_effects`` by expiring or with its
    # creature (``_purge_entity_state``), by ``(target_id, effect.id,
    # effect.origin)``. An end can be reported after the effect is gone: a
    # caster's concentration outlives a target that left the fight. Read only
    # by ``_known_effect``, to name it; no rule consults it.
    ended_effects: dict[tuple[str, str, str], ActiveEffect] = field(default_factory=dict)
    # dead encounter members, in death order (drives loot + XP projection).
    deaths_recorded: list[DeathRecord] = field(default_factory=list)
    # SRD 5.2 Knocking Out a Creature — the creatures a pulled blow left
    # Unconscious at 1 Hit Point, out of the fight until they wake or die; and
    # their records, in knock-out order (``CombatOutcome.knock_outs``).
    knocked_out_ids: set[str] = field(default_factory=set)
    knock_outs: list[KnockOutRecord] = field(default_factory=list)
    # pc_id → {slot_or_feature_label: count_used} (from EffectApplied with
    # concentration / known feature names — projected onto expended_resources).
    expended_resources: dict[str, dict[str, int]] = field(default_factory=dict)
    # current actor (set at TurnStarted). Kill and knock-out credit go to the
    # creature that dealt the damage instead (``_resolution_emitter``).
    current_actor_id: str | None = None
    # The movement Speed 0 keeps from the current actor this turn: what it had
    # left when its Speed became 0, or its whole Speed when the turn opened at
    # Speed 0. Given back if its Speed returns before the turn ends
    # (``_restore_withheld_movement``); reset at every ``TurnStarted``.
    movement_withheld: int = 0
    # The Dashes the current actor has taken this turn, each of which adds its
    # Speed to its movement (``_movement_cap``); reset at every ``TurnStarted``.
    dashes_this_turn: int = 0
    # Who has dropped to 0 Hit Points in the turn that runs, whoever's it is; emptied at
    # every ``TurnStarted``. SRD 5.2 Hex moves on only "on a later turn" (``_marks_to_move``).
    fell_this_turn: set[str] = field(default_factory=set)
    # SRD §Spellcasting + class features — caster resource pools, indexed by
    # entity_id. Populated at ``start_combat`` from ``PartyMemberSpec``;
    # consumed by ``_build_hydration_payload`` to project the per-caster
    # sidecar payload before each evaluator invocation. Non-PCs are absent
    # from these maps (treated as "no spells / no counters" by the handlers).
    spell_slots_by_entity: dict[str, dict[int, int]] = field(default_factory=dict)
    # SRD §Multiclassing — Pact Magic: a second, independent slot pool
    # (Warlock's Pact Magic feature); a cast draws from Spellcasting first,
    # then Pact — see ``_take_spell_slot``.
    pact_slots_by_entity: dict[str, dict[int, int]] = field(default_factory=dict)
    spells_known_by_entity: dict[str, list[str]] = field(default_factory=dict)
    # Only the casters whose host gave ``PartyMemberSpec.spells_prepared``: an entry,
    # even an empty one, is a gate (``_has_prepared``), a missing one is none.
    spells_prepared_by_entity: dict[str, list[str]] = field(default_factory=dict)
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)
    # SRD §Concentration — persistent IEffect parent/child lifecycle graph.
    # ``concentration_chain[caster_id] = [(target_id, effect.id, effect.origin), …]``
    # — full Foundry-shaped identity tuple per emitted effect so two PCs
    # both casting Bless never collapse into a single record. Survives
    # across turns; the transient ``ctx.parent_chain`` on RuntimeContext
    # is per-evaluation only and cannot be relied on for cross-turn
    # cascade walks. Written by ``_record_effect_lifecycle_links`` after
    # each evaluator run; read by ``_drop_concentration`` when a
    # concentration drop must cascade EffectExpired + ConditionRemoved.
    concentration_chain: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    # SRD 5.2 §Concentration — "up to 1 minute, 1 hour, or some other
    # duration": the caster-keyed countdown of the concentration spell's own
    # MAXIMUM duration, in rounds, decremented by the
    # ``engine:concentration-expiry`` turn_end hook at the CASTER's turn end
    # (Bless on three allies is 10 rounds total, not per-target). Sourced
    # from the typed Spell.duration at cast time — the per-effect Foundry
    # ``duration.rounds`` is display-only and unreliable (Bane ships 1).
    # Seeded effects (cross-combat persistence, a host concern) carry no
    # counter and remain cascade-governed only.
    concentration_rounds_remaining: dict[str, int] = field(default_factory=dict)
    # SRD §Conditions — per-effect condition lineage. Keyed by the
    # Foundry-shaped identity tuple ``(target_id, effect.id, effect.origin)``;
    # value is the list of ConditionType values that the named
    # effect-instance applied to that target. Walked on EffectExpired
    # (concentration_drop) to synthesize the matching ConditionRemoved
    # cascade. ``ActiveCondition.source_effect_id`` carries the same link on
    # each condition; this map is the orchestrator's per-effect index of it.
    conditions_by_effect: dict[tuple[str, str, str], list[str]] = field(default_factory=dict)
    # How a creature gets free of an effect before its duration is over: the
    # save it repeats (SRD 5.2 Hold Person), the check it can take an action
    # to make (Entangle), damage or somebody who shakes it awake (Sleep).
    # Keyed by the Foundry-shaped identity tuple ``(target_id, effect.id,
    # effect.origin)``. Each spec carries the DC, the caster_id and, for a
    # spell, its ``Spell.ending`` with every effect that ends together; for a
    # stat-block action the ability and condition of its save. Written by
    # ``_record_effect_lifecycle_links`` and ``_impose_action_condition``.
    repeat_save_on_turn_end: dict[tuple[str, str, str], list[dict[str, Any]]] = field(
        default_factory=dict
    )
    # Per-call event subscribers — ``start_combat`` and ``end_combat`` push a
    # local list's ``append`` here to capture events emitted during their
    # body, then pop it on return. This is how those entry points surface
    # an ``events`` list on the result envelope without changing the
    # canonical queue-based delivery for ``narration_events``.
    event_listeners: list[Any] = field(default_factory=list)
    # The volley being resolved, ``None`` outside one (``_simultaneous_volley``).
    volley: _Volley | None = None
    # The intent ``submit_player_intent`` is resolving, ``None`` between
    # submissions: ``_emit`` reads what a refusal refused from it.
    submitted_intent: PlayerIntent | None = None
    # SRD §Reactions — 's pre-armed reaction queue (see
    # docs/dev/reaction-queue.md). Populated by a ``"ready"`` intent; drained
    # (popped + resolved) by ``_pop_pending_reaction`` when a matching trigger
    # is observed from another combatant's intent.
    pending_reactions: list[_PendingReaction] = field(default_factory=list)
    # The host's answer to a Reaction nobody armed (``start_combat``).
    choose_reaction: ReactionChoice | None = None
    # Whether each legendary creature takes its action by itself as a turn ends, before the
    # next one begins (``start_combat``).
    plays_legendary_actions: bool = False
    # Whether a Hide without ``use_bonus_action`` spends the Action (``start_combat``).
    hide_takes_action: bool = False
    # SRD §Reactions / one-round buffs — a reaction-applied effect (Shield)
    # fires DURING another actor's turn, so the generic caster-turn-end
    # duration tick (``_tick_durations_at_turn_end``) won't recur until the
    # reactor's own NEXT turn ends — one full turn too late for a "until the
    # start of your next turn" effect. Keyed by the effect owner/caster's
    # entity_id -> list of (target_id, effect.id, effect.origin) identities to
    # expire the moment that owner's OWN next TurnStarted fires (see
    # ``_emit_apply_turn_started``). Populated by ``_resolve_readied_spell_cast``.
    reaction_effects_pending_expiry: dict[str, list[tuple[str, str, str]]] = field(
        default_factory=dict
    )
    # SRD 5.2 §Actions in Combat — Help, "Assist an Attack Roll":
    # *"You momentarily distract an enemy within 5 feet of you, giving
    # Advantage to the next attack roll by one of your allies against that
    # enemy. This benefit expires at the start of your next turn."* Keyed by
    # the HELPED-AGAINST target's entity_id -> the list of helper entity_ids
    # who have an outstanding, unconsumed grant against that target (one
    # entry per ``help`` intent — a second helper against the same target
    # queues a second grant, each independently consumable by one ally
    # attack). Populated by the ``"help"`` intent branch in
    # ``submit_player_intent``; consumed (popped) after an allied attack
    # against the target rolls in this resolution (see the one-use pop
    # comment near the PC/monster attack-context build sites); expired per
    # helper at that helper's OWN next ``TurnStarted``
    # (``_emit_apply_turn_started``), never at the target's turn.
    help_grants: dict[str, list[str]] = field(default_factory=dict)
    # SRD 5.2 §Actions in Combat — Hide: the set of entity_ids
    # currently benefiting from a successful Hide check's Invisible
    # condition. Populated by ``_handle_hide`` on a successful DC 15
    # Dexterity (Stealth) check (mirrors the ``ConditionApplied`` fold onto
    # ``Combatant.conditions``); consumed (discarded, with a matching
    # ``ConditionRemoved``) the moment its member "makes an attack roll" or
    # "casts a spell with a Verbal component" (SRD 5.2 Hide's break clause).
    # The found-DC / check total is intentionally NOT stored — the SRD's
    # "an enemy finds you" and "a sound louder than a whisper" break clauses
    # are host/Search concerns out of this engine's scope (no Search action
    # or perception-vs-stealth contest is modeled here).
    hidden_entities: set[str] = field(default_factory=set)
    # SRD 5.2 §Weapon Mastery — Vex: *"If you hit a creature
    # with this weapon and deal damage to the creature, you have Advantage
    # on your next attack roll against that creature before the end of your
    # next turn."* Keyed ATTACKER entity_id -> {TARGET entity_id ->
    # rounds-remaining}. A fresh proc sets rounds-remaining to 2, or 1 for a
    # proc on another creature's turn ("before the end of your NEXT turn"
    # spans this turn's remainder plus the attacker's whole next turn, but an
    # off-turn proc has no remainder of the attacker's own turn left to
    # span); re-procing the SAME attacker/target pair REFRESHES to that same
    # value rather than stacking (riders are
    # non-stacking). Decremented for the ENDING actor's own grants at
    # ``_end_turn_and_advance`` (dropping entries that reach 0); the
    # one-use consumption pop (after that attacker's next attack roll vs
    # the SAME target lands) happens at the PC/monster attack-context build
    # sites, mirroring ``help_grants``' ``_pop_help_grant``. Populated by
    # folding ``ActivityResolutionContext.mastery_procs`` post-resolution.
    vex_grants: dict[str, dict[str, int]] = field(default_factory=dict)
    # The same for a miss of a fighter with Studied Attacks.
    study_grants: dict[str, dict[str, int]] = field(default_factory=dict)
    # SRD 5.2 Rage — "Take a Bonus Action to extend your Rage." The barbarians
    # who took that Bonus Action this turn. The ``engine:rage-extension`` hook
    # reads and clears the mark at that barbarian's turn end; the other two
    # extensions (an attack roll against an enemy, an enemy's saving throw)
    # are read from ``event_log``.
    rage_bonus_extensions: set[str] = field(default_factory=set)
    # SRD 5.2 Breath Weapon: "you can replace one of your attacks with an
    # exhalation"; Acid: "with throwing a vial of Acid". What has replaced one, by
    # creature, in its Attack action under way: the feature or the item. A new
    # Attack action starts without any.
    attacks_replaced: dict[str, set[str]] = field(default_factory=dict)
    # SRD 5.2 §Weapon Mastery — Sap: *"If you hit a creature
    # with this weapon, that creature has Disadvantage on its next attack
    # roll before the start of your next turn."* Keyed SAPPED-entity
    # entity_id -> the SOURCE attacker's entity_id (single mark; a re-proc
    # from a DIFFERENT attacker overwrites rather than stacking).
    # Cleared for the source attacker's outstanding marks at that
    # attacker's OWN next ``TurnStarted`` (``_emit_apply_turn_started``,
    # beside the Help-grant expiry sweep); the one-use consumption pop
    # (after the sapped entity's own next attack roll resolves) happens at
    # the PC/monster attack-context build sites. Populated by folding
    # ``ActivityResolutionContext.mastery_procs`` post-resolution.
    sap_marks: dict[str, str] = field(default_factory=dict)
    # SRD 5.2 §Weapon Mastery — Slow: *"If you hit a creature
    # with this weapon and deal damage to it, you can reduce its Speed by 10
    # feet until the start of your next turn. If the creature is hit more
    # than once by weapons that have this property, the Speed reduction
    # doesn't exceed 10 feet."* Keyed SLOWED-entity entity_id -> the set of
    # SOURCE attacker entity_ids whose marks are outstanding. The reduction
    # is a FLAT -10 ft in ``_effective_speed`` whenever the set is non-empty
    # (the SRD's non-stacking cap — a re-proc
    # refreshes, never stacks); ``_clamp_movement_budget`` re-projects the
    # target's unspent budget on application. Each source's marks are
    # cleared at that SOURCE attacker's own next ``TurnStarted``
    # (``_emit_apply_turn_started``, beside the Sap sweep); an entry whose
    # set empties is dropped. Populated by folding
    # ``ActivityResolutionContext.mastery_procs`` post-resolution.
    slow_marks: dict[str, set[str]] = field(default_factory=dict)
    # C18 §Monster action economy — per-entity, per-action-slug limited-use
    # state (recharge actions, N/Day trait uses). Hydrated at ``start_combat``
    # from the monster template (``_hydrate_monster_action_uses``); mutated by
    # ``_roll_recharges`` at the owner's own turn start. Absent for PCs and
    # template-less foes.
    monster_action_uses_by_entity: dict[str, dict[str, MonsterActionUses]] = field(
        default_factory=dict
    )
    # C18 — idempotency guard for ``_run_monster_turn_start``: the
    # ``(round_number, entity_id)`` pair the turn-start mechanics (legendary
    # reset, recharge rolls, regeneration) last ran for. ``None`` before the
    # first driven monster turn. Keyed by the creature, not its slot: a
    # creature that leaves the initiative order mid-round (C21) shifts every
    # later slot back by one, and a slot key would then skip the next
    # monster's turn start or run one twice.
    monster_turn_start_done: tuple[int, str] | None = None
    # C18 §Monster action economy — legendary actions. The
    # ``(round_number, actor_id)`` of the LAST turn to end (recorded in
    # ``_end_turn_and_advance`` before the round/turn-index bump), read by
    # ``_eligible_legendary_actor``'s "immediately after ANOTHER creature's
    # turn" gate. ``None`` before any turn has ended.
    last_ended_turn: tuple[int, str] | None = None
    # Whether the turn that runs is that of a creature that was dead as it began: the
    # initiative order keeps its place, but nobody has a turn there.
    turn_of_the_dead: bool = False
    # The current actor that left the initiative order while an intent or a
    # legendary action was resolving (C21). The turn passes on only once that
    # resolution completes (``_hand_off_departed_turn``), so every event it
    # emits precedes the next ``TurnStarted``. While it is set no turn is
    # running: the pointer names the next creature to open.
    departed_actor_id: str | None = None
    # C18 §Monster action economy — one-shot guard for "only one of these
    # actions can be taken at a time": every ``(round, ended_actor_id,
    # monster_id)`` window that has already spent a legendary action.
    # Never cleared — a window is identified by the (round, ended actor)
    # pair, which never repeats, so old entries are simply inert going
    # forward rather than needing eviction.
    legendary_windows_used: set[tuple[int, str, str]] = field(default_factory=set)
    # C18 §Monster action economy — Legendary Resistance. SRD 5.2:
    # "If the monster fails a saving throw, it can choose to succeed
    # instead." The engine has no mid-resolution round-trip to a host, so the
    # choice is a PRE-ARMED declaration: ``resolve_legendary_resistance``
    # increments the bearer's count here BEFORE the save it will convert is
    # even rolled. Keyed entity_id -> armed-but-not-yet-consumed use count.
    # ``activities/save_primitive.roll_save`` consults + decrements a
    # per-resolution COPY of this dict (projected by
    # ``_build_hydration_payload``); ``_sync_legendary_resistance`` reconciles
    # this authoritative dict (and ``Combatant.legendary_resistances_remaining``)
    # from the ``LegendaryResistanceUsed`` events a resolution actually
    # emitted (the "read the events" pattern the reaction drains use).
    legendary_resistance_armed: dict[str, int] = field(default_factory=dict)
    # C18 §Monster action economy — Legendary Resistance. Idempotency guard
    # for the single authoritative writer: the ``live.event_log`` index of
    # every ``LegendaryResistanceUsed`` whose decrement has already been
    # applied to ``legendary_resistance_armed`` /
    # ``Combatant.legendary_resistances_remaining``. The orchestrator-level
    # save paths (repeat save, concentration check, Grapple/Shove) decrement
    # synchronously (``_consume_armed_legendary_resistance``) and record their
    # index at emit (``_emit_legendary_resistance_used``);
    # ``_sync_legendary_resistance`` records every index it processes. Any
    # index found here is skipped, so overlapping scan windows (the
    # concentration check fires INSIDE ``resolve_activity``) never
    # double-decrement. Bounded by the combat's total uses.
    legendary_resistance_applied_event_indices: set[int] = field(default_factory=set)
    # Turn-boundary hook registry (``dnd5e_engine.turn_lifecycle``). Populated
    # by ``_register_default_turn_hooks`` in ``start_combat``; run by
    # ``_end_turn_and_advance`` / ``_begin_turn``. Every rule that fires "at the
    # start/end of a turn" registers here rather than being open-coded into the
    # advance path.
    lifecycle: TurnLifecycle = field(default_factory=TurnLifecycle)
    # C21 — caster-owned spell constructs (SRD 5.2 Spiritual Weapon's force),
    # keyed ``_construct_id(owner, spell)``. Never combatants: absent from
    # ``initiative`` and ``actor_zone``, never occupants or targets.
    constructs: dict[str, _Construct] = field(default_factory=dict)
    # The areas that go on while a spell lasts, around its caster (SRD 5.2 Spirit
    # Guardians) or on the ground (Web), in the order they were cast.
    lasting_areas: list[_LastingArea] = field(default_factory=list)
    # What the current actor has moved this turn beyond the Speed it has where it
    # stands, having come into such an Emanation (``_refit_movement``); reset at every
    # ``TurnStarted``.
    movement_overrun: int = 0
    # C21 — live transformations (SRD 5.2 Wild Shape, Polymorph) keyed by the
    # transformed creature's entity id: at most one per creature.
    transforms: dict[str, _Transform] = field(default_factory=dict)
    # C21 — roster summons (SRD 5.2 Summon Dragon's Draconic Spirit) keyed by
    # entity id. Never in ``party_ids`` / ``encounter_ids``: a summon's
    # allegiance is its owner's (``_side_of``), so every reader of the side
    # sets as "the PCs" / "the foes" stays correct.
    summons: dict[str, _Summon] = field(default_factory=dict)
    # C21 — roster summons each owner has made: never reset and never purged,
    # so a summon id is never reused.
    summon_counts: dict[str, int] = field(default_factory=dict)

    @property
    def dead_ids(self) -> frozenset[str]:
        """The dead creatures in the initiative order: every combatant whose
        ``is_alive`` is False. Derived, never stored, so it cannot disagree
        with the combatants; ``_record_death`` is what makes a creature dead.
        A dying character (0 Hit Points, still rolling death saves) is alive."""
        return frozenset(c.entity_id for c in self.initiative if not c.is_alive)


@dataclass(frozen=True)
class _PendingReaction:
    """One armed-but-not-yet-fired reaction — 's queue entry.

    Registered by a ``"ready"`` intent (``owner_id`` spends their Action to
    arm it); popped + resolved by ``_pop_pending_reaction`` the moment a
    matching ``trigger`` is next observed from any OTHER combatant's
    intent. See ``docs/dev/reaction-queue.md``.
    """

    owner_id: str
    trigger: ReactionTrigger
    spell_id: str | None
    slot_level: int | None


@dataclass
class _Construct:
    """One live spell construct. ``anchor`` is its concentration anchor's
    ``(target_id, effect_id, origin)`` identity: the construct ends when that
    effect expires. ``cast_round`` is the round of the cast that made the
    construct's immediate attack ("As a Bonus Action on your later turns")."""

    construct_id: str
    owner_id: str
    spell_id: str
    cell: str
    slot_level: int
    anchor: tuple[str, str, str]
    cast_round: int


@dataclass(eq=False)
class _LastingArea:
    """An area that goes on for as long as the spell of ``owner_id`` lasts: an Emanation that
    moves with its caster, or with ``ground`` one that stays where it was put
    (``template`` around ``origin``, or from there in ``direction``). SRD 5.2
    Spirit Guardians: "When you cast this spell, you can designate creatures to be
    unaffected by it" (``spared_ids``, its caster among them). ``anchor`` is its
    concentration anchor's ``(target_id, effect_id, origin)`` identity: the Emanation
    ends when that effect expires. What is on the ground ends with the concentration of its
    caster (``_drop_concentration``) or after ``turns_left`` of its caster's turns.
    ``save_dc`` is the DC of the item that cast it, ``None``
    for the caster's own. ``inside`` are the creatures it affects that stand in it, as of
    the last movement (``_follow_areas``), ``saved`` those that have made its save since the
    last ``TurnStarted`` ("A creature makes this save only once per turn"), and ``covers``
    the cells it last covered, by its point of origin (``_covered_cells``)."""

    owner_id: str
    spell_id: str
    slot_level: int
    spellcasting_ability: str | None
    save_dc: int | None
    damage_type_choices: dict[str, str]
    template: AreaTemplate
    spared_ids: frozenset[str] = frozenset()
    halves_speed: bool = False
    anchor: tuple[str, str, str] | None = None
    ground: LastingGround | None = None
    origin: str | None = None
    direction: tuple[int, int] | None = None
    turns_left: int | None = None
    inside: set[str] = field(default_factory=set)
    saved: set[str] = field(default_factory=set)
    covers: tuple[str, frozenset[str]] | None = None

    @property
    def catches_who_comes(self) -> bool:
        """Whether it does something to a creature that walks into it."""
        return self.ground is None or not self.ground.caught.isdisjoint({"enter", "step"})


@dataclass
class _Transform:
    """One live transformation. ``stash`` holds the original value of every
    ``Combatant`` field the form replaced; ``original_monster_slug`` /
    ``original_action_uses`` the monster target's own stat block (``None`` for
    a Character, or a Monster with no template). ``(effect_id, origin)`` names
    the effect whose expiry reverts it."""

    entity_id: str
    form_slug: str
    source: TransformSource
    effect_id: str
    origin: str
    stash: dict[str, Any]
    original_monster_slug: str | None
    original_action_uses: dict[str, MonsterActionUses] | None
    form_proficiency_bonus: int
    attacks_per_action: int
    clears_temp_hp_on_end: bool


@dataclass
class _Summon:
    """One summoned creature in the initiative order (C21): SRD 5.2 Summon
    Dragon's Draconic Spirit. ``anchor`` is its caster's concentration-anchor
    ``(target_id, effect_id, origin)`` identity: the creature disappears when
    that effect expires ("when the spell ends"). ``magnitudes`` and
    ``attacks_per_action`` are fixed when it is seated, from the slot level
    and its caster ("Use the spell slot's level for the spell's level in the
    stat block")."""

    entity_id: str
    owner_id: str
    spell_id: str
    stat_block_slug: str
    slot_level: int
    anchor: tuple[str, str, str]
    magnitudes: StatBlockMagnitudes
    attacks_per_action: int
