"""Reactions to damage: Deflect Attacks (Monk 3), Deflect Energy (Monk 13) and Stone's
Endurance (Goliath), asked of ``choose_reaction`` before the damage lands."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import Adjudication, CombatHandle, ReactionOffer, adjudicate
from dnd5e_engine.events import (
    ActionOutcomeText,
    AttackRolled,
    ConditionApplied,
    DamageApplied,
    DamageReduced,
    EffectExpired,
    ReactionTriggered,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

MONK, GOLIATH = "char:monk", "char:goliath"
ROGUE, HUNTER = "char:rogue", "char:hunter"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _dice(d20s: list[int], others: int) -> type[random.Random]:
    """The d20s in this order, the last one again after them; every other die shows
    ``others``, or its highest face when that is less."""
    left = list(d20s)

    class Rolls(random.Random):
        def randint(self, a: int, b: int) -> int:
            if (a, b) != (1, 20):
                return min(others, b)
            return left.pop(0) if len(left) > 1 else left[0]

    return Rolls


def _monk(**fields: Any) -> Any:
    """Monk 3: Dexterity 16, Wisdom 14, AC 12, three Focus Points, a d6."""
    base: dict[str, Any] = {
        "class_slug": "monk",
        "character_level": 3,
        "dexterity": 16,
        "wisdom": 14,
        "ac": 12,
        "hp_current": 50,
        "hp_max": 50,
    }
    return pc(MONK, **(base | fields))


def _goliath(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "species_slug": "goliath",
        "chosen_features": ["stones-endurance"],
        "class_slug": "fighter",
        "character_level": 5,
        "constitution": 16,
        "ac": 12,
        "hp_current": 90,
        "hp_max": 90,
    }
    return pc(GOLIATH, **(base | fields))


type Answer = bool | str | Callable[[ReactionOffer], bool | str]


def _fight(
    slug: str,
    *heroes: Any,
    d20s: list[int] | None = None,
    others: int = 4,
    answer: Answer = True,
    encounter: list[Any] | None = None,
    turns: int = 1,
    **foe_fields: Any,
) -> tuple[list[ReactionOffer], CombatHandle, _LiveCombat]:
    """The heroes pass and the first foe takes its turn."""
    offers: list[ReactionOffer] = []

    def choose(offer: ReactionOffer) -> bool | str:
        offers.append(offer)
        return answer(offer) if callable(answer) else answer

    with rng_factory(_dice(d20s or [15], others)):
        handle, live = start(
            list(heroes),
            seed=1,
            encounter=encounter or [foe(monster_template_slug=slug, **foe_fields)],
            choose_reaction=choose,
        )
    for _ in range(turns):
        for hero in heroes:
            act(handle, hero.entity_id, intent_type="pass")
        monster_turn(handle)
    return offers, handle, live


def _spent(live: _LiveCombat, who: str, feature: str) -> int:
    counters = live.custom_counters_by_entity.get(who, {})
    return int(counters.get(f"feature_use:{feature}", {}).get("spent", 0))


def test_a_deflected_attack_deals_what_the_reduction_leaves() -> None:
    """Ogre, Greatclub: 2d8 + 4 = 20 with eights. The monk rolls an 8 on the d10, and
    takes 8 + 3 + 3 = 14 off."""
    offers, _, live = _fight("ogre", _monk(), others=8)

    assert offers == [
        ReactionOffer(
            reactor_id=MONK,
            spell_id=None,
            slot_level=None,
            trigger="damaged_by_attack",
            triggering_actor_id="mon:foe",
            feature_id="deflect-attacks",
            damage={"bludgeoning": 20},
        )
    ]
    [reduced] = events(live, DamageReduced)
    assert (reduced.amount, reduced.damage_before, reduced.damage_left) == (14, 20, 6)
    assert reduced.roll.total == 14
    assert [d.amount for d in events(live, DamageApplied)] == [6]
    assert [e.reaction_name for e in events(live, ReactionTriggered)] == ["deflect-attacks"]
    assert _spent(live, MONK, "monks-focus") == 0


def test_an_attack_with_nothing_left_is_thrown_back() -> None:
    """Wolf, Bite: 1d6 + 2 = 6. All of it goes, and a Focus Point throws two of the
    monk's Martial Arts dice + 3 at the wolf, of the bite's type; the DC is 8 + 2 + 2."""
    offers, _, live = _fight("wolf", _monk(), d20s=[15, 5])

    assert [(o.trigger, o.target_ids) for o in offers] == [
        ("damaged_by_attack", ()),
        ("attack_deflected", ("mon:foe",)),
    ]
    [save] = events(live, SaveRolled)
    assert (save.target_id, save.dc, save.succeeded) == ("mon:foe", 12, False)
    taken, thrown = events(live, DamageApplied)
    assert (taken.target_id, taken.amount) == (MONK, 0)
    assert (thrown.target_id, thrown.amount, thrown.damage_type) == ("mon:foe", 11, "piercing")
    assert _spent(live, MONK, "monks-focus") == 1
    assert combatant(live, MONK).hp_current == 50


def test_a_save_against_the_throw_takes_nothing() -> None:
    _, _, live = _fight("wolf", _monk(), d20s=[15, 19])
    assert [d.target_id for d in events(live, DamageApplied) if d.amount] == []
    assert _spent(live, MONK, "monks-focus") == 1


def test_the_two_answers_are_separate() -> None:
    offers, _, live = _fight("wolf", _monk(), answer=lambda o: o.trigger == "damaged_by_attack")
    assert len(offers) == 2
    assert events(live, SaveRolled) == []
    assert _spent(live, MONK, "monks-focus") == 0


def test_no_leaves_the_damage_and_the_reaction() -> None:
    offers, _, live = _fight("wolf", _monk(), answer=False)
    assert len(offers) == 1
    assert [d.amount for d in events(live, DamageApplied)] == [6]
    assert events(live, ReactionTriggered) == []
    assert combatant(live, MONK).reaction_available


def test_one_reaction_a_round() -> None:
    """Brown Bear, Multiattack: both attacks hit, the first is deflected."""
    offers, _, live = _fight("brown-bear", _monk())
    assert len([a for a in events(live, AttackRolled) if a.is_hit]) == 2
    assert [o.trigger for o in offers].count("damaged_by_attack") == 1
    assert len(events(live, DamageReduced)) == 1


def test_without_a_focus_point_nothing_is_thrown_back() -> None:
    spent = {"feature_use:monks-focus": {"spent": 3}}
    offers, _, _ = _fight("wolf", _monk(custom_counters=spent))
    assert [o.trigger for o in offers] == ["damaged_by_attack"]


def test_the_monk_may_throw_it_at_another_foe() -> None:
    near = foe(entity_id="mon:near", initiative=0, zone_id=cell_id(0, 1))
    away = foe(entity_id="mon:away", initiative=0, zone_id=cell_id(0, 4))
    offers, _, live = _fight(
        "wolf",
        _monk(),
        d20s=[15, 5],
        encounter=[foe(monster_template_slug="wolf"), near, away],
        answer=lambda o: "mon:near" if o.target_ids else True,
    )
    assert offers[1].target_ids == ("mon:foe", "mon:near")
    assert [d.target_id for d in events(live, DamageApplied) if d.amount] == ["mon:near"]


def test_a_turned_undead_is_offered_last() -> None:
    """A plain yes takes the first on offer, and damage would end the turning."""
    cleric = pc(
        "char:cleric",
        class_slug="cleric",
        character_level=2,
        wisdom=16,
        zone_id=cell_id(5, 0),
        hp_current=90,
        hp_max=90,
    )
    turned = foe(
        entity_id="mon:turned", creature_type="undead", initiative=4, zone_id=cell_id(0, 1)
    )
    living = foe(entity_id="mon:living", initiative=3, zone_id=cell_id(1, 1))
    offers: list[ReactionOffer] = []

    def choose(offer: ReactionOffer) -> bool:
        offers.append(offer)
        return True

    with rng_factory(_dice([1, 15, 5], 4)):
        handle, live = start(
            [cleric, _monk(initiative=15)],
            seed=1,
            encounter=[foe(monster_template_slug="wolf", initiative=5), turned, living],
            choose_reaction=choose,
        )
    turn_undead = {"feature_id": "channel-divinity-cleric", "activity_id": "aOptL5pMaj3WtR8S"}
    act(handle, "char:cleric", intent_type="use_feature", **turn_undead)
    act(handle, MONK, intent_type="pass")
    monster_turn(handle)
    assert offers[1].target_ids == ("mon:foe", "mon:living", "mon:turned")
    assert [s.target_id for s in events(live, SaveRolled)] == ["mon:turned", "mon:foe"]


def test_who_is_not_on_offer_cannot_be_named() -> None:
    with pytest.raises(ValueError, match="mon:nobody"):
        _fight("wolf", _monk(), answer=lambda o: "mon:nobody" if o.target_ids else True)


def test_a_ranged_attack_is_thrown_back_60_feet() -> None:
    offers, _, live = _fight("scout", _monk(), d20s=[15, 5], zone_id=cell_id(9, 0))
    assert offers[1].target_ids == ("mon:foe",)
    assert events(live, DamageApplied)[1].target_id == "mon:foe"


def test_an_attacker_that_falls_to_its_own_blow_attacks_no_more() -> None:
    _, _, live = _fight("brown-bear", _monk(), d20s=[15, 5], hp_current=5, hp_max=5)
    assert len(events(live, AttackRolled)) == 1
    assert combatant(live, "mon:foe").hp_current == 0


def test_the_reduction_comes_before_resistance() -> None:
    """20 less 14 is 6, and Resistance halves that to 3."""
    _, _, live = _fight("ogre", _monk(damage_resistances=["bludgeoning"]), others=8)
    assert [d.amount for d in events(live, DamageApplied)] == [3]


def test_a_point_that_resistance_rounds_away_is_not_deflected() -> None:
    """ "If you reduce the damage to 0": 10 less 9 is 1, and only Resistance makes that 0."""
    offers, _, live = _fight("ogre", _monk(damage_resistances=["bludgeoning"]), others=3)
    [reduced] = events(live, DamageReduced)
    assert (reduced.damage_before, reduced.damage_left) == (10, 1)
    assert [d.amount for d in events(live, DamageApplied)] == [0]
    assert [o.trigger for o in offers] == ["damaged_by_attack"]


def test_the_attacks_own_condition_is_for_whom_it_hit() -> None:
    """Wolf, Bite: "the target has the Prone condition". The wolf that fails its save
    against its own bite stays up."""
    _, _, live = _fight("wolf", _monk(), d20s=[15, 5])
    assert [s.succeeded for s in events(live, SaveRolled)] == [False]
    assert [(c.target_id, c.condition) for c in events(live, ConditionApplied)] == [(MONK, "prone")]


def test_the_attacks_own_text_is_for_whom_it_hit() -> None:
    """Specter, Life Drain: "the target's Hit Point maximum decreases"."""
    _, _, live = _fight("specter", _monk(character_level=13), d20s=[15, 5])
    assert [s.target_id for s in events(live, SaveRolled)] == ["mon:foe"]
    [told] = events(live, ActionOutcomeText)
    assert told.target_ids == [MONK]


@pytest.mark.parametrize(("hp", "held"), [(5, set()), (50, {"grappled", "restrained"})])
def test_an_attacker_felled_by_its_own_blow_holds_nobody(hp: int, held: set[str]) -> None:
    """Crocodile, Bite: "the target has the Grappled condition"."""
    monk = _monk(character_level=9)
    _, _, live = _fight("crocodile", monk, d20s=[15, 5], hp_current=hp, hp_max=50)
    assert (combatant(live, "mon:foe").hp_current == 0) is (hp == 5)
    assert {c.condition for c in combatant(live, MONK).conditions} == held


@pytest.mark.parametrize(("level", "asked"), [(2, 0), (12, 0), (13, 1)])
def test_other_damage_types_ask_from_level_13(level: int, asked: int) -> None:
    """Will-o'-Wisp, Shock: 2d8 + 4 Lightning. A monk of level 2 has no Deflect Attacks."""
    offers, _, _ = _fight("will-o-wisp", _monk(character_level=level), others=8, d20s=[18])
    assert len([o for o in offers if o.trigger == "damaged_by_attack"]) == asked


def test_a_spell_with_a_save_is_not_deflected_but_stone_endures_it() -> None:
    """Burning Hands: 3d6 = 12 Fire, half of it on a goliath monk of level 13 (Evasion)."""
    offers: list[ReactionOffer] = []
    wizard = pc(
        "char:wiz",
        class_slug="wizard",
        character_level=5,
        spells_known=["burning-hands"],
        spell_slots={1: 1},
        zone_id=cell_id(3, 0),
    )
    monk = _monk(character_level=13, chosen_features=["stones-endurance"], initiative=10)
    with rng_factory(_dice([1], 4)):
        handle, live = start(
            [wizard, monk], seed=1, choose_reaction=lambda offer: not offers.append(offer)
        )
    act(
        handle,
        "char:wiz",
        intent_type="cast_spell",
        spell_id="burning-hands",
        slot_level=1,
        target_id=MONK,
    )
    assert [(o.feature_id, o.damage) for o in offers] == [("stones-endurance", {"fire": 6})]
    assert [(d.target_id, d.amount) for d in events(live, DamageApplied)][:1] == [(MONK, 2)]


def test_nobody_is_asked_without_a_host_that_answers() -> None:
    with rng_factory(_dice([15], 4)):
        handle, live = start([_monk()], seed=1, encounter=[foe(monster_template_slug="wolf")])
    act(handle, MONK, intent_type="pass")
    monster_turn(handle)
    assert events(live, DamageReduced) == []
    assert [d.amount for d in events(live, DamageApplied)] == [6]


def test_stones_endurance_takes_a_d12_and_constitution_off() -> None:
    """Ogre: 20. The goliath rolls an 8 on the d12 and adds 3."""
    offers, _, live = _fight("ogre", _goliath(), others=8)
    assert [(o.feature_id, o.trigger, o.damage) for o in offers] == [
        ("stones-endurance", "damaged", {"bludgeoning": 20})
    ]
    [reduced] = events(live, DamageReduced)
    assert (reduced.source_id, reduced.amount, reduced.damage_left) == ("stones-endurance", 11, 9)
    assert _spent(live, GOLIATH, "stones-endurance") == 1


def test_stones_endurance_is_used_up() -> None:
    """Proficiency Bonus 3: three uses, one a round."""
    offers, _, live = _fight("ogre", _goliath(), turns=4)
    assert len(offers) == 3
    assert _spent(live, GOLIATH, "stones-endurance") == 3


def test_a_goliath_monk_is_asked_about_one_then_the_other() -> None:
    offers, _, live = _fight(
        "ogre",
        _monk(chosen_features=["stones-endurance"]),
        answer=lambda o: o.feature_id == "stones-endurance",
    )
    assert [o.feature_id for o in offers] == ["deflect-attacks", "stones-endurance"]
    assert [r.source_id for r in events(live, DamageReduced)] == ["stones-endurance"]


# ── Uncanny Dodge (Rogue 5) and Superior Hunter's Defense (Hunter 15) ────────


def _rogue(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "class_slug": "rogue",
        "character_level": 5,
        "ac": 12,
        "hp_current": 50,
        "hp_max": 50,
    }
    return pc(ROGUE, **(base | fields))


def _hunter(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "class_slug": "ranger",
        "subclass_slug": "hunter",
        "character_level": 15,
        "ac": 12,
        "hp_current": 90,
        "hp_max": 90,
    }
    return pc(HUNTER, **(base | fields))


def test_uncanny_dodge_halves_the_attack() -> None:
    """Ogre, Greatclub: 2d8 + 4 = 12."""
    offers, _, live = _fight("ogre", _rogue())
    assert offers == [
        ReactionOffer(
            reactor_id=ROGUE,
            spell_id=None,
            slot_level=None,
            trigger="damaged_by_attack",
            triggering_actor_id="mon:foe",
            feature_id="uncanny-dodge",
            damage={"bludgeoning": 12},
        )
    ]
    [reduced] = events(live, DamageReduced)
    assert (reduced.amount, reduced.damage_before, reduced.damage_left) == (6, 12, 6)
    assert reduced.roll is None
    assert [d.amount for d in events(live, DamageApplied)] == [6]
    assert combatant(live, ROGUE).hp_current == 44


def test_the_whole_attack_is_rounded_down_and_not_each_of_its_types() -> None:
    """Cultist, Ritual Sickle: 1d4 + 1 = 5 Slashing plus 1 Necrotic. "Halve the attack's
    damage against you (round down)": 6 becomes 3, and not 2 + 0."""
    offers, _, live = _fight("cultist", _rogue())
    assert offers[0].damage == {"slashing": 5, "necrotic": 1}
    assert [d.amount for d in events(live, DamageApplied)] == [3, 0]


def test_the_half_comes_before_resistance() -> None:
    """10 halved is 5, and Resistance leaves 2 of it."""
    _, _, live = _fight("ogre", _rogue(damage_resistances=["bludgeoning"]), others=3)
    assert [d.amount for d in events(live, DamageApplied)] == [2]


@pytest.mark.parametrize("condition", ["blinded", "incapacitated"])
def test_uncanny_dodge_takes_eyes_and_a_free_reaction(condition: Any) -> None:
    """ "When an attacker that you can see hits you"."""
    offers: list[ReactionOffer] = []
    with rng_factory(_dice([15], 4)):
        handle, live = start(
            [_rogue()],
            seed=1,
            encounter=[foe(monster_template_slug="ogre")],
            choose_reaction=lambda offer: not offers.append(offer),
        )
    act(handle, ROGUE, intent_type="pass")
    blinding = Adjudication(
        kind="condition", target_id=ROGUE, condition=condition, reason="A flash of light."
    )
    adjudicate(handle, blinding)
    monster_turn(handle)
    assert offers == []
    assert [d.amount for d in events(live, DamageApplied)] == [12]


def test_uncanny_dodge_answers_no_spell_with_a_save() -> None:
    offers: list[ReactionOffer] = []
    wizard = pc(
        "char:wiz",
        class_slug="wizard",
        character_level=5,
        spells_known=["burning-hands"],
        spell_slots={1: 1},
        zone_id=cell_id(3, 0),
    )
    with rng_factory(_dice([1], 4)):
        handle, _ = start(
            [wizard, _rogue(initiative=10)],
            seed=1,
            choose_reaction=lambda offer: not offers.append(offer),
        )
    burn = {"spell_id": "burning-hands", "slot_level": 1, "target_id": ROGUE}
    act(handle, "char:wiz", intent_type="cast_spell", **burn)
    assert offers == []


def test_the_hunters_resistance_holds_for_the_whole_turn_and_no_longer() -> None:
    """Giant Ape, Multiattack: two Fists. SRD: "Resistance to that damage and any other damage
    of the same type until the end of the current turn"."""
    offers, handle, live = _fight("giant-ape", _hunter())
    assert [(o.feature_id, o.trigger, o.damage) for o in offers] == [
        ("superior-hunters-defense", "damaged", {"bludgeoning": _whole(live)[0]})
    ]
    taken = [d for d in events(live, DamageApplied) if d.target_id == HUNTER]
    assert len(taken) == 2, "both fists hit"
    assert [d.amount for d in taken] == [whole // 2 for whole in _whole(live)]
    assert [d.adjustments for d in taken] == [["resistance"], ["resistance"]]
    # The turn is over, and so is the Resistance.
    assert not live.active_effects.get(HUNTER)
    act(handle, HUNTER, intent_type="pass")
    assert len(events(live, EffectExpired)) == 1


def _whole(live: _LiveCombat) -> list[int]:
    return [
        d.roll.total
        for d in events(live, DamageApplied)
        if d.target_id == HUNTER and d.roll is not None
    ]


def test_who_resists_the_damage_already_is_not_asked() -> None:
    offers, _, _ = _fight("ogre", _hunter(damage_resistances=["bludgeoning"]))
    assert offers == []
