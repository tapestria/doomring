# API reference

Rendered from source docstrings, covering the public API surface. What a fight needs
is exported from the top-level `dnd5e_engine` package (`dnd5e_engine.__all__`). The
rest is imported from the module it is shown under, and each of those modules lists
its public names in its own `__all__`. A name that no `__all__` lists can change in
any release. `tests/test_public_api_surface.py` pins the top-level names and the
public modules.

For what the engine actually resolves behind these signatures, see the
[capability matrix](capabilities.md).

## Combat loop

::: dnd5e_engine.orchestrator
    options:
      members_order: source
      members:
        - start_combat
        - submit_player_intent
        - advance_monster_turn
        - resolve_legendary_resistance
        - end_combat
        - release_combat
        - freeze_combat
        - thaw_combat
        - narration_events
        - get_actor_active_effects
        - get_live
        - movement_by_cell
        - drain_pending_events
        - open_bonus_attacks
        - preview_area
        - hold_opportunity_attacks
        - adjudicate
        - resolved_feature_activities
        - can_use_mastery
        - brutal_strike_choice
        - unread_changes
        - ReactionOffer
        - REACTION_FEATURES
        - PlayerIntent
        - CombatHandle
        - IntentRejectedError

## Results and outcome

::: dnd5e_engine.results
    options:
      members_order: source

::: dnd5e_engine.outcome
    options:
      members_order: source
      members:
        - CombatOutcome
        - DeathRecord
        - KnockOutRecord
        - LootDrop

## Content loading

The engine ships no rules data. It reads typed content through a process-wide
`AssetLoader`, which defaults to the bundled SRD 5.2 corpus. Install your own to
drive the engine from a different corpus.

::: dnd5e_engine.lib_loader
    options:
      members_order: source
      members:
        - get_lib_loader
        - configure_lib_loader

## Checks

::: dnd5e_engine.check
    options:
      members_order: source
      members:
        - resolve_check
        - CheckSpec
        - CheckResult
        - CheckKind

## Scene and grid specs

::: dnd5e_engine.specs
    options:
      members_order: source

::: dnd5e_engine.spatial
    options:
      members_order: source
      members:
        - cell_id
        - parse_cell
        - GridTopology
        - SpatialTopology

## Character building

::: dnd5e_engine.build_spec
    options:
      members_order: source
      members:
        - make_build_spec
        - CharacterBuildSpec
        - AbilityScores
        - CombatInstance
        - DerivedSheet
        - derive_sheet
        - derive_multiclass_slots
        - derive_multiclass_pact_slots
        - prepared_spell_limit

::: dnd5e_engine.rules.character
    options:
      members_order: source
      members:
        - BuildRefusedError
        - AbilityName
        - ABILITY_NAME_BY_CODE
        - AbilityScoreMethod
        - validate_ability_score_method
        - ability_score_improvement
        - HpMode
        - hit_die_size
        - fixed_hit_points
        - AcCalcMode
        - armor_class
        - armor_speed_penalty
        - mastery_categories
        - weapon_mastery_count
        - names_weapon
        - subclass_gate_level

::: dnd5e_engine.rules.uses
    options:
      members_order: source

::: dnd5e_engine.activities.scale
    options:
      members_order: source
      members:
        - build_scale_values
        - feature_owners

::: dnd5e_engine.activities.passive_stats
    options:
      members_order: source
      members:
        - interpret_passive_stats
        - DerivedPassiveStats

::: dnd5e_engine.types.senses
    options:
      members_order: source

::: dnd5e_engine.activities.actor_stats
    options:
      members_order: source
      members:
        - ABILITY_CODES
        - ability_modifier_of
        - proficiency_bonus_of
        - skill_ability

::: dnd5e_engine.activities.attack
    options:
      members_order: source
      members:
        - is_monk_weapon

## Spellcasting

Pure SRD 5.2 spell-slot tables and derivations (C17) — per-class Spellcasting
slots, Pact Magic, multiclass slot-table lookups, upcast target-count
scaling, and out-of-combat Ritual resolution. Zero I/O, zero host imports.

::: dnd5e_engine.spellcasting
    options:
      members_order: source
      members:
        - derive_spell_slots
        - derive_pact_slots
        - multiclass_caster_level
        - slots_for_caster_level
        - effective_caster_level
        - resolve_target_count
        - count_scales_with_cast_level
        - cast_options
        - CastOption
        - damage_choices
        - resistance_choices
        - later_activities
        - can_cast_prepared
        - resolve_ritual_cast
        - RitualCast
        - SPELL_SLOT_TABLE
        - PACT_SLOT_TABLE
        - attack_count
        - counted_activity
        - creatures_affected
        - follows_a_hit
        - on_hit_extra_damage
        - only_on_its_caster
        - lasting_emanation
        - lasting_ground
        - LEAPS_FT

### Areas

::: dnd5e_engine.areas
    options:
      members_order: source
      members:
        - AreaTemplate
        - area_activity
        - area_template
        - area_cells
        - creature_count

### Summons, shapes and teleports

::: dnd5e_engine.activities.conjuration
    options:
      members_order: source
      members:
        - CONSTRUCTS
        - SUMMONS
        - wild_shape_tier

::: dnd5e_engine.activities.teleport
    options:
      members_order: source
      members:
        - TELEPORT_SPELLS
        - TELEPORT_FEATURES
        - Teleport

## Building a party member

::: dnd5e_engine.build_party
    options:
      members_order: source
      members:
        - build_party_member

## What a spell or an item says of its target

Whom the text of a spell or an item can affect at all, and whose saving throw
goes another way. For a host that wants to know before it submits an intent.

::: dnd5e_engine.spell_clauses
    options:
      members_order: source
      members:
        - ONLY_ON
        - NOT_ON_THE_UNWILLING
        - ITEMS_THAT_BIND
        - SaveOutcome
        - can_affect
        - can_be_bound
        - creature_type_of
        - save_clause

## Live combat view

::: dnd5e_engine.views
    options:
      members_order: source
      members:
        - LiveCombatView
        - WayOut
        - EmanationView
        - GroundView
        - AreaPreview
        - BonusAttack

## Rest & recovery

::: dnd5e_engine.rest
    options:
      members_order: source
      members:
        - resolve_short_rest
        - resolve_long_rest
        - recover_feature_uses
        - recover_item_uses
        - recover_slotless_casts
        - HitDicePool
        - RestOutcome
        - RecoveryPeriod

## Effects

::: dnd5e_engine.types.effects
    options:
      members_order: source
      members:
        - ActiveEffect
        - ActiveEffectChange
        - ActiveEffectDuration
        - EffectSource

::: dnd5e_engine.activities.effects
    options:
      members_order: source
      members:
        - HP_MAX_KEY
        - opens_to_attack
        - hides_until_it_acts
        - shows_up
        - takes_invisibility_away
        - passive_effect_to_active_effect

## Dice

::: dnd5e_engine.rules.effects
    options:
      members_order: source
      members:
        - roll_dice_str
        - filter_changes_by_bucket
        - apply_changes_to_check
        - once_per_spell

## Events and intent types

::: dnd5e_engine.events
    options:
      members_order: source
      members:
        - CombatEvent
        - DamageApplied
        - DamageRoll
        - DiceGroup
        - EffectApplied
        - EffectExpired
        - ConcentrationDropped
        - HeldOn
        - AdvantageSource
        - IntentType
