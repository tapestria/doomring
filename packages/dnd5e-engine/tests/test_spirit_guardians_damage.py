"""SRD 5.2 Spirit Guardians: "3d8 Radiant damage (if you are good or neutral) or 3d8 Necrotic
damage (if you are evil)"."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine.events import DamageApplied
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, monster_turn, pc, start


class _PriestOf(BundledAssetLoader):
    def __init__(self, alignment: str) -> None:
        super().__init__()
        self._alignment = alignment

    def get_monster(self, slug: str) -> Monster | None:
        found = super().get_monster(slug)
        return found and found.model_copy(update={"alignment": self._alignment})


@pytest.fixture(autouse=True)
def _loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


@pytest.mark.parametrize(
    ("alignment", "kind"),
    [("Neutral", "radiant"), ("Lawful Good", "radiant"), ("Neutral Evil", "necrotic")],
)
def test_a_stat_block_s_alignment_decides(alignment: str, kind: str) -> None:
    set_lib_loader_for_tests(_PriestOf(alignment))
    priest = foe(entity_id="mon:priest", initiative=20, monster_template_slug="priest")
    handle, live = start(
        [pc(initiative=1, zone_id=cell_id(1, 0), hp_current=200, hp_max=200)],
        seed=1,
        encounter=[priest.model_copy(update={"zone_id": cell_id(0, 0)})],
    )
    monster_turn(handle)
    assert {hit.damage_type for hit in events(live, DamageApplied)} == {kind}


@pytest.mark.parametrize(("said", "kind"), [(None, "radiant"), ("necrotic", "necrotic")])
def test_a_character_s_player_decides(said: str | None, kind: str) -> None:
    cleric = pc(
        class_slug="cleric",
        initiative=20,
        zone_id=cell_id(1, 0),
        spells_known=["spirit-guardians"],
        spell_slots={3: 1},
    )
    handle, live = start([cleric], seed=1, encounter=[foe(hp_current=99, hp_max=99)])
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id="spirit-guardians",
        slot_level=3,
        target_id="mon:foe",
        damage_type=said,
    )
    assert {hit.damage_type for hit in events(live, DamageApplied)} == {kind}
