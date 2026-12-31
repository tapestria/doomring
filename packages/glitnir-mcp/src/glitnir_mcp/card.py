"""The card in the chat: the fight's map and the heroes' sheets, for apps that show MCP Apps.

It is one HTML file that never changes. What it shows it gets by calling ``show_table``, which only
the card can call: like the page of a fight, that tells nothing but what the players may know."""

from __future__ import annotations

import base64
from collections import Counter
from collections.abc import Callable, Iterable
from html import escape

from dnd5e_engine import DerivedSheet
from dnd5e_engine.rules.skills import SKILL_DISPLAY_NAMES

from glitnir_mcp import checks, faces, srd, tokens
from glitnir_mcp.campaign import Campaign, Character
from glitnir_mcp.errors import GameError
from glitnir_mcp.fight_view import bar, fight_view, read_file
from glitnir_mcp.fights import as_it_stands
from glitnir_mcp.pictures import Picture
from glitnir_mcp.prose import coins, signed
from glitnir_mcp.roster import castable, sheet_of, summary, title
from glitnir_mcp.sheets import spellcasting, uses_left
from glitnir_mcp.watching import shown

URI = "ui://glitnir/table.html"
# Beside a result, for the card alone: the campaign's version after the call.
VERSION = "glitnir/version"
_NO_HEROES = "No heroes yet."
_CANT_BE_SHOWN = "This fight can't be shown any more."
# As pips up to here, and as a number above it.
_MOST_PIPS = 6


def document() -> str:
    style = f"{read_file('page.css')}\n{read_file('card.css')}"
    script = f"{read_file('shown.js')}\n{read_file('card.js')}"
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Glitnir</title><style>{style}</style></head><body>"
        '<button id="open" type="button">Show the map and the sheets</button>'
        f'<main id="now" hidden></main><script>{script}</script></body></html>'
    )


async def table(campaign: Campaign, maps_at: str) -> str:
    """What the card shows now. ``maps_at``: what the address of a map's picture begins with."""
    line, panels = f"<b>{escape(campaign.name)}</b>", []
    if campaign.fight is not None:
        line, fight = await _fight(campaign, lambda found: f"{maps_at}{found.file}")
        panels.append(("Fight", fight))
    portraits = faces.portraits(campaign)
    panels += [(c.name, _sheet(c, portraits.get(c.id))) for c in campaign.characters]
    if not panels:
        return f'<p id="turn">{line}</p><p>{_NO_HEROES}</p>'
    tabs = "".join(
        f'<button type="button" role="tab" id="tab-{n}" aria-controls="panel-{n}">{escape(name)}'
        "</button>"
        for n, (name, _) in enumerate(panels)
    )
    shows = "".join(
        f'<section role="tabpanel" id="panel-{n}" aria-labelledby="tab-{n}" data-keep>{body}'
        "</section>"
        for n, (_, body) in enumerate(panels)
    )
    return f'<p id="turn">{line}</p><div role="tablist">{tabs}</div>{shows}'


async def _fight(campaign: Campaign, address: Callable[[Picture], str]) -> tuple[str, str]:
    try:
        async with as_it_stands(campaign, keeps=False) as battle:
            assert battle is not None  # nosec B101  # a fight is running
            fight = shown(campaign, battle)
            return (
                f"<b>Round {fight.round}.</b> {escape(fight.turn)}",
                fight_view(fight, _inside, address),
            )
    except GameError:  # its reason names every foe
        return f"<b>{escape(campaign.name)}</b>", f"<p>{_CANT_BE_SHOWN}</p>"


def _inside(token: str, rim: tokens.Color | None = None, *, lying: bool, dead: bool) -> str:
    """A creature's picture as its own address: the card may load nothing but maps."""
    content = tokens.picture(token, rim, lying=lying, dead=dead)
    return f"data:image/png;base64,{base64.b64encode(content).decode()}"


# ── a sheet ──────────────────────────────────────────────────────────────────


def _sheet(character: Character, token: str | None) -> str:
    build = character.build
    levels = " / ".join(
        f"{title('classes', slug)} {level}" for slug, level in (build.classes or {}).items()
    )
    who = f"{title('species', build.species_slug)} · {levels}"
    if build.subclass_slug:
        who += f" · {title('subclasses', build.subclass_slug)}"
    face = ""
    if token is not None:
        face = f'<img src="{_inside(token, lying=False, dead=character.dead)}" alt="">'
    head = (
        f"<header>{face}<div><h2>{escape(character.name)}</h2><p>{escape(who)}</p></div></header>"
    )
    try:
        saves, skills = checks.bonuses(character)
        sheet = sheet_of(character)
    except GameError:  # the rules refuse the saved character: its line says how it stands
        return f"{head}<p>{escape(summary(character))}</p>"
    worst = "dead" if character.dead else f"{character.hp} / {sheet.hp_max}"
    scores = "".join(
        f"<li><small>{name[:3].upper()}</small><b>{signed(modifier)}</b>"
        f"<span>{getattr(sheet.ability_scores, name)}</span>"
        f"<small>save {signed(saves[name])}</small></li>"
        for name, modifier in sheet.ability_modifiers.items()
    )
    trained = [f"{SKILL_DISPLAY_NAMES[s]} {signed(skills[s])}" for s in sheet.skill_proficiencies]
    rows = {
        "Hit Points": worst,
        "Armor Class": str(sheet.ac),
        "Speed": f"{sheet.base_speed} ft",
        "Passive Perception": str(sheet.passive_perception),
        "Skills": ", ".join(sorted(trained)),
        "Resistant to": ", ".join(sorted(sheet.damage_resistances)),
        **_uses(character, sheet),
        "Spellcasting": "; ".join(spellcasting(character, sheet)),
        "Spells": _names("spells", castable(character)),
        "Carries": _names("items", build.equipment),
        "In the pack": _names("items", character.stowed),
        "Attuned to": _names("items", build.attuned_items),
        "Money": coins(character.copper),
    }
    # What was escaped already holds the pips.
    listed = "".join(
        f"<dt>{escape(name)}</dt><dd>{value if '<' in value else escape(value)}</dd>"
        for name, value in rows.items()
        if value
    )
    left = max(0.0, min(1.0, character.hp / sheet.hp_max))
    return f'{head}{bar(left)}<ul class="scores">{scores}</ul><dl>{listed}</dl>'


def _uses(character: Character, sheet: DerivedSheet) -> dict[str, str]:
    """Spell slots, Hit Point Dice and the uses of features that are left."""
    slots = [(character.spell_slots.get(n, 0), most, n) for n, most in sheet.spell_slots.items()]
    pact = [(character.pact_slots.get(n, 0), most, n) for n, most in sheet.pact_slots.items()]
    dice = [
        f"{character.hit_dice.get(size, 0)} / {most} d{size}"
        for size, most in sorted(sheet.hit_dice.items(), reverse=True)
    ]
    return {
        "Spell slots": _slots(slots),
        "Pact Magic slots": _slots(pact),
        "Hit Point Dice": ", ".join(dice),
        **{
            title("features", slug): _pips(left, most)
            for slug, (left, most) in uses_left(character, sheet).items()
        },
    }


def _slots(slots: Iterable[tuple[int, int, int]]) -> str:
    return " ".join(
        f"<span>Level {level} {_pips(left, most)}</span>"
        for left, most, level in sorted(slots, key=lambda slot: slot[2])
        if most
    )


def _pips(left: int, most: int) -> str:
    if most > _MOST_PIPS:
        return f"{left} / {most}"
    dots = "<i></i>" * left + "<i class='spent'></i>" * (most - left)
    return f'<span class="pips" role="img" aria-label="{left} of {most} left">{dots}</span>'


def _names(category: srd.Category, slugs: Iterable[str]) -> str:
    return ", ".join(
        f"{title(category, slug)} x{count}" if count > 1 else title(category, slug)
        for slug, count in Counter(slugs).items()
    )


__all__ = ["URI", "VERSION", "document", "table"]
