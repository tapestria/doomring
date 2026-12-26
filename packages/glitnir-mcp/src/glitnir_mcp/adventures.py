"""Ready adventures: stories for one evening that come with the package.

A campaign keeps which one it plays and where the story stands. The texts are read from the
package each time, so a corrected sentence reaches games that have begun.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Any

from nat20_bridge.models import AbilityScoresModel, slugify
from pydantic import BaseModel, ConfigDict

from glitnir_mcp import npcs, srd
from glitnir_mcp.campaign import MAX_NPCS, Attitude, Campaign, Npc, Playing
from glitnir_mcp.errors import GameError
from glitnir_mcp.maps import MapName

_SO_FAR = 300


class _Written(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Person(_Written):
    name: str
    stat_block: str
    attitude: Attitude
    # The players may read it from the first minute.
    description: str
    secrets: str


class SceneFight(_Written):
    map: MapName
    # By the levels of all living heroes added up: the highest row not above them counts.
    foes: dict[int, list[str]]
    won: str
    lost: str


class Scene(_Written):
    name: str
    text: str
    fight: SceneFight | None = None


class Adventure(_Written):
    title: str
    level: int
    mood: str
    hook: str
    opening: str
    truth: str
    # The one of ``people`` who fights beside one or two heroes.
    helper: str
    # Why each ready hero is there, by name.
    heroes: dict[str, str]
    people: list[Person]
    scenes: list[Scene]


@cache
def _folder() -> dict[str, dict[str, Any]]:
    return {
        file.name.removesuffix(".toml"): tomllib.loads(file.read_text(encoding="utf-8"))
        for file in sorted(files(__package__).joinpath("stories").iterdir(), key=lambda f: f.name)
        if file.name.endswith(".toml")
    }


@cache
def every() -> dict[str, Adventure]:
    """By slug, which is the name of the file, in the order they are offered."""
    written = [
        (slug, Adventure.model_validate(told))
        for slug, told in _folder().items()
        if slug != "heroes"
    ]
    return dict(sorted(written, key=lambda one: one[1].level))


def _key(title: str) -> str:
    return srd.key(title).removeprefix("the ")


def titled(name: str) -> str | None:
    """The slug of the adventure whose title is in ``name``: "No Rings at Pennyford 2" too."""
    said = f" {srd.key(name)} "
    return next((slug for slug, a in every().items() if f" {_key(a.title)} " in said), None)


def _of(campaign: Campaign) -> Adventure | None:
    # None for one that a newer server put in.
    return every().get(campaign.playing.slug) if campaign.playing else None


# ── offering ─────────────────────────────────────────────────────────────────


def _titles() -> str:
    *first, last = [f"'{a.title}' (level {a.level}, {a.mood})" for a in every().values()]
    return f"{', '.join(first)} or {last}" if first else last


def menu() -> str:
    """For an account without a campaign."""
    lines = "\n".join(
        f"- {a.title} (level {a.level}, {a.mood}): {a.hook}" for a in every().values()
    )
    return (
        "Ready to play in one evening, with heroes to choose from:\n"
        f"{lines}\n"
        "Show the player what is listed here, and say that a story of their own works too. "
        "start_campaign with the title as its `name`, exactly as written here, begins it."
    )


def in_short() -> str:
    """For an account that has campaigns."""
    return (
        f"\nFor something new, a ready adventure for one evening: {_titles()}. start_campaign "
        "takes the title as `name`. So does save_npc, alone, to play it with the heroes of a "
        "campaign above."
    )


def for_an_empty_one() -> str:
    """Under a campaign that was begun with a name of its own."""
    return (
        "If the player has no story in mind, offer a ready adventure for one evening: "
        f"{_titles()}. save_npc with only the title as `name` puts it in this campaign."
    )


def instead(name: str) -> str:
    """In the refusal to begin one more campaign."""
    slug = titled(name)
    if slug is None:
        return ""
    return (
        " This adventure can also join a campaign they have, for the heroes there: save_npc with "
        f"that campaign's code and, alone, `name` '{every()[slug].title}'."
    )


# ── putting one in a campaign ────────────────────────────────────────────────


def join(campaign: Campaign, slug: str) -> str:
    """Put the adventure and its people in. Whoever is there already stays as they are, under a
    new name too."""
    story = every()[slug]
    new = [p for p in story.people if not (_here(campaign, p) or campaign.hero(p.name))]
    if len(campaign.npcs) + len(new) > MAX_NPCS:
        raise GameError(
            f"{story.title} brings {len(new)} NPCs, and a campaign keeps {MAX_NPCS} at most. Ask "
            "the player whom to give up, then call remove_creation."
        )
    campaign.playing = Playing(slug=slug)
    campaign.npcs += [
        Npc(
            id=_id(p),
            name=p.name,
            stat_block=srd.find("monsters", p.stat_block),
            attitude=p.attitude,
            description=p.description,
            secrets=p.secrets,
        )
        for p in new
    ]
    return _start(campaign, story)


def _start(campaign: Campaign, story: Adventure) -> str:
    free = [
        f"- {name}: {_heroes()[name]['line']} {why}"
        for name, why in story.heroes.items()
        if not campaign.hero(name)
    ]
    heroes = (
        [
            f"Then ask who they are. Ready heroes, level {story.level}, for whoever has none:",
            *free,
            "add_character with only that `name` brings one, finished. A hero of the player's own "
            "is made as usual.",
        ]
        if free
        else []
    )
    return "\n".join(
        [
            f"{story.title} is a ready adventure for one evening. Tell the players, in their "
            "language:",
            story.opening,
            *heroes,
            _READ.format(title=story.title),
        ]
    )


_READ = "Before the first scene, read the game master's notes: get_campaign with `npc` '{title}'."


def keep(campaign: Campaign, name: str, description: str | None) -> str | None:
    """What save_npc does with a title: put the adventure in, or keep where the story stands.
    None when ``name`` isn't a title."""
    slug = titled(name)
    if slug is None:
        return None
    here = campaign.playing is not None and campaign.playing.slug == slug
    begun = None if here else join(campaign, slug)
    if description is None:
        return begun or _start(campaign, every()[slug])
    so_far = srd.clean_name(description, _SO_FAR)
    campaign.playing = Playing(slug=slug, so_far=so_far)
    return begun or f"Kept. {every()[slug].title}, so far: {so_far}"


def take_off(campaign: Campaign, name: str) -> str | None:
    """What remove_creation does with the title of the campaign's adventure."""
    if campaign.npc(name) or campaign.playing is None or titled(name) != campaign.playing.slug:
        return None
    campaign.playing = None
    return "The adventure is over in this campaign. Its heroes and people stay."


# ── heroes ───────────────────────────────────────────────────────────────────


@cache
def _heroes() -> dict[str, dict[str, Any]]:
    return _folder()["heroes"]


def hero(
    campaign: Campaign,
    name: str,
    *,
    species: str | None,
    class_levels: Mapping[str, int] | None,
    background: str | None,
    bare: bool,
) -> dict[str, Any] | None:
    """The arguments of add_character for the ready hero of this name, at the level of the
    campaign's adventure. None for anybody else, or when the call says another species, class
    or background than the sheet, or another level."""
    story = _of(campaign)
    called = next((n for n in _heroes() if srd.key(n) == srd.key(name)), None)
    if story is None or called is None or not bare:
        return None
    sheet = _heroes()[called]
    said: list[tuple[srd.Category, str | None, str]] = [
        ("species", species, sheet["species"]),
        ("backgrounds", background, sheet["background"]),
        *(("classes", one, sheet["class"]) for one in class_levels or ()),
    ]
    if any(level != story.level for level in (class_levels or {}).values()):
        return None
    if any(what and srd.find(category, what) != own for category, what, own in said):
        return None
    picked = {**sheet["level"]["1"], **sheet["level"][str(story.level)]}
    return {
        "name": called,
        "species": sheet["species"],
        "background": sheet["background"],
        "class_levels": {sheet["class"]: story.level},
        "score_method": "standard array",
        "ability_scores": AbilityScoresModel(**sheet["scores"]),
        "equipment": sheet["equipment"],
        "gold": sheet["gold"],
        **picked,
    }


def next_step(campaign: Campaign) -> str:
    """Under a finished hero, until the story has begun."""
    story = _of(campaign)
    if story is None or campaign.playing is None or campaign.playing.so_far:
        return ""
    return f"\nAnother player, another hero. {_READ.format(title=story.title)}"


# ── playing ──────────────────────────────────────────────────────────────────


def reminder(campaign: Campaign) -> str | None:
    """For get_campaign, which a later chat calls first."""
    story = _of(campaign)
    if story is None or campaign.playing is None:
        return None
    return (
        f"Ready adventure: {story.title}. "
        f"So far: {campaign.playing.so_far or 'nothing noted yet.'} "
        "Before you go on, read the game master's notes: get_campaign with `npc` "
        f"'{story.title}'. Name nobody of the story whom the heroes haven't met."
    )


def notes(campaign: Campaign, name: str) -> str | None:
    """Everything the game master needs, sized for the heroes alive now. None when ``name``
    isn't a title."""
    slug = titled(name)
    if slug is None:
        return None
    story = every()[slug]
    if campaign.playing is None or campaign.playing.slug != slug:
        raise GameError(
            f"{story.title} isn't in this campaign. save_npc with only that title as `name` puts "
            "it in."
        )
    heroes = campaign.living()
    levels = sum(sum((h.build.classes or {}).values()) for h in heroes)
    parts = [
        npcs.FOR_THE_GAME_MASTER,
        f"{story.title}. So far: {campaign.playing.so_far or 'nothing noted yet.'}",
        f"The truth: {story.truth}",
        _HOW_TO_LEAD,
        "The people:",
        *(_person(campaign, p) for p in story.people),
        "The scenes:",
    ]
    for number, scene in enumerate(story.scenes, start=1):
        parts.append(f"{number}. {scene.name}. {scene.text}")
        if scene.fight is not None:
            parts.append(_fight(campaign, story, scene.fight, max(1, levels), len(heroes)))
    parts.append(
        f"The foes above are for heroes whose levels add up to {levels or 1}, as now. When the "
        "party changes, read this again."
        if levels
        else "The foes above are for one level 1 hero. Read this again when the party is complete."
    )
    parts.append(_KEEP.format(title=story.title))
    return "\n".join(parts)


_HOW_TO_LEAD = (
    "How to lead: tell what the heroes see and hear, then ask what they do. Every scene can be won "
    "by talking, by a trick or by a fight, and any good idea counts. When they go elsewhere, play "
    "that, and let the truth decide what they find. Give a secret only when they find it or earn "
    "it. A failed check costs something, and the story goes on. Foes flee or give up when half of "
    "them are down: end_fight. A lost fight means tied up, robbed or late, never the end."
)
_KEEP = (
    "After each scene: save_npc with `name` '{title}' and `description`, one or two sentences the "
    "players may read on where the story stands. When it is over: level_up for each hero, and "
    "remove_creation with kind npc and the title."
)


def _id(person: Person) -> str:
    return f"npc:{slugify(person.name)}"


def _here(campaign: Campaign, person: Person) -> Npc | None:
    return campaign.npc(_id(person)) or campaign.npc(person.name)


def _person(campaign: Campaign, person: Person) -> str:
    """As the campaign has them now, so that a change of heart or a death counts."""
    npc = _here(campaign, person)
    if npc is None:
        return f"- {person.name}: no longer an NPC here."
    now = "dead" if npc.dead else npc.attitude
    return f"- {npc.name} ({now}): {npc.secrets}"


def _fight(
    campaign: Campaign, story: Adventure, fight: SceneFight, levels: int, heroes: int
) -> str:
    people = {p.name: p for p in story.people}
    row = fight.foes[max(at for at in fight.foes if at <= levels)]
    named = ", ".join(f'"{_fighter(campaign, people, foe)}"' for foe in row)
    beside = ""
    helper = _here(campaign, people[story.helper])
    if heroes <= 2 and helper is not None and not helper.dead:
        beside = f', allies ["{helper.name}"]'
    return (
        f'   If it comes to a fight: start_fight with map "{fight.map}", monsters '
        f"[{named}]{beside}."
    )


def _fighter(campaign: Campaign, people: Mapping[str, Person], foe: str) -> str:
    """The name for start_fight. For one of the people who is dead or gone, somebody like them."""
    if foe not in people:
        return foe
    npc = _here(campaign, people[foe])
    return people[foe].stat_block if npc is None or npc.dead else npc.name


def after_fight(campaign: Campaign, map_name: str | None, *, won: bool | None) -> str:
    """What a fight on the map of a scene changes in the story. ``won`` is None for one that was
    closed before the rules decided it."""
    story = _of(campaign)
    if story is None:
        return ""
    scene = next((s for s in story.scenes if s.fight and s.fight.map == map_name), None)
    if scene is None or scene.fight is None:
        return ""
    where = f"If this was the scene '{scene.name}'"
    if won is None:
        said = (
            f"{where}, and the foes gave way: {scene.fight.won}\n"
            f"If the heroes did: {scene.fight.lost}"
        )
    elif won:
        said = f"{where}: {scene.fight.won}"
    else:
        said = (
            f"{where}, nobody who is down dies of it: change_hp heals each by 1. {scene.fight.lost}"
        )
    return f"{said}\nThe notes, for the game master alone: get_campaign with `npc` '{story.title}'."


__all__ = [
    "Adventure",
    "after_fight",
    "every",
    "for_an_empty_one",
    "hero",
    "in_short",
    "instead",
    "join",
    "keep",
    "menu",
    "next_step",
    "notes",
    "reminder",
    "take_off",
    "titled",
]
