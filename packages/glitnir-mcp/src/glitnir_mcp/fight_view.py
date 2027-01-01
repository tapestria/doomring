"""A running fight as HTML, for its page and for the card in the chat."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path

from glitnir_mcp import pictures
from glitnir_mcp.drawing import Show, badge, is_a_part, legend, picture
from glitnir_mcp.pictures import Picture
from glitnir_mcp.watching import Creature, Shown

# Under a map with a picture. The style sheet alone does the switching.
_SWITCH = (
    '<p class="switch"><label><input type="checkbox" id="rules"> Show rules marks</label></p>'
    '<p class="switch quiet">Whatever has no mark is only decoration. '
    "So are light and weather.</p>"
)


def fight_view(fight: Shown, show: Show, address: Callable[[Picture], str]) -> str:
    """``address``: where the picture of a map is."""
    ours = [c for c in fight.creatures if c.ours]
    theirs = [c for c in fight.creatures if not c.ours]
    part = (
        "The map is bigger: only the part around the fight is shown. " if is_a_part(fight) else ""
    )
    found = pictures.IN_USE.get().find(fight.map_name, fight.look, fight.scene)
    entries = legend(fight, painted=found is not None)
    marks = "".join(f"<li>{mark}{escape(words)}</li>" for mark, words in entries)
    drawn = picture(fight, show, address(found) if found else None)
    switch = _SWITCH if found else ""
    # ``data-keep``: the script looks inside for what changed, so that the switch stays as it is
    # and a map that is scrolled stays where it is.
    return (
        '<div class="fight" data-keep><div data-keep><div class="map-box" data-keep '
        'role="group" aria-label="The map. In a narrow window it scrolls sideways.">'
        f'<div class="stage" data-keep>{drawn}{_floor(drawn)}</div></div>'
        f'{switch}<ul class="legend">{marks}</ul></div>'
        f"<div><h2>The heroes&#x27; side</h2>{_people(ours, show)}<h2>Foes in sight</h2>"
        f"{_people(theirs, show) if theirs else '<p>None.</p>'}"
        '<p class="quiet">Foes that no hero can see are never shown here. '
        f"{part}Places are column, row on the map, and one square is 5 ft.</p></div></div>"
    )


def _floor(drawn: str) -> str:
    """As wide as a narrow window lets the map get, 28 pixels a square. Below that the map
    scrolls in its own box."""
    found = re.search(r' width="(\d+)"', drawn)
    assert found is not None  # nosec B101  # the map says how wide it is
    return f'<svg class="floor" width="{int(found[1]) * 7 // 10}" height="0" aria-hidden="true"/>'


def _people(creatures: Sequence[Creature], show: Show) -> str:
    standing = "".join(_person(c, show) for c in creatures if c.state != "dead")
    dead = "".join(
        f"<li>{badge(c, show)}{escape(c.name)}, {c.health}, at {c.cell}</li>"
        for c in creatures
        if c.state == "dead"
    )
    return (f'<ul class="people">{standing}</ul>' if standing else "") + (
        f'<ul class="dead">{dead}</ul>' if dead else ""
    )


def _person(creature: Creature, show: Show) -> str:
    size = [creature.size] if creature.big else []
    more = ", ".join([f"at {creature.cell}", *size, *creature.notes])
    return (
        f"<li{' class="turn"' if creature.turn else ''}>{badge(creature, show)}"
        f"<div><p><span><strong>{escape(creature.name)}</strong>"
        f"{' <em>acting now</em>' if creature.turn else ''}"
        f"{' <em>can use a Reaction</em>' if creature.asked else ''}</span> "
        f"<span>{escape(creature.health)}</span></p>"
        f'{bar(creature.left)}<span class="more">{escape(more)}</span></div></li>'
    )


def bar(left: float | None) -> str:
    if left is None:
        return ""
    state = "well" if left > 0.5 else "hurt"
    return (
        f'<svg class="bar {state}" viewBox="0 0 100 4" preserveAspectRatio="none" '
        f'aria-hidden="true"><rect class="all" width="100" height="4"/>'
        f'<rect class="left" width="{100 * left:.0f}" height="4"/></svg>'
    )


def read_file(name: str) -> str:
    """A style sheet or a script beside this file."""
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


__all__ = ["bar", "fight_view", "read_file"]
