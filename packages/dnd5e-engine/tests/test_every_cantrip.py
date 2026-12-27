"""Every cantrip of the data that deals damage deals as much at each level as its text says."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import AttackRolled, CastFailed, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, pc, start

# Its d8 that rolls an 8 brings another d8, which the engine can't roll yet.
REFUSED = "sorcerous-burst"
CANTRIPS = [
    spell.slug
    for spell in map(get_lib_loader().get_spell, get_lib_loader().list_slugs("spells"))
    if spell is not None
    and spell.level == 0
    and spell.slug != REFUSED
    and any(a.kind in ("attack", "save") and a.damage.parts for a in spell.activities)
]


def _dice_of_one_cast(cantrip: str, level: int) -> int:
    """How many dice of damage a cast rolls on a foe that every attack hits and every save
    of which fails, a Critical Hit counted once."""
    spell = get_lib_loader().get_spell(cantrip)
    assert spell is not None
    away = 1 if spell.range.units == "touch" else 3
    for seed in range(1, 40):
        caster: dict[str, Any] = {
            "class_slug": "sorcerer",
            "character_level": level,
            "charisma": 18,
            "spells_known": [cantrip],
        }
        handle, live = start([pc(**caster)], seed=seed, encounter=[foe(zone_id=cell_id(away, 0))])
        act(handle, "char:hero", intent_type="cast_spell", spell_id=cantrip, target_id="mon:foe")
        attacks = events(live, AttackRolled)
        if all(a.is_hit and not a.is_crit for a in attacks) and not any(
            s.succeeded for s in events(live, SaveRolled)
        ):
            return sum(
                len(group.faces)
                for hit in events(live, DamageApplied)
                if hit.roll is not None
                for group in hit.roll.dice
            )
    raise AssertionError(f"{cantrip} never landed plainly")


@pytest.mark.parametrize("cantrip", CANTRIPS)
def test_a_cantrip_grows_once_at_levels_5_11_and_17(cantrip: str) -> None:
    """SRD 5.2: "The damage increases by 1d10 when you reach levels 5 (2d10), 11 (3d10), and
    17 (4d10)"; Eldritch Blast: "two beams at level 5, three beams at level 11, and four
    beams at level 17", of 1d10 each."""
    assert [_dice_of_one_cast(cantrip, level) for level in (1, 5, 11, 17)] == [1, 2, 3, 4]


def test_the_one_it_cannot_roll_is_refused() -> None:
    handle, live = start([pc(class_slug="sorcerer", spells_known=[REFUSED])], seed=1)
    act(handle, "char:hero", intent_type="cast_spell", spell_id=REFUSED, target_id="mon:foe")
    assert [e.reason for e in events(live, CastFailed)] == ["unsupported_activity"]
    assert live.initiative[live.current_turn_index].action_available
