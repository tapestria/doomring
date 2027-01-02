"""Which ``ResolutionPath`` each way into a resolution goes by, and the scene it gives."""

from __future__ import annotations

import random
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from dnd5e_engine import Adjudication, CombatHandle, adjudicate
from dnd5e_engine.combat.act import ResolutionPath
from dnd5e_engine.combat.context import Scene, context_for
from dnd5e_engine.events import SaveRolled
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import LiveCombat, rng_factory
from tests.c21_support import act, cleric, druid, events, foe, monster_turn, pc, start

FOE = "mon:foe"


@dataclass(frozen=True)
class Built:
    path: ResolutionPath
    scene: Scene


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[Built]:
    """Every context that an act resolves in: not those that only weigh an act or ask
    whether it can be evaluated, which draw no dice of the fight."""
    found: list[Built] = []

    def note(live: LiveCombat, path: ResolutionPath, actor: Any, scene: Scene, **rest: Any) -> Any:
        if rest["rng"] is live.rng:
            found.append(Built(path, scene))
        return context_for(live, path, actor, scene, **rest)

    for name, module in list(sys.modules.items()):
        if name.startswith("dnd5e_engine.") and vars(module).get("context_for") is context_for:
            monkeypatch.setattr(module, "context_for", note)
    return found


def _low(_seed: int) -> random.Random:
    """Every d20 shows a 10, which hits AC 1 and fails most saves; every other die a 1."""

    class Rolls(random.Random):
        def randint(self, a: int, b: int) -> int:
            return 10 if (a, b) == (1, 20) else a

    return Rolls()


def _caster(*spells: str, level: int = 9, **fields: Any) -> Any:
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": level,
        "intelligence": 20,
        "spells_known": list(spells),
        "spell_slots": dict.fromkeys(range(1, 6), 2),
        "hp_current": 300,
        "hp_max": 300,
    }
    return pc(**(base | fields))


def _player_act() -> Callable[[], None]:
    handle, _ = start([pc()], seed=1)
    return lambda: act(
        handle, "char:hero", intent_type="attack", weapon_id="longsword", target_id=FOE
    )


def _item() -> Callable[[], None]:
    handle, _ = start([pc(hp_current=5)], seed=1)
    return lambda: act(
        handle,
        "char:hero",
        intent_type="use_item",
        item_id="potion-of-healing",
        target_id="char:hero",
    )


def _form_action() -> Callable[[], None]:
    handle, live = start([druid()], seed=1)
    act(handle, "char:druid", intent_type="use_feature", feature_id="wild-shape", form_id="wolf")
    _own_turn(handle, live, "char:druid")
    return lambda: act(
        handle, "char:druid", intent_type="attack", stat_block_action_id="bite", target_id=FOE
    )


def _own_turn(handle: CombatHandle, live: LiveCombat, hero: str) -> None:
    if live.current_actor_id == hero:
        act(handle, hero, intent_type="pass")
    monster_turn(handle)
    assert live.current_actor_id == hero


def _monster_attack() -> Callable[[], None]:
    handle, _ = start([pc(initiative=1)], seed=1, encounter=[foe(initiative=20)])
    return lambda: monster_turn(handle)


def _monster_cast() -> Callable[[], None]:
    priest = foe(initiative=20, monster_template_slug="priest")
    handle, _ = start([pc(initiative=1, hp_current=300, hp_max=300)], seed=1, encounter=[priest])
    return lambda: monster_turn(handle)


def _weapon_opportunity_attack() -> Callable[[], None]:
    handle, _ = start([pc(initiative=1)], seed=1, encounter=[foe(initiative=20)])
    return lambda: act(handle, FOE, intent_type="move", target_zone_id=cell_id(3, 0))


def _counterspell() -> Callable[[], None]:
    hero = _caster("counterspell")
    priest = foe(monster_template_slug="priest", hp_current=300, hp_max=300)
    handle, _ = start([hero], seed=1, encounter=[priest])
    act(
        handle,
        "char:hero",
        intent_type="ready",
        spell_id="counterspell",
        slot_level=3,
        reaction_trigger="cast_spell",
    )
    return lambda: monster_turn(handle)


def _readied_shield() -> Callable[[], None]:
    handle, _ = start([_caster("shield")], seed=1)
    act(
        handle,
        "char:hero",
        intent_type="ready",
        spell_id="shield",
        slot_level=1,
        reaction_trigger="hit_by_attack",
    )
    return lambda: monster_turn(handle)


def _lasting_area() -> Callable[[], None]:
    handle, _ = start([_caster("moonbeam", class_slug="druid", wisdom=20)], seed=1)
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id="moonbeam",
        slot_level=2,
        target_zone_id=cell_id(1, 0),
    )
    return lambda: monster_turn(handle)


def _thrown_back() -> Callable[[], None]:
    monk = pc(class_slug="monk", character_level=3, dexterity=16, wisdom=14)
    wolf = foe(monster_template_slug="wolf")
    handle, _ = start([monk], seed=1, encounter=[wolf], choose_reaction=lambda _offer: True)
    act(handle, "char:hero", intent_type="pass")
    return lambda: monster_turn(handle)


def _hurt_again() -> Callable[[], None]:
    handle, _ = start([_caster("phantasmal-killer")], seed=1)
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id="phantasmal-killer",
        slot_level=4,
        target_id=FOE,
    )
    return lambda: monster_turn(handle)


def _plain_damage() -> Callable[[], None]:
    handle, _ = start([pc()], seed=1)
    fire = Adjudication(
        kind="damage", target_id=FOE, amount=3, damage_type="fire", reason="a falling lamp"
    )
    return lambda: adjudicate(handle, fire)


_MONSTER = ResolutionPath.MONSTER_ATTACK


@pytest.mark.parametrize(
    ("ready", "paths"),
    [
        (_player_act, {ResolutionPath.PLAYER_ACT}),
        (_item, {ResolutionPath.ITEM_CAST}),
        (_form_action, {ResolutionPath.BEAST_FORM_ACTION}),
        (_monster_attack, {_MONSTER}),
        (_monster_cast, {ResolutionPath.MONSTER_CAST}),
        (_weapon_opportunity_attack, {ResolutionPath.WEAPON_OPPORTUNITY_ATTACK}),
        (_counterspell, {ResolutionPath.REACTION_CAST}),
        (_readied_shield, {_MONSTER, ResolutionPath.READIED_CAST}),
        (_lasting_area, {_MONSTER, ResolutionPath.FOLD_AREA_HARM}),
        (_thrown_back, {_MONSTER, ResolutionPath.FOLD_THROW_BACK}),
        (_hurt_again, {_MONSTER, ResolutionPath.FOLD_REPEATED_HURT}),
        (_plain_damage, {ResolutionPath.PLAIN_DAMAGE}),
    ],
)
def test_the_path_of_a_resolution(
    ready: Callable[[], Callable[[], None]], paths: set[ResolutionPath], built: list[Built]
) -> None:
    with rng_factory(_low):
        resolve = ready()
    built.clear()
    resolve()
    assert {one.path for one in built} == paths


def test_a_construct_strikes_from_where_it_is(built: list[Built]) -> None:
    handle, live = start([cleric(ac=30)], seed=1)
    spell = {"spell_id": "spiritual-weapon"}
    act(handle, "char:cleric", intent_type="cast_spell", target_zone_id=cell_id(5, 0), **spell)
    _own_turn(handle, live, "char:cleric")
    built.clear()
    act(
        handle,
        "char:cleric",
        intent_type="attack",
        target_id=FOE,
        target_zone_id=cell_id(2, 0),
        **spell,
    )
    [one] = built
    assert one.path is ResolutionPath.CONSTRUCT_ATTACK
    assert (one.scene.cover_origin, one.scene.distance_origin) == (cell_id(2, 0), cell_id(2, 0))


def test_a_lasting_area_gives_cover_from_where_it_is(built: list[Built]) -> None:
    resolve = _lasting_area()
    built.clear()
    resolve()
    origins = {b.scene.cover_origin for b in built if b.path is ResolutionPath.FOLD_AREA_HARM}
    assert origins == {cell_id(1, 0)}


def test_a_readied_shatter_gives_a_construct_no_disadvantage() -> None:
    """``NO_SAVE_CLAUSE``. SRD 5.2 Shatter: "A Construct has Disadvantage on the save"; a
    readied spell falls on its own caster."""
    hero = _caster("shatter", creature_type="construct")
    handle, live = start([hero], seed=1)
    act(
        handle,
        "char:hero",
        intent_type="ready",
        spell_id="shatter",
        slot_level=2,
        reaction_trigger="hit_by_attack",
    )
    monster_turn(handle)
    [save] = [e for e in events(live, SaveRolled) if e.target_id == "char:hero"]
    assert (save.advantage, len(save.dice)) == ("normal", 1)
