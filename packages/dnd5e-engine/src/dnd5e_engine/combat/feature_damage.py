"""The damage a class feature adds to a spell or to a hit, without anything being spent."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.combat.roster import _class_levels, _features_in_force

if TYPE_CHECKING:
    from dnd5e_srd_data import Spell, Weapon

    from dnd5e_engine.combat.intents import PlayerIntent
    from dnd5e_engine.combat.live_state import _LiveCombat
    from dnd5e_engine.types.combat import Combatant

# SRD 5.2 Potent Spellcasting: "Add your Wisdom modifier to the damage you deal with any
# Cleric cantrip"; the Druid's says it of any Druid cantrip.
_POTENT_SPELLCASTING: Final[Mapping[str, str]] = {
    "blessed-strikes-potent-spellcasting": "cleric",
    "elemental-fury-potent-spellcasting": "druid",
}

# SRD 5.2 Divine Strike and Primal Strike: per feature, what raises its 1d8 to 2d8, and the
# damage types the attacker chooses from.
_STRIKES: Final[Mapping[str, tuple[str, tuple[str, ...]]]] = {
    "blessed-strikes-divine-strike": ("improved-blessed-strikes", ("radiant", "necrotic")),
    "elemental-fury-primal-strike": (
        "improved-elemental-fury",
        ("cold", "fire", "lightning", "thunder"),
    ),
}


# Which cantrip an invocation goes with isn't kept, so it is the one nearly everybody takes.
CANTRIP_OF_THE_INVOCATIONS: Final = "eldritch-blast"


def spell_damage_bonus(live: _LiveCombat, caster: Combatant, spell: Spell | None) -> int:
    """What ``caster`` adds to every damage roll of ``spell``. SRD 5.2 Agonizing Blast:
    "Choose one of your known Warlock cantrips that deals damage. You can add your Charisma
    modifier to that spell's damage rolls"."""
    if spell is None or spell.level != 0:
        return 0
    features = _features_in_force(live, caster)
    bonus = sum(
        max(0, ability_modifier_of(caster, "wis"))
        for feature, class_slug in _POTENT_SPELLCASTING.items()
        if feature in features and class_slug in spell.classes
    )
    if spell.slug == CANTRIP_OF_THE_INVOCATIONS and "agonizing-blast" in features:
        bonus += max(0, ability_modifier_of(caster, "cha"))
    return bonus


def spell_damage_bonus_once(live: _LiveCombat, caster: Combatant, spell: Spell | None) -> int:
    """What ``caster`` adds to one damage roll of ``spell``. SRD 5.2 Empowered Evocation:
    "Whenever you cast a Wizard spell from the Evocation school, you can add your Intelligence
    modifier to one damage roll of that spell"."""
    if spell is None or spell.school != "evo" or "wizard" not in spell.classes:
        return 0
    if "wizard" not in _class_levels(caster):
        return 0
    if "empowered-evocation" not in _features_in_force(live, caster):
        return 0
    return max(0, ability_modifier_of(caster, "int"))


def affinity(live: _LiveCombat, caster: Combatant, spell: Spell | None) -> tuple[str, int] | None:
    """The damage type of ``caster``'s Elemental Affinity, and what it adds to one damage roll
    of a spell that deals it. SRD 5.2: "when you cast a spell that deals damage of that type,
    you can add your Charisma modifier to one damage roll of that spell"."""
    if spell is None or "elemental-affinity" not in _features_in_force(live, caster):
        return None
    chosen = (t.partition(":")[2] for t in caster.chosen_traits if t.startswith("affinity:"))
    bonus = max(0, ability_modifier_of(caster, "cha"))
    return next(((damage_type, bonus) for damage_type in chosen), None)


def strike(
    live: _LiveCombat, attacker: Combatant, intent: PlayerIntent, weapon: Weapon | None
) -> tuple[str, str] | None:
    """The dice and the type Divine Strike or Primal Strike adds to the next hit of
    ``attacker``: "Once on each of your turns when you hit a creature with an attack roll using
    a weapon", and for the Druid also with "a Beast form's attack in Wild Shape"."""
    if attacker.strike_spent_this_turn or live.current_actor_id != attacker.entity_id:
        return None
    armed = weapon is not None and weapon.slug != "unarmed-strike"
    features = _features_in_force(live, attacker)
    for feature, (improved, types) in _STRIKES.items():
        as_a_beast = intent.stat_block_action_id and feature == "elemental-fury-primal-strike"
        if feature in features and (armed or as_a_beast):
            chosen = intent.damage_type if intent.damage_type in types else types[0]
            return "2d8" if improved in features else "1d8", str(chosen)
    return None


__all__ = [
    "CANTRIP_OF_THE_INVOCATIONS",
    "affinity",
    "spell_damage_bonus",
    "spell_damage_bonus_once",
    "strike",
]
