"""The scripted scenes of ``scripts/fight_check.py``: each reaches what it is there for, and a
combat thawed from bytes after every act plays it the same."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from functools import partial

import pytest

from dnd5e_engine import CombatHandle, freeze_combat, release_combat, thaw_combat
from dnd5e_engine.testing import reset_registry
from scripts.fight_check import Recorder
from scripts.fight_scenes import MISSED, SCENES, Scripted, refused, takes_every_reaction


@pytest.fixture(autouse=True)
def _no_combat_left_over() -> Iterator[None]:
    yield
    reset_registry()


def _thawed_anew(handle: CombatHandle) -> CombatHandle:
    frozen = freeze_combat(handle)
    release_combat(handle)
    return thaw_combat(frozen, choose_reaction=takes_every_reaction)


@pytest.mark.parametrize("name", SCENES)
def test_a_scene_shows_its_subject_and_plays_the_same_thawed(name: str) -> None:
    straight = asyncio.run(SCENES[name](Recorder))
    assert straight[MISSED] == []
    thawed = asyncio.run(SCENES[name](partial(Recorder, between=_thawed_anew)))
    assert thawed == straight


def test_a_scene_says_what_it_no_longer_shows() -> None:
    scene = SCENES["the hidden caster"]
    assert isinstance(scene, Scripted)
    quiet = replace(scene, shows=(refused("shield_unavailable"),))
    played = asyncio.run(quiet(Recorder))
    assert played[MISSED] == ["1 x refused {'refused': 'shield_unavailable'}"]
