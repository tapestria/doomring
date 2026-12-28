"""Spells that stay on somebody for an hour or more, from one fight into the next.

A fight's effects end with it, and the server keeps no clock. So the campaign keeps those that
the rules engine plays, whether they were cast in a fight or outside one, until a rest says that
their time is over, or the game master does.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from dnd5e_engine import DerivedSheet
from dnd5e_engine.activities.effects import HP_MAX_KEY, passive_effect_to_active_effect
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectDuration, EffectSource
from dnd5e_srd_data.schema.common import CastActivity
from dnd5e_srd_data.schema.spell import Spell
from nat20_bridge.models import BuildRequest

from glitnir_mcp import srd
from glitnir_mcp.campaign import Campaign, Character, Lasting, Npc
from glitnir_mcp.gear import body_armor, on_top
from glitnir_mcp.prose import joined

AID, ENERGY, MAGE_ARMOR = "aid", "protection-from-energy", "mage-armor"
_DEATH_WARD = "death-ward"
# The spells of an hour or longer that the engine plays whole on whoever has them. Not here:
# Hex, Hunter's Mark and the like, which need a creature of the fight to be cast on; Invisibility,
# which make_ruling can give; Magic Weapon, which is on a weapon; Gaseous Form and Wind Walk, whose
# cloud doesn't fight; Warding Bond and Foresight, of which the engine plays only the better half.
SPELLS = frozenset(
    {
        AID,
        "barkskin",
        _DEATH_WARD,
        "longstrider",
        MAGE_ARMOR,
        ENERGY,
        "protection-from-poison",
        "stoneskin",
    }
)
# What the engine doesn't play of one of them.
UNSAID = {
    "protection-from-poison": "the Advantage on saving throws against being Poisoned",
}
# The engine's own flag for the effect of a spell on the caster who concentrates on it.
_FOR_ANOTHER = "concentration_anchor"
_ADDS = "system.traits.dr.value"
_AC_FLOOR = "system.attributes.ac.min"
_WALK = "system.attributes.movement.walk"


# ── one of them ──────────────────────────────────────────────────────────────


def made(spell: Spell, level: int, kind: str, by: str) -> Lasting:
    """The spell cast at ``level`` by the creature with the id ``by``. ``kind`` is the damage
    type of Protection from Energy."""
    refs = [
        ref.id
        for activity in spell.activities
        if not isinstance(activity, CastActivity)
        for ref in activity.effects
        if (ref.level.min or 0) <= level <= (ref.level.max or level)
    ]
    effect = next(
        passive
        for passive in spell.passive_effects
        if passive.id in refs and passive.name.casefold().startswith(kind)
    )
    return _kept(
        spell,
        by,
        # Whom it is on, the fight is told as it starts.
        passive_effect_to_active_effect(
            effect, target_id="", caster_id=by, concentration=spell.concentration
        ),
    )


def _kept(spell: Spell, by: str, effect: ActiveEffect) -> Lasting:
    source = EffectSource(kind="spell", id=spell.slug, name=spell.name)
    # No fight counts its hours down.
    forever = effect.model_copy(update={"duration": ActiveEffectDuration(), "source": source})
    return Lasting(spell=spell.slug, by=by, hours=spell.duration.value or 1, effect=forever)


def with_one_more(held: Sequence[Lasting], new: Lasting) -> list[Lasting]:
    """``held`` with ``new``. SRD 5.2: "The effects of the same spell cast multiple times don't
    combine. Instead, the most potent effect [...] applies"."""
    alike = [
        one
        for one in held
        if one.spell == new.spell and (new.spell != ENERGY or one.effect.id == new.effect.id)
    ]
    if hp_raise(alike) > hp_raise([new]):
        return list(held)
    return [*(one for one in held if one not in alike), new]


def after_a_fight(before: Sequence[Lasting], effects: Iterable[ActiveEffect]) -> list[Lasting]:
    """What of the ``effects`` on somebody in a fight goes on when it is over."""
    known = {(one.effect.id, one.effect.origin): one for one in before}
    held: list[Lasting] = []
    for effect in effects:
        if effect.source is None or effect.source.id not in SPELLS or is_for_another(effect):
            continue
        spell = srd.library().get_spell(effect.source.id)
        # A cast in the fight has its own hours, and one from before it has none there.
        carried_in = effect.duration == ActiveEffectDuration()
        old = known.get((effect.id, effect.origin)) if carried_in else None
        if old is not None:
            held = with_one_more(held, old)
        elif spell is not None:
            held = with_one_more(held, _kept(spell, _caster_in(effect.origin), effect))
    return held


def death_warded(who: Character | Npc) -> bool:
    """Whether Death Ward holds ``who``, who has just dropped to 0 Hit Points, at 1. SRD 5.2:
    "The first time the target would drop to 0 Hit Points before the spell ends, the target
    instead drops to 1 Hit Point, and the spell ends"."""
    left = [one for one in who.lasting if one.spell != _DEATH_WARD]
    held = len(left) < len(who.lasting)
    who.lasting = left
    return held


def _caster_in(origin: str) -> str:
    """The id in "cast:shielded:char:brom", the engine's way to say whose an effect is."""
    return origin.split(":", 2)[-1]


def into_a_fight(who: Character | Npc) -> list[ActiveEffect]:
    return [one.effect.model_copy(update={"target_id": who.id}, deep=True) for one in who.lasting]


def held_on_others(campaign: Campaign, fighting: Sequence[Character | Npc]) -> list[ActiveEffect]:
    """What those in a fight concentrate on for somebody who stayed away. The caster bears it
    there, with nothing behind it, so that what breaks Concentration in the fight ends it."""
    there = {who.id for who in fighting}
    held = {
        one.by: one
        for who in everyone(campaign)
        for one in who.lasting
        if who.id not in there and one.by in there and is_held(one)
    }
    return [
        ActiveEffect(
            id=f"effect:{one.spell}",
            name=srd.name_of("spells", one.spell),
            origin=one.effect.origin,
            target_id=caster,
            flags={"concentration": True, _FOR_ANOTHER: True},
            source=one.effect.source,
        )
        for caster, one in held.items()
    ]


def is_for_another(effect: ActiveEffect) -> bool:
    """Whether its bearer only concentrates on it."""
    return bool(effect.flags.get(_FOR_ANOTHER))


def is_held(one: Lasting) -> bool:
    """Whether its caster has to concentrate on it."""
    return bool(one.effect.flags.get("concentration"))


def called_anew(campaign: Campaign, was: str, now: str) -> None:
    """The caster with the id ``was`` has another one: their spells stay theirs."""
    for who in everyone(campaign):
        for one in who.lasting:
            if one.by == was:
                one.by = now
                one.effect.origin = one.effect.origin.removesuffix(was) + now


# ── what they change ─────────────────────────────────────────────────────────


def _values(held: Iterable[Lasting], key: str) -> list[str]:
    return [str(c.value) for one in held for c in one.effect.changes if c.key == key]


def resistances(held: Iterable[Lasting]) -> list[str]:
    """The types of damage that the spells give Resistance to."""
    return _values(held, _ADDS)


def hp_raise(held: Iterable[Lasting]) -> int:
    """How much higher the Hit Point maximum is."""
    return max(map(int, _values(held, HP_MAX_KEY)), default=0)


def on_the_sheet(sheet: DerivedSheet, build: BuildRequest, held: Sequence[Lasting]) -> DerivedSheet:
    """``sheet`` with what the spells change on it, as the engine counts them in a fight."""
    if not held:
        return sheet
    ac = sheet.ac
    if any(one.spell == MAGE_ARMOR for one in held) and body_armor(build) is None:
        ac = max(ac, 13 + sheet.ability_modifiers["dexterity"] + on_top(sheet, build))
    resisted = dict.fromkeys([*sheet.damage_resistances, *resistances(held)])
    return sheet.model_copy(
        update={
            "ac": max([ac, *map(int, _values(held, _AC_FLOOR))]),
            "hp_max": sheet.hp_max + hp_raise(held),
            "base_speed": sheet.base_speed + sum(map(int, _values(held, _WALK))),
            "damage_resistances": tuple(resisted),
        }
    )


# ── telling of them ──────────────────────────────────────────────────────────


def name_of(one: Lasting) -> str:
    name = srd.name_of("spells", one.spell)
    return f"{name} ({one.effect.name.split()[0].lower()})" if one.spell == ENERGY else name


def everyone(campaign: Campaign) -> list[Character | Npc]:
    return [*campaign.characters, *campaign.npcs]


def told(campaign: Campaign, among: Collection[str] | None = None) -> str:
    """ "Aid on Brom and Finn; Mage Armor on Finn": every spell that is still on somebody, or on
    those with the ids ``among``. "" without one."""
    on: dict[str, list[str]] = {}
    for who in everyone(campaign):
        if among is None or who.id in among:
            for one in who.lasting:
                on.setdefault(name_of(one), []).append(who.name)
    return "; ".join(f"{spell} on {joined(names)}" for spell, names in on.items())


def listed(campaign: Campaign) -> str:
    """The same for the campaign's page, with who cast each and how long it can go on."""
    names = {one.id: one.name for one in everyone(campaign)}
    rows = []
    for who in everyone(campaign):
        for one in who.lasting:
            by = names.get(one.by, "somebody who is gone")
            holds = ", who concentrates on it" if is_held(one) else ""
            left = f"{one.hours} hour{'s' if one.hours > 1 else ''}"
            rows.append(f"- {name_of(one)} on {who.name}: cast by {by}{holds}; at most {left} left")
    if not rows:
        return ""
    return "\n".join(
        ["Spells still on, which count in the next fight too:", *rows, how_it_ends("Mage Armor")]
    )


def for_the_unarmored(name: str) -> str:
    return f"{name} wears armor, and Mage Armor is for somebody who doesn't. Nothing was spent."


def how_it_ends(name: str) -> str:
    return (
        "The server keeps no clock: a Short Rest counts as 1 hour, and a Long Rest ends every such "
        f"spell. To end one before, call cast_or_use with `spell` {f'end {name}'!r}."
    )


__all__ = [
    "AID",
    "ENERGY",
    "MAGE_ARMOR",
    "SPELLS",
    "UNSAID",
    "after_a_fight",
    "called_anew",
    "death_warded",
    "everyone",
    "for_the_unarmored",
    "held_on_others",
    "how_it_ends",
    "hp_raise",
    "into_a_fight",
    "is_for_another",
    "is_held",
    "listed",
    "made",
    "name_of",
    "on_the_sheet",
    "resistances",
    "told",
    "with_one_more",
]
