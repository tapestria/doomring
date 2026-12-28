"""Spells cast outside a fight: on whom, and what of them stays on for the next one.

The tools have no field for a spell's target, nor for ending one, so both are words of the
spell's name: "Aid on Brom and Finn", "end Mage Armor".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from typing import Any

from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.spellcasting import counted_activity, creatures_affected
from dnd5e_srd_data.schema.monster import Monster

from glitnir_mcp import lasting, npcs, roster, srd
from glitnir_mcp.campaign import Campaign, Character, Lasting, Npc
from glitnir_mcp.errors import GameError
from glitnir_mcp.gear import body_armor
from glitnir_mcp.prose import joined, signed

_ENDING = re.compile(r"\s*(?:end|stop|drop|dismiss)\s+(?:the\s+)?(?:spell\s+)?(.+)", re.IGNORECASE)
_ON = re.compile(r"\s+on\s+", re.IGNORECASE)
_AND = re.compile(r"\s*(?:,\s*and\b|,|&|\band\b)\s*", re.IGNORECASE)
_ENERGY = re.compile(r"protection from energy (acid|cold|fire|lightning|thunder)( damage)?")
_ONESELF = frozenset({"me", "self", "myself", "himself", "herself", "themself", "themselves"})


NO_END_IN_A_FIGHT = (
    " Whoever concentrates on a spell lets go of it with drop_concentration. Any other spell from "
    "before the fight goes on to its end: if something in the story ends it at once, such as "
    "Dispel Magic, call end_fight, then this again, and start_fight with those who are left."
)


def is_an_ending(spell: str) -> bool:
    """Whether the words ask for the end of a spell and not for a cast."""
    return _ENDING.fullmatch(spell) is not None


def cast(campaign: Campaign, character: str, spell: str, slot_level: int | None) -> str:
    if ending := _ENDING.fullmatch(spell):
        return _end(campaign, campaign.someone(character), ending[1])
    who = campaign.someone(character)
    named, on = _on_whom(spell)
    slug, energy = _read(named)
    entry = srd.lookup("spells", slug)
    keeps = slug in lasting.SPELLS
    if isinstance(who, Npc):
        text, level = _by_an_npc(who, slug, slot_level)
    else:
        roster.check_can_act(who)
        others = keeps and bool(on) and _named(campaign, who, on) != [who]
        text, level = roster.cast(who, slug, slot_level, others=others)
    lines = [text]
    if entry.concentration:
        lines.append(_let_go(campaign, who, f"to concentrate on {entry.name}"))
    if keeps:
        targets = _targets(campaign, who, entry, on, _how_many(entry, level), energy)
        lines.append(_put_on(campaign, who, entry, level, targets, energy))
    return "\n".join(filter(None, lines))


# ── an NPC's spells ──────────────────────────────────────────────────────────


def _by_an_npc(npc: Npc, slug: str, slot_level: int | None) -> tuple[str, int]:
    """Spend a use of the stat block's. The text, and the level it is cast at."""
    if npc.dead:
        raise GameError(f"{npc.name} is dead.")
    block, entry = npcs.needed_block(npc), srd.lookup("spells", slug)
    known = [one for one in npcs.spells_of(block) if one.spell.slug == slug]
    if not known:
        has = npcs.casts(npc, block)
        raise GameError(
            f"{npc.name}'s stat block doesn't have {entry.name}. "
            + (f"They cast: {has}." if has else "They cast no spells.")
        )
    if slot_level is not None:
        raise GameError(
            f"{npc.name} has no spell slots: the stat block says how often they cast each spell. "
            "Leave slot_level out."
        )
    spent = "at will"
    one = next((k for k in known if not k.uses or npcs.uses_left(npc, block, k.uses)[0]), None)
    if one is None:
        raise GameError(
            f"{npc.name} has no use of {entry.name} left. A Long Rest brings them back: take_rest "
            f"with characters ['{npc.name}']."
        )
    if one.uses:
        npc.uses[one.uses] = npc.uses.get(one.uses, 0) + 1
        left, most = npcs.uses_left(npc, block, one.uses)
        shared = [k.spell.name for k in npcs.spells_of(block) if k.uses == one.uses]
        what = f" for {joined(shared)} together" if len(shared) > 1 else ""
        spent = f"one use spent, {left} of {most} left{what} until a Long Rest"
    text = f"{npc.name} (NPC) casts {entry.name}: {spent}.\n{srd.text_of('spells', slug)}"
    if slug in lasting.SPELLS:
        return text, one.level
    if dice := _healing(block, one):
        text += f"\nNobody is healed yet: call change_hp for that, healing {dice}."
    if entry.duration.units != "inst":
        text += f"\n{roster.NOT_KEPT}"
    return text, one.level


def _healing(block: Monster, known: npcs.Known) -> str:
    """The dice of a healing spell at this level, with the caster's modifier: "2d4+3"."""
    for activity in known.spell.activities:
        if activity.kind != "heal" or activity.healing.types != ["healing"]:
            continue
        part = activity.healing
        if part.number is None:
            return ""
        more = part.scaling.number or 0 if part.scaling.mode == "whole" else 0
        dice = f"{part.number + more * (known.level - known.spell.level)}d{part.denomination}"
        ability = block.spellcasting_ability
        if part.bonus != "@mod" or ability is None:
            return dice
        return dice + signed(ability_modifier(getattr(block.ability_scores, ability)))
    return ""


# ── reading what was asked ───────────────────────────────────────────────────


def _on_whom(spell: str) -> tuple[str, str]:
    """ "Aid on Brom" is the spell and who it is on."""
    if srd.has("spells", spell):
        return spell, ""
    named, *on = _ON.split(spell, maxsplit=1)
    return named, on[0] if on else ""


def _read(named: str) -> tuple[str, str]:
    """The spell, and for Protection from Energy which one."""
    if energy := _ENERGY.fullmatch(srd.key(named)):
        return lasting.ENERGY, energy[1]
    return srd.find("spells", named), ""


def _how_many(entry: Any, level: int) -> int:
    activity = counted_activity(entry, entry.activities)
    return creatures_affected(entry, activity, cast_level=level) if activity else 1


def _targets(
    campaign: Campaign, caster: Character | Npc, entry: Any, on: str, most: int, energy: str
) -> list[Character | Npc]:
    """Whom the spell is on: those named, or everybody if it is enough for all."""
    there: list[Character | Npc]
    if on:
        there = _named(campaign, caster, on)
    elif isinstance(caster, Character) and entry.slug in roster.for_oneself(caster):
        there = [caster]
    else:
        there = _around(campaign, entry.slug)
    what = f"{entry.name}{f' ({energy})' if energy else ''}"
    if entry.slug == lasting.ENERGY and not energy:
        raise GameError(
            f"Against which energy? Say it with the name, such as `spell` {f'{what} (fire)'!r}: "
            "acid, cold, fire, lightning or thunder. Nothing was spent."
        )
    if not 0 < len(there) <= most:
        some = joined([one.name for one in there[:most]] or [caster.name])
        raise GameError(
            f"On whom? This cast of {entry.name} is for "
            f"{f'up to {most} creatures' if most > 1 else 'one creature'}. Say it with the name, "
            f"such as `spell` {f'{what} on {some}'!r}. A first name is enough. Nothing was spent."
        )
    for one in there:
        if one.dead:
            raise GameError(f"{one.name} is dead. Nothing was spent.")
        if entry.slug == lasting.MAGE_ARMOR and _is_armored(one):
            raise GameError(lasting.for_the_unarmored(one.name))
    return there


def _is_armored(who: Character | Npc) -> bool:
    return isinstance(who, Character) and body_armor(who.build) is not None


def _around(campaign: Campaign, slug: str) -> list[Character | Npc]:
    """Who might be meant when nobody is named."""
    if slug == lasting.MAGE_ARMOR:
        return [hero for hero in campaign.living() if not _is_armored(hero)]
    friends = [n for n in campaign.npcs if n.attitude == "friendly" and not n.dead]
    return [*campaign.living(), *friends]


def _named(campaign: Campaign, caster: Character | Npc, on: str) -> list[Character | Npc]:
    """Everyone ``on`` names, each once."""
    try:
        return [campaign.someone(on)]
    except GameError:
        words = [name for name in _AND.split(on.strip(" .")) if name]
    found = [caster if w.casefold() in _ONESELF else campaign.someone(w) for w in words]
    return list({one.id: one for one in found}.values())


# ── putting on ───────────────────────────────────────────────────────────────


def _put_on(
    campaign: Campaign,
    caster: Character | Npc,
    entry: Any,
    level: int,
    targets: list[Character | Npc],
    energy: str,
) -> str:
    new = lasting.made(entry, level, energy, caster.id)
    shown = []
    for one in targets:
        one.lasting = lasting.with_one_more(one.lasting, new)
        if entry.slug == lasting.AID:
            _raise(one, lasting.hp_raise([new]))
        shown.append(f"{one.name}{_what_it_does(one, entry.slug, energy)}")
    hours = f"{new.hours} hour{'s' if new.hours > 1 else ''}"
    unsaid = lasting.UNSAID.get(entry.slug)
    return (
        f"On the sheet now, and counting in fights: {lasting.name_of(new)} on {joined(shown)}. "
        f"It lasts up to {hours}. {lasting.how_it_ends(entry.name)}"
        + (f"\nNot counted for you: {unsaid}." if unsaid else "")
    )


def _raise(who: Character | Npc, more: int) -> None:
    """SRD 5.2 Aid: "Each target's Hit Point maximum and current Hit Points increase"."""
    if isinstance(who, Npc):
        who.wounds = max(-lasting.hp_raise(who.lasting), who.wounds - more)
    else:
        who.hp = min(roster.sheet_of(who).hp_max, who.hp + more)


def _what_it_does(who: Character | Npc, slug: str, energy: str) -> str:
    """The number it changed, for the reader to check."""
    if isinstance(who, Npc):
        return ""
    sheet = roster.sheet_of(who)
    if slug == lasting.AID:
        return f" ({who.hp}/{sheet.hp_max} HP)"
    if slug in (lasting.MAGE_ARMOR, "barkskin"):
        return f" (AC {sheet.ac})"
    if slug == "longstrider":
        return f" (Speed {sheet.base_speed} ft)"
    return ""


# ── ending ───────────────────────────────────────────────────────────────────


def _end(campaign: Campaign, who: Character | Npc, what: str) -> str:
    named, on = _on_whom(what)
    if srd.key(named) == "concentration":
        said = _let_go(campaign, who, "")
        if not said:
            raise GameError(f"{who.name} concentrates on no spell that the server keeps.")
        return said
    slug, energy = _read(named)
    bearers = {one.id for one in _named(campaign, who, on)} if on else set()

    def is_meant(bearer: Character | Npc, one: Lasting) -> bool:
        whose = bearer.id in bearers if on else who.id in (bearer.id, one.by)
        return one.spell == slug and whose and one.effect.name.casefold().startswith(energy)

    if ended := _take_off(campaign, is_meant):
        return f"Ended: {ended}."
    still = lasting.told(campaign)
    raise GameError(
        f"{srd.name_of('spells', slug)} isn't on, as far as the server knows. "
        + (f"Still on: {still}." if still else "No spell is.")
    )


def _take_off(
    campaign: Campaign,
    is_meant: Callable[[Character | Npc, Lasting], bool],
    *,
    healed: Collection[str] = (),
) -> str:
    """End the spells that ``is_meant`` picks, and name them. Hit Points above a maximum that
    Aid no longer raises go with it. ``healed``: the ids of those whom a Long Rest is about
    to heal."""
    said = []
    for who in lasting.everyone(campaign):
        gone = [one for one in who.lasting if is_meant(who, one)]
        if not gone:
            continue
        who.lasting = [one for one in who.lasting if one not in gone]
        left = ""
        if lasting.hp_raise(gone):
            left = f" ({_below_the_maximum(who, healed=who.id in healed)})"
        said += [f"{lasting.name_of(one)} on {who.name}{left}" for one in gone]
    return ", ".join(said)


def _below_the_maximum(who: Character | Npc, *, healed: bool) -> str:
    if isinstance(who, Npc):
        who.wounds = max(-lasting.hp_raise(who.lasting), who.wounds)
        return "their Hit Point maximum is back to what it was"
    top = roster.sheet_of(who).hp_max
    who.hp = top if healed else min(who.hp, top)
    return f"now {who.hp}/{top} HP"


def _let_go(campaign: Campaign, caster: Character | Npc, why: str) -> str:
    """End what ``caster`` concentrates on."""
    ended = _take_off(campaign, lambda _, one: one.by == caster.id and lasting.is_held(one))
    return f"{caster.name} lets go of a spell{f' {why}' if why else ''}: {ended}." if ended else ""


def time_passed(campaign: Campaign, resting: Collection[str], *, long: bool) -> str:
    """A rest of the heroes ``resting``, by id, for every spell that is on. SRD 5.2: a Short
    Rest is "a 1-hour period", and no spell here outlasts the 8 hours of a Long Rest."""
    for who in lasting.everyone(campaign):
        for one in who.lasting:
            one.hours = 0 if long else one.hours - 1
    ended = _take_off(campaign, lambda _, one: one.hours <= 0, healed=resting if long else ())
    return f"Their time is over: {ended}." if ended else ""


def armor_put_on(campaign: Campaign, who: Character) -> str:
    """SRD 5.2 Mage Armor: "The spell ends early if the target dons armor"."""
    if not _is_armored(who):
        return ""
    ended = _take_off(campaign, lambda one, held: one is who and held.spell == lasting.MAGE_ARMOR)
    return f"That ends {ended}." if ended else ""


def hurt(campaign: Campaign, who: Character | Npc, taken: int) -> str:
    """What the damage ``taken`` outside a fight does to the spells on ``who`` and to those they
    hold."""
    if who.dead:
        who.lasting = []
    if who.dead or (isinstance(who, Character) and who.hp == 0):
        return _let_go(campaign, who, "as they fall")
    held = _held_by(campaign, who)
    if not held:
        return ""
    # SRD 5.2 Concentration: "The DC equals 10 or half the damage taken (round down), whichever
    # number is higher, up to a maximum DC of 30."
    dc = min(30, max(10, taken // 2))
    return (
        f"{who.name} concentrates on {held}: roll a Constitution saving throw with make_check, DC "
        f"{dc}. If it fails, call cast_or_use with `spell` 'end concentration'."
    )


def _held_by(campaign: Campaign, caster: Character | Npc) -> str:
    held: Iterable[Lasting] = (
        one
        for who in lasting.everyone(campaign)
        for one in who.lasting
        if one.by == caster.id and lasting.is_held(one)
    )
    return next(map(lasting.name_of, held), "")


__all__ = [
    "NO_END_IN_A_FIGHT",
    "armor_put_on",
    "cast",
    "hurt",
    "is_an_ending",
    "time_passed",
]
