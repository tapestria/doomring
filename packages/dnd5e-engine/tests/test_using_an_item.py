"""What a use of each item of the data does: on whom it lands, how far it reaches, what it
spends, and what a swing of a magic weapon brings with it."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, IntentRejectedError, get_live
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    CheckRolled,
    DamageApplied,
    EffectApplied,
    HealingApplied,
    SaveRolled,
    TempHpApplied,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.spellcasting import cast_options, damage_choices, resistance_choices
from dnd5e_engine.testing import emit
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
LOADER = get_lib_loader()
ITEMS = {slug: LOADER.get_item(slug) for slug in LOADER.list_slugs("items")}
WIDE = GridScene(width=40, height=3)


def _bearer(*slugs: str, **fields: Any) -> Any:
    return pc(equipment=slugs, attuned_items=slugs, **fields)


def _refusals(live: Any) -> list[str]:
    return [event.reason for event in events(live, CastFailed)]


def test_a_swing_is_one_attack_and_spends_no_power_of_the_weapon() -> None:
    swung = 0
    for slug, weapon in ITEMS.items():
        attacks = [a for a in weapon.activities if a.kind == "attack"]
        if weapon.item_kind != "weapon" or not (attacks or weapon.damage_parts):
            continue
        handle, live = start([_bearer(slug)], seed=3)
        act(handle, HERO, intent_type="attack", weapon_id=slug, target_id=FOE)
        rolled = events(live, AttackRolled)
        if not rolled:
            continue  # An enchantment on a weapon the data doesn't name: refused.
        swung += 1
        assert len(rolled) == 1, slug
        assert not live.custom_counters_by_entity.get(HERO), slug
        assert sum(e.amount for e in events(live, DamageApplied)) < 50, slug
        assert not [e for e in events(live, SaveRolled) if e.source_id == slug], slug
    assert swung > 50


@pytest.mark.parametrize(
    ("weapon", "creature_type", "col", "bonus"),
    [
        ("mace-of-smiting", "construct", 1, 2),
        ("mace-of-smiting", "beast", 1, 0),
        ("dwarven-thrower", "beast", 3, 0),
    ],
)
def test_a_weapon_of_several_attacks_makes_the_one_its_target_calls_for(
    weapon: str, creature_type: str, col: int, bonus: int
) -> None:
    plain = ITEMS[weapon].magical_bonus
    there = foe(creature_type=creature_type, zone_id=cell_id(col, 0))
    handle, live = start([_bearer(weapon)], seed=1, encounter=[there])
    act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
    [roll] = events(live, AttackRolled)
    bare, bare_live = start([_bearer("mace", "warhammer")], seed=1)
    base = "mace" if weapon == "mace-of-smiting" else "warhammer"
    act(bare, HERO, intent_type="attack", weapon_id=base, target_id=FOE)
    [other] = events(bare_live, AttackRolled)
    assert roll.modifier - other.modifier == plain + bonus


def _stated_reach_ft(item: Any, activity: Any) -> int | None:
    """The feet that the data states, and 5 for what one touches with the item or
    administers. SRD 5.2 Potions: "administer it to another creature within 5 feet"."""
    within = activity.range
    if within.units == "ft":
        return int(within.value) if str(within.value or "").isdigit() else None
    if activity.target.template is not None and activity.target.template.type:
        return None
    given = item.item_kind == "weapon" or (item.uses is not None and item.uses.auto_destroy)
    return 5 if within.units == "touch" or (within.units == "self" and given) else None


def test_no_item_reaches_beyond_its_range() -> None:
    """SRD 5.2 Acid: "Target one creature or object you can see within 20 feet"."""
    checked = 0
    for slug, item in ITEMS.items():
        for activity in item.activities:
            if activity.kind not in ("save", "damage", "heal", "attack"):
                continue
            reach = _stated_reach_ft(item, activity)
            if (
                reach is None
                or reach > 150
                or (item.item_kind, activity.kind) == ("weapon", "attack")
            ):
                continue
            there = foe(zone_id=cell_id(reach // 5 + 1, 0))
            handle, live = start([_bearer(slug)], seed=1, encounter=[there], grid_scene=WIDE)
            use = {"intent_type": "use_item", "item_id": slug, "activity_id": activity.id}
            act(handle, HERO, **use, target_id=FOE)
            assert _refusals(live), (slug, activity.name)
            assert not live.custom_counters_by_entity.get(HERO), slug
            assert combatant(live).action_available
            assert combatant(live).bonus_action_available
            checked += 1
    assert checked > 40


def test_what_an_item_does_to_its_user_alone_lands_on_no_other() -> None:
    """A Periapt of Health's Hit Points, Boots of Levitation, with nobody named or a foe."""
    checked = 0
    for slug, item in ITEMS.items():
        for activity in item.activities:
            if activity.kind == "check" or activity.target.affects.type != "self":
                continue
            for named in ({}, {"target_id": FOE}):
                hero = _bearer(slug, hp_current=5)
                handle, live = start([hero], seed=1)
                use = {"intent_type": "use_item", "item_id": slug, "activity_id": activity.id}
                act(handle, HERO, **use, **named)
                if _refusals(live):
                    continue
                landed = events(live, HealingApplied) + events(live, DamageApplied)
                changed = {e.target_id for e in landed}
                changed |= {e.effect.target_id for e in events(live, EffectApplied)}
                assert FOE not in changed, (slug, activity.name)
                if activity.kind == "heal":
                    assert changed == {HERO}, slug
                checked += 1
    assert checked > 40


def test_a_power_with_a_daily_use_has_one() -> None:
    """SRD 5.2 Staff of Thunder and Lightning: "Once one of these properties is used, it
    can't be used again until the next dawn"."""
    checked = 0
    for slug, item in ITEMS.items():
        for activity in item.activities:
            if activity.uses.max != "1" or not activity.uses.recovery:
                continue
            handle, live = start([_bearer(slug)], seed=1, grid_scene=WIDE)
            use = {"intent_type": "use_item", "item_id": slug, "activity_id": activity.id}
            act(handle, HERO, **use, target_id=FOE)
            if _refusals(live):
                continue
            counters = live.custom_counters_by_entity[HERO]
            assert counters[f"item_use:{slug}:{activity.id}"] == {"spent": 1}
            again, second = start([_bearer(slug, custom_counters=counters)], seed=1)
            act(again, HERO, **use, target_id=FOE)
            assert _refusals(second) == ["no_charges_remaining"], (slug, activity.name)
            checked += 1
    assert checked >= 8


@pytest.mark.parametrize(("potion", "effect"), [("growth", "Enlarged"), ("diminution", "Reduced")])
def test_a_potion_changes_whoever_drinks_it_without_a_save(potion: str, effect: str) -> None:
    for seed in range(6):
        handle, live = start([_bearer(f"potion-of-{potion}", constitution=20)], seed=seed)
        drink = {"intent_type": "use_item", "item_id": f"potion-of-{potion}"}
        act(handle, HERO, **drink, target_id=HERO)
        assert [e.effect.name for e in events(live, EffectApplied)] == [effect]
        assert not [e for e in events(live, SaveRolled) if e.succeeded]
        # "(no Concentration required)"
        assert combatant(live, HERO).concentration_effect_id is None


def test_the_item_casts_the_version_of_its_spell_that_is_asked_for() -> None:
    [cast] = [
        a.id
        for a in ITEMS["hat-of-many-spells"].activities
        if a.kind == "cast" and LOADER.get_spell_by_uuid(a.spell.uuid).slug == "enlarge-reduce"
    ]
    use = {
        "intent_type": "use_item",
        "item_id": "hat-of-many-spells",
        "activity_id": cast,
        "target_id": HERO,
        "willing_target_ids": (HERO,),
    }
    for option in cast_options(LOADER.get_spell("enlarge-reduce")):
        handle, live = start([_bearer("hat-of-many-spells")], seed=1)
        act(handle, HERO, **use, spell_option_id=option.id)
        assert [e.effect.name for e in events(live, EffectApplied)] == [option.name]
    handle, live = start([_bearer("hat-of-many-spells")], seed=1)
    act(handle, HERO, **use, spell_option_id="none of them")
    assert _refusals(live) == ["unsupported_activity"]


def test_a_potion_of_resistance_gives_the_one_type_that_is_named() -> None:
    """SRD 5.2: "you have Resistance to one type of damage for 1 hour. The GM chooses the
    type"."""
    drink = {"intent_type": "use_item", "item_id": "potion-of-resistance", "target_id": HERO}
    offered = resistance_choices(ITEMS["potion-of-resistance"])
    assert len(offered) == 10
    for kind in offered:
        handle, live = start([_bearer("potion-of-resistance")], seed=1)
        act(handle, HERO, **drink, damage_type=kind)
        [event] = events(live, EffectApplied)
        assert [change.value for change in event.effect.changes] == [kind]
    for wrong in (None, "slashing"):
        handle, live = start([_bearer("potion-of-resistance")], seed=1)
        act(handle, HERO, **drink, damage_type=wrong)
        assert _refusals(live) == ["invalid_damage_type"]


def test_a_potion_of_heroism_blesses() -> None:
    """SRD 5.2: "you are under the effect of the Bless spell"."""
    handle, live = start([_bearer("potion-of-heroism")], seed=1)
    act(handle, HERO, intent_type="use_item", item_id="potion-of-heroism", target_id=HERO)
    assert [e.amount for e in events(live, TempHpApplied)] == [10]
    assert [e.effect.name for e in events(live, EffectApplied)] == ["Blessed"]


def test_a_spell_with_range_self_needs_no_target() -> None:
    """False Life: "You gain 2d4 + 4 Temporary Hit Points"."""
    caster = pc(class_slug="wizard", spells_known=["false-life"], spell_slots={1: 1})
    handle, live = start([caster], seed=1)
    act(handle, HERO, intent_type="cast_spell", spell_id="false-life")
    assert [e.target_id for e in events(live, TempHpApplied)] == [HERO]


def test_whoever_binds_makes_the_check_and_only_on_a_creature_already_held() -> None:
    """SRD 5.2 Manacles: "bind an unwilling ... creature ... that has the Grappled,
    Incapacitated, or Restrained condition if you succeed on a DC 13 ... check"."""
    bind = next(a.id for a in ITEMS["manacles"].activities if a.name == "Bind")
    use = {"intent_type": "use_item", "item_id": "manacles", "activity_id": bind}
    handle, live = start([pc(equipment=("manacles",))], seed=1)
    act(handle, HERO, **use, target_id=FOE)
    assert _refusals(live) == ["target_invalid"]

    outcomes = set()
    for seed in range(12):
        held = ActiveEffect(
            id="held",
            name="Held",
            target_id=FOE,
            origin="test:held",
            statuses=["restrained"],
            changes=[],
        )
        handle, live = start([pc(equipment=("manacles",))], seed=seed, active_effects=[held])
        act(handle, HERO, **use, target_id=FOE)
        [check] = events(live, CheckRolled)
        assert (check.actor_id, check.dc) == (HERO, 13)
        bound = [e.effect.target_id for e in events(live, EffectApplied)]
        assert bound == ([FOE] if check.succeeded else [])
        outcomes.add(check.succeeded)
    assert outcomes == {True, False}


def test_a_net_that_catches_restrains() -> None:
    caught = 0
    for seed in range(8):
        handle, live = start([pc(equipment=("net",))], seed=seed)
        act(handle, HERO, intent_type="use_item", item_id="net", target_id=FOE)
        [save] = events(live, SaveRolled)
        assert ("restrained" in live.active_conditions.get(FOE, {})) is not save.succeeded
        caught += not save.succeeded
    assert caught


THROWN = [
    slug for slug, item in ITEMS.items() if "can replace one of your attacks" in item.description
]


def test_what_is_thrown_in_place_of_an_attack() -> None:
    assert THROWN == ["acid", "alchemists-fire", "holy-water", "net", "oil"]


@pytest.mark.parametrize("slug", THROWN)
@pytest.mark.parametrize("first", ["throw", "swing"])
def test_throwing_a_flask_replaces_one_attack(slug: str, first: str) -> None:
    """SRD 5.2 Acid: "When you take the Attack action, you can replace one of your attacks with
    throwing a vial of Acid". A Fighter of level 5 has another attack, before or after it."""
    fighter = pc(class_slug="fighter", character_level=5, equipment=("longsword", slug, slug))
    handle, live = start(
        [fighter], seed=2, encounter=[foe(creature_type="undead", hp_current=500, hp_max=500)]
    )
    thrown = next(a for a in ITEMS[slug].activities if a.kind == "save")
    throw = {"intent_type": "use_item", "item_id": slug, "activity_id": thrown.id}
    swing = {"intent_type": "attack", "weapon_id": "longsword"}
    for ask in (throw, swing) if first == "throw" else (swing, throw):
        assert live.current_actor_id == HERO
        act(handle, HERO, **ask, target_id=FOE)
    assert (len(events(live, AttackRolled)), len(events(live, SaveRolled))) == (1, 1)
    assert combatant(live, HERO).attacks_remaining == 0


def test_only_one_attack_is_replaced_by_the_same_thing() -> None:
    fighter = pc(class_slug="fighter", character_level=11, equipment=("acid", "acid", "net"))
    handle, live = start([fighter], seed=2, encounter=[foe(hp_current=500, hp_max=500)])
    acid = {"intent_type": "use_item", "item_id": "acid", "target_id": FOE}
    act(handle, HERO, **acid)
    before = live.custom_counters_by_entity.get(HERO)
    act(handle, HERO, **acid)
    assert _refusals(live) == ["no_action_economy"]
    assert live.custom_counters_by_entity.get(HERO) == before
    act(handle, HERO, intent_type="use_item", item_id="net", target_id=FOE)
    assert len(events(live, SaveRolled)) == 2
    assert combatant(live, HERO).attacks_remaining == 1


def _on_fire(handle: Any, live: Any) -> bool:
    act(handle, HERO, intent_type="use_item", item_id="alchemists-fire", target_id=FOE)
    return any(e.effect.name == "Burning" for e in events(live, EffectApplied))


def _burnt(live: Any) -> list[DamageApplied]:
    return [e for e in events(live, DamageApplied) if e.source_id == "burning"]


def test_who_burns_takes_fire_damage_as_each_turn_starts() -> None:
    """SRD 5.2 Burning: "takes 1d4 Fire damage at the start of each of its turns"."""
    burning = 0
    for seed in range(8):
        handle, live = start([pc(equipment=("alchemists-fire",))], seed=seed)
        lit = _on_fire(handle, live)
        monster_turn(handle)
        act(handle, HERO, intent_type="pass")
        assert [e.target_id for e in _burnt(live)] == ([FOE, FOE] if lit else [])
        assert all(e.damage_type == "fire" and 1 <= e.amount <= 4 for e in _burnt(live))
        burning += lit
    assert 0 < burning < 8


def test_flames_can_be_put_out_and_respect_immunity() -> None:
    """SRD 5.2 Burning: "As an action, you can extinguish fire on yourself by giving yourself
    the Prone condition and rolling on the ground"."""
    ally = pc("char:ally", initiative=10, zone_id=cell_id(0, 1), equipment=())
    lit = 0
    for seed in range(8):
        handle, live = start([pc(equipment=("alchemists-fire",)), ally], seed=seed)
        act(handle, HERO, intent_type="use_item", item_id="alchemists-fire", target_id="char:ally")
        if not events(live, EffectApplied):
            continue
        lit += 1
        [way] = get_live(handle).ways_out_by_entity["char:ally"]
        assert (way.spell_id, way.by_itself, way.ability) == ("burning", True, None)
        act(handle, "char:ally", intent_type="escape_grapple")
        assert "prone" in live.active_conditions["char:ally"]
        assert "char:ally" not in get_live(handle).ways_out_by_entity
        monster_turn(handle)
        act(handle, HERO, intent_type="pass")
        assert len(_burnt(live)) == 1
    assert lit


def _friend_on_fire(**fields: Any) -> tuple[Any, Any]:
    """The hero, whose turn it is, beside a friend who burns."""
    ally = pc("char:ally", initiative=10, zone_id=cell_id(0, 1), equipment=(), **fields)
    for seed in range(20):
        handle, live = start([pc(equipment=("alchemists-fire",)), ally], seed=seed)
        act(handle, HERO, intent_type="use_item", item_id="alchemists-fire", target_id="char:ally")
        if events(live, EffectApplied):
            return handle, live
    raise AssertionError("nobody caught fire")


def _until(handle: Any, live: Any, who: str) -> None:
    while live.current_actor_id != who:
        if live.current_actor_id == FOE:
            monster_turn(handle)
        else:
            act(handle, live.current_actor_id, intent_type="pass")


@pytest.mark.parametrize("named", [None, "burning"])
def test_somebody_beside_the_burning_puts_the_flames_out(named: str | None) -> None:
    """SRD 5.2 Burning: "The fire also goes out if it is doused, submerged, or suffocated"."""
    handle, live = _friend_on_fire()
    [way] = get_live(handle).ways_out_by_entity["char:ally"]
    assert (way.spell_id, way.by_others) == ("burning", True)
    _until(handle, live, HERO)
    act(handle, HERO, intent_type="help", target_id="char:ally", spell_id=named)
    assert "char:ally" not in get_live(handle).ways_out_by_entity
    assert "prone" not in live.active_conditions.get("char:ally", set())
    burnt = len(_burnt(live))
    _until(handle, live, "char:ally")
    assert len(_burnt(live)) == burnt


def test_help_on_the_dying_puts_the_flames_out_only_when_it_is_asked_to() -> None:
    for named, checks, burns in ((None, 1, True), ("burning", 0, False)):
        handle, live = _friend_on_fire()
        _until(handle, live, HERO)
        left = live.tracked_hp["char:ally"]
        emit(
            live,
            DamageApplied(
                target_id="char:ally", amount=left, damage_type="cold", is_overkill=False
            ),
            dealer_id=FOE,
        )
        act(handle, HERO, intent_type="help", target_id="char:ally", spell_id=named)
        assert len(events(live, CheckRolled)) == checks
        assert ("char:ally" in get_live(handle).ways_out_by_entity) == burns


def test_help_and_escape_refuse_a_hold_that_is_not_there() -> None:
    handle, live = _friend_on_fire()
    _until(handle, live, HERO)
    with pytest.raises(IntentRejectedError, match="ends no 'web'"):
        act(handle, HERO, intent_type="help", target_id="char:ally", spell_id="web")
    assert combatant(live, HERO).action_available
    act(handle, HERO, intent_type="pass")
    _until(handle, live, "char:ally")
    with pytest.raises(IntentRejectedError, match="nothing to escape"):
        act(handle, "char:ally", intent_type="escape_grapple", spell_id="web")


def test_who_is_grappled_and_burning_chooses_which_to_end() -> None:
    handle, live = _friend_on_fire()
    _until(handle, live, "char:ally")
    act(handle, "char:ally", intent_type="pass")
    combatant(live, FOE).strength = 30
    act(handle, FOE, intent_type="grapple", target_id="char:ally")
    _until(handle, live, "char:ally")
    ways = [way.spell_id for way in get_live(handle).ways_out_by_entity["char:ally"]]
    assert ways == [None, "burning"]
    act(handle, "char:ally", intent_type="escape_grapple", spell_id="burning")
    assert [w.spell_id for w in get_live(handle).ways_out_by_entity["char:ally"]] == [None]
    assert live.active_conditions["char:ally"] == {"grappled", "prone"}


def test_flames_that_kill_leave_the_turn_to_the_next() -> None:
    fell = 0
    for seed in range(12):
        weak = foe(hp_current=4, hp_max=4)
        other = foe(entity_id="mon:other", name="Other", initiative=0, zone_id=cell_id(3, 3))
        handle, live = start(
            [pc(equipment=("alchemists-fire",))], seed=seed, encounter=[weak, other]
        )
        _on_fire(handle, live)
        if FOE in live.dead_ids and _burnt(live):
            fell += 1
            monster_turn(handle)
            assert live.current_actor_id == "mon:other"
    assert fell


def test_a_spell_deals_the_damage_its_caster_chose() -> None:
    chosen = {
        spell.slug: damage_choices(spell)
        for spell in map(LOADER.get_spell, LOADER.list_slugs("spells"))
        if damage_choices(spell)
    }
    assert set(chosen) == {"chromatic-orb", "dragons-breath", "sorcerous-burst"}
    # The engine refuses Sorcerous Burst: it doesn't roll dice that bring further dice.
    for slug in ("chromatic-orb", "dragons-breath"):
        kinds = chosen[slug]
        level = LOADER.get_spell(slug).level
        caster = {"class_slug": "sorcerer", "charisma": 30, "spells_known": [slug]}
        for kind in kinds:
            handle, live = start([pc(**caster, spell_slots={level: 1})], seed=5)
            cast = {"intent_type": "cast_spell", "spell_id": slug, "target_id": FOE}
            act(handle, HERO, **cast, damage_type=kind)
            assert {e.damage_type for e in events(live, DamageApplied)} == {kind}, slug
        handle, live = start([pc(**caster, spell_slots={level: 1})], seed=5)
        act(handle, HERO, **cast, damage_type="radiant")
        assert _refusals(live) == ["invalid_damage_type"]


def test_what_is_used_up_goes_even_without_rule_data() -> None:
    """SRD 5.2 Spell Scroll: "the scroll crumbles to dust"."""
    gone = 0
    for slug, item in ITEMS.items():
        if item.activities or not (item.uses and item.uses.auto_destroy):
            continue
        handle, live = start([_bearer(slug)], seed=1)
        act(handle, HERO, intent_type="use_item", item_id=slug)
        assert live.custom_counters_by_entity[HERO][f"item_use:{slug}"] == {"spent": 1}, slug
        gone += 1
    assert gone >= 3
