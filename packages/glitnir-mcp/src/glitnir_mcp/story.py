"""What a campaign is about: its premise, its acts and scenes, and what came of them.

The assistant writes every word. This module keeps them in bounds, hands a scene or an act what it
draws on at the moment it begins, and tells the game master's part from the players'.
"""

from __future__ import annotations

import difflib
import itertools
import json
import re
from collections.abc import Iterable, Mapping

from nat20_bridge.encounter import sanitize_name

from glitnir_mcp import adventures, npcs, srd
from glitnir_mcp.campaign import MAX_NPCS, Campaign, Npc, Scene, Story, free_id
from glitnir_mcp.errors import GameError

PREMISE, TRUTH, PALETTE, TIES = 600, 1000, 500, 500
ACT, SCENE, HAPPENED, ENDED = 300, 1200, 300, 400
MOST_ACTS, MOST_SCENES = 4, 6
_MOST_KEPT = 12  # notes on the scenes of an act, and acts that are over
_LATEST = 3  # notes on scenes that a new one is reminded of
_MOST_PEOPLE = 4  # whose secrets come with a scene


def _clean(text: str | None, most: int) -> str:
    # Straight brackets stay: a plan may hold the arguments of start_fight.
    return srd.unmarked(sanitize_name(text, most)) if text else ""


def _key(name: str) -> str:
    """ "The Hush House" is "hush house", and a name of signs alone stays itself."""
    return srd.key(name).removeprefix("the ") or name.strip().casefold()


def _same(one: str, other: str) -> bool:
    return _key(one) == _key(other)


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
    new_premise, new_truth = _clean(premise, PREMISE), _clean(truth, TRUTH)
    new_palette, new_ties = _clean(palette, PALETTE), _clean(ties, TIES)
    new_acts = [act for one in acts or () if (act := _clean(one, ACT))]
    scene, note, ended = _clean(now, 80), _clean(happened, HAPPENED), _clean(act_ends, ENDED)
    given = (new_premise, new_truth, new_palette, new_ties, acts, scenes, scene, note, ended)
    if not any(given):
        raise GameError("Give what is to be kept, such as `premise`. get_story shows the plan.")
    story = campaign.story = campaign.story or Story()
    first, old_truth = not story.premise, story.truth
    said = close(campaign, happened=happened, act_ends=act_ends, now=now)
    story.premise = new_premise or story.premise
    if new_premise and not (story.now or story.acts or story.scenes):
        # The ready adventure is over, and what follows is the table's own story.
        story.ready = ""
    story.truth = new_truth or story.truth
    story.palette = new_palette or story.palette
    if new_ties:
        story.ties, story.hero_ties = new_ties, {}
    # A list of one empty text takes all the acts out, as an empty text does with a scene.
    if acts:
        story.acts = new_acts
    if not story.premise:
        raise GameError(
            "Begin with `premise` and `truth`: what the players may know of the story, and what "
            "is really going on. Nothing was kept."
        )
    for name, text in (scenes or {}).items():
        said += _keep_scene(story, _clean(name, 80), _clean(text, SCENE))
    if old_truth and story.truth != old_truth:
        said.append(
            f"The truth is changed. It was: {old_truth}\nWhatever of that still holds has to be in "
            "the new one, and all of it has to fit what the players have seen."
        )
    said += _following(campaign, story, scene, ended=bool(ended), first=first)
    return _to_the_master(*said)


def _following(
    campaign: Campaign, story: Story, scene: str, *, ended: bool, first: bool
) -> list[str]:
    """What comes next, with all that a scene or an act draws on where one begins."""
    if scene:
        return [*_begin(campaign, story, scene), *_frame(campaign, story), _WHEN_OVER]
    if ended:
        return [_next_act(story), *_frame(campaign, story)]
    if first:
        return [_first(story)]
    return ["Kept. plan_story with `now` begins a scene and gives its notes."]


def close(
    campaign: Campaign, *, happened: str | None, act_ends: str | None, now: str | None
) -> list[str]:
    """Note the scene and the act that are over. The same call sent twice changes nothing: it
    would repeat the last line while nothing but the scene it began has come since."""
    note, ended = _clean(happened, HAPPENED), _clean(act_ends, ENDED)
    if not (note or ended):
        return []
    story = campaign.story = campaign.story or Story()
    scene = _clean(now, 80)
    again = story.now is None or bool(scene and _same(story.now.name, scene))
    said: list[str] = []
    if note and not (again and story.happened[-1:] == [note]):
        said += _close_scene(story, note)
    if ended:
        kept = [note] if note else []
        if again and story.over[-1:] == [ended] and story.happened == kept:
            said.append("That end of an act is noted already, so no other act is closed.")
        else:
            said += _close_act(story, ended, kept)
    return said


def _close_scene(story: Story, note: str) -> list[str]:
    # Without the scene's name: the players read this, and a name may give something away.
    story.happened.append(note)
    _retire(story)
    return _pushed_out(story.happened)


def _close_act(story: Story, ended: str, last: list[str]) -> list[str]:
    """``last`` is what came of the scene that ended the act, when it is told in the same call."""
    story.over.append(ended)
    story.acts, story.happened, story.ready = story.acts[1:], last, ""
    _retire(story)
    return [_ACT_OVER, *_pushed_out(story.over)]


_ACT_OVER = (
    "The act is over. A good moment for level_up, and for the people it changed: save_npc with a "
    "new `description` or `attitude`, remove_creation for one who is gone for good."
)


def _retire(story: Story) -> None:
    if story.now is not None and story.now.plan:
        story.past = [*story.past, story.now][-_MOST_KEPT:]
    story.now = None


def _pushed_out(kept: list[str]) -> list[str]:
    if len(kept) <= _MOST_KEPT:
        return []
    return [
        f"Only the last {_MOST_KEPT} are kept, so this one is gone: {kept.pop(0)}\nIf it still "
        "counts, put it in `truth`."
    ]


def _keep_scene(story: Story, name: str, text: str) -> list[str]:
    here = [story.now] if story.now else []
    old = next((s for s in [*here, *story.scenes, *story.past] if _same(s.name, name)), None)
    played = old is not None and any(s is old for s in story.past)
    if not text:
        if old is None:
            return [f"There is no scene {name!r} to take out."]
        story.scenes = [s for s in story.scenes if s is not old]
        story.past = [s for s in story.past if s is not old]
        if old is not story.now:
            return []
        story.now = None
        return [f"{old.name!r} was the scene being played. It is out: `now` begins another."]
    if old is not None and not played:
        old.plan = text
        return []
    if len(story.scenes) >= MOST_SCENES:
        raise GameError(
            f"{npcs.FOR_THE_GAME_MASTER}\nThe plan has {MOST_SCENES} scenes ahead already: "
            f"{', '.join(repr(s.name) for s in story.scenes)}. An empty text takes one out. "
            "Nothing was kept."
        )
    if old is None:
        story.scenes.append(Scene(name=name, plan=text))
    else:
        story.past = [s for s in story.past if s is not old]
        old.plan = text
        story.scenes.append(old)
    return []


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
    said: list[str] = []
    if story.now is None or not _same(story.now.name, name):
        if (left := story.now) is not None:
            said.append(
                f"What came of {left.name!r} isn't noted. Tell it with the next `happened`."
            )
            if left.plan:
                # Not played out, as far as anybody has said: it stays ahead.
                story.scenes.insert(0, left)
                said.append(f"`now` {left.name!r} brings its notes back.")
        found = next((s for s in [*story.scenes, *story.past] if _same(s.name, name)), None)
        if found is None:
            planned = [s.name for s in [*story.scenes, *story.past]]
            if near := difflib.get_close_matches(name, planned, n=1, cutoff=0.8):
                said.append(f"If you meant {near[0]!r}, plan_story with `now` that name.")
        story.scenes = [s for s in story.scenes if s is not found]
        story.past = [s for s in story.past if s is not found]
        story.now = found or Scene(name=name)
    return [*said, *_bring(campaign, story, story.now), *_scene(campaign, story.now)]


def _bring(campaign: Campaign, story: Story, scene: Scene) -> list[str]:
    """The people of a ready scene join the campaign when it begins, so nobody hears of them
    before. A scene of the table's own brings those whom it names."""
    if scene.people:
        coming = [n for n in story.waiting if n.id in scene.people]
    else:
        text = _plain(f"{scene.name} {scene.plan}")
        everyone = [*campaign.npcs, *story.waiting]
        coming = [n for n in story.waiting if _is_named(n, text, everyone)]
    return [line for npc in coming for line in _join(campaign, story, npc)]


def meet(campaign: Campaign, names: Iterable[str]) -> list[str]:
    """One of a ready adventure's people whom a call names before their scene joins now, so
    that the call means them and nobody makes a second one."""
    story = campaign.story
    if story is None:
        return []
    return [
        line
        for name in names
        if not (campaign.npc(name) or campaign.hero(name))
        and (npc := waiting(campaign, name)) is not None
        for line in _join(campaign, story, npc)
    ]


def waiting(campaign: Campaign, name: str) -> Npc | None:
    """The person of this name whom the campaign's ready adventure hasn't brought yet."""
    people = campaign.story.waiting if campaign.story else []
    return next((n for n in people if _same(n.name, name)), None)


def _join(campaign: Campaign, story: Story, npc: Npc) -> list[str]:
    if len(campaign.npcs) >= MAX_NPCS:
        return [
            f"No room to keep {npc.name}, as a campaign has {MAX_NPCS} NPCs at most. "
            f"remove_creation makes room. {npc.secrets}"
        ]
    story.waiting.remove(npc)
    said, written, old_id = [], npc.name, npc.id
    if campaign.npc(npc.name) or campaign.hero(npc.name):
        said.append(_under_another_name(campaign, story, npc))
    npc.id = free_id("npc", npc.name, (n.id for n in campaign.npcs))
    for scene in _scenes(story):
        scene.people = [npc.id if person == old_id else person for person in scene.people]
    story.cast[npc.id] = written
    campaign.npcs.append(npc)
    return said


def _scenes(story: Story) -> list[Scene]:
    return [*([story.now] if story.now else []), *story.scenes, *story.past]


def _under_another_name(campaign: Campaign, story: Story, npc: Npc) -> str:
    """The campaign has somebody of this name already, so the story's person gets another, and
    the story says it everywhere. Else the fight would be fought by the wrong one."""
    old = npc.name
    numbers = itertools.chain(("II", "III", "IV", "V"), map(str, itertools.count(6)))
    npc.name = next(
        name
        for name in (f"{old} {number}" for number in numbers)
        if not campaign.npc(name) and not campaign.hero(name)
    )
    # Not the quoted names in a fight's line: _as_called finds the person by those.
    whole = rf'(?<!")\b{re.escape(old)}\b(?!")'
    story.truth = re.sub(whole, npc.name, story.truth)
    for scene in _scenes(story):
        scene.plan = re.sub(whole, npc.name, scene.plan)
    return (
        f"The campaign has its own {old}. The story means somebody else, who is kept as "
        f"{npc.name!r}. save_npc with `new_name` gives them a better name."
    )


def _scene(campaign: Campaign, scene: Scene) -> list[str]:
    if scene.plan:
        lines = [f"{scene.name!r} begins. {scene.plan}"]
    else:
        lines = [f"{scene.name!r} begins, and wasn't planned.", _UNPLANNED]
    if scene.fights:
        total = sum(sum((h.build.classes or {}).values()) for h in campaign.living())
        levels, most = max(1, total), max(scene.fights)
        row = scene.fights[max(at for at in scene.fights if at <= levels)]
        if not total:
            fits = "That is for one hero of level 1, as no hero is made yet."
        elif total > most:
            fits = (
                f"The heroes' levels add up to {total}, and the largest line written is for "
                f"{most}: add more of these foes."
            )
        else:
            fits = f"That is for heroes whose levels add up to {total}, as now."
            ready = adventures.every().get(campaign.story.ready) if campaign.story else None
            if ready and total > ready.level * len(campaign.living()):
                fits += (
                    f" But the story is written for heroes of level {ready.level}: for those of a "
                    "higher level add foes, or it is easy."
                )
        lines.append(
            f"If it comes to a fight: start_fight with {_as_called(campaign, row)}. {fits}"
        )
    if there := _people(campaign, scene):
        lines += ["In it:", *there]
    if not scene.plan:
        lines += _everybody(campaign)
    return lines


def _everybody(campaign: Campaign) -> list[str]:
    """Names, so that nobody the story knows is made up a second time."""
    lines = []
    if campaign.npcs:
        names = ", ".join(n.name for n in campaign.npcs)
        lines.append(f"The campaign's people: {names}. get_campaign with `npc` shows one.")
    if campaign.story and campaign.story.waiting:
        names = ", ".join(n.name for n in campaign.story.waiting)
        lines.append(f"The story's people not met yet: {names}. One who is named joins.")
    return lines


def _as_called(campaign: Campaign, row: str) -> str:
    """A fight's line as things stand: with the names the people have now. A dead helper stays
    away, and in the place of a foe who can't be fought stands another of their kind."""
    story = campaign.story
    if story is None:
        return row
    for written, block in story.blocks.items():
        npc = next((n for n in campaign.npcs if story.cast.get(n.id) == written), None)
        if npc is None or npc.dead:
            row = row.replace(f' and allies ["{written}"]', "")
            row = row.replace(f'"{written}"', f'"{npc.stat_block if npc else block}"')
        else:
            row = row.replace(f'"{written}"', json.dumps(npc.name, ensure_ascii=False))
    return row


def _plain(text: str) -> str:
    return re.sub(r"['\u2019]s\b", "", text)


def _people(campaign: Campaign, scene: Scene) -> list[str]:
    """The NPCs whom the scene names, with what only the game master knows."""
    named_in = _plain(f"{scene.name} {scene.plan}")
    cast = campaign.story.cast if campaign.story else {}
    # "Button II" is not a mention of the campaign's own Button.
    for npc in campaign.npcs:
        if npc.id in scene.people:
            named_in = named_in.replace(npc.name, " ").replace(cast.get(npc.id, npc.name), " ")
    named = [
        n for n in campaign.npcs if n.id in scene.people or _is_named(n, named_in, campaign.npcs)
    ]
    lines = [
        f"- {n.name} ({'dead' if n.dead else n.attitude}): {n.secrets or n.description}"
        for n in named[:_MOST_PEOPLE]
    ]
    if more := [n.name for n in named[_MOST_PEOPLE:]]:
        lines.append(f"- {', '.join(more)}: get_campaign with `npc`.")
    return lines


# Short words that begin a sentence or a title as well as a name. Any other of three letters,
# as in Brother Osk, names somebody.
_NO_NAMES = frozenset({"And", "Big", "Del", "Den", "Der", "Mad", "Old", "Red", "Sir", "The", "Von"})


def _is_named(npc: Npc, text: str, everyone: Iterable[Npc]) -> bool:
    """By the whole name, or by a capitalized word of it: "Dabb" is Constable Dabb, and "a
    guard" is not the Captain of the Guard. A first word that two of ``everyone`` have is a
    title: "Brother Bert" is not Brother Osk."""
    if (name := srd.key(npc.name)) and f" {name} " in f" {srd.key(text)} ":
        return True
    words = npc.name.split()
    if any(n.id != npc.id and n.name.split()[0] == words[0] for n in everyone):
        words = words[1:]
    return any(
        re.search(rf"\b{re.escape(word)}\b", text)
        for word in words
        if len(word) > 2 and word[0].isupper() and word not in _NO_NAMES
    )


def _frame(campaign: Campaign, story: Story, *, whole: bool = False) -> list[str]:
    """What every scene and act draws on, however long ago it was written."""
    seen = _seen(story) if whole else [*story.over[-_LATEST:], *story.happened[-_LATEST:]]
    ahead = "" if whole else ", ".join(repr(s.name) for s in story.scenes)
    ties = [
        story.ties,
        *(f"{name}: {why}" for name, why in story.hero_ties.items() if campaign.hero(name)),
    ]
    act = ""
    if story.acts:
        act = f"The act: {story.acts[0]}"
    elif story.over:
        act = "No act is planned: the last one is over."
    after = ""
    if not (whole or ahead) and story.acts:
        after = "No scene is planned after this one: write the next with `scenes`."
    return [
        f"The premise, which the players know: {story.premise}",
        f"Seen by the players: {' / '.join(seen)}" if seen else "",
        act,
        f"The truth: {story.truth}" if story.truth else "",
        f"What belongs here: {story.palette}" if story.palette else "",
        f"What ties the heroes to it: {' '.join(filter(None, ties))}" if any(ties) else "",
        f"Scenes ahead: {ahead}. Any other order is fine." if ahead else after,
    ]


def in_full(campaign: Campaign) -> str:
    """The whole plan, for a chat that goes on with the game."""
    story = campaign.story
    if story is None:
        return (
            "This campaign has no story plan yet. plan_story keeps one: what it is about, its "
            "acts and its scenes."
        )
    played = ", ".join(repr(s.name) for s in story.past)
    return _to_the_master(
        *(_scene(campaign, story.now) if story.now else []),
        *_frame(campaign, story, whole=True),
        *(f"Act ahead: {act}" for act in story.acts[1:]),
        *(f"Scene ahead, {s.name!r}: {s.plan}" for s in story.scenes),
        f"Played: {played}. `now` brings one back with its notes." if played else "",
        *([] if story.now and not story.now.plan else _everybody(campaign)),
        *(f"- {n.name}, not met yet: {n.secrets}" for n in story.waiting),
        "An act is over: level_up, if the heroes haven't had it for that." if story.over else "",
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
    story = campaign.story
    # Only while the story says so itself: a table may have changed its mind.
    if story is None or not story.ready or "Nobody dies for good" not in story.palette:
        return scene_may_end(campaign)
    dead = [c.name for c in campaign.characters if c.dead and c.id not in story.dead_before]
    dead += [n.name for n in campaign.npcs if n.dead and n.id in story.cast]
    if not dead:
        return scene_may_end(campaign)
    return (
        f"Nobody dies for good in this story: make_ruling with kind revive brings back "
        f"{', '.join(dead)}, if the table wants them back.\n{scene_may_end(campaign)}"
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
    "close",
    "first_scene",
    "in_full",
    "meet",
    "of_somebody_new",
    "plan",
    "scene_may_end",
    "told",
    "waiting",
]
