"""C02-S03 — ``PartyMemberSpec.reach_ft`` threads an equipped reach weapon's
reach onto the live ``Combatant``.

``Combatant.melee_reach_ft: int = 5`` already exists, but ``PartyMemberSpec``
had no ``reach_ft`` field to source it from, and ``start_combat``
never threaded any such value in — a glaive-wielding PC's ``Combatant`` always
read the hardcoded default. Focused unit test on the spec-default +
threading seam; the full start_combat -> get_live path is covered end to
end by ``tests/e2e/test_c02_small_mechanics.py::test_c02_s03_...``.
"""

from __future__ import annotations

from dnd5e_engine import get_live
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import PartyMemberSpec
from dnd5e_engine.types.combat import Combatant
from tests.c21_support import start


def _pc(**overrides) -> PartyMemberSpec:
    base = dict(
        entity_id="char:hero",
        name="Hero",
        initiative=10,
        hp_current=20,
        hp_max=20,
        zone_id=cell_id(0, 0),
    )
    base.update(overrides)
    return PartyMemberSpec(**base)


def _seated(member: PartyMemberSpec) -> Combatant:
    handle, _ = start([member], seed=1)
    return next(c for c in get_live(handle).initiative if c.entity_id == member.entity_id)


def test_reach_ft_defaults_to_five_mirroring_melee_reach_ft_default():
    assert _pc().reach_ft == 5


def test_reach_ft_threads_into_combatant_melee_reach_ft():
    assert _seated(_pc(reach_ft=10)).melee_reach_ft == 10


def test_reach_ft_default_still_yields_five_on_combatant():
    assert _seated(_pc()).melee_reach_ft == 5
