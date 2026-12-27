"""What the text of a stat block's attack makes depend on something: other damage, and
Advantage on the roll. A walk over every such attack of the data."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Any

import pytest

from dnd5e_engine import ActiveEffect
from dnd5e_engine.activities.monster_actions import other_damage
from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, monster_turn, pc, start

LOADER = get_lib_loader()
HERO, FOE = "char:hero", "mon:foe"
FAVORED = "with Advantage if the target "


def _held_by_it(name: str) -> ActiveEffect:
    return ActiveEffect(
        id=name, name=name, target_id=HERO, origin=f"cast:{name}:{FOE}", statuses=[name]
    )


def _hits(
    slug: str,
    *,
    hp: int = 900,
    at: int = 1,
    own_hp: int = 900,
    holds: str = "",
    every: bool = False,
    immune: Sequence[str] = (),
) -> Iterator[tuple[AttackRolled, list[DamageApplied]]]:
    """The first attack of ``slug``'s first turn, in the fights where it hits, or
    ``every`` one: the first may have changed something for the next."""
    for seed in range(24):
        hero = pc(initiative=30, hp_current=hp, hp_max=900, ac=5, damage_immunities=list(immune))
        beast = foe(
            monster_template_slug=slug, zone_id=cell_id(at, 0), hp_current=own_hp, hp_max=900
        )
        held = [_held_by_it(holds)] if holds else []
        handle, live = start([hero], seed=seed, encounter=[beast], active_effects=held)
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        attacks: list[tuple[AttackRolled, list[DamageApplied]]] = []
        for event in live.event_log:
            if isinstance(event, AttackRolled) and event.attacker_id == FOE:
                attacks.append((event, []))
            elif isinstance(event, DamageApplied) and attacks:
                attacks[-1][1].append(event)
        for hit, dealt in attacks if every else attacks[:1]:
            if hit.is_hit and dealt:
                yield hit, dealt


def _dice(activity: Any, *, crit: bool) -> Counter[int]:
    dice: Counter[int] = Counter()
    for part in activity.damage.parts:
        if part.number and part.denomination:
            dice[part.denomination] += part.number * (2 if crit else 1)
    return dice


def _rolled(dealt: list[DamageApplied]) -> Counter[int]:
    dice: Counter[int] = Counter()
    for event in dealt:
        for group in event.roll.dice if event.roll else ():
            dice[group.die_size] += len(group.faces)
    return dice


OTHERS = [
    (slug, action.slug, found[0])
    for slug in LOADER.list_slugs("monsters")
    for action in LOADER.get_monster(slug).actions
    if (found := other_damage(action)) is not None
]


@pytest.mark.parametrize(("slug", "action", "when"), OTHERS)
def test_a_hit_deals_the_other_damage_when_its_text_says(slug: str, action: str, when: str) -> None:
    [entry] = [a for a in LOADER.get_monster(slug).actions if a.slug == action]
    found = other_damage(entry)
    assert found is not None
    usual, other = entry.activities[0], found[1]
    so: dict[str, dict[str, Any]] = {
        "advantage": {"holds": "restrained"},
        "bloodied": {"own_hp": 400},
        "charge": {"at": 5},
        "grappled": {"holds": "grappled"},
        "target_bloodied": {"hp": 400},
    }
    seen = set()
    for setup in ({}, so[when]):
        for hit, dealt in _hits(slug, every=when == "advantage", **setup):
            holds = hit.advantage == "advantage" if when == "advantage" else bool(setup)
            either = [_dice(activity, crit=hit.is_crit) for activity in (usual, other)]
            if _rolled(dealt) not in either:
                continue  # another of its attacks
            assert _rolled(dealt) == either[holds], (slug, action, setup)
            seen.add(holds)
    assert seen == {True, False}


def test_the_data_has_all_of_them() -> None:
    assert Counter(when for _, _, when in OTHERS) == {
        "advantage": 5,
        "bloodied": 7,
        "charge": 2,
        "grappled": 1,
        "target_bloodied": 1,
    }


def _modes(slug: str, action: Any, **setup: Any) -> set[str]:
    """How the hits of ``action`` were rolled."""
    own = [_dice(a, crit=False) for a in action.activities if a.kind == "attack"]
    hits = _hits(slug, immune=["acid"], **setup)
    return {h.advantage for h, dealt in hits if not h.is_crit and _rolled(dealt) in own}


def test_an_attack_has_the_advantage_that_its_text_gives() -> None:
    walked = 0
    for slug in LOADER.list_slugs("monsters"):
        for action in LOADER.get_monster(slug).actions:
            said = [a.activation.condition.replace("\u2019", "'") for a in action.activities]
            if not (text := next((c for c in said if c.startswith(FAVORED)), "")):
                continue
            # An Ankheg would spray its acid instead of biting.
            setup: dict[str, Any] = {"holds": "grappled"} if "Grappled" in text else {"hp": 899}
            assert _modes(slug, action, **setup) <= {"advantage"}, (slug, action.slug)
            assert _modes(slug, action) <= {"normal"}, (slug, action.slug)
            walked += bool(_modes(slug, action, **setup) and _modes(slug, action))
    assert walked >= 6


def test_a_monster_leaves_out_what_does_nothing_to_its_target() -> None:
    """The Chimera's Fire Breath deals the most, but not to who is immune to Fire damage."""

    def kinds(immune: list[str]) -> set[str]:
        hero = pc(initiative=30, hp_current=900, hp_max=900, ac=5, damage_immunities=immune)
        beast = foe(monster_template_slug="chimera", hp_current=900, hp_max=900)
        handle, live = start([hero], seed=3, encounter=[beast])
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        return {e.damage_type for e in events(live, DamageApplied) if e.target_id == HERO}

    assert "fire" in kinds([])
    assert "fire" not in kinds(["fire"])
    assert kinds(["fire"]) != set()
