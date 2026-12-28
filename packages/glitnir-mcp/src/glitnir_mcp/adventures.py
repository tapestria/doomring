"""Ready adventures: stories for one evening that come with the package.

Each is a premise with its act, its scenes and its people filled in. Beginning one copies it into
the campaign, and from then on it is a story like any other: every part of it can change.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Any

from nat20_bridge.models import AbilityScoresModel, slugify
from pydantic import BaseModel, ConfigDict

from glitnir_mcp import npcs, srd
from glitnir_mcp.campaign import Attitude, Campaign, Npc, Scene, Story
from glitnir_mcp.errors import GameError
from glitnir_mcp.maps import Look, MapName


class _Written(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Person(_Written):
    name: str
    stat_block: str
    attitude: Attitude
    description: str
    secrets: str


class WrittenScene(_Written):
    name: str
    plan: str
    # Who joins the campaign when it begins, by name.
    people: list[str] = []
    fights: dict[int, str] = {}


class Adventure(_Written):
    title: str
    level: int
    mood: str
    hook: str
    premise: str
    truth: str
    palette: str
    act: str
    # Why each ready hero is there, by name.
    ties: dict[str, str]
    # Of the built-in maps that look other than usual in this story, how.
    looks: dict[MapName, Look] = {}
    people: list[Person]
    scenes: list[WrittenScene]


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


def titled(name: str) -> str | None:
    """The slug of the adventure that ``name`` is the title of: "No Rings at Pennyford 2" too,
    and no other name that only holds the title."""
    said = re.sub(r" (\d+|ii|iii|iv|v)$", "", _key(name))
    return next((s for s, a in every().items() if _key(a.title) == said), None)


def is_title(text: str) -> str | None:
    """The slug when ``text`` is a title and nothing more."""
    return next((s for s, a in every().items() if _key(a.title) == _key(text)), None)


def _key(title: str) -> str:
    return srd.key(title).removeprefix("the ")


# ── offering ─────────────────────────────────────────────────────────────────


def menu() -> str:
    lines = "\n".join(
        f"- {a.title} (level {a.level}, {a.mood}): {a.hook}" for a in every().values()
    )
    return (
        "The player can have a story of their own, or a ready adventure for one evening:\n"
        f"{lines}\nstart_campaign with the title as its `name` begins that one."
    )


def ask() -> str:
    """What comes first in a campaign of the table's own."""
    ready = ", ".join(
        f"{a.title!r} (level {a.level}: {a.hook.rstrip('.')})" for a in every().values()
    )
    return (
        "Next, the story, unless somebody at the table leads their own. Ask the player in one "
        "short message, and only for what they haven't said yet: the mood, where it begins, what "
        "should stay out. Offer three ideas of your own for players from 13 on, each another kind "
        "of place with another kind of trouble, a surprise, or a ready adventure for one "
        f"evening: {ready}. Then plan_story: a ready adventure's title is the whole "
        "`premise`. For any other story write `premise`, `truth`, `palette`, `acts` and the first "
        "two or three `scenes` yourself, and don't tell the players the plan. Then add_character "
        "for each hero."
    )


def instead(name: str) -> str:
    """In the refusal to begin one more campaign."""
    slug = titled(name)
    if slug is None:
        return ""
    return (
        " This adventure can also begin in a campaign they have, between two stories: plan_story "
        f"with that campaign's code and `premise` '{every()[slug].title}'."
    )


# ── beginning one ────────────────────────────────────────────────────────────


def begin(campaign: Campaign, slug: str, room: int | None) -> str:
    """Fill the campaign's story in. What happened before stays. ``room`` is how many more
    heroes the campaign can have, or None where there is no limit."""
    ready, old = every()[slug], campaign.story or Story()
    if old.now or old.acts or old.scenes:
        raise GameError(
            f"This campaign is in the middle of a story. {ready.title} can begin when that is over "
            "(`act_ends`, no `acts` ahead, and every scene ahead taken out with an empty text), "
            "or in a campaign of its own: start_campaign."
        )
    campaign.story = Story(
        premise=ready.premise,
        truth=ready.truth,
        palette=ready.palette,
        ties=old.ties,
        hero_ties=ready.ties,
        acts=[ready.act],
        over=old.over,
        happened=old.happened,
        scenes=[
            Scene(
                name=scene.name,
                plan=scene.plan,
                fights=scene.fights,
                people=[_id(name) for name in scene.people],
            )
            for scene in ready.scenes
        ],
        waiting=[_npc(person) for person in ready.people],
        blocks={p.name: srd.find("monsters", p.stat_block) for p in ready.people},
        dead_before=[c.id for c in campaign.characters if c.dead],
        ready=slug,
    )
    replaced = [
        f"Its {what}: {text}"
        for what, text, new in (
            ("premise", old.premise, ready.premise),
            ("truth", old.truth, ready.truth),
            ("palette", old.palette, ready.palette),
        )
        if text and text != new
    ]
    if replaced:
        replaced = [
            npcs.FOR_THE_GAME_MASTER,
            "The campaign's story before this one is replaced. Keep what still holds, with "
            "`truth`, `palette` or `premise`.",
            *replaced,
        ]
    free = [
        f"- {name}: {_heroes()[name]['line']} {why}"
        for name, why in ready.ties.items()
        if not campaign.hero(name)
    ]
    limit = f", {room} more at most" if room is not None and room < len(free) else ""
    heroes = [
        f"Ask who they are. Ready heroes, level {ready.level}, for whoever has none{limit}:",
        *free,
        "add_character with only that `name` brings one, finished. A hero of the player's own is "
        "made as usual.",
    ]
    return "\n".join(
        [
            *replaced,
            f"{ready.title} is a ready adventure for one evening, for heroes of level "
            f"{ready.level}. What the players know: {ready.premise}",
            *(heroes if free and room != 0 else []),
            f"Then plan_story with `now` '{ready.scenes[0].name}' gives the opening to read out "
            "and the game master's notes.",
        ]
    )


def _id(name: str) -> str:
    return f"npc:{slugify(name)}"


def _npc(person: Person) -> Npc:
    return Npc(
        id=_id(person.name),
        name=person.name,
        stat_block=srd.find("monsters", person.stat_block),
        attitude=person.attitude,
        description=person.description,
        secrets=person.secrets,
    )


def look_of(campaign: Campaign, map_name: str) -> str:
    """How a built-in map looks in the adventure that the campaign is in. Empty: as usual."""
    story = every().get(campaign.story.ready) if campaign.story else None
    looks = story.looks if story else {}
    return next((look for name, look in looks.items() if name == map_name), "")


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
    """The arguments of add_character for the ready hero of this name, or first name, at the
    level of the campaign's adventure. None for anybody else, or when the call says another
    species, class, background or level than the sheet."""
    story = every().get(campaign.story.ready) if campaign.story else None
    said_name = srd.key(name)
    called = next((n for n in _heroes() if said_name in (srd.key(n), srd.key(n).split()[0])), None)
    if story is None or called is None or not bare or campaign.hero(called):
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
    return {
        "name": called,
        "species": sheet["species"],
        "background": sheet["background"],
        "class_levels": {sheet["class"]: story.level},
        "score_method": "standard array",
        "ability_scores": AbilityScoresModel(**sheet["scores"]),
        "equipment": sheet["equipment"],
        "gold": sheet["gold"],
        **sheet["level"]["1"],
        **sheet["level"][str(story.level)],
    }


__all__ = [
    "Adventure",
    "ask",
    "begin",
    "every",
    "hero",
    "instead",
    "is_title",
    "look_of",
    "menu",
    "titled",
]
