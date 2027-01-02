"""The one way from the live fight to the context an Activity resolves in.

``context_for`` is given four parts: the creature that acts (read from the fight),
the scene (whom it acts on, and from where), the source (``SourceFacts``) and the
swing (``Swing``). What a resolution path leaves out of that, ``PATH_DIFFERENCES``
says, and ``_LEFT_OUT`` says which fields each of its cells stands for.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal, NotRequired

from dnd5e_srd_data.schema.common import DamagePartBlock, PassiveEffect
from dnd5e_srd_data.schema.item import Weapon
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.conjuration import (
    UNSUMMONED_ROLL_DATA,
    ConjurationCarrier,
    StatBlockMagnitudes,
    SummonRollData,
    enchant_weapon,
)
from dnd5e_engine.activities.context import (
    ActivityResolutionContext,
    DamageReaction,
    HitReaction,
)
from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.combat.act import PATH_DIFFERENCES, Difference, ResolutionPath
from dnd5e_engine.combat.aiming import martial_arts_active
from dnd5e_engine.combat.effect_projection import (
    Hydration,
    Wards,
    extra_damage_on_marked,
    hydration_payload,
    saves_settled_by_text,
    shown_up_by,
    what_wards,
)
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.names import HUNTERS_MARK
from dnd5e_engine.combat.roster import (
    class_levels_of,
    current_stat_block_slug,
    dodge_benefit_active,
    imbued_with,
    is_proficient_with_weapon,
    own_attack_magnitudes_of,
    scale_values_of,
    stat_block_magnitudes_of,
)
from dnd5e_engine.combat.targeting import (
    attacker_vex_advantage_map,
    combatant_can_see,
    condition_source_entity,
    grappled_by_map,
    hostile_adjacent_to_attacker,
    invisibility_pierced_maps,
    marked_by,
    pack_tactics_map,
    sees_source_of_fear,
    sneak_ally_adjacent_map,
    target_beyond_normal_range_map,
    target_cover_map,
    target_distance_map,
    target_help_advantage_map,
    target_visibility_maps,
)
from dnd5e_engine.events import CombatEvent
from dnd5e_engine.spatial import CoverDegree
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect, EffectSource


def path_of(intent: PlayerIntent) -> ResolutionPath:
    """The path of an intent that resolves activities through the player's own act."""
    if intent.stat_block_action_id:
        return ResolutionPath.BEAST_FORM_ACTION
    return (
        ResolutionPath.ITEM_CAST if intent.intent_type == "use_item" else ResolutionPath.PLAYER_ACT
    )


@dataclass(frozen=True)
class Scene:
    """Whom the act is on, and where it is measured from."""

    targets: list[Combatant]
    # Cleave's second target: everything said of a target is said of it too, but it is
    # not among the targets, which damage and effects fall on.
    cleave_candidate: Combatant | None = None
    # The cell that cover counts from, an area's point of origin; ``None`` for the actor's.
    cover_origin: str | None = None
    # The cell of a force that strikes for the actor: distance counts from it too.
    distance_origin: str | None = None
    # Who chooses to fail every save asked here.
    willing_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SourceFacts:
    """What the resolved activities come from: a spell, an item, a feature or a stat
    block action. The defaults are those of an act that casts no spell."""

    slot_level: int | None = None
    base_spell_level: int | None = None
    spellcasting_ability: str | None = None
    concentration: bool = False
    passive_effects: Sequence[PassiveEffect] = ()
    spell_book: Mapping[str, Spell] = field(default_factory=dict)
    effect_source: EffectSource | None = None
    # The spell or item whose text may settle a target's save, or give it Advantage or
    # Disadvantage.
    text_slug: str | None = None
    # A stat block's own action: it rolls with that block's numbers.
    own_numbers: bool = False
    # A feature's or an item's save activity states its own DC.
    states_own_dc: bool = False
    activity_source_id: str | None = None
    cast_level_override: int | None = None
    damage_type_choices: Mapping[str, str] | None = None
    healing_minimums: Mapping[str, int] | None = None
    item_user_abilities: Sequence[str] | None = None
    item_spell_modifier: int | None = None
    item_uses_remaining: int | None = None
    scaling_value: int | None = None
    conjuration: ConjurationCarrier | None = None
    potent_cantrip: bool = False
    # A DC that is fixed whoever the caster is now: a lasting area's, as it was cast.
    save_dc: int | None = None
    spell_option_id: str | None = None
    caster_checks: bool = False
    healing_bonus: int = 0
    healing_is_shared: bool = False
    heals_at_most: bool = False
    spell_damage_bonus: int = 0
    spell_damage_bonus_once: int = 0
    affinity: tuple[str, int] | None = None


@dataclass(frozen=True)
class Swing:
    """What is particular to this attack roll, whatever it comes from."""

    # The weapon as the resolver is given it (enchanted), and as it was fetched.
    weapon: Weapon | None = None
    base_weapon: Weapon | None = None
    opportunity: bool = False
    knock_out: bool = False
    weapon_damage_type: str | None = None
    use_versatile_damage: bool = False
    suppress_positive_ability_damage_mod: bool = False
    cleave_available: bool = False
    granted_die: str | None = None
    strike: tuple[str, str] | None = None
    brutal_dice: str | None = None
    # Of the hit whose damage this adds to (Divine Smite): whether it was a Critical Hit,
    # and the least that a die of it counts.
    in_crit: bool = False
    attack_die_floor: int | None = None


_NO_SPELL: Final = SourceFacts()
_NO_SWING: Final = Swing()


# What the fight says, by the name of the builder's argument. ``NotRequired`` is what a
# path can leave out.
class _CreatureFacts(Hydration):
    undead_fortitude_holds: dict[str, bool]
    hit_reaction: NotRequired[HitReaction | None]
    damage_reaction: NotRequired[DamageReaction | None]
    scale_values: NotRequired[dict[str, int | str]]
    class_levels: NotRequired[dict[str, int]]
    martial_arts: bool
    active_effects: NotRequired[Sequence[ActiveEffect]]
    sneak_attack_spent: dict[str, bool]
    savage_attacker_spent: dict[str, bool]
    on_hit_extra_damage: NotRequired[dict[str, tuple[DamagePartBlock, ...]]]
    hunted_ids: NotRequired[frozenset[str]]
    attacker_grappler_id: str | None
    attacker_fear_source_in_sight: NotRequired[bool]
    attacker_ranged_in_melee: NotRequired[bool]
    attacker_sapped: NotRequired[bool]
    attacker_in_sunlight: NotRequired[bool]
    stat_block_magnitudes: NotRequired[StatBlockMagnitudes | None]
    summon_roll_data: NotRequired[SummonRollData | None]


class _SceneFacts(Wards):
    shown_up_by: NotRequired[dict[str, str]]
    target_cover: NotRequired[dict[str, CoverDegree]]
    target_distance_ft: dict[str, int]
    target_dodging: NotRequired[dict[str, bool]]
    target_help_advantage: NotRequired[dict[str, bool]]
    target_unseen: NotRequired[dict[str, bool]]
    attacker_unseen_by: NotRequired[dict[str, bool]]
    attacker_invisibility_pierced_by: NotRequired[dict[str, bool]]
    target_invisibility_pierced: NotRequired[dict[str, bool]]
    attacker_vex_advantage: NotRequired[dict[str, str]]
    pack_tactics_ally_adjacent: NotRequired[dict[str, bool]]
    sneak_attack_ally_adjacent: dict[str, bool]
    target_grappled_by_attacker: NotRequired[dict[str, bool]]
    knock_out_ids: NotRequired[frozenset[str]]
    is_proficient_attack: bool
    target_beyond_normal_range: dict[str, bool]
    weapon_enchantment_to_hit: int


class _Facts(_CreatureFacts, _SceneFacts):
    pass


_LeftOut = Literal[
    "active_effects",
    "attacker_fear_source_in_sight",
    "attacker_in_sunlight",
    "attacker_invisibility_pierced_by",
    "attacker_ranged_in_melee",
    "attacker_sapped",
    "attacker_unseen_by",
    "attacker_vex_advantage",
    "blurred_ids",
    "class_levels",
    "damage_reaction",
    "duplicates",
    "hit_reaction",
    "hunted_ids",
    "knock_out_ids",
    "next_attack_spoiled_by",
    "on_hit_extra_damage",
    "pack_tactics_ally_adjacent",
    "scale_values",
    "shown_up_by",
    "stat_block_magnitudes",
    "summon_roll_data",
    "target_cover",
    "target_dodging",
    "target_grappled_by_attacker",
    "target_help_advantage",
    "target_invisibility_pierced",
    "target_unseen",
    "warded_ids",
]

#: The facts that each cell leaves at the builder's default. A cell that is not here changes
#: what a path does; ``NO_SAVE_CLAUSE`` alone is read by ``context_for`` itself.
_LEFT_OUT: Final[Mapping[Difference, tuple[_LeftOut, ...]]] = MappingProxyType(
    {
        Difference.NO_SUNLIGHT_SENSITIVITY: ("attacker_in_sunlight",),
        Difference.NO_OWN_EFFECTS: ("active_effects",),
        Difference.NO_COVER_OR_SIGHT: (
            "target_cover",
            "target_unseen",
            "attacker_unseen_by",
            "attacker_invisibility_pierced_by",
            "target_invisibility_pierced",
            "attacker_fear_source_in_sight",
        ),
        Difference.NO_ATTACK_ROLL_FACTS: (
            "on_hit_extra_damage",
            "hunted_ids",
            "shown_up_by",
            "blurred_ids",
            "warded_ids",
            "duplicates",
            "next_attack_spoiled_by",
            "target_dodging",
            "target_help_advantage",
            "pack_tactics_ally_adjacent",
            "attacker_vex_advantage",
            "attacker_sapped",
            "attacker_ranged_in_melee",
            "hit_reaction",
        ),
        Difference.NO_CHOSEN_SHIELD: ("hit_reaction",),
        Difference.NO_GRAPPLER: ("target_grappled_by_attacker",),
        Difference.NO_CLASS_NUMBERS: ("scale_values", "class_levels"),
        Difference.NO_FORM_NUMBERS: ("stat_block_magnitudes",),
        Difference.NO_SUMMON_LEVEL: ("summon_roll_data",),
        Difference.NO_UNASKED_KNOCK_OUT: ("knock_out_ids",),
        Difference.NO_DAMAGE_REACTION: ("damage_reaction",),
    }
)


def context_for(
    live: LiveCombat,
    path: ResolutionPath,
    actor: Combatant,
    scene: Scene,
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    out: ActOutput,
    source: SourceFacts = _NO_SPELL,
    swing: Swing = _NO_SWING,
    payload: Hydration | None = None,
) -> ActivityResolutionContext:
    """The context of one resolution on ``path``; what it carries from the fight goes
    into ``out``. ``payload`` is everybody's modifiers, which ``hydration_payload`` gives:
    for a caller that changes them, or that shares them between several contexts."""
    payload = payload if payload is not None else hydration_payload(live)
    differences = PATH_DIFFERENCES[path]
    facts: _Facts = {
        **_creature_facts(live, actor, payload),
        **_scene_facts(live, actor, scene, swing),
    }
    for difference in differences:
        for name in _LEFT_OUT.get(difference, ()):
            del facts[name]
    settled_saves = (
        saves_settled_by_text(
            live, actor, source.text_slug, scene.targets, payload["save_modifiers"]
        )
        # Not dropped after the call, which also writes into the payload.
        if source.text_slug is not None and Difference.NO_SAVE_CLAUSE not in differences
        else {}
    )
    if source.own_numbers:
        facts["stat_block_magnitudes"] = own_attack_magnitudes_of(live, actor)
    return build_activity_context(
        actor,
        scene.targets,
        rng=rng,
        event_emitter=event_emitter,
        out=out,
        slot_level=source.slot_level,
        base_spell_level=source.base_spell_level,
        spellcasting_ability=source.spellcasting_ability,
        concentration=source.concentration,
        source_passive_effects=list(source.passive_effects),
        spell_book=dict(source.spell_book),
        effect_source=source.effect_source,
        activities_state_own_dc=source.states_own_dc,
        activity_source_id=source.activity_source_id,
        cast_level_override=source.cast_level_override,
        damage_type_choices=source.damage_type_choices,
        healing_minimums=source.healing_minimums,
        item_user_abilities=source.item_user_abilities,
        item_spell_modifier=source.item_spell_modifier,
        item_uses_remaining=source.item_uses_remaining,
        scaling_value=source.scaling_value,
        conjuration=source.conjuration,
        potent_cantrip=source.potent_cantrip,
        is_opportunity_attack=swing.opportunity,
        knock_out=swing.knock_out,
        # Read for a chosen knock-out, and for one the engine decides: that never picks
        # a summon.
        knock_out_exempt_ids=frozenset(live.summons) if swing.knock_out else frozenset(),
        weapon_damage_type=swing.weapon_damage_type,
        use_versatile_damage=swing.use_versatile_damage,
        suppress_positive_ability_damage_mod=swing.suppress_positive_ability_damage_mod,
        cleave_available=swing.cleave_available,
        cleave_candidate=scene.cleave_candidate,
        granted_die=swing.granted_die,
        settled_saves=settled_saves,
        fixed_save_dc=source.save_dc,
        willing_ids=scene.willing_ids,
        spell_option_id=source.spell_option_id,
        caster_checks=source.caster_checks,
        healing_bonus=source.healing_bonus,
        healing_is_shared=source.healing_is_shared,
        heals_at_most=source.heals_at_most,
        spell_damage_bonus=source.spell_damage_bonus,
        spell_damage_bonus_once=source.spell_damage_bonus_once,
        affinity=source.affinity,
        strike=swing.strike,
        brutal_dice=swing.brutal_dice,
        attack_die_floor=swing.attack_die_floor,
        variables={"in_crit": 1} if swing.in_crit else {},
        **facts,
    )


def _creature_facts(live: LiveCombat, actor: Combatant, payload: Hydration) -> _CreatureFacts:
    """What the fight says of the creature that acts, and of everyone's modifiers."""
    from dnd5e_engine.combat import reactions  # cycle

    return {
        **payload,
        # C18 §Monster action economy, Undead Fortitude is a TARGET-side
        # trait, so this handshake dict goes into every context. See
        # ``LiveCombat.undead_fortitude_holds`` / ``Carried.undead_fortitude_holds``
        # for the full contract — this MUST be the live
        # object itself, never a copy.
        "undead_fortitude_holds": live.undead_fortitude_holds,
        "hit_reaction": reactions.shield_reaction(live, actor),
        "damage_reaction": reactions.damage_reaction_for(live, actor),
        # The caster's ScaleValue magnitudes + class levels, pre-resolved at
        # the seam (loader access here): ``@scale.*`` /
        # ``@classes.<class>.levels`` formula tokens read these carriers.
        "scale_values": scale_values_of(actor),
        "class_levels": class_levels_of(actor),
        # SRD 5.2 Martial Arts: PRE-RESOLVED (armor/Shield + the granted
        # feature) — ``attack.py`` still gates per swing on the weapon being
        # unarmed or a Monk weapon.
        "martial_arts": martial_arts_active(actor),
        # SRD §Advantage / §Sneak Attack — the caster's own active effects
        # (attacker-side advantage flags).
        "active_effects": tuple(live.active_effects.get(actor.entity_id, [])),
        # The per-turn uses, rebuilt from the live Combatant flags
        # (``record_savage_attacker_spent`` writes it back).
        "sneak_attack_spent": {actor.entity_id: actor.sneak_attack_spent_this_turn},
        "savage_attacker_spent": {actor.entity_id: actor.savage_attacker_spent_this_turn},
        "on_hit_extra_damage": extra_damage_on_marked(live, actor),
        "hunted_ids": marked_by(live, actor.entity_id, HUNTERS_MARK),
        "attacker_grappler_id": condition_source_entity(live, actor, "grappled"),
        # SRD 5.2 Frightened line-of-sight gate (C16b): PRE-RESOLVED
        # attacker-own-perception flag.
        "attacker_fear_source_in_sight": sees_source_of_fear(live, actor),
        # SRD 5.2 "Ranged Attacks in Close Combat": per-ATTACKER flag folded
        # into attack disadvantage (attack.py, "ranged_in_melee") for an
        # effectively-ranged attack.
        "attacker_ranged_in_melee": hostile_adjacent_to_attacker(live, actor),
        # SRD 5.2 §Weapon Mastery, Sap. A monster's attack makes no such mark
        # (no ``Weapon``), but can use up what a weapon hit left.
        "attacker_sapped": actor.entity_id in live.sap_marks,
        # C18 §Monster action economy, Sunlight Sensitivity.
        "attacker_in_sunlight": live.scene_sunlight,
        # C21: a transformed creature rolls at its form's real scores and
        # Proficiency Bonus, and a summon at those it was seated with.
        "stat_block_magnitudes": stat_block_magnitudes_of(live, actor),
        # A summon stat block seated with no summoner (an Animated Object
        # fought as a foe) reads the level its spell prints it at.
        "summon_roll_data": UNSUMMONED_ROLL_DATA.get(
            current_stat_block_slug(live, actor.entity_id) or ""
        ),
    }


def _scene_facts(live: LiveCombat, actor: Combatant, scene: Scene, swing: Swing) -> _SceneFacts:
    """What holds between the actor and each creature the act is on."""
    targets = (
        scene.targets
        if scene.cleave_candidate is None
        else [*scene.targets, scene.cleave_candidate]
    )
    target_unseen, attacker_unseen_by = target_visibility_maps(live, actor, targets)
    attacker_invisibility_pierced_by, target_invisibility_pierced = invisibility_pierced_maps(
        live, actor, targets
    )
    return {
        "shown_up_by": shown_up_by(live, actor, targets),
        **what_wards(live, actor, targets),
        "target_cover": target_cover_map(
            live, actor.entity_id, targets, origin_cell=scene.cover_origin
        ),
        "target_distance_ft": _distances(live, actor, targets, scene.distance_origin),
        # SRD 5.2 §Actions in Combat, Dodge (C16b): *"any attack roll made
        # against you has Disadvantage if you can see the attacker"*: the
        # dodging target must also see THIS attacker.
        "target_dodging": {
            t.entity_id: dodge_benefit_active(live, t) and combatant_can_see(live, t, actor)
            for t in targets
        },
        # SRD 5.2 §Actions in Combat, Help, Assist an Attack Roll: from an
        # ally of the attacker, a monster's or a character's. The one-use pop
        # fires after resolution.
        "target_help_advantage": target_help_advantage_map(live, actor.entity_id, targets),
        "target_unseen": target_unseen,
        "attacker_unseen_by": attacker_unseen_by,
        "attacker_invisibility_pierced_by": attacker_invisibility_pierced_by,
        "target_invisibility_pierced": target_invisibility_pierced,
        # SRD 5.2 §Weapon Mastery, Vex: PRE-RESOLVED per-target vex grants.
        "attacker_vex_advantage": attacker_vex_advantage_map(live, actor.entity_id, targets),
        # C18 §Monster action economy, Pack Tactics holds whichever entry
        # point drives its bearer: a monster's turn, a form's (C21) or a
        # host-driven monster's. ``attack.py`` applies it only to an attacker
        # carrying the trait.
        "pack_tactics_ally_adjacent": pack_tactics_map(live, actor, targets),
        # The per-target ally-adjacent predicate of Sneak Attack, a spatial read
        # owned here, not in the pure resolver.
        "sneak_attack_ally_adjacent": sneak_ally_adjacent_map(live, actor, targets),
        # SRD 5.2 Grappler: which targets this attacker grapples.
        "target_grappled_by_attacker": grappled_by_map(live, actor, targets),
        "knock_out_ids": _knocked_out_unasked(live, actor, targets),
        # SRD 5.2 §Weapon Proficiency (C15): ``True`` for no weapon, and for a
        # creature whose host never listed its proficiencies.
        "is_proficient_attack": is_proficient_with_weapon(actor, swing.weapon),
        # SRD 5.2 §Range, "beyond normal range". A creature that an opportunity
        # attack strikes is still inside its reach, even one an Unarmed Strike
        # reaches past the weapon's range.
        "target_beyond_normal_range": (
            {}
            if swing.opportunity
            else target_beyond_normal_range_map(live, actor.entity_id, swing.weapon, targets)
        ),
        "weapon_enchantment_to_hit": _weapon_enchantment_to_hit(
            actor, swing.base_weapon, swing.weapon
        )
        + _sacred_to_hit(live, actor, swing.weapon),
    }


def _distances(
    live: LiveCombat, actor: Combatant, targets: list[Combatant], origin: str | None
) -> dict[str, int]:
    if origin is None:
        return target_distance_map(live, actor.entity_id, targets)
    found = {}
    for target in targets:
        cell = live.actor_zone.get(target.entity_id)
        distance = live.topology.distance_ft(origin, cell) if cell else None
        if distance is not None:
            found[target.entity_id] = distance
    return found


def _knocked_out_unasked(
    live: LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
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


def enchanted_weapon(live: LiveCombat, attacker: Combatant, weapon: Weapon | None) -> Weapon | None:
    """``weapon`` with the attacker's live enchantments applied (the weapon
    itself when none names it); ``None`` for a weapon-less intent."""
    if weapon is None:
        return None
    return enchant_weapon(weapon, live.active_effects.get(attacker.entity_id, ()))


def _weapon_enchantment_to_hit(
    attacker: Combatant, base: Weapon | None, enchanted: Weapon | None
) -> int:
    """The enchantment's to-hit a host-pinned ``attack_bonus`` would drop:
    ``to_hit_bonus`` returns a pinned value verbatim, before the weapon's
    ``magical_bonus``, so the delta rides on top of the pin (as Archery does).
    0 for an unpinned attacker, whose ``magical_bonus`` already counts."""
    if attacker.attack_bonus is None or base is None or enchanted is None:
        return 0
    return enchanted.magical_bonus - base.magical_bonus


def _sacred_to_hit(live: LiveCombat, attacker: Combatant, weapon: Weapon | None) -> int:
    """ "You add your Charisma modifier to attack rolls you make with that weapon
    (minimum bonus of +1)"."""
    if not imbued_with(live, attacker.entity_id, weapon):
        return 0
    return max(1, ability_modifier_of(attacker, "cha"))
