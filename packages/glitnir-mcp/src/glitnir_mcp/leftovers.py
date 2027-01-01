"""What an action does that the rules engine leaves to the table, and the text to play it by:
the reply names both, so that nobody takes a spell for played that is played by half."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import takewhile
from typing import Any

from dnd5e_engine import CombatEvent, PlayerIntent, later_activities, unread_changes
from dnd5e_engine.activities.conjuration import CONSTRUCTS
from dnd5e_engine.activities.effects import (
    opens_to_attack,
    spoils_next_attack,
    takes_invisibility_away,
)
from dnd5e_engine.activities.teleport import TELEPORT_SPELLS
from dnd5e_engine.events import (
    ConditionApplied,
    DamageApplied,
    Death,
    EffectApplied,
    HealingApplied,
    SaveRolled,
    SpellCast,
)
from dnd5e_engine.spellcasting import on_hit_extra_damage
from dnd5e_engine.types.effects import ActiveEffect
from dnd5e_engine.views import BURNING, GroundView

from glitnir_mcp import srd
from glitnir_mcp.actions import ONE_OF_ITS_AREA, OPEN_HAND, spell_cast_by
from glitnir_mcp.battle import Battle
from glitnir_mcp.prose import joined

# The events an accepted action always reports. An action that reports nothing
# else had no effect the engine applies.
NO_EFFECT = frozenset(
    {"intent_submitted", "spell_cast", "turn_started", "turn_ended", "turn_phase", "round_started"}
)


def of_the_action(intent: PlayerIntent, me: str, battle: Battle) -> str:
    """The text of a spell, item or feature the engine doesn't wholly apply, for
    the assistant to apply: one that changed nothing, one that left an effect
    with a name and nothing behind it or with changes no number reads, or a
    spell that goes on doing something on later turns."""
    if intent.intent_type not in ("cast_spell", "use_item", "use_feature"):
        return ""
    own = list(takewhile(lambda event: event.type != "turn_ended", battle.events))
    category, slug = _whose_text(intent)
    # The engine refuses a feature it doesn't resolve, so a silent one worked.
    lies_there = any(ground.owner_id == me for ground in battle.view.grounds)
    silent = (
        intent.intent_type != "use_feature"
        and all(map(_changes_nothing, own))
        and not (lies_there and any(event.type == "area_targeted" for event in own))
    )
    if intent.spell_id in CONSTRUCTS:
        return f"On later turns it attacks with the Bonus Action: `attack` with `spell`: {slug!r}."
    if silent and any(a.kind == "heal" for a in srd.lookup(category, slug).activities):
        return "It was used, and healed nothing."
    # What is left of Rage is Advantage on Strength checks, which make_check counts, and
    # of Open Hand Technique nothing.
    if slug in ("rage", OPEN_HAND):
        return ""
    where = f" at {intent.target_zone_id}" if intent.target_zone_id else ""
    missing = [f"what it does{where}"] if silent else _besides(category, slug, own, battle)
    return _said("", category, slug, missing, own)


def of_the_others(battle: Battle) -> Iterator[str]:
    """The same for each spell that a creature of the server cast, a foe's or an ally's."""
    told = set()
    for at, event in enumerate(battle.events):
        if not isinstance(event, SpellCast) or battle.controlled(battle.view, event.actor_id):
            continue
        slug = event.spell_id
        if slug in told or slug in _REACTIONS:
            continue
        rest = battle.events[at + 1 :]
        own = list(takewhile(lambda e: e.type not in _ENDS_A_CAST, rest))
        if all(map(_changes_nothing, own)):
            entry = srd.lookup("spells", slug)
            missing = [] if any(a.kind == "heal" for a in entry.activities) else ["what it does"]
        else:
            missing = _besides("spells", slug, own, battle)
        name = srd.name_of("spells", slug)
        if left := _said(
            f"{battle.names[event.actor_id]} cast {name}. ", "spells", slug, missing, own
        ):
            told.add(slug)
            yield left


# What comes after a cast and is no part of it.
_ENDS_A_CAST = frozenset({"intent_submitted", "spell_cast", "turn_ended", "turn_started"})
# What they do stands in the line of what they answer.
_REACTIONS = frozenset({"counterspell", "shield"})


def _besides(
    category: srd.Category, slug: str, own: list[CombatEvent], battle: Battle
) -> list[str]:
    """What is left of something that did a part of what it does."""
    entry = srd.lookup(category, slug)
    missing = _missing(own, battle, srd.name_of(category, slug))
    if unhurt := _failed_for_nothing(own, entry, battle.view.grounds):
        who = ", ".join(battle.names[target] for target in unhurt)
        missing.append(f"what the failed save does to {who}")
    if slug in ONCE_IT_HOLDS and _holds(own, slug):
        missing.append(ONCE_IT_HOLDS[slug])
    if slug in UNSAID:
        missing.append(UNSAID[slug])
    # What Dimension Door has for later is the damage of a teleport that fails.
    elif category == "spells" and slug not in TELEPORT_SPELLS and later_activities(entry):
        missing.append("what it does after this turn")
    if slug == "chromatic-orb" and _shows_a_pair(own):
        missing.append(
            "the leap: two of its dice show the same number, so the orb leaps to another target "
            "within 30 ft of the first, with a new attack roll and a new damage roll"
        )
    return missing


def _said(
    lead: str, category: srd.Category, slug: str, missing: list[str], own: list[CombatEvent]
) -> str:
    if not missing:
        return ""
    done = any(isinstance(event, DamageApplied | HealingApplied) for event in own)
    return (
        f"{lead}{'The Hit Points in the story are changed already. ' if done else ''}"
        f"The rules engine doesn't work out {' or '.join(missing)}. Apply "
        f"{'only that' if done else 'it'} yourself from the text, and if it changes someone's Hit "
        f"Points or conditions, record that with make_ruling and rule {slug!r}: "
        f"{srd.text_of(category, slug)}"
    )


def _holds(own: list[CombatEvent], slug: str) -> bool:
    """Whether it took hold of somebody: an effect landed, or a save against it failed."""
    failed = any(isinstance(e, SaveRolled) and not e.succeeded and e.source_id == slug for e in own)
    landed = [e.effect for e in own if isinstance(e, EffectApplied) and not _changes_nothing(e)]
    return failed or any(e.source is not None and e.source.id == slug for e in landed)


def _shows_a_pair(own: list[CombatEvent]) -> bool:
    rolls = [e.roll for e in own if isinstance(e, DamageApplied) and e.roll is not None]
    return any(
        len(set(dice.faces)) < len(dice.faces)
        for roll in rolls
        for dice in roll.dice
        if dice.die_size == 8
    )


_RETRIBUTIVE = (
    "the explosion that fills 30 ft around the staff, with a DC 17 Dexterity saving throw for "
    "everybody else in it, and the even chance that its user is carried off to another plane "
    "unhurt"
)
# What a spell or item with working effects does besides, which its data says nothing of.
UNSAID = {
    "ice-knife": "the explosion and its saving throw",
    **dict.fromkeys(ONE_OF_ITS_AREA, "the saves of the others in its area"),
    **dict.fromkeys(
        ("blade-barrier", "wall-of-fire", "wall-of-thorns", "wind-wall"),
        "the saves of the others in its area, and what it does after this turn",
    ),
    "stinking-cloud": "the saves of the others in its area and of whoever starts a later turn "
    "there, and that a creature Poisoned by it can't take an action or a Bonus Action",
    "haste": "the extra action it gives each turn, and the lethargy when it ends",
    **dict.fromkeys(("cloudkill", "sleet-storm"), "that its area is Heavily Obscured"),
    "conjure-woodland-beings": "that its caster can take the Disengage action as a Bonus Action "
    "on later turns",
    "insect-plague": "that its area is Lightly Obscured",
    "moonbeam": "moving the beam on a later turn (it stays where it is), and the true form of a "
    "shape-shifter",
    "spike-growth": "that the thorns look like natural ground to whoever didn't see the cast",
    **dict.fromkeys(
        ("conjure-animals", "flaming-sphere", "guardian-of-faith"),
        "what stays there: whom it harms on later turns, and where it moves",
    ),
    **dict.fromkeys(
        ("dragons-breath", "flame-blade", "produce-flame", "vampiric-touch"),
        "using it again on later turns",
    ),
    "beacon-of-hope": "that any healing gives whoever it helps the most Hit Points it can",
    "aura-of-life": "that it holds for its caster and allies and never for a foe, that nobody's "
    "Hit Point maximum can be reduced in it, and that an ally with 0 Hit Points who starts a turn "
    "in it regains 1",
    "bead-of-force": "the sphere of force that stands there for 1 minute and holds whoever failed "
    "the save",
    **dict.fromkeys(
        ("ball-bearings", "caltrops"),
        "the save of whoever comes in on a later turn: it stays there",
    ),
    "dust-of-disappearance": "that everybody within 10 ft of its user is Invisible too",
    "fire-shield": "the 2d8 damage to whoever hits its target with a melee attack from within 5 ft",
    "horn-of-blasting": "the 20 percent chance that the horn explodes",
    "staff-of-power": _RETRIBUTIVE,
    "staff-of-the-magi": _RETRIBUTIVE,
    "warding-bond": "that its caster takes the same damage whenever the one it protects takes "
    "damage, and that it ends when they are more than 60 ft apart",
    "web": "that its webs are Lightly Obscured, and the fire that burns them away",
}
# What it does to whoever it took hold of, besides the conditions that the engine gives them.
_OBEYS = (
    "that whoever it holds obeys its caster: they still act by themselves on their turns, and may "
    "attack anybody but the caster"
)
_FLEES = "that whoever is Frightened by it uses their turns to flee as fast as they can"
ONCE_IT_HOLDS = {
    "banishment": "that whoever is banished is gone: they stay on the map, Incapacitated, and "
    "nobody can reach or hurt them there. An Aberration, Celestial, Elemental, Fey or Fiend "
    "doesn't return after the full minute",
    **dict.fromkeys(
        ("charm-monster", "charm-person"),
        "that whoever it charms is Friendly to its "
        "caster: they still attack the caster's friends on their turns",
    ),
    "compulsion": "the direction its caster names with a Bonus Action, in which whoever is Charmed "
    "must move on their next turn",
    "dissonant-whispers": "that whoever fails the save must use their Reaction at once to move as "
    "far away from the caster as they can",
    "divine-word": "that a Celestial, Elemental, Fey or Fiend that fails the save is sent home to "
    "its own plane",
    **dict.fromkeys(("dominate-beast", "dominate-monster", "dominate-person"), _OBEYS),
    "dust-of-sneezing-and-choking": "that whoever sneezes is suffocating",
    "fear": f"that whoever fails drops what they hold, and {_FLEES}",
    "harm": "that the Hit Point maximum of whoever fails the save is reduced by the damage taken",
    "iron-bands": "how the bands come off: a command from their thrower as a Bonus Action, or a "
    "DC 20 Strength (Athletics) check as an action by whoever can touch them",
    "irresistible-dance": "that whoever dances must use all their movement for it, has "
    "Disadvantage on Dexterity saves and attack rolls, is attacked with Advantage, and can repeat "
    "the save with an action",
    "mace-of-terror": _FLEES,
    "net": "how to get out: a DC 10 Strength (Athletics) check as an action, by whoever is caught "
    "or by somebody within 5 ft",
    "ring-of-elemental-command": "that the Elemental does on its next turn what its user wants",
    "rod-of-rulership": _OBEYS,
    "rope-of-entanglement": "how to get out: a DC 15 Strength (Athletics) or Dexterity "
    "(Acrobatics) check as an action, or the user letting go",
    "slow": "that whoever is slowed can't take Reactions, has an action or a Bonus Action on a "
    "turn and not both, makes one attack with it, and may lose a spell with a Somatic component",
    **dict.fromkeys(
        ("talisman-of-pure-good", "talisman-of-ultimate-evil"),
        "that whoever fails the save falls into the fissure and is destroyed",
    ),
}


def _failed_for_nothing(
    own: list[CombatEvent], entry: Any, grounds: Iterable[GroundView]
) -> list[str]:
    """Who failed a save of ``entry`` that its data gives no result for, such as Command's.
    What stays on the ground has its result from the engine (Grease)."""
    if entry.slug in {ground.spell_id for ground in grounds} or not any(
        a.kind == "save" and not a.effects and not (a.damage and a.damage.parts)
        for a in entry.activities
    ):
        return []
    failed = [
        e.target_id
        for e in own
        if isinstance(e, SaveRolled) and not e.succeeded and e.source_id == entry.slug
    ]
    changed = {
        e.effect.target_id if isinstance(e, EffectApplied) else e.target_id
        for e in own
        if isinstance(e, ConditionApplied | DamageApplied | EffectApplied)
    }
    return [target for target in dict.fromkeys(failed) if target not in changed]


def _missing(own: list[CombatEvent], battle: Battle, used: str) -> list[str]:
    """What the effects among ``own`` say and no number of the fight shows. ``used`` is what
    brought them about."""
    # What a new form changes stands on the creature, and its effect only ends it.
    forms = {shape.effect_id for shape in battle.view.transformations.values()}
    dead = {e.target_id for e in own if isinstance(e, Death)}
    effects = [
        e.effect
        for e in own
        if isinstance(e, EffectApplied)
        and e.effect.id not in forms
        and e.effect.target_id not in dead
    ]
    unread = {e.name: [_about(key) for key in unread_changes(e)] for e in effects}
    empty = dict.fromkeys(e.name for e in effects if _only_a_name(e) or None in unread[e.name])
    verb = "do" if len(empty) > 1 else "does"
    said = [f"what {'else ' if used in empty else ''}{joined(empty)} {verb}"] if empty else []
    for name, parts in unread.items():
        if parts and name not in empty:
            said.append(f"what {name} does to {' and '.join(dict.fromkeys(filter(None, parts)))}")
    return said


# What the changes the engine reads nowhere are about, by how their keys begin.
_ABOUT = {
    "system.attributes.movement": "the ways of moving",
    "system.attributes.senses": "the senses",
    "system.attributes.death": "death saves",
    "system.attributes.init": "Initiative",
    "system.traits.ci": "the conditions it is immune to",
    "system.traits.languages": "the languages",
    "system.abilities": "ability checks that fight_action rolls (make_check counts it)",
    "system.skills": "skill checks that fight_action rolls, such as hide (make_check counts it)",
}


def _about(key: str) -> str | None:
    return next((what for start, what in _ABOUT.items() if key.startswith(start)), None)


def _changes_nothing(event: CombatEvent) -> bool:
    """Whether the event says no more than that the action was taken. The effect
    that only marks what the caster concentrates on is such a one."""
    if isinstance(event, EffectApplied):
        return bool(event.effect.flags.get("concentration_anchor"))
    return event.type in NO_EFFECT


# What the engine plays by the spell alone: nothing in its effect says what it does.
_KNOWN_BY_SPELL = frozenset({"blur", "death-ward", "protection-from-evil-and-good"})


def _only_a_name(effect: ActiveEffect) -> bool:
    real = srd.library().list_conditions()
    spell = effect.source.id if effect.source and effect.source.kind == "spell" else ""
    return (
        not effect.changes
        and spell not in _KNOWN_BY_SPELL
        and effect.name.lower() != BURNING
        and not _hits_harder(spell)
        and not opens_to_attack(effect)
        and not spoils_next_attack(effect)
        and not takes_invisibility_away(effect)
        and not effect.flags.get("concentration_anchor")
        and not effect.flags.get("sacred_weapon")
        and not any(status in real for status in effect.statuses)
    )


def _hits_harder(spell: str) -> bool:
    """Whether the engine adds the spell's damage to later hits (Hunter's Mark)."""
    found = srd.library().get_spell(spell) if spell else None
    return found is not None and bool(on_hit_extra_damage(found))


def source(intent: PlayerIntent) -> tuple[srd.Category, str]:
    if intent.spell_id is not None:
        return "spells", intent.spell_id
    if intent.item_id is not None:
        return "items", intent.item_id
    return "features", intent.feature_id or ""


def _whose_text(intent: PlayerIntent) -> tuple[srd.Category, str]:
    """The entry that says what the action does: of an item that casts a spell, the spell."""
    category, slug = source(intent)
    spell = spell_cast_by(slug, intent.activity_id) if category == "items" else None
    return ("spells", spell) if spell else (category, slug)
