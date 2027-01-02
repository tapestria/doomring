"""What each resolution path's context holds, and what its cells keep out of it."""

from __future__ import annotations

import asyncio
import dataclasses
import random
from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, ActiveEffectDuration, GridScene, cell_id, start_combat
from dnd5e_engine.activities.conjuration import StatBlockMagnitudes
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.combat import context as combat_context
from dnd5e_engine.combat.act import PATH_DIFFERENCES, Difference, ResolutionPath
from dnd5e_engine.combat.context import Scene, SourceFacts, Swing, context_for
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.specs import EncounterMemberSpec, PartyMemberSpec
from dnd5e_engine.testing import Summon, registry
from dnd5e_engine.types.conditions import ActiveCondition

_ACTOR, _FOE = "char:0000000000a1", "mon:0000000000f0"
_MAGNITUDES = StatBlockMagnitudes(
    ability_scores={"str": 19, "dex": 10, "con": 10, "int": 3, "wis": 12, "cha": 7},
    proficiency_bonus=4,
)


def _fight() -> LiveCombat:
    """A fight in which the actor has something to say under every cell."""
    hero = PartyMemberSpec(
        entity_id=_ACTOR,
        name="Hero",
        initiative=20,
        hp_current=30,
        hp_max=30,
        zone_id=cell_id(0, 0),
        class_slug="rogue",
        character_level=5,
    )
    foe = EncounterMemberSpec(
        entity_id=_FOE,
        entity_type="Monster",
        name="Foe",
        initiative=10,
        hp_current=30,
        hp_max=30,
        zone_id=cell_id(1, 0),
        like_a_character=True,
        condition_immunities=["exhaustion"],
    )
    handle = asyncio.run(
        start_combat(
            session_id="context-for",
            party=[hero],
            encounter=[foe],
            grid_scene=GridScene(width=8, height=8),
            rng_seed=1,
        )
    ).handle
    live = registry[handle.handle_id]
    live.scene_sunlight = True
    foe_in_fight = next(c for c in live.initiative if c.entity_id == _FOE)
    foe_in_fight.conditions.append(
        ActiveCondition(condition="grappled", source_entity_id=_ACTOR, scope="combat")
    )
    live.choose_reaction = lambda _offer: False
    live.active_effects[_ACTOR] = [
        ActiveEffect(
            id="effect:mine",
            name="Mine",
            origin=f"{_ACTOR}:effect:mine",
            target_id=_ACTOR,
            duration=ActiveEffectDuration(),
        )
    ]
    # A summon stat block that reads a summoner's level, and a summon's own numbers.
    live.monster_slug_by_entity[_ACTOR] = "tiny-animated-object"
    live.summons[_ACTOR] = Summon(
        entity_id=_ACTOR,
        owner_id=_FOE,
        spell_id="animate-objects",
        stat_block_slug="tiny-animated-object",
        slot_level=5,
        anchor=(_FOE, "effect:anchor", f"{_FOE}:effect:anchor"),
        magnitudes=_MAGNITUDES,
        attacks_per_action=1,
    )
    return live


_SLEEP = SourceFacts(text_slug="sleep")
_BARE = Swing()


def _build(
    live: LiveCombat,
    path: ResolutionPath,
    *,
    source: SourceFacts = _SLEEP,
    swing: Swing = _BARE,
    scene: Scene | None = None,
) -> ActivityResolutionContext:
    by_id = {c.entity_id: c for c in live.initiative}
    return context_for(
        live,
        path,
        by_id[_ACTOR],
        scene or Scene([by_id[_FOE]]),
        rng=random.Random(0),
        event_emitter=lambda _event: None,
        source=source,
        swing=swing,
    )


def _default(name: str) -> Any:
    [found] = [f for f in dataclasses.fields(ActivityResolutionContext) if f.name == name]
    if found.default_factory is not dataclasses.MISSING:
        return found.default_factory()
    return found.default


#: The fields the fight above fills, that a path can leave out.
_FILLED = frozenset(
    {
        "active_effects",
        "attacker_in_sunlight",
        "attacker_unseen_by",
        "class_levels",
        "damage_reaction",
        "knock_out_ids",
        "scale_values",
        "settled_saves",
        "stat_block_magnitudes",
        "summon_roll_data",
        "target_cover",
        "target_dodging",
        "target_grappled_by_attacker",
        "target_unseen",
    }
)

_CLASS = {"class_levels", "scale_values"}
_SIGHT = {"attacker_unseen_by", "target_cover", "target_unseen"}
_SUN = {"attacker_in_sunlight"}
_PLAYER = _SUN | {"stat_block_magnitudes", "knock_out_ids"}
_REACTION = _SUN | _SIGHT | _CLASS | {"active_effects", "settled_saves"}

#: Of ``_FILLED``, what each path is to go without.
_WITHOUT: dict[ResolutionPath, set[str]] = {
    ResolutionPath.PLAYER_ACT: _PLAYER,
    ResolutionPath.ITEM_CAST: _PLAYER,
    ResolutionPath.BEAST_FORM_ACTION: _SUN | {"summon_roll_data", "knock_out_ids"},
    ResolutionPath.CONSTRUCT_ATTACK: _CLASS | {"target_grappled_by_attacker", "knock_out_ids"},
    ResolutionPath.MONSTER_ATTACK: _CLASS | {"active_effects", "target_grappled_by_attacker"},
    ResolutionPath.MONSTER_CAST: _CLASS | {"active_effects", "knock_out_ids"},
    ResolutionPath.WEAPON_OPPORTUNITY_ATTACK: _SUN,
    ResolutionPath.REACTION_CAST: _REACTION,
    ResolutionPath.READIED_CAST: _REACTION
    | {"target_dodging", "target_grappled_by_attacker", "knock_out_ids"},
    ResolutionPath.FOLD_AREA_HARM: _CLASS | {"settled_saves"},
    ResolutionPath.FOLD_THROW_BACK: set(),
    ResolutionPath.FOLD_REPEATED_HURT: _CLASS | {"stat_block_magnitudes"},
    ResolutionPath.PLAIN_DAMAGE: {"damage_reaction", "stat_block_magnitudes"},
    ResolutionPath.OUTSIDE: set(),
}


@pytest.mark.parametrize("path", ResolutionPath)
def test_a_path_holds_what_it_needs(path: ResolutionPath) -> None:
    context = _build(_fight(), path)
    left_out = {name for name in _FILLED if getattr(context, name) == _default(name)}
    assert left_out == _WITHOUT[path]


_CELLS = [
    (path, difference)
    for path, row in PATH_DIFFERENCES.items()
    for difference in sorted(row)
    if difference in combat_context._LEFT_OUT
]


@pytest.mark.parametrize(("path", "difference"), _CELLS)
def test_a_cell_of_the_table_is_real(
    path: ResolutionPath, difference: Difference, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _fight()
    kept_out = _build(live, path)
    row = PATH_DIFFERENCES[path] - {difference}
    monkeypatch.setattr(combat_context, "PATH_DIFFERENCES", {**PATH_DIFFERENCES, path: row})
    let_in = _build(live, path)
    names = combat_context._LEFT_OUT[difference]
    assert any(getattr(kept_out, name) != getattr(let_in, name) for name in names)


def test_every_left_out_name_is_a_field_of_the_context() -> None:
    fields = {f.name for f in dataclasses.fields(ActivityResolutionContext)}
    assert {name for names in combat_context._LEFT_OUT.values() for name in names} <= fields


def test_an_opportunity_attack_is_never_at_long_range() -> None:
    live = _fight()
    live.actor_zone[_FOE] = cell_id(7, 0)  # 35 ft: past a thrown dagger's 20
    dagger = get_lib_loader().get_weapon("dagger")
    path = ResolutionPath.WEAPON_OPPORTUNITY_ATTACK
    own_turn = _build(live, path, swing=Swing(weapon=dagger, base_weapon=dagger))
    reaction = _build(live, path, swing=Swing(weapon=dagger, base_weapon=dagger, opportunity=True))
    assert own_turn.target_beyond_normal_range == {_FOE: True}
    assert reaction.target_beyond_normal_range == {}


def test_a_force_measures_distance_from_its_own_cell() -> None:
    live = _fight()
    live.actor_zone[_FOE] = cell_id(7, 0)
    foe = next(c for c in live.initiative if c.entity_id == _FOE)
    context = _build(
        live,
        ResolutionPath.CONSTRUCT_ATTACK,
        scene=Scene([foe], cover_origin=cell_id(6, 0), distance_origin=cell_id(6, 0)),
    )
    assert context.target_distance_ft == {_FOE: 5}


def test_a_stat_blocks_own_action_rolls_with_its_numbers() -> None:
    context = _build(_fight(), ResolutionPath.PLAYER_ACT, source=SourceFacts(own_numbers=True))
    assert context.stat_block_magnitudes == _MAGNITUDES
