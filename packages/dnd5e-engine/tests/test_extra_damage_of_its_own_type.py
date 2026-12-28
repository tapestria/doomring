"""Extra damage that has a type of its own: Divine Favor and Radiant Strikes.

The dataset writes it as a bonus with the type in brackets (``1d4[radiant]``). It is a
damage part beside the weapon's, not a bonus to the weapon's damage.
"""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.activities.effects import passive_effect_to_active_effect
from dnd5e_engine.events import (
    AttackFailed,
    AttackRolled,
    CastFailed,
    DamageApplied,
    EffectExpired,
    IntentSubmitted,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
PALADIN: dict[str, Any] = {
    "class_slug": "paladin",
    "character_level": 5,
    "strength": 16,
    "dexterity": 14,
    "charisma": 16,
    "equipment": ["longsword", "longbow"],
    "spells_known": ["divine-favor"],
    "spell_slots": {1: 2},
}
MELEE, RANGED = "system.bonuses.mwak.damage", "system.bonuses.rwak.damage"


def _favored(seed: int = 1, *, hero: Any = (), **kwargs: Any) -> tuple[CombatHandle, _LiveCombat]:
    """A paladin who has cast Divine Favor as a Bonus Action."""
    handle, live = start([pc(**(PALADIN | dict(hero)))], seed=seed, **kwargs)
    act(
        handle,
        HERO,
        intent_type="cast_spell",
        spell_id="divine-favor",
        target_id=HERO,
        slot_level=1,
    )
    return handle, live


def _attack(handle: CombatHandle, weapon: str = "longsword", by: str = HERO) -> None:
    target = FOE if by == HERO else HERO
    act(handle, by, intent_type="attack", target_id=target, weapon_id=weapon)


def _hits(live: _LiveCombat) -> list[list[DamageApplied]]:
    """The damage of each hit, one event for each type."""
    hits: list[list[DamageApplied]] = [[]]
    for event in events(live, DamageApplied):
        hits[-1].append(event)
        if not event.hit_continues:
            hits.append([])
    return hits[:-1]


def _dice(part: DamageApplied) -> list[tuple[int, int]]:
    """How many dice of which size were rolled for it."""
    assert part.roll is not None
    return [(len(group.faces), group.die_size) for group in part.roll.dice]


def _effect(target_id: str, key: str, value: str) -> ActiveEffect:
    return ActiveEffect(
        id="effect:host",
        name="Host",
        origin="host",
        target_id=target_id,
        changes=[ActiveEffectChange(key=key, mode="add", value=value)],
    )


# ── Divine Favor ────────────────────────────────────────────────────────────
# SRD 5.2: "Until the spell ends, your attacks with weapons deal an extra 1d4 Radiant damage
# on a hit."


def test_each_hit_of_the_turn_deals_the_radiant_damage() -> None:
    handle, live = _favored()
    _attack(handle)
    _attack(handle)
    assert len(_hits(live)) == 2
    for slashing, radiant in _hits(live):
        assert (slashing.damage_type, _dice(slashing)) == ("slashing", [(1, 8)])
        assert (radiant.damage_type, _dice(radiant)) == ("radiant", [(1, 4)])
        assert radiant.roll is not None
        assert radiant.amount == radiant.roll.total
        assert radiant.source_id == "longsword"
    lost = sum(part.amount for hit in _hits(live) for part in hit)
    assert combatant(live, FOE).hp_current == 500 - lost


def test_a_ranged_weapon_deals_it_too() -> None:
    handle, live = _favored()
    _attack(handle, "longbow")
    [[piercing, radiant]] = _hits(live)
    assert (piercing.damage_type, radiant.damage_type) == ("piercing", "radiant")
    assert _dice(radiant) == [(1, 4)]


def _critical_hit(**hero: Any) -> list[DamageApplied]:
    for seed in range(200):
        handle, live = _favored(seed, hero=hero)
        _attack(handle)
        if events(live, AttackRolled)[0].is_crit:
            return _hits(live)[0]
    raise AssertionError("no Critical Hit")


def test_a_critical_hit_doubles_its_dice() -> None:
    slashing, radiant = _critical_hit()
    assert _dice(slashing) == [(2, 8)]
    assert _dice(radiant) == [(2, 4)]
    assert radiant.is_crit


@pytest.mark.parametrize(
    ("defense", "share"),
    [
        ("damage_resistances", lambda rolled: rolled // 2),
        ("damage_immunities", lambda rolled: 0),
        ("damage_vulnerabilities", lambda rolled: rolled * 2),
    ],
)
def test_the_targets_defenses_apply_to_it_alone(defense: str, share: Any) -> None:
    handle, live = _favored(encounter=[foe(**{defense: ["radiant"]})])
    _attack(handle)
    [[slashing, radiant]] = _hits(live)
    assert slashing.roll is not None
    assert radiant.roll is not None
    assert slashing.amount == slashing.roll.total
    assert radiant.amount == share(radiant.roll.total)


def test_it_stops_with_the_spell() -> None:
    handle, live = _favored(hero={"ac": 30, "hp_current": 500, "hp_max": 500})
    while not events(live, EffectExpired):
        assert live.round_number <= 12
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
    _attack(handle)
    [hero_hit] = [hit for hit in _hits(live) if hit[0].target_id == FOE]
    assert [part.damage_type for part in hero_hit] == ["slashing"]


def test_cast_again_it_adds_nothing_and_goes_on_for_longer() -> None:
    """SRD 5.2: "the effects of the same spell cast multiple times don't combine"."""
    handle, live = _favored(hero={"ac": 30, "spell_slots": {1: 3}})
    for casts in (2, 3):
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="divine-favor",
            target_id=HERO,
            slot_level=1,
        )
        assert len(live.active_effects[HERO]) == casts
    while len(events(live, EffectExpired)) < 3:
        assert live.round_number <= 14
        _attack(handle)
        for hit in _hits(live):
            if hit[0].target_id == FOE:
                assert [_dice(part) for part in hit] == [[(1, 8)], [(1, 4)]]
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
    assert live.round_number > 12


@pytest.mark.parametrize(("level", "radiant"), [(5, []), (11, [[(1, 8)]])])
def test_an_unarmed_strike_is_no_weapon(level: int, radiant: list[Any]) -> None:
    """Divine Favor is for weapons. Radiant Strikes is for Unarmed Strikes too."""
    handle, live = _favored(hero={"character_level": level})
    _attack(handle, "unarmed-strike")
    [[own, *extra]] = _hits(live)
    assert own.damage_type == "bludgeoning"
    assert [_dice(part) for part in extra] == radiant


def test_a_bonus_without_a_type_still_joins_the_weapons_damage() -> None:
    handle, live = _favored(active_effects=[_effect(HERO, MELEE, "2")])
    _attack(handle)
    [[slashing, radiant]] = _hits(live)
    assert slashing.roll is not None
    assert radiant.roll is not None
    assert slashing.roll.flat_bonus == 3 + 2
    assert radiant.roll.flat_bonus == 0


def test_a_creature_that_has_it_deals_it_with_a_weapon() -> None:
    spell = BundledAssetLoader().get_spell("divine-favor")
    assert spell is not None
    [passive] = spell.passive_effects
    favor = passive_effect_to_active_effect(passive, target_id=FOE, caster_id=FOE)
    handle, live = start([pc(ac=1)], seed=1, active_effects=[favor])
    act(handle, HERO, intent_type="pass")
    _attack(handle, by=FOE)
    [[slashing, radiant]] = _hits(live)
    assert (slashing.damage_type, radiant.damage_type) == ("slashing", "radiant")
    assert _dice(radiant) == [(1, 4)]


# ── Radiant Strikes ─────────────────────────────────────────────────────────
# SRD 5.2 Paladin 11: "When you hit a target with an attack roll using a Melee weapon or an
# Unarmed Strike, the target takes an extra 1d8 Radiant damage."


def _paladin(level: int, **kwargs: Any) -> tuple[CombatHandle, _LiveCombat]:
    return start([pc(**(PALADIN | {"character_level": level}))], seed=1, **kwargs)


@pytest.mark.parametrize("weapon", ["longsword", "unarmed-strike"])
def test_radiant_strikes_adds_to_every_melee_hit(weapon: str) -> None:
    handle, live = _paladin(11)
    _attack(handle, weapon)
    _attack(handle, weapon)
    assert len(_hits(live)) == 2
    for own, radiant in _hits(live):
        assert own.damage_type != "radiant"
        assert (radiant.damage_type, _dice(radiant)) == ("radiant", [(1, 8)])


@pytest.mark.parametrize(("level", "weapon"), [(10, "longsword"), (11, "longbow")])
def test_radiant_strikes_needs_its_level_and_a_melee_weapon(level: int, weapon: str) -> None:
    handle, live = _paladin(level)
    _attack(handle, weapon)
    [[own]] = _hits(live)
    assert own.damage_type != "radiant"


def test_radiant_strikes_and_divine_favor_are_one_part_with_the_dice_of_both() -> None:
    _, radiant = _critical_hit(character_level=11)
    assert radiant.damage_type == "radiant"
    assert _dice(radiant) == [(2, 8), (2, 4)]


def test_an_opportunity_attack_has_radiant_strikes() -> None:
    runner = foe(hp_current=10, behavior_profile="defensive")
    handle, live = _paladin(11, encounter=[runner])
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    [roll] = [e for e in events(live, AttackRolled) if e.is_opportunity_attack]
    assert roll.is_hit
    [[_, radiant]] = [hit for hit in _hits(live) if hit[0].target_id == FOE]
    assert (radiant.damage_type, _dice(radiant)) == ("radiant", [(1, 8)])


# ── a bonus the engine can't read ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("target_id", "key", "value"),
    [
        (HERO, MELEE, "one d six"),
        (HERO, MELEE, "1d4[holy]"),
        (HERO, MELEE, "2 * 1d4[radiant]"),
        (HERO, "damage.bonus", "1d4[fire][magic]"),
        (HERO, "attack.roll.bonus", "1d4[radiant]"),
        (FOE, "ac.bonus", "some"),
    ],
)
def test_the_attack_is_refused_before_anything_is_spent(
    target_id: str, key: str, value: str
) -> None:
    handle, live = _paladin(5, active_effects=[_effect(target_id, key, value)])
    before, dice = len(live.event_log), live.rng.getstate()
    _attack(handle)
    assert live.event_log[before:] == [
        AttackFailed(actor_id=HERO, target_id=FOE, reason="no_attack")
    ]
    assert combatant(live).action_available
    assert live.rng.getstate() == dice
    act(handle, HERO, intent_type="dodge")
    assert events(live, IntentSubmitted)[-1].intent_type == "dodge"


def test_a_weapon_that_the_bonus_is_not_for_can_attack() -> None:
    handle, live = _paladin(5, active_effects=[_effect(HERO, MELEE, "one d six")])
    _attack(handle, "longbow")
    assert len(_hits(live)) == 1


def test_a_spell_attack_with_such_a_bonus_is_refused_and_keeps_the_slot() -> None:
    caster = pc(
        class_slug="wizard",
        character_level=5,
        intelligence=16,
        spells_known=["scorching-ray"],
        spell_slots={2: 1},
    )
    handle, live = start(
        [caster],
        seed=1,
        encounter=[foe(zone_id=cell_id(5, 0))],
        active_effects=[_effect(HERO, "system.bonuses.rsak.damage", "some")],
    )
    act(
        handle,
        HERO,
        intent_type="cast_spell",
        spell_id="scorching-ray",
        target_id=FOE,
        slot_level=2,
    )
    [refused] = events(live, CastFailed)
    assert refused.reason == "unsupported_activity"
    assert combatant(live).action_available
    assert live.spell_slots_by_entity[HERO] == {2: 1}


# ── the bundled data ────────────────────────────────────────────────────────


def _damage_changes() -> list[tuple[str, str, str]]:
    """Every bonus to weapon damage in the dataset, but Rage's, whose number comes with the
    level of the barbarian."""
    loader = BundledAssetLoader()
    found = []
    for kind, get in (
        ("features", loader.get_feature),
        ("items", loader.get_item),
        ("spells", loader.get_spell),
    ):
        for slug in loader.list_slugs(kind):
            entry = get(slug)
            for passive in entry.passive_effects if entry is not None else ():
                found += [
                    (slug, change.key, change.value)
                    for change in passive.changes
                    if change.key in (MELEE, RANGED) and "@" not in change.value
                ]
    return found


@pytest.mark.parametrize(("slug", "key", "value"), _damage_changes())
def test_every_bonus_to_weapon_damage_in_the_data_can_be_rolled(
    slug: str, key: str, value: str
) -> None:
    handle, live = _paladin(5, active_effects=[_effect(HERO, key, value)])
    _attack(handle, "longsword" if key == MELEE else "longbow")
    [hit] = _hits(live)
    assert [part.damage_type for part in hit[1:]] == (["radiant"] if "[" in value else [])


@pytest.mark.parametrize("weapon", ["sword-of-sharpness", "sword-of-life-stealing"])
def test_a_sword_the_data_has_no_damage_for_is_refused_as_before(weapon: str) -> None:
    """Theirs is a bonus to an enchanted weapon's Critical Hits, which no fight plays."""
    handle, live = _paladin(5)
    _attack(handle, weapon)
    [refused] = events(live, AttackFailed)
    assert refused.reason == "no_attack"
    assert combatant(live).action_available
