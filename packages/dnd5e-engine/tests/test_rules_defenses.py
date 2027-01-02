"""rules/defenses.py: Resistance, then Vulnerability, and Immunity above both."""

from __future__ import annotations

import itertools
from typing import Any, get_args

import pytest

from dnd5e_engine.activities.apply import _adjustments, _apply_modifiers
from dnd5e_engine.events import DamageType
from dnd5e_engine.rules.defenses import DamageDefenses, after_defenses

#: (amount, Resistance, Vulnerability, Immunity, what lands)
DEFENDED = [
    (11, False, False, False, 11),
    (11, True, False, False, 5),
    (11, False, True, False, 22),
    (11, True, True, False, 10),  # halved first: 5, then doubled
    (28 - 5, True, True, False, 22),  # the SRD's own example
    (11, False, False, True, 0),
    (11, True, True, True, 0),
    (1, True, False, False, 0),
    (-3, False, True, False, 0),
]


@pytest.mark.parametrize(("amount", "resisted", "vulnerable", "immune", "lands"), DEFENDED)
def test_the_order_of_defences(
    amount: int, resisted: bool, vulnerable: bool, immune: bool, lands: int
) -> None:
    def to_fire(has: bool) -> frozenset[Any]:
        return frozenset({"fire"} if has else ())

    defenses = DamageDefenses(to_fire(resisted), to_fire(vulnerable), to_fire(immune))
    assert after_defenses(amount, "fire", defenses).amount == lands
    assert after_defenses(amount, "cold", defenses).amount == max(0, amount)


def test_defences_are_those_of_the_damage_resolver() -> None:
    lists: list[frozenset[Any]] = [frozenset(), frozenset({"fire"}), frozenset({"all"})]
    kinds: tuple[DamageType, ...] = get_args(DamageType)
    for resisted, vulnerable, immune in itertools.product(lists, repeat=3):
        defenses = DamageDefenses(resisted, vulnerable, immune)
        for kind, amount in itertools.product(kinds, (0, 1, 7, 10)):
            ours = after_defenses(amount, kind, defenses)
            assert ours.amount == _apply_modifiers(amount, kind, resisted, immune, vulnerable)
            assert list(ours.adjustments) == _adjustments(kind, resisted, immune, vulnerable)
