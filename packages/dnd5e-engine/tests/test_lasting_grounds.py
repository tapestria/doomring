"""The areas that stay on the ground while their spell lasts: SRD 5.2 Web, Entangle, Grease,
Sleet Storm, Moonbeam, Insect Plague, Black Tentacles, Cloudkill, Spike Growth, Ice Storm."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import (
    CombatHandle,
    PlayerIntent,
    drain_pending_events,
    freeze_combat,
    get_live,
    preview_area,
    thaw_combat,
)
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    AttackRolled,
    ConcentrationDropped,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    EffectApplied,
    MoveFailed,
    SaveRolled,
    SpellCast,
    TurnStarted,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat, push_combatant
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.spellcasting import lasting_ground
from dnd5e_engine.testing import rng_factory
from dnd5e_engine.views import GroundView
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start
from tests.test_spells_repeat_their_save import Dice

WIZ, BROM, FOE = "char:wiz", "char:brom", "mon:foe"
SRD = BundledAssetLoader()


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(SRD)
    yield
    set_lib_loader_for_tests(None)


def _wizard(spell: str, **fields: Any) -> PartyMemberSpec:
    """A Wizard 17 with a spell save DC of 18 at 2,5, who acts first."""
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 17,
        "intelligence": 18,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": [spell, "fog-cloud", "misty-step"],
        "spell_slots": {1: 2, 2: 2} | {level: 3},
        "zone_id": cell_id(2, 5),
    }
    return pc(WIZ, **(base | fields))


def _cast(
    spell: str,
    walker: tuple[int, int] = (20, 5),
    foe_at: tuple[int, int] = (38, 10),
    *,
    face: int = 1,
    at: tuple[int, int] = (12, 5),
    foe_fields: dict[str, Any] | None = None,
    encounter: list[EncounterMemberSpec] | None = None,
    **fields: Any,
) -> tuple[CombatHandle, _LiveCombat, Dice]:
    """The wizard's spell lands on ``at``, and it is Brom's turn: he acts second, with a Speed
    of 30 feet. The foe acts last and stays where it is. Each die shows ``face``."""
    dice = Dice()
    dice.face = face
    brom = {"zone_id": cell_id(*walker), "initiative": 15, "hp_current": 900, "hp_max": 900}
    one = {"zone_id": cell_id(*foe_at), "base_speed": 0, "hp_current": 900, "hp_max": 900}
    with rng_factory(lambda _: dice):
        handle, live = start(
            [_wizard(spell), pc(BROM, **(brom | fields))],
            seed=1,
            encounter=encounter or [foe(**(one | (foe_fields or {})))],
            grid_scene=GridScene(width=40, height=11),
        )
    _again(handle, spell, at)
    assert [e.spell_id for e in events(live, SpellCast)] == [spell]
    _pass(handle, WIZ)
    return handle, live, dice


def _again(handle: CombatHandle, spell: str, at: tuple[int, int]) -> None:
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id=spell,
        slot_level=level,
        target_zone_id=cell_id(*at),
    )


def _go(handle: CombatHandle, who: str, col: int, row: int = 5) -> None:
    act(handle, who, intent_type="move", target_zone_id=cell_id(col, row))


def _pass(handle: CombatHandle, who: str) -> None:
    if get_live(handle).initiative[get_live(handle).current_turn_index].entity_id == who:
        act(handle, who, intent_type="pass")


def _round(handle: CombatHandle, *others: str) -> None:
    """The foe's turn and the wizard's, back to Brom."""
    monster_turn(handle)
    _pass(handle, WIZ)


def _savers(live: _LiveCombat, since: int = 0) -> list[str]:
    return [e.target_id for e in live.event_log[since:] if isinstance(e, SaveRolled)]


def _ground(handle: CombatHandle) -> GroundView:
    [ground] = get_live(handle).grounds
    return ground


def _conditions(live: _LiveCombat, who: str) -> set[str]:
    return set(live.active_conditions.get(who, ()))


# ── Web ──────────────────────────────────────────────────────────────────────


def test_web_waits_for_a_turn_to_start_in_it() -> None:
    """ "The first time a creature enters the webs on a turn or starts its turn there, it must
    succeed on a Dexterity saving throw or have the Restrained condition"."""
    handle, live, _ = _cast("web", walker=(12, 5), foe_at=(11, 4), face=1)
    [area] = events(live, AreaTargeted)
    assert (area.shape, area.size_ft, area.origin) == ("cube", 20, cell_id(12, 5))
    assert area.affected_ids == [BROM, FOE]
    # Nobody saves at the cast; Brom does as his turn starts.
    assert _savers(live) == [BROM]
    save = events(live, SaveRolled)[0]
    assert (save.ability, save.dc, save.source_id) == ("dex", 18, "web")
    begun = next(e for e in events(live, TurnStarted) if e.actor_id == BROM)
    assert live.event_log.index(begun) < live.event_log.index(save)
    assert "restrained" in _conditions(live, BROM)
    assert combatant(live, BROM).movement_remaining == 0
    assert "restrained" not in _conditions(live, FOE)
    _pass(handle, BROM)
    monster_turn(handle)
    assert _savers(live) == [BROM, FOE]
    assert events(live, DamageApplied) == []
    ground = _ground(handle)
    assert (ground.owner_id, ground.spell_id, ground.difficult) == (WIZ, "web", True)
    assert len(ground.cells) == 16
    assert ground.inside_ids == {BROM, FOE}


def test_the_casters_place_gives_nobody_in_the_webs_cover() -> None:
    """SRD 5.2 Cover: "if a target is behind an area of effect's point of origin, measure
    cover from that point". The foe stands between the wizard and Brom, outside the webs."""
    _, live, _ = _cast("web", walker=(12, 5), foe_at=(8, 5), face=10)
    [save] = events(live, SaveRolled)
    assert (save.target_id, save.modifier, save.target_cover) == (BROM, 0, "none")


def test_an_attack_that_breaks_the_webs_frees_the_attacker_for_its_next() -> None:
    """SRD 5.2 Restrained: "your attack rolls have Disadvantage"; the Concentration on the
    webs ends with the first of the owlbear's two attacks."""
    owlbear = foe(monster_template_slug="owlbear", zone_id=cell_id(3, 5), ac=10)
    dice = Dice()
    dice.face = 14
    with rng_factory(lambda _: dice):
        handle, live = start(
            [_wizard("web", constitution=1)],
            seed=1,
            encounter=[owlbear],
            grid_scene=GridScene(width=40, height=11),
        )
    _again(handle, "web", (5, 5))
    _pass(handle, WIZ)
    assert "restrained" in _conditions(live, FOE)
    monster_turn(handle)
    first, second = [e for e in events(live, AttackRolled) if e.attacker_id == FOE]
    assert first.is_hit
    assert events(live, ConcentrationDropped)
    assert (first.advantage, first.causes) == ("disadvantage", ["attacker Restrained"])
    assert (second.advantage, second.causes) == ("normal", [])


def test_web_catches_who_walks_in_once_a_turn() -> None:
    handle, live, dice = _cast("web", walker=(15, 5), face=20)
    _go(handle, BROM, 13)
    assert _savers(live) == [BROM]
    # 5 feet to the edge, and 10 for a cell of webs: "The webs are Difficult Terrain".
    assert combatant(live, BROM).movement_remaining == 15
    _go(handle, BROM, 14)
    _go(handle, BROM, 13)
    assert _savers(live) == [BROM]
    dice.face = 1
    _pass(handle, BROM)
    _round(handle)
    assert _savers(live) == [BROM, BROM]
    assert "restrained" in _conditions(live, BROM)


def test_a_walk_ends_where_the_webs_hold() -> None:
    handle, live, _ = _cast("web", walker=(15, 5), face=1)
    _go(handle, BROM, 11)
    assert "restrained" in _conditions(live, BROM)
    moved = events(live, ActorMoved)[-1]
    assert live.actor_zone[BROM] == moved.to_zone != cell_id(11, 5)
    assert moved.to_zone in _ground(handle).cells
    assert moved.from_zone not in _ground(handle).cells


def test_who_gets_free_of_the_webs_is_caught_again_where_it_stays() -> None:
    handle, live, dice = _cast("web", walker=(13, 5), face=1)
    dice.face = 20
    act(handle, BROM, intent_type="escape_grapple")
    assert "restrained" not in _conditions(live, BROM)
    # The wizard's concentration was on the webs all along: no second beginning of it.
    begun = [e for e in events(live, EffectApplied) if e.effect.flags.get("concentration_anchor")]
    assert len(begun) == 1
    assert combatant(live, WIZ).concentration_effect_id == "effect:web"
    dice.face = 1
    _pass(handle, BROM)
    _round(handle)
    assert "restrained" in _conditions(live, BROM)


def test_a_push_out_of_the_webs_frees_and_one_into_them_catches() -> None:
    """ "Restrained while in the webs or until it breaks free"."""
    _, live, _ = _cast("web", walker=(13, 5), foe_at=(9, 5), face=1)
    assert "restrained" in _conditions(live, BROM)
    push_combatant(live, BROM, cell_id(12, 5), 10)
    assert live.actor_zone[BROM] == cell_id(15, 5)
    assert "restrained" not in _conditions(live, BROM)
    push_combatant(live, FOE, cell_id(8, 5), 5)
    assert "restrained" in _conditions(live, FOE)


@pytest.mark.parametrize("how", ["dropped", "another"])
def test_the_webs_go_with_the_concentration(how: str) -> None:
    handle, live, _ = _cast("web", walker=(13, 5), face=1)
    _pass(handle, BROM)
    monster_turn(handle)
    if how == "dropped":
        act(handle, WIZ, intent_type="drop_concentration")
    else:
        _again(handle, "fog-cloud", (24, 5))
    assert get_live(handle).grounds == ()
    assert "restrained" not in _conditions(live, BROM)
    _pass(handle, WIZ)
    assert _savers(live) == [BROM]
    _go(handle, BROM, 8)
    assert events(live, MoveFailed) == []


def test_a_second_web_takes_the_place_of_the_first() -> None:
    handle, live, _ = _cast("web", walker=(13, 5), face=1)
    _pass(handle, BROM)
    monster_turn(handle)
    _again(handle, "web", (7, 5))
    assert _ground(handle).origin == cell_id(7, 5)
    assert "restrained" not in _conditions(live, BROM)
    assert combatant(live, WIZ).concentration_effect_id == "effect:web"


def test_the_preview_of_a_web_names_who_stands_there() -> None:
    handle, _, _ = _cast("web", walker=(13, 5))
    _pass(handle, BROM)
    monster_turn(handle)
    intent = PlayerIntent(
        intent_type="cast_spell", spell_id="web", slot_level=2, target_zone_id=cell_id(12, 5)
    )
    preview = preview_area(handle, actor_id=WIZ, intent=intent)
    assert preview is not None
    assert preview.affected_ids == (BROM,)


# ── Difficult Terrain ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("spell", "difficult"),
    [
        ("black-tentacles", True),
        ("cloudkill", False),
        ("entangle", True),
        ("grease", True),
        ("ice-storm", True),
        ("insect-plague", True),
        ("moonbeam", False),
        ("sleet-storm", True),
        ("spike-growth", True),
        ("web", True),
    ],
)
def test_the_ground_costs_what_the_text_says(spell: str, difficult: bool) -> None:
    text = SRD.get_spell(spell).description.replace(" ", "").lower()  # type: ignore[union-attr]
    assert ("difficultterrain" in text) is difficult
    handle, live, _ = _cast(spell, walker=(12, 5), face=20)
    ground = _ground(handle)
    assert ground.difficult is difficult
    _go(handle, BROM, 11)
    assert combatant(live, BROM).movement_remaining == (20 if difficult else 25)


def test_a_monster_pays_for_the_ground_too() -> None:
    """A bear comes less far through the locusts than through a fog, which costs nothing."""
    far = {"base_speed": 30, "monster_template_slug": "brown-bear"}
    walked = {}
    for spell in ("insect-plague", "fog-cloud"):
        handle, live, _ = _cast(
            spell, walker=(38, 0), foe_at=(12, 5), face=20, foe_fields=far, at=(12, 5)
        )
        before = len(live.event_log)
        _pass(handle, BROM)
        monster_turn(handle)
        moves = [e for e in live.event_log[before:] if isinstance(e, ActorMoved)]
        cells = sum(
            abs(int(e.from_zone.split(",")[0]) - int(e.to_zone.split(",")[0])) for e in moves
        )
        walked[spell] = cells
    assert walked["insect-plague"] < walked["fog-cloud"]


def test_entangle_saves_at_the_cast_alone() -> None:
    """ "Each creature (other than you) in the area when you cast the spell must succeed on a
    Strength saving throw"."""
    handle, live, _ = _cast("entangle", walker=(12, 5), face=20)
    assert _savers(live) == [BROM]
    _go(handle, BROM, 15)
    _go(handle, BROM, 14)
    _pass(handle, BROM)
    _round(handle)
    _go(handle, BROM, 13)
    _pass(handle, BROM)
    assert _savers(live) == [BROM]


def test_the_ice_of_a_storm_melts_at_the_end_of_the_casters_next_turn() -> None:
    """ "Difficult Terrain until the end of your next turn"."""
    handle, live, _ = _cast("ice-storm", walker=(12, 5), face=20)
    _pass(handle, BROM)
    monster_turn(handle)
    assert _ground(handle).spell_id == "ice-storm"
    _pass(handle, WIZ)
    assert get_live(handle).grounds == ()
    assert combatant(live, WIZ).concentration_effect_id is None


# ── The saves of the others ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("spell", "ability"),
    [
        ("black-tentacles", "str"),
        ("cloudkill", "con"),
        ("insect-plague", "con"),
        ("moonbeam", "con"),
    ],
)
def test_one_save_a_turn_whoever_comes_or_stays(spell: str, ability: str) -> None:
    """ "...makes the save when the spell's area moves into its space and when it enters the
    Sphere or ends its turn there. A creature makes this save only once per turn"."""
    handle, live, _ = _cast(spell, walker=(12, 5), foe_at=(34, 5), face=20)
    ground = _ground(handle)
    out = max(int(c.split(",")[0]) for c in ground.cells if c.endswith(",5")) + 1
    assert _savers(live) == [BROM]
    [save] = events(live, SaveRolled)
    assert (save.ability, save.dc) == (ability, 18)
    since = len(live.event_log)
    _pass(handle, BROM)
    assert _savers(live, since) == [BROM]
    push_combatant(live, BROM, cell_id(11, 5), 5 * (out - 12))
    assert live.actor_zone[BROM] == cell_id(out, 5)
    _round(handle)
    since = len(live.event_log)
    _go(handle, BROM, out - 1)
    _go(handle, BROM, out)
    _go(handle, BROM, out - 1)
    _pass(handle, BROM)
    assert _savers(live, since) == [BROM]
    assert {e.damage_type for e in events(live, DamageApplied)} == {
        {"cloudkill": "poison", "moonbeam": "radiant", "insect-plague": "piercing"}.get(
            spell, "bludgeoning"
        )
    }


def test_the_tentacles_go_on_hurting_whom_they_hold() -> None:
    """ "or take 3d6 Bludgeoning damage and have the Restrained condition until the spell
    ends"."""
    handle, live, _ = _cast("black-tentacles", walker=(12, 5), face=1)
    _pass(handle, BROM)
    _round(handle)
    _pass(handle, BROM)
    assert _savers(live) == [BROM] * 3
    assert [e.amount for e in events(live, DamageApplied)] == [3, 3, 3]
    assert [e.condition for e in events(live, ConditionApplied)] == ["restrained"]


def test_grease_knocks_down_at_the_cast_and_whoever_comes() -> None:
    """ "each creature standing in its area must succeed on a Dexterity saving throw or have
    the Prone condition. A creature that enters the area or ends its turn there must also
    succeed on that save or fall Prone"."""
    handle, live, dice = _cast("grease", walker=(12, 5), foe_at=(38, 10), face=1)
    assert _conditions(live, BROM) == {"prone"}
    assert combatant(live, WIZ).concentration_effect_id is None
    act(handle, BROM, intent_type="stand_up")
    dice.face = 20
    _go(handle, BROM, 13)
    dice.face = 1
    since = len(live.event_log)
    _go(handle, BROM, 12)
    assert live.actor_zone[BROM] == cell_id(12, 5)
    assert _savers(live, since) == [BROM]
    assert _conditions(live, BROM) == {"prone"}
    since = len(live.event_log)
    _pass(handle, BROM)
    # No "once per turn" in its text: the end of the turn asks again.
    assert _savers(live, since) == [BROM]


def test_grease_lasts_a_minute_without_concentration() -> None:
    handle, _, _ = _cast("grease", face=20)
    for _ in range(10):
        assert _ground(handle).spell_id == "grease"
        _pass(handle, BROM)
        _round(handle)
    assert get_live(handle).grounds == ()


def test_sleet_knocks_down_and_breaks_concentration() -> None:
    """ "it must succeed on a Dexterity saving throw or have the Prone condition and lose
    Concentration"."""
    handle, live, _ = _cast(
        "sleet-storm",
        walker=(17, 5),
        face=1,
        at=(12, 5),
        class_slug="druid",
        character_level=5,
        spells_known=["fog-cloud"],
        spell_slots={1: 2},
    )
    assert _savers(live) == []
    act(
        handle,
        BROM,
        intent_type="cast_spell",
        spell_id="fog-cloud",
        slot_level=1,
        target_zone_id=cell_id(30, 5),
    )
    assert combatant(live, BROM).concentration_effect_id is not None
    _pass(handle, BROM)
    _round(handle)
    _go(handle, BROM, 15)
    assert int(live.actor_zone[BROM].split(",")[0]) == 16
    assert _conditions(live, BROM) == {"prone"}
    assert combatant(live, BROM).concentration_effect_id is None
    assert [e.target_id for e in events(live, ConcentrationDropped)] == [BROM]


def test_a_cloud_of_poison_drifts_from_its_caster() -> None:
    """ "The Sphere moves 10 feet away from you at the start of each of your turns"."""
    handle, live, _ = _cast("cloudkill", walker=(20, 5), foe_at=(17, 5), face=20)
    assert _ground(handle).origin == cell_id(12, 5)
    since = len(live.event_log)
    _pass(handle, BROM)
    monster_turn(handle)
    assert _ground(handle).origin == cell_id(14, 5)
    # It has come over the foe, on the wizard's turn.
    assert _savers(live, since) == [FOE]


def test_spikes_hurt_every_five_feet() -> None:
    """ "When a creature moves into or within the area, it takes 2d4 Piercing damage for every
    5 feet it travels"."""
    handle, live, _ = _cast("spike-growth", walker=(18, 5), foe_at=(12, 5), face=1)
    assert (_savers(live), events(live, DamageApplied)) == ([], [])
    _go(handle, BROM, 15)
    hits = events(live, DamageApplied)
    assert [(e.target_id, e.amount, e.damage_type) for e in hits] == [(BROM, 2, "piercing")] * 2
    assert combatant(live, BROM).movement_remaining == 5
    push_combatant(live, FOE, cell_id(11, 5), 10)
    assert [e.target_id for e in events(live, DamageApplied)] == [BROM, BROM, FOE, FOE]


def test_a_teleport_onto_spikes_travels_no_feet() -> None:
    handle, live, _ = _cast(
        "spike-growth",
        walker=(18, 5),
        class_slug="wizard",
        character_level=5,
        spells_known=["misty-step"],
        spell_slots={2: 1},
    )
    act(
        handle,
        BROM,
        intent_type="cast_spell",
        spell_id="misty-step",
        slot_level=2,
        target_zone_id=cell_id(14, 5),
    )
    assert live.actor_zone[BROM] == cell_id(14, 5)
    assert events(live, DamageApplied) == []


def test_a_caster_that_loses_concentration_to_its_own_beam_has_no_beam() -> None:
    """The wizard stands in the light of the Moonbeam, and its damage breaks the spell."""
    dice = Dice()
    with rng_factory(lambda _: dice):
        handle, live = start(
            [_wizard("moonbeam", constitution=1)],
            seed=1,
            encounter=[foe(zone_id=cell_id(30, 5))],
            grid_scene=GridScene(width=40, height=11),
        )
    _again(handle, "moonbeam", (2, 5))
    held = combatant(live, WIZ).concentration_effect_id is not None
    assert bool(get_live(handle).grounds) is held


def test_nature_spirits_move_with_their_caster() -> None:
    """Conjure Woodland Beings: "whenever the Emanation enters the space of a creature you can
    see and whenever a creature [...] enters the Emanation or ends its turn there"."""
    dice = Dice()
    with rng_factory(lambda _: dice):
        handle, live = start(
            [_wizard("conjure-woodland-beings")],
            seed=1,
            encounter=[foe(zone_id=cell_id(8, 5), base_speed=0)],
            grid_scene=GridScene(width=40, height=11),
        )
    act(handle, WIZ, intent_type="cast_spell", spell_id="conjure-woodland-beings", slot_level=4)
    assert _savers(live) == []
    [area] = get_live(handle).emanations.values()
    assert (area.size_ft, area.halves_speed) == (10, False)
    _pass(handle, WIZ)
    monster_turn(handle)
    _go(handle, WIZ, 6)
    assert _savers(live) == [FOE]
    assert [(e.amount, e.damage_type) for e in events(live, DamageApplied)] == [(5, "force")]


# ── What a host keeps ────────────────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["web", "grease", "cloudkill", "spike-growth"])
def test_a_frozen_fight_keeps_its_ground(spell: str) -> None:
    def _play(*, frozen: bool) -> list[str]:
        handle, _, _ = _cast(spell, walker=(18, 5), foe_at=(13, 5))
        drain_pending_events(handle)
        if frozen:
            handle = thaw_combat(freeze_combat(handle))
        _go(handle, BROM, 15)
        _pass(handle, BROM)
        _round(handle)
        return [str(get_live(handle).grounds), str(get_live(handle).initiative)]

    assert _play(frozen=True) == _play(frozen=False)


def test_every_spell_with_a_ground_is_one_of_the_srds() -> None:
    spells = [SRD.get_spell(slug) for slug in SRD.list_slugs("spells")]
    assert sum(lasting_ground(spell) is not None for spell in spells if spell) == 10


def test_restrained_by_the_webs_is_reported_ended_when_they_go() -> None:
    handle, live, _ = _cast("web", walker=(13, 5), face=1)
    _pass(handle, BROM)
    monster_turn(handle)
    act(handle, WIZ, intent_type="drop_concentration")
    assert [(e.target_id, e.condition) for e in events(live, ConditionRemoved)] == [
        (BROM, "restrained")
    ]
