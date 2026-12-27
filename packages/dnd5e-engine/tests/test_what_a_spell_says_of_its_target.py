"""Whom a spell or item can affect, whose save its text settles, and what ends or comes with
it later: rules that the dataset has in words alone, played in real fights."""

from __future__ import annotations

import html
import re
from typing import Any

import pytest

from dnd5e_engine import EffectSource, unread_changes
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    ConcentrationCheck,
    ConditionApplied,
    DamageApplied,
    Death,
    EffectExpired,
    SaveRolled,
    SpellCast,
    TempHpApplied,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spell_clauses import NOT_ON_THE_UNWILLING, ONLY_ON, save_clause
from dnd5e_engine.types.effects import ActiveEffect
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

LOADER = get_lib_loader()
HERO, FOE = "char:hero", "mon:foe"
TYPES = (
    "aberration",
    "beast",
    "celestial",
    "construct",
    "dragon",
    "elemental",
    "fey",
    "fiend",
    "giant",
    "humanoid",
    "monstrosity",
    "ooze",
    "plant",
    "undead",
)
SLOTS = dict.fromkeys(range(1, 10), 2)


def caster(*spells: str, **fields: Any) -> Any:
    known: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 20,
        "intelligence": 20,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": list(spells),
        "spell_slots": SLOTS,
    }
    return pc(**(known | fields))


def cast(spell: str, *, seed: int = 1, target: str = FOE, party: Any = None, **of_foe: Any) -> Any:
    level = LOADER.get_spell(spell).level or None
    handle, live = start(party or [caster(spell)], seed=seed, encounter=[foe(**of_foe)])
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=target, slot_level=level)
    return handle, live


def refused(live: Any) -> list[str]:
    return [e.reason for e in events(live, CastFailed)]


def text(slug: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(LOADER.get_spell(slug).description))


@pytest.mark.parametrize("slug", sorted(set(ONLY_ON) & set(LOADER.list_slugs("spells"))))
def test_a_spell_for_one_type_is_refused_on_any_other(slug: str) -> None:
    for kind in TYPES:
        _, live = cast(slug, creature_type=kind)
        if kind in ONLY_ON[slug]:
            assert "target_invalid" not in refused(live), (slug, kind)
        else:
            assert refused(live) == ["target_invalid"], (slug, kind)
            assert not events(live, SpellCast)


def test_every_spell_that_asks_for_one_type_is_known() -> None:
    """ "One Humanoid you can see", "Target a Beast", "Each Humanoid in a 20-foot-radius Sphere":
    a new such spell in the data has to join ``ONLY_ON``."""
    named = re.compile(
        r"^(?:You attempt to charm |Choose |Target |One |Each |A (?:Tiny )?)+(?:an? )?"
        r"(Humanoid|Beast|Undead|Fiend|Construct|Plant)\b"
    )
    found = {s for s in LOADER.list_slugs("spells") if named.match(text(s))}
    assert found <= set(ONLY_ON)
    assert {"hold-person", "dominate-beast", "calm-emotions", "animal-messenger"} <= found


def test_no_enemy_is_willing() -> None:
    for slug in NOT_ON_THE_UNWILLING:
        assert "willing" in text(slug)
        _, live = cast(slug)
        assert refused(live) == ["target_invalid"], slug
        assert not events(live, SpellCast), slug


@pytest.mark.parametrize(
    ("slug", "fields", "succeeds"),
    [
        ("blight", {"creature_type": "plant"}, False),
        ("flesh-to-stone", {"creature_type": "construct"}, True),
        ("sleep", {"condition_immunities": ["exhaustion"]}, True),
        ("enthrall", {}, True),
    ],
)
def test_a_save_the_text_settles_takes_no_die(
    slug: str, fields: dict[str, Any], succeeds: bool
) -> None:
    for seed in range(6):
        _, live = cast(slug, seed=seed, **fields)
        [save] = events(live, SaveRolled)
        assert (save.natural, save.succeeded) == (None, succeeds), (slug, seed)
        assert save.causes


@pytest.mark.parametrize(
    ("slug", "kind", "mode"),
    [
        ("shatter", "construct", "disadvantage"),
        ("charm-person", "humanoid", "advantage"),
        ("charm-monster", "ooze", "advantage"),
        ("dominate-beast", "beast", "advantage"),
        ("dominate-person", "humanoid", "advantage"),
        ("dominate-monster", "dragon", "advantage"),
    ],
)
def test_who_is_fought_or_built_saves_another_way(slug: str, kind: str, mode: str) -> None:
    _, live = cast(slug, creature_type=kind)
    [save] = [e for e in events(live, SaveRolled) if e.target_id == FOE]
    assert save.advantage == mode
    assert save.causes


def test_an_elf_does_not_fall_asleep() -> None:
    """No stat block here casts Sleep at a hero, so the elf's clause is read alone."""
    party = [pc("char:elf", species_slug="elf-high-elf"), pc("char:dwarf", species_slug="dwarf")]
    _, live = start(party, seed=1)
    elf, dwarf = combatant(live, "char:elf"), combatant(live, "char:dwarf")
    assert save_clause("sleep", elf, fought=True) == ("succeeds", "Elf")
    assert save_clause("sleep", dwarf, fought=True) is None


def test_a_word_kills_by_the_hit_points_left() -> None:
    """SRD 5.2 Power Word Kill, Power Word Stun and Divine Word."""
    _, live = cast("power-word-kill", hp_current=100)
    assert [(e.target_id, e.reason) for e in events(live, Death)] == [(FOE, "instant_kill")]
    assert live.deaths_recorded[-1].killer_id == HERO
    assert not events(live, DamageApplied)
    _, live = cast("power-word-kill", hp_current=101)
    assert not events(live, Death)
    assert [e.damage_type for e in events(live, DamageApplied)] == ["psychic"]

    for hp, stunned in ((150, True), (151, False)):
        _, live = cast("power-word-stun", hp_current=hp)
        assert ("stunned" in [e.condition for e in events(live, ConditionApplied)]) is stunned
        assert len(live.active_effects[FOE]) == 1

    bands = {
        20: "dead",
        21: {"blinded", "deafened", "stunned"},
        31: {"blinded", "deafened"},
        41: {"deafened"},
        51: set(),
    }
    for hp, result in bands.items():
        for seed in range(30):
            _, live = cast("divine-word", seed=seed, hp_current=hp)
            [save] = events(live, SaveRolled)
            if not save.succeeded:
                break
        if result == "dead":
            assert [e.target_id for e in events(live, Death)] == [FOE]
        else:
            assert {e.condition for e in events(live, ConditionApplied)} == result, hp


def test_death_ward_negates_a_death_without_damage() -> None:
    ward = ActiveEffect(
        id="ward",
        name="Death Ward",
        target_id=FOE,
        origin=f"cast:ward:{FOE}",
        source=EffectSource(kind="spell", id="death-ward", name="Death Ward"),
    )
    handle, live = start(
        [caster("power-word-kill")], seed=1, encounter=[foe(hp_current=50)], active_effects=[ward]
    )
    word = {"intent_type": "cast_spell", "spell_id": "power-word-kill", "slot_level": 9}
    act(handle, HERO, **word, target_id=FOE)
    assert not events(live, Death)
    assert [e.reason for e in events(live, EffectExpired)] == ["expended"]


def test_invisibility_ends_once_its_bearer_acts() -> None:
    """ "The spell ends early immediately after the target makes an attack roll, deals damage,
    or casts a spell"; Greater Invisibility doesn't."""
    for slug, stays in (("invisibility", False), ("greater-invisibility", True)):
        for deed in (
            {"intent_type": "attack", "weapon_id": "dagger"},
            {"intent_type": "cast_spell", "spell_id": "fire-bolt"},
            {"intent_type": "cast_spell", "spell_id": "sacred-flame"},
        ):
            party = [caster(slug, "fire-bolt", "sacred-flame", equipment=("dagger",))]
            handle, live = cast(slug, party=party, target=HERO)
            assert live.active_effects[HERO]
            monster_turn(handle)
            before = len(events(live, AttackRolled))
            act(handle, HERO, **deed, target_id=FOE)
            unseen = [e for e in events(live, AttackRolled)[before:] if e.attacker_id == HERO]
            assert all(e.advantage == "advantage" for e in unseen), (slug, deed)
            names = [e.name for e in live.active_effects.get(HERO, [])]
            assert ("Invisible" in names) is stays, (slug, deed)


def test_a_trait_with_the_name_of_the_spell_has_no_end() -> None:
    """The Invisible Stalker "has the Invisible condition", whatever it does."""
    trait = ActiveEffect(
        id="effect:invisibility",
        name="Invisibility",
        origin=f"action:invisibility:{HERO}",
        target_id=HERO,
        statuses={"invisible"},
        source=EffectSource(kind="feature", id="invisibility", name="Invisibility"),
    )
    hero = pc(class_slug="fighter", character_level=5, equipment=("longsword",))
    handle, live = start([hero], seed=1, active_effects=[trait])
    for _ in range(2):
        act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert [e.advantage for e in events(live, AttackRolled)] == ["advantage"] * 2
    assert not events(live, EffectExpired)


@pytest.mark.parametrize("deed", ["attack", "bless", "invisibility"])
def test_the_concentration_on_invisibility_ends_with_it(deed: str) -> None:
    """ "The spell ends early": nothing is left to concentrate on, but for the spell that was
    cast in its stead."""
    party = [caster("invisibility", "bless", equipment=("dagger",), ac=1, constitution=30)]
    handle, live = cast("invisibility", party=party, target=HERO)
    monster_turn(handle)
    assert HERO in live.concentration_chain
    checks = len(events(live, ConcentrationCheck))
    if deed == "attack":
        act(handle, HERO, intent_type="attack", weapon_id="dagger", target_id=FOE)
        assert HERO not in live.concentration_chain
        assert combatant(live).concentration_effect_id is None
        hurt = len(events(live, DamageApplied))
        act(handle, HERO, intent_type="pass")
        for _ in range(4):
            monster_turn(handle)
            act(handle, HERO, intent_type="pass")
        assert len(events(live, DamageApplied)) > hurt
        assert len(events(live, ConcentrationCheck)) == checks
        return
    level = LOADER.get_spell(deed).level
    act(handle, HERO, intent_type="cast_spell", spell_id=deed, target_id=HERO, slot_level=level)
    held = live.concentration_chain[HERO]
    [effect] = [e for e in live.active_effects[HERO] if (HERO, e.id, e.origin) in held]
    assert effect.source is not None
    assert effect.source.id == deed


def test_invisibility_on_several_ends_for_the_one_who_acts() -> None:
    friend = pc("char:friend", initiative=15, equipment=("dagger",), zone_id="1,1")
    handle, live = start([caster("invisibility"), friend], seed=1)
    spell = {"intent_type": "cast_spell", "spell_id": "invisibility", "slot_level": 3}
    act(handle, HERO, **spell, target_ids=[HERO, "char:friend"])
    act(handle, "char:friend", intent_type="attack", weapon_id="dagger", target_id=FOE)
    assert not live.active_effects.get("char:friend")
    assert [target for target, *_ in live.concentration_chain[HERO]] == [HERO]


def _bears(slug: str, bearer: str) -> ActiveEffect:
    return ActiveEffect(
        id="lit",
        name="Lit",
        target_id=bearer,
        origin=f"cast:lit:{HERO}",
        source=EffectSource(kind="spell", id=slug, name=slug),
    )


def _is(condition: str, bearer: str) -> ActiveEffect:
    return ActiveEffect(
        id=condition,
        name=condition.title(),
        target_id=bearer,
        origin=f"cast:{condition}:{bearer}",
        statuses={condition},
    )


def _swings(*effects: ActiveEffect) -> list[str]:
    """How a hero's attack roll and the foe's are made under ``effects``."""
    hero = pc(class_slug="fighter", strength=16, character_level=5, equipment=("greatsword",))
    handle, live = start([hero], seed=1, active_effects=list(effects))
    act(handle, HERO, intent_type="attack", weapon_id="greatsword", target_id=FOE)
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    return [e.advantage for e in events(live, AttackRolled)]


@pytest.mark.parametrize(
    ("slug", "seen", "blind"),
    [
        ("faerie-fire", "advantage", "disadvantage"),
        ("shining-smite", "advantage", "normal"),
        ("starry-wisp", "normal", "disadvantage"),
    ],
)
def test_who_is_lit_up_is_easier_to_hit(slug: str, seen: str, blind: str) -> None:
    """Also when Invisible, which gives its bearer nothing then. Faerie Fire alone asks that
    "the attacker can see it"."""
    lit = _bears(slug, FOE)
    assert _swings(lit) == [seen, "normal"]
    assert _swings(_is("invisible", FOE)) == ["disadvantage", "advantage"]
    assert _swings(_is("invisible", FOE), lit) == [seen, "normal"]
    assert _swings(_is("blinded", HERO), lit)[0] == blind


@pytest.mark.parametrize("slug", ["shining-smite", "starry-wisp"])
def test_the_light_of_a_spell_that_was_cast_shows_the_invisible(slug: str) -> None:
    party = [caster(slug, equipment=("dagger",), class_slug="paladin")]
    handle, live = start(party, seed=2, active_effects=[_is("invisible", FOE)])
    if slug == "shining-smite":
        act(handle, HERO, intent_type="attack", weapon_id="dagger", target_id=FOE)
    level = LOADER.get_spell(slug).level or None
    act(handle, HERO, intent_type="cast_spell", spell_id=slug, target_id=FOE, slot_level=level)
    [lit] = [e for e in live.active_effects[FOE] if e.source and e.source.id == slug]
    assert not unread_changes(lit)
    if slug == "shining-smite":
        act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    act(handle, HERO, intent_type="attack", weapon_id="dagger", target_id=FOE)
    modes = [e.advantage for e in events(live, AttackRolled) if e.attacker_id == HERO]
    assert modes[0] == "disadvantage"
    assert modes[-1] == ("advantage" if slug == "shining-smite" else "normal")


def test_heroism_gives_its_hit_points_at_the_start_of_each_turn() -> None:
    handle, live = cast("heroism", target=HERO, party=[caster("heroism", ac=40)])
    assert not events(live, TempHpApplied)
    for turn in (1, 2):
        monster_turn(handle)
        assert [(e.target_id, e.amount) for e in events(live, TempHpApplied)] == [(HERO, 5)] * turn
        act(handle, HERO, intent_type="pass")


def test_ray_of_sickness_poisons_until_its_casters_next_turn_ends() -> None:
    handle, live = cast("ray-of-sickness")
    assert [e.condition for e in events(live, ConditionApplied)] == ["poisoned"]
    monster_turn(handle)
    assert live.active_effects[FOE]
    act(handle, HERO, intent_type="pass")
    assert not live.active_effects.get(FOE)


def test_a_monster_casts_nothing_at_whom_it_cannot_affect() -> None:
    """The Dryad's Animal Friendship is for Beasts, and no hero is one."""
    for seed in range(12):
        dryad = foe(monster_template_slug="dryad", hp_current=22, hp_max=22, ac=16)
        handle, live = start([pc(initiative=30)], seed=seed, encounter=[dryad])
        for _ in range(3):
            act(handle, HERO, intent_type="pass")
            monster_turn(handle)
        assert "animal-friendship" not in [e.spell_id for e in events(live, SpellCast)]


def test_holy_water_is_for_fiends_and_the_undead() -> None:
    for kind in ("humanoid", "undead", "fiend"):
        handle, live = start(
            [pc(equipment=("holy-water",))], seed=1, encounter=[foe(creature_type=kind)]
        )
        act(handle, HERO, intent_type="use_item", item_id="holy-water", target_id=FOE)
        assert refused(live) == (["target_invalid"] if kind == "humanoid" else [])


@pytest.mark.parametrize("item", ["potion-of-invisibility", "dust-of-disappearance"])
def test_the_invisibility_of_an_item_ends_too(item: str) -> None:
    handle, live = start([pc(equipment=(item, "dagger"))], seed=1)
    act(handle, HERO, intent_type="use_item", item_id=item, target_id=HERO)
    assert "invisible" in live.active_conditions[HERO]
    # The Dust takes the action, the Potion a Bonus Action.
    if item == "dust-of-disappearance":
        monster_turn(handle)
    act(handle, HERO, intent_type="attack", weapon_id="dagger", target_id=FOE)
    assert "invisible" not in live.active_conditions[HERO]
