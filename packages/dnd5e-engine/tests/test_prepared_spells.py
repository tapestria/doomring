"""SRD 5.2 Preparing Spells: "Before you can cast a spell, you must have the spell prepared
in your mind or have access to the spell from a magic item"; "If you have a list of level 1+
spells you prepare", so a cantrip is on no list. The class table says how many a caster
prepares, and Multiclassing: "You determine what spells you can prepare for each class
individually".
"""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import (
    CombatHandle,
    ReactionOffer,
    drain_pending_events,
    freeze_combat,
    get_live,
    prepared_spell_limit,
    thaw_combat,
)
from dnd5e_engine.build_party import build_party_member
from dnd5e_engine.build_spec import CombatInstance, make_build_spec
from dnd5e_engine.events import (
    CastFailed,
    DamageApplied,
    IntentSubmitted,
    ReactionTriggered,
    SpellCast,
    TurnEnded,
)
from dnd5e_engine.orchestrator import _get_live, _LiveCombat
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import PartyMemberSpec
from dnd5e_engine.spellcasting import can_cast_prepared
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start
from tests.test_chosen_reactions import _d20s, _fight, _wizard

LOADER = BundledAssetLoader()
HERO, FOE, WIZ = "char:hero", "mon:foe", "char:wiz"
WIZARD: dict[str, Any] = {
    "class_slug": "wizard",
    "character_level": 5,
    "intelligence": 16,
    "spell_slots": {1: 4, 2: 3},
    "spells_known": ["magic-missile", "fire-bolt", "shield", "misty-step"],
}


def _hero(seed: int = 1, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    return start([pc(**(WIZARD | fields))], seed=seed)


def _cast(handle: CombatHandle, spell_id: str, **more: Any) -> None:
    more.setdefault("target_id", FOE)
    act(handle, HERO, intent_type="cast_spell", spell_id=spell_id, **more)


def _refusals(live: _LiveCombat) -> list[str]:
    return [event.reason for event in events(live, CastFailed)]


def _cast_ids(live: _LiveCombat) -> list[str]:
    return [event.spell_id for event in events(live, SpellCast)]


def _nothing_spent(live: _LiveCombat) -> None:
    assert live.spell_slots_by_entity[HERO] == {1: 4, 2: 3}
    hero = combatant(live)
    assert (hero.action_available, hero.bonus_action_available, hero.reaction_available) == (
        True,
        True,
        True,
    )
    assert not hero.cast_leveled_spell_this_turn
    assert events(live, IntentSubmitted) == []
    assert events(live, SpellCast) == []


# ── the limit ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("class_slug", "by_level"),
    [("wizard", (4, 5, 6, 7, 9, 10, 11)), ("paladin", (2, 3, 4, 5, 6, 6, 7))],
)
def test_the_limit_is_the_class_tables(class_slug: str, by_level: tuple[int, ...]) -> None:
    limits = [prepared_spell_limit(class_slug, level, loader=LOADER) for level in range(1, 8)]
    assert tuple(limits) == by_level


@pytest.mark.parametrize("class_slug", ["fighter", "barbarian", "no-such-class"])
def test_a_class_without_the_column_prepares_none(class_slug: str) -> None:
    assert prepared_spell_limit(class_slug, 5, loader=LOADER) == 0


def test_a_cantrip_needs_no_preparing_and_a_leveled_spell_does() -> None:
    fire_bolt = LOADER.get_spell("fire-bolt")
    missile = LOADER.get_spell("magic-missile")
    assert fire_bolt is not None
    assert missile is not None
    assert can_cast_prepared(fire_bolt, ())
    assert not can_cast_prepared(missile, ())
    assert can_cast_prepared(missile, {"magic-missile"})


# ── the gate ─────────────────────────────────────────────────────────────────


def test_without_a_list_the_engine_has_no_gate() -> None:
    handle, live = _hero(spells_known=[])
    _cast(handle, "magic-missile")
    assert _refusals(live) == []
    assert _cast_ids(live) == ["magic-missile"]
    assert get_live(handle).spells_prepared_by_entity == {}


@pytest.mark.parametrize("prepared", [[], ["shield"]])
def test_an_unprepared_spell_is_refused_with_nothing_spent(prepared: list[str]) -> None:
    handle, live = _hero(spells_prepared=prepared)
    _cast(handle, "magic-missile")
    [refused] = events(live, CastFailed)
    assert (refused.spell_id, refused.reason) == ("magic-missile", "spell_not_prepared")
    assert live.event_log[-1] is refused
    _nothing_spent(live)


def test_a_bonus_action_spell_is_refused_the_same_way() -> None:
    handle, live = _hero(spells_prepared=[])
    _cast(handle, "misty-step", slot_level=2, target_id=None, target_zone_id=cell_id(0, 2))
    assert _refusals(live) == ["spell_not_prepared"]
    _nothing_spent(live)


def test_a_prepared_spell_and_a_cantrip_are_cast() -> None:
    handle, live = _hero(spells_prepared=["magic-missile"])
    _cast(handle, "magic-missile")
    monster_turn(handle)
    _cast(handle, "fire-bolt")
    assert _refusals(live) == []
    assert _cast_ids(live) == ["magic-missile", "fire-bolt"]


def test_a_ritual_in_combat_is_still_that() -> None:
    handle, live = _hero(spells_prepared=[])
    _cast(handle, "detect-magic", target_id=None, as_ritual=True)
    assert _refusals(live) == ["ritual_in_combat"]


def test_an_item_casts_its_spell_unprepared() -> None:
    handle, live = _hero(spells_prepared=[], equipment=("wand-of-magic-missiles",))
    act(handle, HERO, intent_type="use_item", item_id="wand-of-magic-missiles", target_id=FOE)
    assert _refusals(live) == []
    assert events(live, DamageApplied) != []


def test_a_slotless_spell_is_free_of_the_list_only_without_a_slot() -> None:
    # SRD 5.2 Gift of the Depths: "You can also cast Water Breathing once without expending a
    # spell slot." It prepares nothing.
    warlock = pc(
        class_slug="warlock",
        character_level=5,
        pact_slots={3: 2},
        spells_prepared=[],
        slotless_casts=("water-breathing",),
    )
    handle, live = start([warlock], seed=1)
    _cast(handle, "water-breathing", target_id=HERO)
    assert _cast_ids(live) == ["water-breathing"]
    monster_turn(handle)
    _cast(handle, "water-breathing", target_id=HERO)
    assert _refusals(live) == ["spell_not_prepared"]
    assert live.pact_slots_by_entity[HERO] == {3: 2}


def test_a_slotless_spell_that_is_prepared_is_cast_with_slots_too() -> None:
    # SRD 5.2 Magic Initiate: "You always have that spell prepared", which
    # ``build_party_member`` puts in the list.
    handle, live = _hero(spells_prepared=["magic-missile"], slotless_casts=("magic-missile",))
    _cast(handle, "magic-missile")
    assert live.spell_slots_by_entity[HERO] == {1: 4, 2: 3}
    monster_turn(handle)
    _cast(handle, "magic-missile")
    assert live.spell_slots_by_entity[HERO] == {1: 3, 2: 3}
    assert _refusals(live) == []


def test_an_at_will_cast_is_free_of_the_list_and_an_upcast_is_not() -> None:
    # SRD 5.2 Armor of Shadows: "You can cast *Mage Armor* on yourself without expending a
    # spell slot." It prepares nothing.
    handle, live = _hero(spells_prepared=[], at_will_casts=("mage-armor",))
    _cast(handle, "mage-armor", slot_level=2, target_id=HERO)
    assert _refusals(live) == ["spell_not_prepared"]
    _cast(handle, "mage-armor", target_id=HERO)
    assert _cast_ids(live) == ["mage-armor"]


def test_a_mark_that_can_move_is_the_spell_already_cast() -> None:
    handle, live = start(
        [pc(class_slug="ranger", spells_prepared=["hunters-mark"], spell_slots={1: 1})],
        seed=1,
        encounter=[foe(hp_current=1, hp_max=1), foe(entity_id="mon:other", zone_id=cell_id(0, 1))],
    )
    _cast(handle, "hunters-mark")
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    monster_turn(handle)
    monster_turn(handle)
    live.spells_prepared_by_entity[HERO] = []
    _cast(handle, "hunters-mark", target_id="mon:other")
    assert _refusals(live) == []
    assert _cast_ids(live) == ["hunters-mark", "hunters-mark"]


# ── Ready, Reactions and spells that follow a hit ────────────────────────────


def _ready(handle: CombatHandle, spell_id: str) -> None:
    act(handle, HERO, intent_type="ready", spell_id=spell_id, reaction_trigger="hit_by_attack")


def test_an_unprepared_spell_cannot_be_readied() -> None:
    handle, live = _hero(spells_prepared=[])
    _ready(handle, "shield")
    assert _refusals(live) == ["spell_not_prepared"]
    assert live.pending_reactions == []
    _nothing_spent(live)


def test_a_prepared_spell_is_readied_and_fires() -> None:
    handle, live = _hero(spells_prepared=["shield"])
    _ready(handle, "shield")
    monster_turn(handle)
    assert [e.reaction_name for e in events(live, ReactionTriggered)] == ["shield"]


def test_shield_is_offered_only_when_prepared() -> None:
    offers, _, live = _fight("wolf", 11, wizard=_wizard(spells_prepared=[]))
    assert offers == []
    assert events(live, ReactionTriggered) == []
    offers, _, _ = _fight("wolf", 11, wizard=_wizard(spells_prepared=["shield"]))
    assert [offer.spell_id for offer in offers] == ["shield"]


def test_a_prepared_reaction_need_not_be_in_the_known_list() -> None:
    wizard = _wizard(spells_known=[], spells_prepared=["shield"])
    offers, _, _ = _fight("wolf", 11, wizard=wizard)
    assert [offer.spell_id for offer in offers] == ["shield"]


@pytest.mark.parametrize(("spent", "offered"), [(0, [None]), (1, [])])
def test_an_unprepared_slotless_reaction_is_offered_only_without_a_slot(
    spent: int, offered: list[int | None]
) -> None:
    wizard = _wizard(
        spells_prepared=[],
        slotless_casts=("shield",),
        custom_counters={f"{SLOTLESS_CAST_COUNTER_PREFIX}shield": {"spent": spent}},
    )
    offers, _, _ = _fight("wolf", 11, wizard=wizard)
    assert [offer.slot_level for offer in offers] == offered


def _counterspell_offers(prepared: list[str]) -> list[ReactionOffer]:
    offers: list[ReactionOffer] = []

    def choose(offer: ReactionOffer) -> bool:
        offers.append(offer)
        return False

    with rng_factory(_d20s(15)):
        handle, _ = start(
            [_wizard(spells_prepared=prepared)],
            seed=1,
            encounter=[foe(monster_template_slug="mage")],
            choose_reaction=choose,
        )
    act(handle, WIZ, intent_type="pass")
    monster_turn(handle)
    return offers


def test_counterspell_is_offered_only_when_prepared() -> None:
    assert [o.spell_id for o in _counterspell_offers(["counterspell"])] == ["counterspell"]
    assert _counterspell_offers([]) == []


@pytest.mark.parametrize(
    ("known", "prepared", "follows"),
    [
        (["divine-smite"], ["divine-smite"], True),
        ([], ["divine-smite"], True),
        (["divine-smite"], [], False),
    ],
)
def test_a_smite_keeps_the_turn_only_when_prepared(
    known: list[str], prepared: list[str], follows: bool
) -> None:
    paladin = pc(
        class_slug="paladin",
        strength=16,
        spell_slots={1: 2},
        spells_known=known,
        spells_prepared=prepared,
    )
    handle, live = start([paladin], seed=1)
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert (events(live, TurnEnded) == []) is follows
    if follows:
        _cast(handle, "divine-smite")
        assert _cast_ids(live) == ["divine-smite"]


@pytest.mark.parametrize("field", ["slotless_casts", "at_will_casts"])
def test_a_smite_that_needs_no_entry_keeps_the_turn(field: str) -> None:
    paladin = pc(
        class_slug="paladin",
        strength=16,
        spells_known=[],
        spells_prepared=[],
        **{field: ("divine-smite",)},
    )
    handle, live = start([paladin], seed=1)
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert events(live, TurnEnded) == []
    _cast(handle, "divine-smite")
    assert _cast_ids(live) == ["divine-smite"]


# ── carrying the list ────────────────────────────────────────────────────────


def test_the_view_and_a_thawed_combat_keep_the_list() -> None:
    handle, _ = _hero(spells_prepared=[])
    assert get_live(handle).spells_prepared_by_entity == {HERO: []}
    drain_pending_events(handle)
    thawed = thaw_combat(freeze_combat(handle))
    _cast(thawed, "magic-missile")
    assert _refusals(_get_live(thawed)) == ["spell_not_prepared"]


def _built(**instance: Any) -> PartyMemberSpec:
    spec = make_build_spec(
        class_slug="fighter",
        species_slug="dwarf",
        background_slug="acolyte",
        selected_choices=("magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt",),
    )
    return build_party_member(
        spec,
        CombatInstance(entity_id=HERO, name="Hero", zone_id=cell_id(0, 0), **instance),
        loader=LOADER,
    )


def test_a_built_member_has_a_list_only_when_the_instance_does() -> None:
    assert _built().spells_prepared is None


def test_a_built_member_has_magic_initiates_spells_prepared() -> None:
    member = _built(spells_prepared=("bless",))
    assert member.spells_prepared == ["bless", "guidance", "sacred-flame", "guiding-bolt"]
    assert _built(spells_prepared=("guiding-bolt",)).spells_prepared == [
        "guiding-bolt",
        "guidance",
        "sacred-flame",
    ]
