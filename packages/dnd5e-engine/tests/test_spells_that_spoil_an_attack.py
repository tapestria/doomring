"""The spells that turn attack rolls aside: Blur, Mirror Image, Protection from Evil and Good and
Vicious Mockery."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CombatHandle
from dnd5e_engine.combat.roster import _update_combatant
from dnd5e_engine.events import (
    ActionOutcomeText,
    AttackRolled,
    ConditionApplied,
    DamageApplied,
    EffectApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.specs import EncounterMemberSpec, GridScene
from dnd5e_engine.testing import LiveCombat
from dnd5e_engine.types.senses import CombatantSenses
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, FRIEND, FOE = "char:hero", "char:friend", "mon:foe"


def _mage(*spells: str, **fields: Any) -> Any:
    known: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 9,
        "intelligence": 18,
        "ac": 5,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": list(spells),
        "spell_slots": {1: 4, 2: 3, 3: 3},
    }
    return pc(**(known | fields))


def _brute(**fields: Any) -> EncounterMemberSpec:
    """A Commoner's stat block in a body that lasts: one attack a turn, at +2."""
    return foe(**({"monster_template_slug": "commoner", "base_speed": 0} | fields))


def _turn_over(handle: CombatHandle, live: LiveCombat, who: str = HERO) -> None:
    if live.current_actor_id == who:
        act(handle, who, intent_type="pass")


def _cast_and_be_hit(
    spell: str, *, seed: int, turns: int = 1, **of_foe: Any
) -> tuple[CombatHandle, LiveCombat]:
    handle, live = start([_mage(spell)], seed=seed, encounter=[_brute(**of_foe)])
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO)
    for _ in range(turns):
        _turn_over(handle, live)
        monster_turn(handle)
    return handle, live


def _rolls(live: LiveCombat, by: str = FOE) -> list[AttackRolled]:
    return [e for e in events(live, AttackRolled) if e.attacker_id == by]


def _over(live: LiveCombat, name: str) -> list[str]:
    return [e.reason for e in events(live, EffectExpired) if e.name == name]


# ── Blur ─────────────────────────────────────────────────────────────────────


def test_blur_gives_attacks_disadvantage() -> None:
    _, live = _cast_and_be_hit("blur", seed=1)
    [roll] = _rolls(live)
    assert (roll.advantage, roll.causes, len(roll.dice)) == ("disadvantage", ["Blur"], 2)


@pytest.mark.parametrize("sense", ["blindsight", "truesight"])
def test_blur_deceives_nobody_who_perceives_without_sight(sense: str) -> None:
    for reach, mode in ((30, "normal"), (None, "disadvantage")):
        _, live = _cast_and_be_hit("blur", seed=1, senses=CombatantSenses(**{sense: reach}))
        assert _rolls(live)[0].advantage == mode


def test_blur_is_over_with_the_concentration() -> None:
    handle, live = _cast_and_be_hit("blur", seed=1)
    act(handle, HERO, intent_type="drop_concentration")
    _turn_over(handle, live)
    monster_turn(handle)
    assert _rolls(live)[-1].advantage == "normal"


@pytest.mark.parametrize(
    ("spell", "name"), [("blur", "Blurred"), ("protection-from-evil-and-good", "Protected")]
)
def test_a_second_cast_ends_with_the_concentration_too(spell: str, name: str) -> None:
    """SRD 5.2: "the effects of the same spell cast multiple times don't combine"."""
    mage = _mage(spell, constitution=30)
    handle, live = start([mage], seed=1, encounter=[_brute(creature_type="fiend")])
    for _ in range(2):
        act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO)
        _turn_over(handle, live)
        monster_turn(handle)
    assert [e.name for e in live.active_effects[HERO]] == [name]
    act(handle, HERO, intent_type="drop_concentration")
    _turn_over(handle, live)
    monster_turn(handle)
    assert not live.active_effects[HERO]
    assert _rolls(live)[-1].advantage == "normal"


# ── Mirror Image ─────────────────────────────────────────────────────────────


def _mirrored(seeds: range, **of_foe: Any) -> list[LiveCombat]:
    return [_cast_and_be_hit("mirror-image", seed=s, turns=8, **of_foe)[1] for s in seeds]


def test_a_duplicate_takes_the_hit_and_is_destroyed() -> None:
    destroyed = 0
    for live in _mirrored(range(12)):
        left = 3
        for roll in _rolls(live):
            # No die is rolled for an attack that misses, and one for each duplicate left.
            assert len(roll.duplicate_dice) in ((left,) if roll.is_hit else (0, left))
            assert roll.hit_duplicate == any(die >= 3 for die in roll.duplicate_dice)
            assert not (roll.hit_duplicate and (roll.is_hit or roll.is_crit))
            left -= roll.hit_duplicate
        assert _over(live, "Duplicate A") + _over(live, "Duplicate B") + _over(
            live, "Duplicate C"
        ) == ["expended"] * (3 - left)
        harmed = [e for e in events(live, DamageApplied) if e.target_id == HERO]
        assert len(harmed) == sum(roll.is_hit for roll in _rolls(live))
        destroyed += 3 - left
    assert destroyed > 12


@pytest.mark.parametrize("sense", ["blindsight", "truesight"])
def test_a_duplicate_deceives_nobody_who_perceives_without_sight(sense: str) -> None:
    for live in _mirrored(range(3), senses=CombatantSenses(**{sense: 10})):
        assert not any(roll.duplicate_dice for roll in _rolls(live))


def test_a_second_cast_leaves_three_duplicates() -> None:
    """Whatever the first has left."""
    left = set()
    for seed in range(8):
        handle, live = _cast_and_be_hit("mirror-image", seed=seed, turns=2)
        left.add(len(live.active_effects[HERO]))
        act(handle, HERO, intent_type="cast_spell", spell_id="mirror-image", target_id=HERO)
        assert sorted(e.name for e in live.active_effects[HERO]) == [
            "Duplicate A",
            "Duplicate B",
            "Duplicate C",
        ]
    assert len(left) > 1


def test_a_duplicate_deceives_nobody_who_sees_nothing_in_the_dark() -> None:
    """SRD 5.2 Heavily Obscured: "You have the Blinded condition while trying to see something in
    a Heavily Obscured space." """
    for senses, deceived in ((CombatantSenses(), False), (CombatantSenses(darkvision=60), True)):
        dice = 0
        for seed in range(6):
            handle, live = start(
                [_mage("mirror-image")],
                seed=seed,
                encounter=[_brute(senses=senses)],
                grid_scene=GridScene(width=10, height=10, default_lighting="dark"),
            )
            act(handle, HERO, intent_type="cast_spell", spell_id="mirror-image", target_id=HERO)
            _turn_over(handle, live)
            monster_turn(handle)
            dice += sum(len(roll.duplicate_dice) for roll in _rolls(live))
        assert bool(dice) == deceived


def test_every_ray_finds_the_duplicates_the_last_one_left() -> None:
    """Three rays, one cast: the dice of each tell how many duplicates were left."""
    for seed in range(8):
        party = [
            _mage("mirror-image", entity_id=FRIEND, initiative=25, zone_id="1,1"),
            _mage("scorching-ray"),
        ]
        handle, live = start(party, seed=seed, encounter=[_brute(zone_id="5,5")])
        act(handle, FRIEND, intent_type="cast_spell", spell_id="mirror-image", target_id=FRIEND)
        _turn_over(handle, live, FRIEND)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="scorching-ray",
            target_id=FRIEND,
            slot_level=2,
        )
        left = 3
        rays = _rolls(live, HERO)
        assert len(rays) == 3
        for ray in rays:
            assert len(ray.duplicate_dice) in (0, left)
            left -= ray.hit_duplicate
        assert sum(e.name.startswith("Duplicate") for e in live.active_effects[FRIEND]) == left


# ── Vicious Mockery ──────────────────────────────────────────────────────────


def _mocked(seed: int, **of_foe: Any) -> tuple[CombatHandle, LiveCombat]:
    bard = _mage("vicious-mockery", class_slug="bard", charisma=18)
    handle, live = start([bard], seed=seed, encounter=[_brute(**of_foe)])
    act(handle, HERO, intent_type="cast_spell", spell_id="vicious-mockery", target_id=FOE)
    _turn_over(handle, live)
    return handle, live


def test_mockery_spoils_the_next_attack_and_no_other() -> None:
    handle, live = _mocked(1)
    assert not events(live, SaveRolled)[0].succeeded
    monster_turn(handle)
    _turn_over(handle, live)
    monster_turn(handle)
    first, second = _rolls(live)
    assert (first.advantage, first.causes) == ("disadvantage", ["Vicious Mockery"])
    assert (second.advantage, second.causes) == ("normal", [])
    assert _over(live, "Mocked") == ["expended"]


def test_a_save_leaves_the_attack_as_it_was() -> None:
    for seed in range(40):
        handle, live = _mocked(seed)
        if events(live, SaveRolled)[0].succeeded:
            monster_turn(handle)
            assert _rolls(live)[0].advantage == "normal"
            return
    pytest.fail("no seed had a successful save")


def test_mockery_is_over_at_the_end_of_the_turn_without_an_attack() -> None:
    handle, live = _mocked(1, zone_id="9,9")
    monster_turn(handle)
    assert not _rolls(live)
    assert _over(live, "Mocked") == ["duration"]


# ── Protection from Evil and Good ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "mode"), [("fiend", "disadvantage"), ("undead", "disadvantage"), ("beast", "normal")]
)
def test_protection_hinders_the_types_it_names(kind: str, mode: str) -> None:
    _, live = _cast_and_be_hit("protection-from-evil-and-good", seed=1, creature_type=kind)
    [roll] = _rolls(live)
    assert roll.advantage == mode
    assert ("Protection from Evil and Good" in roll.causes) == (mode == "disadvantage")


@pytest.mark.parametrize("kind", ["undead", "humanoid"])
def test_those_types_cannot_frighten_the_protected(kind: str) -> None:
    """Fear cast by such a creature, and by another."""
    party = [
        _mage("protection-from-evil-and-good", entity_id=FRIEND, initiative=25, zone_id="1,0"),
        _mage("fear", creature_type=kind),
    ]
    for seed in range(20):
        handle, live = start(party, seed=seed, encounter=[_brute(zone_id="9,9")])
        act(
            handle,
            FRIEND,
            intent_type="cast_spell",
            spell_id="protection-from-evil-and-good",
            target_id=FRIEND,
        )
        _turn_over(handle, live, FRIEND)
        _update_combatant(live, FRIEND, wisdom=1)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="fear",
            target_id=FRIEND,
            slot_level=3,
        )
        saves = [e for e in events(live, SaveRolled) if e.target_id == FRIEND]
        if saves and not saves[0].succeeded:
            feared = [e for e in events(live, ConditionApplied) if e.target_id == FRIEND]
            assert bool(feared) == (kind == "humanoid")
            held = next(c for c in live.initiative if c.entity_id == FRIEND).conditions
            assert bool(held) == (kind == "humanoid")
            assert any(e.effect.target_id == FRIEND for e in events(live, EffectApplied))
            return
    pytest.fail("no seed had a failed save")


def test_a_mummys_glare_frightens_the_protected_only_once_the_spell_is_over() -> None:
    frightened, failed = 0, 0
    for seed in range(20):
        _, live = _cast_and_be_hit(
            "protection-from-evil-and-good",
            seed=seed,
            turns=3,
            monster_template_slug="mummy",
            creature_type="undead",
        )
        protected = False
        for event in live.event_log:
            if isinstance(event, EffectApplied) and event.effect.name == "Protected":
                protected = True
            elif isinstance(event, EffectExpired) and event.name == "Protected":
                protected = False
            elif isinstance(event, SaveRolled) and event.cause == "activity":
                failed += protected and not event.succeeded
            elif isinstance(event, ConditionApplied):
                assert not protected
                frightened += 1
    assert frightened > 0
    assert failed > 0


@pytest.mark.parametrize("kind", ["fey", "humanoid"])
def test_without_the_charm_a_pattern_does_nothing_else(kind: str) -> None:
    """SRD 5.2 Hypnotic Pattern: "While Charmed, the creature has the Incapacitated condition and a
    Speed of 0." """
    party = [
        _mage("protection-from-evil-and-good", entity_id=FRIEND, initiative=25, zone_id="1,0"),
        _mage("hypnotic-pattern", creature_type=kind),
    ]
    for seed in range(20):
        handle, live = start(party, seed=seed, encounter=[_brute(zone_id="9,9")])
        act(
            handle,
            FRIEND,
            intent_type="cast_spell",
            spell_id="protection-from-evil-and-good",
            target_id=FRIEND,
        )
        _turn_over(handle, live, FRIEND)
        _update_combatant(live, FRIEND, wisdom=1)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="hypnotic-pattern",
            target_id=FRIEND,
            slot_level=3,
        )
        saves = [e for e in events(live, SaveRolled) if e.target_id == FRIEND]
        if saves and not saves[0].succeeded:
            held = next(c for c in live.initiative if c.entity_id == FRIEND).conditions
            names = {effect.name for effect in live.active_effects.get(FRIEND, [])}
            if kind == "fey":
                assert (held, names) == ([], {"Protected"})
            else:
                assert {c.condition for c in held} == {"charmed", "incapacitated"}
                assert "Hypnotized" in names
            return
    pytest.fail("no seed had a failed save")


@pytest.mark.parametrize(
    ("slug", "kind", "action"),
    [("ghost", "undead", "possession"), ("aboleth", "aberration", "dominate-mind")],
)
def test_the_host_is_not_told_to_apply_what_the_ward_stops(
    slug: str, kind: str, action: str
) -> None:
    """Possession, and a charm that the stat block has only as text."""
    spell = "protection-from-evil-and-good"
    failed = {True: 0, False: 0}
    for seed in range(12):
        for protected in (True, False):
            handle, live = start(
                [_mage(spell, wisdom=1, constitution=30)],
                seed=seed,
                encounter=[_brute(monster_template_slug=slug, creature_type=kind)],
            )
            if protected:
                act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO)
            _turn_over(handle, live)
            monster_turn(handle)
            lost = any(e.source_id == action and not e.succeeded for e in events(live, SaveRolled))
            told = [
                e.target_ids for e in events(live, ActionOutcomeText) if e.action_slug == action
            ]
            if protected and lost:
                # Nothing but the ward kept the text back: the spell was still there.
                assert "Protected" in {e.name for e in live.active_effects[HERO]}
            assert told == ([[HERO]] if lost and not protected else [])
            failed[protected] += lost
    assert failed[False] > 0


def test_a_monster_does_not_try_to_frighten_the_protected() -> None:
    """A Cloaker's Moan gives Frightened and nothing else."""
    spell = "protection-from-evil-and-good"
    moans = {True: 0, False: 0}
    for seed in range(6):
        for protected in (True, False):
            handle, live = start(
                [_mage(spell, constitution=30)],
                seed=seed,
                encounter=[_brute(monster_template_slug="cloaker", creature_type="aberration")],
            )
            if protected:
                act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO)
            _turn_over(handle, live)
            monster_turn(handle)
            moans[protected] += sum(e.source_id == "moan" for e in events(live, SaveRolled))
    assert moans[True] == 0
    assert moans[False] > 0
