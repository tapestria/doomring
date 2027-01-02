"""``creature/resources`` gives what the fight and ``dnd5e_engine.rest`` give today.

Where a function of the orchestrator does the same sum, both run over every item and
feature of the dataset.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.combat.roster import _feature_use_cap
from dnd5e_engine.creature.resources import (
    CastPayment,
    SlotPool,
    SlotPools,
    activity_charge_cost,
    activity_own_uses,
    charged_activity,
    feature_use_cap,
    feature_use_key,
    fits,
    item_charge_cap,
    item_charge_cost,
    item_use_key,
    left,
    pay_for_cast,
    recover,
    slotless_cast_key,
    spendable_charges,
    take_slot,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _activity_item_use_cost,
    _carried_charge_cap,
    _cast_payable,
    _eval_consumption_max,
    _item_charge_activity,
    _item_charge_cap,
    _item_charge_cost,
    _own_uses,
    _pay_for_cast,
    _take_spell_slot,
)
from dnd5e_engine.rest import (
    RecoveryPeriod,
    recover_feature_uses,
    recover_item_uses,
    recover_slotless_casts,
)
from dnd5e_engine.rules.uses import UsesRollData

LOADER = BundledAssetLoader()
ITEMS = [item for slug in LOADER.list_slugs("items") if (item := LOADER.get_item(slug))]
FEATURES = [f for slug in LOADER.list_slugs("features") if (f := LOADER.get_feature(slug))]
PERIODS: tuple[RecoveryPeriod, ...] = ("sr", "lr", "dawn", "day", "dusk")


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


@pytest.mark.parametrize("spellcasting", [0, 1])
@pytest.mark.parametrize("pact", [0, 2])
def test_a_slot_is_taken_as_the_fight_takes_it(spellcasting: int, pact: int) -> None:
    live = SimpleNamespace(
        spell_slots_by_entity={"c": {3: spellcasting}}, pact_slots_by_entity={"c": {3: pact}}
    )
    pools = SlotPools({3: spellcasting}, {3: pact})

    taken = take_slot(pools, 3)

    assert (taken is not None) == _take_spell_slot(live, "c", 3)
    if taken is not None:
        assert taken.pools.spellcasting == live.spell_slots_by_entity["c"]
        assert taken.pools.pact == live.pact_slots_by_entity["c"]
        assert taken.pool == (SlotPool.SPELLCASTING if spellcasting else SlotPool.PACT)
    # The pools handed in are not touched.
    assert pools == SlotPools({3: spellcasting}, {3: pact})


def _pay(
    slot_level: int,
    *,
    uses_spent: dict[str, int],
    at_will: tuple[str, ...] = (),
    slotless: tuple[str, ...] = (),
    pools: SlotPools | None = None,
):
    return pay_for_cast(
        "bless",
        spell_level=1,
        slot_level=slot_level,
        pools=SlotPools({1: 1}, {2: 1}) if pools is None else pools,
        uses_spent=uses_spent,
        at_will=at_will,
        slotless=slotless,
    )


def test_a_cast_without_a_slot_goes_before_a_slot_and_only_at_the_spells_level() -> None:
    first = _pay(1, uses_spent={}, slotless=("bless",))
    assert first is not None
    assert first.by is CastPayment.SLOTLESS
    assert first.uses_spent == {slotless_cast_key("bless"): 1}
    assert first.pools == SlotPools({1: 1}, {2: 1})

    second = _pay(1, uses_spent=dict(first.uses_spent), slotless=("bless",))
    assert second is not None
    assert second.by is CastPayment.SPELLCASTING_SLOT

    higher = _pay(2, uses_spent={}, slotless=("bless",), at_will=("bless",))
    assert higher is not None
    assert higher.by is CastPayment.PACT_SLOT
    assert higher.uses_spent == {}


def test_a_cast_at_will_costs_nothing_and_a_spell_named_twice_has_two_casts() -> None:
    at_will = _pay(1, uses_spent={}, at_will=("bless",), slotless=("bless",))
    assert at_will is not None
    assert (at_will.by, at_will.uses_spent) == (CastPayment.AT_WILL, {})

    twice = _pay(1, uses_spent={slotless_cast_key("bless"): 1}, slotless=("bless", "bless"))
    assert twice is not None
    assert twice.uses_spent == {slotless_cast_key("bless"): 2}


def test_nothing_pays_below_the_spells_level_or_from_empty_pools() -> None:
    assert _pay(0, uses_spent={}, at_will=("bless",)) is None
    assert _pay(1, uses_spent={}, pools=SlotPools({}, {})) is None


@pytest.mark.parametrize("spell_level", [1, 2, 3])
@pytest.mark.parametrize("slot_level", [0, 1, 2, 3, 4])
def test_a_cast_is_paid_for_as_the_fight_pays(
    spell_level: int, slot_level: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What only a fight knows: a mark that moves, and the slot already spent this turn.
    monkeypatch.setattr("dnd5e_engine.orchestrator._marks_to_move", lambda *_: frozenset())
    monkeypatch.setattr("dnd5e_engine.orchestrator._update_combatant", lambda *_, **__: None)
    spell = SimpleNamespace(slug="bless", level=spell_level)
    key = slotless_cast_key("bless")
    for spellcasting, pact, at_will, slotless, spent in itertools.product(
        ({}, {1: 1}, {1: 2, 2: 1}, {3: 1, 4: 1}),
        ({}, {1: 1}, {2: 2}, {3: 1}),
        ((), ("bless",)),
        ((), ("bless",), ("bless", "bless", "bane")),
        (0, 1, 2),
    ):
        uses_spent = {key: spent} if spent else {}
        caster = SimpleNamespace(
            entity_id="c",
            at_will_casts=at_will,
            slotless_casts=slotless,
            spent_slot_this_turn=False,
        )
        live = SimpleNamespace(
            spell_slots_by_entity={"c": dict(spellcasting)},
            pact_slots_by_entity={"c": dict(pact)},
            custom_counters_by_entity={"c": {k: {"spent": n} for k, n in uses_spent.items()}},
        )
        old_pays = _cast_payable(live, caster, spell, slot_level) and _pay_for_cast(
            live, caster, spell, slot_level
        )

        paid = pay_for_cast(
            "bless",
            spell_level=spell_level,
            slot_level=slot_level,
            pools=SlotPools(spellcasting, pact),
            uses_spent=uses_spent,
            at_will=at_will,
            slotless=slotless,
        )

        case = (spellcasting, pact, at_will, slotless, spent)
        assert (paid is not None) == old_pays, case
        if paid is None:
            continue
        counters = live.custom_counters_by_entity["c"]
        assert paid.pools.spellcasting == live.spell_slots_by_entity["c"], case
        assert paid.pools.pact == live.pact_slots_by_entity["c"], case
        assert paid.uses_spent == {k: c["spent"] for k, c in counters.items()}, case
        spent_by = {
            CastPayment.SPELLCASTING_SLOT: paid.pools.spellcasting != spellcasting,
            CastPayment.PACT_SLOT: paid.pools.pact != pact,
            CastPayment.SLOTLESS: paid.uses_spent != uses_spent,
        }
        assert [by for by, changed in spent_by.items() if changed] == (
            [] if paid.by is CastPayment.AT_WILL else [paid.by]
        ), case


def test_the_cap_of_a_feature_is_the_one_the_fight_counts_against() -> None:
    roll_data = UsesRollData(
        proficiency_bonus=3,
        ability_modifiers={"cha": 4, "wis": -1},
        class_levels={"paladin": 6},
        scale_values={"barbarian.rages": 4, "monk.focus": 6},
    )
    caps = {f.slug: feature_use_cap(f.uses, roll_data) for f in FEATURES}
    assert caps == {f.slug: _feature_use_cap(f, roll_data) for f in FEATURES}
    assert {3, 30, 1, None} <= set(caps.values())


def test_fits_and_left() -> None:
    assert (fits(None, 99, 5), fits(2, 1, 1), fits(2, 1, 2)) == (True, True, False)
    assert (left(None, 3), left(2, 1), left(2, 5)) == (None, 1, 0)


def test_every_item_costs_and_holds_what_the_fight_says() -> None:
    for item in ITEMS:
        cap = _item_charge_cap(item)
        assert item_charge_cap(item.uses, copies=1) == cap, item.slug
        live = SimpleNamespace()
        if cap is not None and item.uses is not None:
            for copies in (0, 1, 3):
                actor = SimpleNamespace(equipment=[item.slug] * copies)
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(
                        "dnd5e_engine.orchestrator._find_combatant", lambda *_, a=actor: a
                    )
                    held = _carried_charge_cap(live, "c", item)
                assert item_charge_cap(item.uses, copies=copies) == held, item.slug
        for activity_id in (None, "no-such-activity", *(a.id for a in item.activities)):
            assert charged_activity(item, activity_id) == _item_charge_activity(item, activity_id)
            assert item_charge_cost(item, activity_id) == _item_charge_cost(item, activity_id)
        for activity in item.activities:
            assert activity_charge_cost(activity) == _activity_item_use_cost(item.slug, activity)


def test_the_price_of_every_use_an_item_has_is_read_as_no_cost() -> None:
    """The named difference: ``@item.uses.max`` is a price nobody pays."""
    whole_pool = {
        (item.slug, activity.id): activity_charge_cost(activity)
        for item in ITEMS
        for activity in item.activities
        if any(
            t.type == "itemUses" and t.value == "@item.uses.max"
            for t in activity.consumption.targets
        )
    }
    assert len(whole_pool) == 11
    assert len({slug for slug, _ in whole_pool}) == 10
    assert set(whole_pool.values()) == {0}


def test_charges_the_user_chooses_are_bounded_as_the_fight_bounds_them() -> None:
    seen = set()
    for item in ITEMS:
        cap = item_charge_cap(item.uses, copies=1)
        for activity in item.activities:
            scaling = activity.consumption.scaling
            for charges_left in range(0, 8) if cap is not None else ():
                most = spendable_charges(activity, charges_left=charges_left, cap=cap)
                if activity.kind != "cast" or not scaling.allowed:
                    assert most is None
                    continue
                ceiling = _eval_consumption_max(scaling.max, remaining=charges_left, cap=cap)
                assert most == (charges_left if ceiling is None else min(ceiling, charges_left))
                seen.add(scaling.max)
    assert "min(@item.uses.value,3)" in seen


def test_an_activitys_own_uses_and_their_key_are_the_ones_the_fight_counts() -> None:
    caps = set()
    for item in ITEMS:
        for activity in item.activities:
            own = activity_own_uses(activity)
            new = None if own is None else (item_use_key(item.slug, activity.id), own)
            intent = SimpleNamespace(item_id=item.slug, activity_id=activity.id)
            assert new == _own_uses(intent), (item.slug, activity.id)
            caps.add(own)
    assert {None, 1, 2, 5, 7, 15, 30} <= caps


def test_the_counter_keys_are_the_ones_in_saved_records() -> None:
    assert feature_use_key("rage") == "feature_use:rage"
    assert item_use_key("wand") == "item_use:wand"
    assert item_use_key("staff", "act1") == "item_use:staff:act1"
    assert slotless_cast_key("bless") == "slotless_cast:bless"


def test_an_activity_has_uses_of_its_own_only_where_it_spends_them() -> None:
    staff = LOADER.get_item("staff-of-thunder-and-lightning")
    assert staff is not None
    assert {activity_own_uses(a) for a in staff.activities} >= {1}
    wand = LOADER.get_item("wand-of-magic-missiles")
    assert wand is not None
    assert {activity_own_uses(a) for a in wand.activities} == {None}


def _all_counts() -> tuple[dict[str, int], dict[str, object]]:
    """Every counted thing of the dataset, partly spent, with its recovery rules."""
    spent: dict[str, int] = {slotless_cast_key("bless"): 1}
    rules: dict[str, object] = {}
    for feature in FEATURES:
        if feature.uses is not None:
            spent[feature_use_key(feature.slug)] = 3
            rules[feature_use_key(feature.slug)] = feature.uses.recovery
    for item in ITEMS:
        if item.uses is not None:
            spent[item_use_key(item.slug)] = 20
            rules[item_use_key(item.slug)] = item.uses.recovery
        for activity in item.activities:
            key = item_use_key(item.slug, activity.id)
            spent[key] = 1
            rules[key] = activity.uses.recovery
    return spent, rules


@pytest.mark.parametrize("period", PERIODS)
@pytest.mark.parametrize("data", ["rules", "no-rules", "no-rng"])
def test_what_comes_back_is_what_the_rest_resolvers_give(period: RecoveryPeriod, data: str) -> None:
    spent, rules = _all_counts()
    counters = {key: {"spent": count} for key, count in spent.items()}
    recovery = None if data == "no-rules" else rules
    new_rng, old_rng = (None, None) if data == "no-rng" else (random.Random(5), random.Random(5))

    after = recover(spent, period, recovery=recovery, rng=new_rng)

    def by_slug(prefix: str) -> dict[str, object] | None:
        if recovery is None:
            return None
        return {k.removeprefix(prefix): v for k, v in recovery.items() if k.startswith(prefix)}

    expected = {
        f"{prefix}{slug}": count
        for prefix, counts in (
            (
                "feature_use:",
                recover_feature_uses(counters, period, by_slug("feature_use:"), rng=old_rng),
            ),
            ("item_use:", recover_item_uses(counters, period, by_slug("item_use:"), rng=old_rng)),
            ("slotless_cast:", recover_slotless_casts(counters, period)),
        )
        for slug, count in counts.items()
    }
    assert after == expected
    if new_rng is not None and old_rng is not None:
        assert new_rng.getstate() == old_rng.getstate()


def test_a_count_of_something_else_is_left_out() -> None:
    assert recover({"other:thing": 1}, "lr", recovery=None, rng=None) == {}
