"""``creature.homebrew``: made items and monsters, and a stat block's numbers.

Every stat block of the dataset is seated in a fight, and each of its activities
is resolved in the context a fight builds for it. What the resolver rolls there
is what ``stat_block_numbers`` is expected to say.
"""

from __future__ import annotations

import asyncio
import random
from collections import defaultdict
from collections.abc import Iterator

import pytest
from dnd5e_srd_data import BundledAssetLoader, MemoryAssetLoader
from dnd5e_srd_data.schema.common import (
    Activity,
    AttackActivity,
    CastActivity,
    CheckActivity,
    DamageActivity,
    DamagePart,
    SaveActivity,
)
from dnd5e_srd_data.schema.item import ItemRarity
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import GridScene, PartyMemberSpec, cell_id, start_combat
from dnd5e_engine.activities.formula import MissingSpellcastingAbilityError
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.combat.effect_projection import hydration_payload
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.monster_acts import _resolve_monster_cast
from dnd5e_engine.combat.monster_planning import monster_attack_context, monster_cast_context
from dnd5e_engine.combat.roster import stat_block_athletics
from dnd5e_engine.creature.homebrew import (
    ActivityNumbers,
    DamageNumbers,
    DiceTerm,
    ForgeError,
    forge_item,
    forge_monster,
    stat_block_numbers,
    value_of,
)
from dnd5e_engine.events import AttackRolled, CheckRolled, CombatEvent, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.testing import registry
from dnd5e_engine.types.combat import Combatant

LOADER = BundledAssetLoader()
MONSTERS: list[Monster] = [
    monster for slug in LOADER.list_slugs("monsters") if (monster := LOADER.get_monster(slug))
]


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


class _Loaded(random.Random):
    """A d20 shows ``d20``; every other die its lowest or its highest face."""

    def __init__(self, *, d20: int, high: bool) -> None:
        super().__init__(0)
        self._d20 = d20
        self._high = high

    def randint(self, a: int, b: int) -> int:
        if b == 20:
            return self._d20
        return b if self._high else a


def _seat(monster: Monster) -> tuple[LiveCombat, Combatant, Combatant]:
    hero = PartyMemberSpec(
        entity_id="char:hero",
        name="Hero",
        initiative=20,
        hp_current=10_000,
        hp_max=10_000,
        zone_id=cell_id(0, 0),
    )
    member = forge_monster(monster, entity_id="mon:foe", name=monster.name, zone_id=cell_id(1, 0))
    handle = asyncio.run(
        start_combat(
            session_id=f"homebrew-{monster.slug}",
            party=[hero],
            encounter=[member],
            grid_scene=GridScene(width=12, height=12),
            rng_seed=1,
        )
    ).handle
    live = registry[handle.handle_id]
    by_id = {c.entity_id: c for c in live.initiative}
    # An AC that every d20 of 10 meets, and scores that fail every save on a 1.
    target = by_id["char:hero"].model_copy(
        update={"ac": 1, "strength": 1, "dexterity": 1, "constitution": 1}
        | {"intelligence": 1, "wisdom": 1, "charisma": 1}
    )
    return live, by_id["mon:foe"], target


def _attack_events(
    live: LiveCombat,
    actor: Combatant,
    target: Combatant,
    activity: Activity,
    *,
    d20: int,
    high: bool,
) -> list[CombatEvent]:
    seen: list[CombatEvent] = []
    context = monster_attack_context(
        live,
        actor,
        [target],
        hydration_payload(live),
        rng=_Loaded(d20=d20, high=high),
        event_emitter=seen.append,
        out=ActOutput(),
    )
    resolve_activity(activity, context)
    return seen


def _dealt(events: list[CombatEvent]) -> dict[str, int]:
    dealt: defaultdict[str, int] = defaultdict(int)
    for event in events:
        if isinstance(event, DamageApplied) and event.amount:
            dealt[event.damage_type] += event.amount
    return dict(dealt)


def _stated(damage: tuple[DamageNumbers, ...], *, high: bool) -> dict[str, int]:
    stated: defaultdict[str, int] = defaultdict(int)
    for part in damage:
        dice = sum(term.count * (term.size if high else 1) for term in part.dice)
        stated[part.damage_types[0]] += dice + part.bonus
    return {kind: amount for kind, amount in stated.items() if amount > 0}


def _check_cast(
    live: LiveCombat,
    actor: Combatant,
    target: Combatant,
    activity: CastActivity,
    numbers: ActivityNumbers,
) -> None:
    spell = LOADER.get_spell_by_uuid(activity.spell.uuid)
    assert spell is not None, activity.spell.uuid
    context = monster_cast_context(
        live,
        actor,
        [target],
        activity,
        spell,
        hydration_payload(live),
        rng=random.Random(0),
        event_emitter=lambda _: None,
        out=ActOutput(),
    )
    assert numbers.to_hit == context.attack_bonus_override
    assert (numbers.save_dc, numbers.check_dc) == (context.spell_save_dc, None)


def _check_activity(
    live: LiveCombat,
    actor: Combatant,
    target: Combatant,
    activity: Activity,
    numbers: ActivityNumbers,
) -> None:
    if isinstance(activity, CastActivity):
        _check_cast(live, actor, target, activity, numbers)
        return
    d20 = 10 if isinstance(activity, AttackActivity) else 1
    for high in (False, True):
        try:
            events = _attack_events(live, actor, target, activity, d20=d20, high=high)
        except MissingSpellcastingAbilityError:
            # The DC is a summoner's, and nobody summoned this creature.
            assert (numbers.save_dc, numbers.check_dc) == (None, None)
            return
        if isinstance(activity, AttackActivity):
            [rolled] = [e for e in events if isinstance(e, AttackRolled)]
            assert numbers.to_hit == rolled.roll_total - d20
        if isinstance(activity, SaveActivity):
            [save] = [e for e in events if isinstance(e, SaveRolled)]
            assert (numbers.save_dc, save.succeeded) == (save.dc, False)
        if isinstance(activity, CheckActivity):
            [check] = [e for e in events if isinstance(e, CheckRolled)]
            assert numbers.check_dc == check.dc
        assert _stated(numbers.damage, high=high) == _dealt(events)


_NUMBERED = (AttackActivity, CastActivity, CheckActivity, DamageActivity, SaveActivity)


@pytest.mark.parametrize("monster", MONSTERS, ids=lambda monster: monster.slug)
def test_the_numbers_are_the_ones_the_fight_rolls_with(monster: Monster) -> None:
    live, actor, target = _seat(monster)
    found = stat_block_numbers(monster)
    activities = [
        activity
        for actions in (
            monster.special_abilities,
            monster.actions,
            monster.legendary_actions,
        )
        for action in actions
        for activity in action.activities
        if isinstance(activity, _NUMBERED)
    ]
    assert [n.activity_id for n in found.activities] == [a.id for a in activities]
    for activity, numbers in zip(activities, found.activities, strict=True):
        _check_activity(live, actor, target, activity, numbers)


def test_escape_dcs_are_the_ones_the_fight_sets() -> None:
    grapplers = 0
    for monster in MONSTERS:
        stated = stat_block_numbers(monster).escape_dcs
        if not stated:
            continue
        grapplers += 1
        live, actor, _ = _seat(monster)
        for action in [*monster.actions, *monster.legendary_actions]:
            if action.slug not in stated or action.outcome is None:
                continue
            [given] = [c for c in action.outcome.conditions if c.condition == "grappled"]
            expected = given.escape_dc or 10 + stat_block_athletics(live, actor)
            assert stated[action.slug] == expected, (monster.slug, action.slug)
    assert grapplers > 20


@pytest.mark.parametrize("printed", [None, 3, 4, 5, 6])
def test_a_made_grapplers_escape_dc_is_the_one_the_fight_sets(printed: int | None) -> None:
    """Strength 15 and a Proficiency Bonus of 2 make 2, 4 or 6; a made block may
    print any total."""
    crocodile = LOADER.get_monster("crocodile")
    assert crocodile is not None
    skills = crocodile.skills.model_copy(update={"athletics": printed})
    made = crocodile.model_copy(update={"skills": skills})
    set_lib_loader_for_tests(MemoryAssetLoader(monsters=[made]))
    live, actor, _ = _seat(made)
    assert stat_block_numbers(made).escape_dcs == {"bite": 10 + stat_block_athletics(live, actor)}


def test_a_stat_blocks_own_cast_keeps_the_casters_numbers() -> None:
    """A named difference between a stat block's cast and an item's: the fight does not
    read a fixed DC or attack bonus on the block's own (``spell.challenge``)."""
    mage = LOADER.get_monster("mage")
    fireball = LOADER.get_spell("fireball")
    assert mage is not None
    assert fireball is not None
    [(action, cast)] = [
        (action, activity)
        for action in mage.actions
        for activity in action.activities
        if isinstance(activity, CastActivity)
        and LOADER.get_spell_by_uuid(activity.spell.uuid) == fireball
    ]
    challenge = cast.spell.challenge.model_copy(update={"override": True, "attack": 12, "save": 20})
    fixed = cast.model_copy(
        update={"spell": cast.spell.model_copy(update={"challenge": challenge})}
    )
    made_action = action.model_copy(update={"activities": [fixed]})
    made = mage.model_copy(update={"actions": [made_action]})
    set_lib_loader_for_tests(MemoryAssetLoader(monsters=[made], spells=[fireball]))
    [stated] = [n for n in stat_block_numbers(made).activities if n.activity_id == fixed.id]
    live, actor, target = _seat(made)
    _resolve_monster_cast(live, actor, target, made_action, fixed, fireball)
    [save] = [event for event in live.event_log if isinstance(event, SaveRolled)]
    assert stated.save_dc == save.dc == 14


def test_a_stat_block_reads_as_it_prints() -> None:
    # SRD 5.2 Ogre, Greatclub: "Melee Attack Roll: +6 ... Hit: 13 (2d8 + 4) Bludgeoning damage."
    ogre = LOADER.get_monster("ogre")
    assert ogre is not None
    [club] = [n for n in stat_block_numbers(ogre).activities if n.action == "greatclub"]
    assert (club.to_hit, club.save_dc) == (6, None)
    assert club.damage == (DamageNumbers(("bludgeoning",), (DiceTerm(2, 8),), 4),)
    assert club.damage[0].average == 13


def test_the_printed_numbers_that_are_not_what_the_creature_rolls() -> None:
    """A named difference between the SRD 5.2 text and the engine:

    - Adult Bronze Dragon, Spellcasting: "spell save DC 17, +10 to hit with spell
      attacks", though 8 plus that bonus is 18.
    - Giant Frog, Bite: "5 (1d6 + 2) Piercing damage", with Strength and Dexterity +1.
    - Aboleth, Tentacle: "escape DC 14", where the dataset's check has 10 plus
      Athletics. The grapple itself has the printed DC.
    """
    dragon, frog, aboleth = (
        stat_block_numbers(monster)
        for slug in ("adult-bronze-dragon", "giant-frog", "aboleth")
        if (monster := LOADER.get_monster(slug)) is not None
    )
    spells = {
        (n.to_hit, n.save_dc)
        for n in dragon.activities
        if n.action in ("spellcasting", "guiding-light")
    }
    assert spells == {(10, 18)}
    [bite] = [n for n in frog.activities if n.action == "bite" and n.to_hit is not None]
    assert [(part.bonus, part.average) for part in bite.damage] == [(1, 4)]
    checks = [n.check_dc for n in aboleth.activities if n.check_dc is not None]
    assert (checks, aboleth.escape_dcs) == ([15], {"tentacle": 14})


def test_a_monster_enters_a_fight_with_its_own_hit_points_and_speed() -> None:
    dragon = LOADER.get_monster("adult-red-dragon")
    assert dragon is not None
    member = forge_monster(dragon, entity_id="mon:one", name="Ash", zone_id=cell_id(2, 2))
    assert (member.entity_id, member.name, member.side) == ("mon:one", "Ash", "encounter")
    assert (member.hp_current, member.hp_max, member.initiative) == (dragon.hp, dragon.hp, None)
    assert member.monster_template_slug == "adult-red-dragon"
    assert member.base_speed == dragon.movement.fly
    assert member.damage_immunities == ["fire"]


def test_a_forged_weapon_keeps_its_base_damage() -> None:
    longsword = LOADER.get_weapon("longsword")
    assert longsword is not None
    cold = DamagePart(dice="1d6", damage_type="cold")
    made = forge_item(name="Frost Brand", base=longsword, bonus=1, extra_damage=cold)
    assert (made.slug, made.name, made.magical_bonus) == ("hb-frost-brand", "Frost Brand", 1)
    assert made.damage_parts == [*longsword.damage_parts, cold]
    assert made.cost_gp == longsword.cost_gp
    assert forge_item(name="../../evil", base=longsword).slug == "hb-evil"


@pytest.mark.parametrize(
    ("name", "bonus", "extra"),
    [
        ("///", 0, None),
        ("Cursed", -1, None),
        ("Odd", 0, DamagePart(dice="lots", damage_type="cold")),
        ("Endless", 0, DamagePart(dice="999999999d6", damage_type="cold")),
        ("Vast", 0, DamagePart(dice="1d999999999", damage_type="cold")),
        ("Weightless", 0, DamagePart(dice="0d6", damage_type="cold")),
        ("Odd", 0, DamagePart(dice="1d6", damage_type="coldish")),
    ],
)
def test_a_recipe_that_makes_no_weapon_is_refused(
    name: str, bonus: int, extra: DamagePart | None
) -> None:
    longsword = LOADER.get_weapon("longsword")
    assert longsword is not None
    with pytest.raises(ForgeError):
        forge_item(name=name, base=longsword, bonus=bonus, extra_damage=extra)


def test_a_magic_item_is_worth_what_the_table_says() -> None:
    # SRD 5.2 Magic Item Rarities and Values: "Common | 100 GP ... Legendary |
    # 200,000 GP / Artifact | Priceless", and "Halve the value for a consumable item".
    assert [value_of(rarity, consumable=False) for rarity in ItemRarity] == [
        100,
        400,
        4_000,
        40_000,
        200_000,
        None,
    ]
    assert value_of(ItemRarity.RARE, consumable=True) == 2_000
    assert value_of(ItemRarity.ARTIFACT, consumable=True) is None
