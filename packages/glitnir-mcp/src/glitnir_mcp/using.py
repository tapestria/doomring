"""The ways to use an item: what its entry offers and under which name, what nobody does
with it on a turn of a fight, and what one use costs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NamedTuple

from dnd5e_engine import CastOption, cast_options
from dnd5e_engine.rest import ITEM_USE_COUNTER_PREFIX
from dnd5e_srd_data.schema.spell import Spell

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError

# Spells whose choice is the shape of the area alone: the numbers are the same,
# and the first will do when the player says nothing.
SHAPES = frozenset(
    {
        "blade-barrier",
        "freezing-sphere",
        "prismatic-wall",
        "wall-of-fire",
        "wall-of-ice",
        "wall-of-thorns",
        "wind-wall",
    }
)
# What an item's own text chooses of its spell: "the 'reduce' effect".
_CHOSEN = frozenset({"potion-of-diminution", "potion-of-growth"})
# The powers of a weapon that go with a hit, or with a miss's damage, by weapon.
_WITH_A_HIT = {
    "dagger-of-venom": ("Poison Save",),
    "energy-bow": ("Arrow of Restraint",),
    "hammer-of-thunderbolts": ("Giants' Bane (On Crit)",),
    "nine-lives-stealer": ("Life Stealing",),
    "rod-of-lordly-might": ("Drain Life", "Paralyze"),
    "staff-of-striking": ("Charge Damage",),
    "staff-of-thunder-and-lightning": ("Lightning", "Thunder", "Thunder & Lightning"),
    "staff-of-withering": ("Damage & Save",),
    "sword-of-wounding": ("Sword of Wounding Save",),
}
# What comes of another way to use the item, or of wearing it, and is no way of its own.
_COMES_OF_IT = {
    "burnt-othur-fumes": ("Successive Failed Save Damage",),
    "hat-of-many-spells": ("Unknown Spell Check",),
    "helm-of-brilliance": ("Explosive Emanation",),
    "horn-of-blasting": ("Explosion Damage",),
    "oil": ("Douse Space",),
    "ring-of-x-ray-vision": ("Ring of X-ray Vision",),
    "robe-of-eyes": ("Light Save", "Daylight Save"),
}
# What heals in its own time and takes no action.
_BY_ITSELF = frozenset({"regeneration-ioun-stone", "ring-of-regeneration"})
_READ_FOR_DAYS = re.compile(r"(manual|tome)-of-")
_POISON = re.compile(r"\b(Injury|Ingested|Contact) Poison\b")
_COATS = (
    "{name} goes on a weapon or on ammunition, and harms whom that then hits. The rules engine "
    "doesn't play it: attack with the weapon, and after a hit apply the poison from its text, "
    "with roll_dice and make_ruling."
)
_NOT_THROWN = {
    "Injury": _COATS,
    "Ingested": "{name} works on whoever swallows it, and nobody does in a fight.",
    "Contact": "{name} works on whoever touches what it was smeared on. Nobody is aimed at.",
}


WHICH_GIANT = (
    "comes in six kinds, hill, frost, stone, fire, cloud and storm, and this one doesn't say "
    "which. Change it for one of them with change_inventory, such as Potion of Giant Strength "
    "(Hill)."
)


class Way(NamedTuple):
    """One thing to do with an item: the activity of its entry, the spell it casts, and
    which of the options that spell offers."""

    name: str
    activity: Any
    spell: Any = None
    option: CastOption | None = None


def ways(entry: Any) -> list[Way]:
    """What the entry offers to its user, each under a name of its own."""
    found: list[Way] = []
    for activity in entry.activities:
        if not _is_offered(activity, entry):
            continue
        spell = None
        if activity.kind == "cast":
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            if spell is None:
                continue
        name = activity.name or (spell.name if spell else entry.name)
        options = _options(spell, entry) if spell else ()
        found += [Way(f"{name}: {o.name}", activity, spell, o) for o in options]
        if not options:
            found.append(Way(name, activity, spell))
    return found


def _options(spell: Spell, entry: Any) -> tuple[CastOption, ...]:
    return () if spell.slug in SHAPES or entry.slug in _CHOSEN else cast_options(spell)


def _is_offered(activity: Any, entry: Any) -> bool:
    """Whether the activity is something to do with the item, and not a swing of it, its
    magic as such, or what comes of another of its activities."""
    casts = any(a.kind == "cast" for a in entry.activities)
    if activity.kind == "attack" and (entry.item_kind == "weapon" or (casts and not activity.name)):
        return False
    if activity.kind == "enchant" and activity.name == entry.name:
        return False
    dropped = _WITH_A_HIT.get(entry.slug, ()) + _COMES_OF_IT.get(entry.slug, ())
    if activity.name in dropped or entry.slug in _BY_ITSELF:
        return False
    # An act says what it takes; what comes of one doesn't.
    comes_after = not activity.activation.type and any(a.activation.type for a in entry.activities)
    return entry.item_kind == "item" or activity.kind == "check" or not comes_after


def pick(option: str | None, options: Mapping[Any, str]) -> Any:
    """The key of the option with this name. With one there is nothing to choose, and the
    answer is ``None``; with several the assistant must say which."""
    if option is None:
        if len(options) <= 1:
            return None
        raise GameError(f"Say which way to use it, as `option`: {_listed(options)}.")
    if not options:
        raise GameError("There is only one way to use it. Leave `option` out.")
    wanted = option.strip().casefold()
    exact = [i for i, name in options.items() if wanted == name.casefold()]
    close = exact or [i for i, name in options.items() if wanted in name.casefold()]
    if len(close) != 1:
        raise GameError(f"The ways to use it are: {_listed(options)}.")
    return close[0]


def _listed(options: Mapping[Any, str]) -> str:
    return ", ".join(dict.fromkeys(options.values()))


def way(entry: Any, option: str | None) -> Way | None:
    """The way asked for, or the only one; ``None`` for an item that is only a text."""
    found = ways(entry)
    chosen = pick(option, dict(enumerate(w.name for w in found)))
    if chosen is not None:
        return found[int(chosen)]
    return found[0] if found else None


def check_on_a_turn(entry: Any, option: str | None) -> None:
    """Refuse what would take the action of a turn and do nothing with it."""
    name = srd.shown(entry.name)
    asked = (option or "").strip().casefold()
    if asked in map(str.casefold, _WITH_A_HIT.get(entry.slug, ())):
        raise GameError(f"{after_a_hit(entry)} Nothing was spent.")
    if asked in map(str.casefold, _COMES_OF_IT.get(entry.slug, ())):
        raise GameError(
            f"The rules engine doesn't play {option} ({name}): take what it uses up with "
            "change_inventory once the fight is over, tell the rest from its text, and record "
            "what it does to anybody with make_ruling. Nothing was spent."
        )
    if why := _never_on_a_turn(entry, name):
        raise GameError(f"{why} Nothing was spent.")


def _never_on_a_turn(entry: Any, name: str) -> str:
    if entry.slug == "poison-basic":
        return _COATS.format(name=name)
    if entry.slug == "potion-of-giant-strength":
        return f"{name} {WHICH_GIANT}"
    if found := _POISON.search(entry.description):
        return _NOT_THROWN[found[1]].format(name=name)
    if _READ_FOR_DAYS.match(entry.slug):
        return f"{name} takes days of reading: too long for a fight."
    if entry.slug in _BY_ITSELF:
        return f"{name} heals in its own time while it is worn, and takes no action."
    if ways(entry):
        return ""
    if entry.item_kind == "weapon":
        with_hit = f" {after_a_hit(entry)}" if entry.slug in _WITH_A_HIT else ""
        return f"{name} is a weapon: use attack, with it as `weapon`.{with_hit}"
    lasting = any(p.transfer and not p.disabled for p in entry.passive_effects)
    if entry.item_kind == "armor" or entry.activities or lasting:
        return f"{name} is nothing to use: what it does counts while it is worn or carried."
    return ""


def check_way_on_a_turn(chosen: Way, entry: Any) -> None:
    """Refuse a way to use the item that no turn has room for."""
    takes = chosen.activity.activation.type
    what = chosen.name if chosen.name == entry.name else f"{chosen.name} ({entry.name})"
    if takes == "reaction":
        raise GameError(
            f"{what} is a Reaction: on one's own turn it would only be wasted, and these fights "
            "don't play it. Nothing was spent."
        )
    if takes in ("minute", "hour", "day"):
        long = chosen.activity.activation.value or 1
        raise GameError(
            f"{what} takes {long} {takes}{'s' if long > 1 else ''}: too long for a fight. "
            "Nothing was spent."
        )


def after_a_hit(entry: Any) -> str:
    """What to do with a weapon's power that goes with a hit, or ""."""
    powers = _WITH_A_HIT.get(entry.slug)
    if powers is None:
        return ""
    named = " or ".join(p for p in powers if p not in ("Damage & Save", "Charge Damage"))
    what = f"{named} ({entry.name})" if named and entry.name not in named else entry.name
    return (
        f"The power {what} goes with a hit. The rules engine doesn't play it: after a hit apply "
        "its text with roll_dice and make_ruling, and keep count of its uses yourself."
    )


def fits_a_turn(chosen: Way, entry: Any) -> bool:
    """Whether a fight takes this use of the item: it needs no days or minutes, and is no
    effect of a card, which comes of drawing it."""
    if chosen.spell is None and not chosen.activity.activation.type:
        return False
    try:
        check_on_a_turn(entry, None)
        check_way_on_a_turn(chosen, entry)
    except GameError:
        return False
    return True


def spells_in(entry: Any) -> set[str]:
    """The spells that the item casts."""
    uuids = [a.spell.uuid for a in entry.activities if a.kind == "cast"]
    return {s.slug for s in map(srd.library().get_spell_by_uuid, uuids) if s is not None}


def cost(entry: Any, activity: Any) -> int:
    """How many of the item's uses the activity spends."""
    if entry.uses is None or not entry.uses.max.strip().isdigit():
        return 0
    if activity is None:
        return 0 if entry.activities else 1
    spent = 0
    for target in activity.consumption.targets:
        if target.type != "itemUses":
            continue
        if target.value == "@item.uses.max":
            spent += int(entry.uses.max)
        elif target.value.strip().isdigit():
            spent += int(target.value)
    return spent


def most_charges(activity: Any) -> int | None:
    """The most charges that one use can spend, 0 where only those left limit it, or ``None``
    where nobody chooses how many. The data words it "4" or "min(@item.uses.value,3)"."""
    scaling = activity.consumption.scaling
    if activity.kind != "cast" or not scaling.allowed:
        return None
    return min(map(int, re.findall(r"\d+", scaling.max)), default=0)


def item_counted(counter: str) -> str | None:
    """The item whose uses the counter counts, its own or those of one of its powers
    (``item_use:<item>:<activity>``), or ``None`` for a counter of something else."""
    if not counter.startswith(ITEM_USE_COUNTER_PREFIX):
        return None
    return counter.removeprefix(ITEM_USE_COUNTER_PREFIX).partition(":")[0]


def own_uses(activity: Any) -> int | None:
    """How often the activity can be done before its own uses come back, or ``None`` when it
    counts none beside the item's."""
    counts = any(target.type == "activityUses" for target in activity.consumption.targets)
    most = activity.uses.max.strip()
    return int(most) if counts and most.isdigit() else None


__all__ = [
    "SHAPES",
    "Way",
    "after_a_hit",
    "check_on_a_turn",
    "check_way_on_a_turn",
    "cost",
    "fits_a_turn",
    "item_counted",
    "most_charges",
    "own_uses",
    "pick",
    "spells_in",
    "way",
    "ways",
]
