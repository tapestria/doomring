"""What a campaign is about: its premise, its acts and scenes, and what came of them.

The assistant writes every word. This module keeps them in bounds, hands a scene or an act what it
draws on at the moment it begins, and tells the game master's part from the players'.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from nat20_bridge.encounter import sanitize_name

from glitnir_mcp import npcs, srd
from glitnir_mcp.campaign import MAX_NPCS, Campaign, Npc, Scene, Story, free_id
from glitnir_mcp.errors import GameError

PREMISE, TRUTH, PALETTE, TIES = 600, 1000, 500, 500
ACT, SCENE, HAPPENED, ENDED = 300, 700, 300, 400
MOST_ACTS, MOST_SCENES = 4, 6
_MOST_KEPT = 12  # notes on the scenes of an act, and acts that are over
_LATEST = 3  # notes on scenes that a new one is reminded of
_MOST_PEOPLE = 4  # whose secrets come with a scene


def _clean(text: str | None, most: int) -> str:
    # Straight brackets stay: a plan may hold the arguments of start_fight.
    return srd.unmarked(sanitize_name(text, most)) if text else ""


def _same(one: str, other: str) -> bool:
    return srd.key(one) == srd.key(other)


# ── keeping ──────────────────────────────────────────────────────────────────


def plan(
    campaign: Campaign,
    *,
    premise: str | None,
    truth: str | None,
    palette: str | None,
    ties: str | None,
    acts: list[str] | None,
    scenes: Mapping[str, str] | None,
    now: str | None,
    happened: str | None,
    act_ends: str | None,
) -> str:
    """Keep what is given, in the order in which it comes about at the table: the scene that is
    over, the act that is over, the plans for what comes, the scene that begins. An empty text
    counts as left out, as some apps send one."""
    if not any((premise, truth, palette, ties, acts, scenes, now, happened, act_ends)):
        raise GameError("Give what is to be kept, such as `premise`. get_story shows the plan.")
    story = campaign.story = campaign.story or Story()
    first, old_truth = not story.premise, story.truth
    said: list[str] = []
    if note := _clean(happened, HAPPENED):
        said += _close_scene(story, note)
    ended = _clean(act_ends, ENDED)
    if ended:
        said += _close_act(story, ended)
    story.premise = _clean(premise, PREMISE) or story.premise
    if premise and not (story.now or story.acts or story.scenes):
        # The ready adventure is over, and what follows is the table's own story.
        story.ready = ""
    story.truth = _clean(truth, TRUTH) or story.truth
    story.palette = _clean(palette, PALETTE) or story.palette
    story.ties = _clean(ties, TIES) or story.ties
    story.acts = [act for one in acts or () if (act := _clean(one, ACT))] or story.acts
    if not story.premise:
        raise GameError(
            "Begin with `premise` and `truth`: what the players may know of the story, and what "
            "is really going on. Nothing was kept."
        )
    for name, text in (scenes or {}).items():
        _keep_scene(story, _clean(name, 80), _clean(text, SCENE))
    if old_truth and story.truth != old_truth:
        said.append(
            f"The truth is changed. It was: {old_truth}\nWhatever of that still holds has to be in "
            "the new one, and all of it has to fit what the players have seen."
        )
    said += _following(campaign, story, _clean(now, 80), ended=bool(ended), first=first)
    return _to_the_master(*said)


def _following(
    campaign: Campaign, story: Story, scene: str, *, ended: bool, first: bool
) -> list[str]:
    """What comes next, with all that a scene or an act draws on where one begins."""
    if scene:
        return [*_begin(campaign, story, scene), *_frame(story), _WHEN_OVER]
    if ended:
        return [_next_act(story), *_frame(story)]
    if first:
        return [_first(story)]
    return ["Kept. plan_story with `now` begins a scene and gives its notes."]


def _close_scene(story: Story, note: str) -> list[str]:
    # The same call sent twice must not close the scene that the first one began.
    if story.happened[-1:] == [note]:
        return []
    # Without the scene's name: the players read this, and a name may give something away.
    story.happened.append(note)
    story.now = None
    return _pushed_out(story.happened)


def _close_act(story: Story, ended: str) -> list[str]:
    if story.over[-1:] == [ended]:
        return []
    story.over.append(ended)
    story.acts, story.happened, story.now = story.acts[1:], [], None
    return ["The act is over. A good moment for level_up.", *_pushed_out(story.over)]


def _pushed_out(kept: list[str]) -> list[str]:
    if len(kept) <= _MOST_KEPT:
        return []
    return [
        f"Only the last {_MOST_KEPT} are kept, so this one is gone: {kept.pop(0)}\nIf it still "
        "counts, put it in `truth`."
    ]


def _keep_scene(story: Story, name: str, text: str) -> None:
    here = [story.now] if story.now else []
    old = next((s for s in [*here, *story.scenes] if _same(s.name, name)), None)
    if not text:
        story.scenes = [s for s in story.scenes if s is not old]
    elif old is not None:
        old.plan = text
    elif len(story.scenes) >= MOST_SCENES:
        raise GameError(
            f"The plan has {MOST_SCENES} scenes ahead already: "
            f"{', '.join(repr(s.name) for s in story.scenes)}. An empty text takes one out. "
            "Nothing was kept."
        )
    else:
        story.scenes.append(Scene(name=name, plan=text))


# ── handing over ─────────────────────────────────────────────────────────────

_UNPLANNED = (
    "Build it from the lines below: somebody here wants something, one thing here points to the "
    "truth, and something is different when it ends. Its foes, places and rewards are of the kind "
    "that belongs here."
)
_WHEN_OVER = (
    "When it is over: plan_story with `happened`, and `now` for the next scene in the same call. "
    "When the players change the course, change what they haven't seen yet: `truth`, `acts`, "
    "`scenes`."
)


def _to_the_master(*lines: str) -> str:
    return "\n".join([npcs.FOR_THE_GAME_MASTER, *filter(None, lines)])


def _first(story: Story) -> str:
    missing = [f"`{what}`" for what in ("truth", "palette", "acts") if not getattr(story, what)]
    still = f"Still to write, as every scene draws on it: {', '.join(missing)}. " if missing else ""
    return (
        f"Kept. {still}Make the heroes with add_character, and ask each player for one person or "
        "thing their hero would hate to lose. Then plan_story with that as `ties`, and `now`, "
        "begins the first scene."
    )


def _next_act(story: Story) -> str:
    if story.acts:
        return "If what happened has overtaken the act that follows, write `acts` anew."
    return (
        "No act is planned. End the story here, or draw what follows from the lines below, from "
        "what is still open and what those who oppose the heroes do next: `acts`, and what is new "
        "in `truth` and `premise`."
    )


def _begin(campaign: Campaign, story: Story, name: str) -> list[str]:
    said = []
    if story.now is None or not _same(story.now.name, name):
        if story.now is not None:
            said.append(
                f"What came of {story.now.name!r} isn't noted. Tell it with the next `happened`."
            )
        found = next((s for s in story.scenes if _same(s.name, name)), None)
        story.scenes = [s for s in story.scenes if s is not found]
        story.now = found or Scene(name=name)
    return [*said, *_bring(campaign, story, story.now), *_scene(campaign, story.now)]


def _bring(campaign: Campaign, story: Story, scene: Scene) -> list[str]:
    """The people of a ready scene join the campaign when it begins, so nobody hears of them
    before."""
    said = []
    for npc in [one for one in story.waiting if one.id in scene.people]:
        story.waiting.remove(npc)
        if len(campaign.npcs) >= MAX_NPCS:
            said.append(
                f"No room to keep {npc.name}, as a campaign has {MAX_NPCS} NPCs at most: "
                f"{npc.secrets}"
            )
            continue
        if campaign.npc(npc.name) or campaign.hero(npc.name):
            said.append(_under_another_name(campaign, story, scene, npc))
        npc_id = free_id("npc", npc.name, (n.id for n in campaign.npcs))
        _now_called(story, scene, npc.id, npc_id)
        npc.id = npc_id
        story.cast[npc_id] = npc.name
        campaign.npcs.append(npc)
    return said


def _under_another_name(campaign: Campaign, story: Story, scene: Scene, npc: Npc) -> str:
    """The campaign has somebody of this name already, so the story's person gets another, and
    the story says it everywhere. Else the fight would be fought by the wrong one."""
    old = npc.name
    npc.name = next(
        name
        for name in (f"{old} {number}" for number in ("II", "III", "IV", "V"))
        if not campaign.npc(name) and not campaign.hero(name)
    )
    whole = rf"\b{re.escape(old)}\b"
    story.truth = re.sub(whole, npc.name, story.truth)
    for one in [scene, *story.scenes]:
        one.plan = re.sub(whole, npc.name, one.plan)
        one.fights = {
            at: row.replace(f'"{old}"', f'"{npc.name}"') for at, row in one.fights.items()
        }
    return (
        f"The campaign has its own {old}. The story means somebody else, who is kept as "
        f"{npc.name!r}. save_npc with `new_name` gives them a better name."
    )


def _now_called(story: Story, scene: Scene, old: str, new: str) -> None:
    for one in [scene, *story.scenes]:
        one.people = [new if person == old else person for person in one.people]


def _scene(campaign: Campaign, scene: Scene) -> list[str]:
    if scene.plan:
        lines = [f"{scene.name!r} begins. {_as_called(campaign, scene.plan)}"]
    else:
        lines = [f"{scene.name!r} begins, and wasn't planned.", _UNPLANNED]
    if scene.fights:
        levels = max(1, sum(sum((h.build.classes or {}).values()) for h in campaign.living()))
        row = scene.fights[max(at for at in scene.fights if at <= levels)]
        for npc in campaign.npcs:
            if npc.dead:
                # A dead helper stays away, and another of their kind stands in a dead foe's place.
                name = _written(campaign, npc)
                row = row.replace(f' and allies ["{name}"]', "")
                row = row.replace(f'"{name}"', f'"{npc.stat_block}"')
        lines.append(
            f"If it comes to a fight: start_fight with {_as_called(campaign, row)}. That is for "
            f"heroes whose levels add up to {levels}, as now."
        )
    if there := _people(campaign, scene):
        lines += ["In it:", *there]
    return lines


def _written(campaign: Campaign, npc: Npc) -> str:
    """The name under which the scenes of a ready adventure speak of this NPC."""
    return (campaign.story.cast if campaign.story else {}).get(npc.id, npc.name)


def _as_called(campaign: Campaign, text: str) -> str:
    """With the names the people have now, for one whom save_npc has renamed."""
    for npc in campaign.npcs:
        if (written := _written(campaign, npc)) != npc.name:
            text = text.replace(f'"{written}"', f'"{npc.name}"')
    return text


def _people(campaign: Campaign, scene: Scene) -> list[str]:
    """The NPCs whom the scene names, with what only the game master knows."""
    named_in = re.sub(r"['\u2019]s\b", "", f"{scene.name} {scene.plan}")
    # "Button II" is not a mention of the campaign's own Button.
    for npc in campaign.npcs:
        if npc.id in scene.people:
            named_in = named_in.replace(_written(campaign, npc), " ")
    words = f" {srd.key(named_in)} "
    named = [n for n in campaign.npcs if n.id in scene.people or _is_named(n, words)]
    lines = [
        f"- {n.name} ({'dead' if n.dead else n.attitude}): {n.secrets or n.description}"
        for n in named[:_MOST_PEOPLE]
    ]
    if more := [n.name for n in named[_MOST_PEOPLE:]]:
        lines.append(f"- {', '.join(more)}: get_campaign with `npc`.")
    return lines


def _is_named(npc: Npc, words: str) -> bool:
    """By the whole name or a word of it: "Dabb" is Constable Dabb."""
    name = srd.key(npc.name)
    return any(f" {one} " in words for one in (name, *(w for w in name.split() if len(w) > 3)))


def _frame(story: Story, *, whole: bool = False) -> list[str]:
    """What every scene and act draws on, however long ago it was written."""
    seen = _seen(story) if whole else [*story.over[-1:], *story.happened[-_LATEST:]]
    ahead = "" if whole else ", ".join(repr(s.name) for s in story.scenes)
    return [
        f"The premise, which the players know: {story.premise}",
        f"Seen by the players: {' / '.join(seen)}" if seen else "",
        f"The act: {story.acts[0]}" if story.acts else "",
        f"The truth: {story.truth}" if story.truth else "",
        f"What belongs here: {story.palette}" if story.palette else "",
        f"What ties the heroes to it: {story.ties}" if story.ties else "",
        f"Scenes ahead: {ahead}. Any other order is fine." if ahead else "",
    ]


def in_full(campaign: Campaign) -> str:
    """The whole plan, for a chat that goes on with the game."""
    story = campaign.story
    if story is None:
        return (
            "This campaign has no story plan yet. plan_story keeps one: what it is about, its "
            "acts and its scenes."
        )
    return _to_the_master(
        *(_scene(campaign, story.now) if story.now else []),
        *_frame(story, whole=True),
        *(f"Act ahead: {act}" for act in story.acts[1:]),
        *(f"Scene ahead, {s.name!r}: {s.plan}" for s in story.scenes),
        _WHEN_OVER if story.now else "plan_story with `now` begins a scene and gives its notes.",
    )


# ── what the players may read ────────────────────────────────────────────────


def _seen(story: Story) -> list[str]:
    return [*story.over, *story.happened]


def told(campaign: Campaign) -> str:
    """The players' part, for get_campaign."""
    story = campaign.story
    if story is None:
        return ""
    return "\n".join(
        [
            f"The story: {story.premise}",
            *(f"- {line}" for line in _seen(story)),
            "Before you go on, read the game master's part: get_story.",
        ]
    )


def scene_may_end(campaign: Campaign) -> str:
    """Under a fight that is over and a Long Rest."""
    if campaign.story is None:
        return ""
    return "If this ends the scene: plan_story with `happened`, what came of it, and `now`."


def after_fight(campaign: Campaign) -> str:
    dead = [c.name for c in campaign.characters if c.dead]
    if campaign.story is None or not campaign.story.ready or not dead:
        return scene_may_end(campaign)
    return (
        f"Nobody dies for good in this story: make_ruling with kind revive brings back "
        f"{', '.join(dead)}, if the player wants it.\n{scene_may_end(campaign)}"
    )


def of_somebody_new(campaign: Campaign, *, secrets: str | None) -> str:
    if campaign.story is None or secrets:
        return ""
    return "\nHow are they tied to the story? Keep it in `secrets`."


def first_scene(campaign: Campaign) -> str:
    """Under a finished hero, until a scene has begun."""
    story = campaign.story
    if story is None or story.now or story.happened or story.over:
        return ""
    return "\nWhen each player has a hero, plan_story with `ties` and `now` begins the first scene."


__all__ = [
    "after_fight",
    "first_scene",
    "in_full",
    "of_somebody_new",
    "plan",
    "scene_may_end",
    "told",
]
