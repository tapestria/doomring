"""Spells of an hour or longer that are cast before a fight and count in it.

SRD 5.2 gives each of them its hours, and the server has no clock: a Short Rest counts as one
hour, a Long Rest ends them, and the game master ends one by its name.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from dnd5e_engine import unread_changes
from dnd5e_engine.activities.effects import passive_effect_to_active_effect
from dnd5e_engine.types.effects import EffectSource

from glitnir_mcp import lasting, srd
from tests.conftest import BROM, Player
from tests.test_told_in_a_fight import BY_HAND, Dice, cast, caster, no_cast, turn_of

SPELLS = (
    "aid",
    "barkskin",
    "death ward",
    "longstrider",
    "mage armor",
    "protection from energy",
    "protection from poison",
    "stoneskin",
)
# 44 Hit Points, Armor Class 12, Speed 30 ft.
MIRA = caster(*SPELLS, "haste", class_levels={"wizard": 7})
WARLOCK = {
    **MIRA,
    "name": "Vex",
    "class_levels": {"warlock": 5},
    "subclass": "fiend",
    "spells": ["hellish-rebuke"],
    "choices": ["armor-of-shadows"],
}


async def before(player: Player, spell: str, **rest: Any) -> str:
    return await player.play("cast_or_use", character="Mira", spell=spell, **rest)


async def not_before(player: Player, spell: str, **rest: Any) -> str:
    return await player.denied("cast_or_use", character="Mira", spell=spell, **rest)


async def fight(player: Player, *foes: str, **rest: Any) -> str:
    rest = {"map": "open-field", **rest}
    return await player.play("start_fight", monsters=list(foes or ["ogre"]), **rest)


async def row(player: Player, name: str) -> str:
    """The first line of a character's sheet."""
    text = await player.play("get_campaign")
    return next(line for line in text.splitlines() if line.startswith(f"{name}: "))


async def still_on(player: Player) -> list[str]:
    text = await player.play("get_campaign")
    return re.findall(r"^- (.+ on .+): cast by", text, re.MULTILINE)


# ── what each does in the next fight ─────────────────────────────────────────


async def test_mage_armor_counts_on_the_sheet_and_against_blows(player: Player, dice: Dice) -> None:
    await player.begin(MIRA)
    text = await before(player, "mage armor")
    assert "Mage Armor on Mira (AC 15)" in text
    assert "'end Mage Armor'" in text
    assert "a Long Rest ends every such spell" in text
    assert "a fight starts without it" not in text
    assert "AC 15" in await row(player, "Mira")
    rolls: dict[int, str] = {}
    for seed in range(1, 25):
        dice(seed)
        text = await fight(player, *["goblin warrior"] * 4, distance_ft=5)
        assert "Spells from before the fight that count in it: Mage Armor on Mira." in text
        text += await player.play("end_fight")
        assert "count in the next fight too: Mage Armor on Mira." in text
        found = re.findall(r"attacks Mira: rolls (\d+), (hits|misses)", text)
        rolls |= {int(total): outcome for total, outcome in found}
        await player.play("change_hp", character="Mira", kind="healing", amount="99")
    assert {rolls[total] for total in rolls if total < 15} == {"misses"}
    assert {12, 13, 14} & rolls.keys()
    assert {rolls[total] for total in rolls if total >= 15} == {"hits"}


async def test_longstrider_is_ten_feet_more(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA)
    assert "Longstrider on Mira (Speed 40 ft)" in await before(player, "longstrider")
    await fight(player)
    assert "40 ft of movement" in await turn_of(player, "Mira")


async def test_barkskin_is_an_armor_class_of_17(player: Player) -> None:
    await player.begin(MIRA)
    assert "Barkskin on Mira (AC 17)" in await before(player, "barkskin")


async def test_death_ward_holds_at_one_hit_point_once(player: Player, dice: Dice) -> None:
    await player.begin(MIRA, BROM)
    await before(player, "Death Ward on Mira")
    await player.play("change_hp", character="Mira", kind="damage", amount="43")
    dice(1)
    text = await fight(player, "ogre", "ogre", "ogre", characters=["Mira"], distance_ft=5)
    for _ in range(6):
        if "Death Ward keeps Mira at 1 Hit Point, and ends." in text:
            break
        text = await player.play("fight_action", action="end_turn")
    story = text.partition("Death Ward keeps Mira at 1 Hit Point, and ends.")
    assert story[1]
    assert "falls unconscious" not in story[0]
    assert "overkill" not in story[0]
    assert await still_on(player) == []


@pytest.mark.parametrize("amount", ["60", "200"])
async def test_death_ward_holds_outside_a_fight_too(player: Player, amount: str) -> None:
    """ "The first time the target would drop to 0 Hit Points [...] the target instead drops to 1
    Hit Point, and the spell ends"."""
    await player.begin(MIRA, BROM)
    await player.play("save_npc", name="Tomas Reed", stat_block="guard", attitude="friendly")
    blow = {"kind": "damage", "amount": amount}
    for name in ("Brom", "Tomas Reed"):
        await player.play("take_rest", kind="long")
        await before(player, f"Death Ward on {name}")
        text = await player.play("change_hp", character=name, kind="damage", amount="1")
        assert "Death Ward" not in text
        text = await player.play("change_hp", character=name, **blow)
        assert f"Death Ward keeps {name} at 1 HP, and ends. Now 1/" in text
        assert await still_on(player) == []
        text = await player.play("change_hp", character=name, kind="damage", amount="5")
        assert "drops to 0 HP" in text


async def test_an_npcs_spells_resist_outside_a_fight(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("save_npc", name="Tomas Reed", stat_block="guard", attitude="friendly")
    await before(player, "Stoneskin on Tomas Reed")
    blow = {"character": "Tomas Reed", "kind": "damage", "amount": "8"}
    text = await player.play("change_hp", **blow, damage_type="slashing")
    assert "takes 4 slashing damage" in text
    assert "halved by Resistance" in text


@pytest.mark.parametrize(
    ("worn", "attuned", "changes", "expected"),
    [
        (["shield"], [], {}, 15),  # a Wizard has no training with it
        (["shield"], [], {"class_levels": {"cleric": 7}, "subclass": "life"}, 17),
        (["cloak of protection"], ["cloak of protection"], {}, 16),
        (["bracers of defense"], ["bracers of defense"], {}, 17),
    ],
)
async def test_what_lies_on_the_base_armor_class_stays_on_mage_armor(
    player: Player,
    dice: Dice,
    worn: list[str],
    attuned: list[str],
    changes: dict[str, Any],
    expected: int,
) -> None:
    """ "the target's base AC becomes 13 plus its Dexterity modifier", on the sheet and against
    each blow."""
    await player.begin(MIRA | changes)
    await player.play(
        "change_inventory",
        character="Mira",
        gain=dict.fromkeys(worn, 1),
        wear=[w for w in worn if w == "shield"],
        attuned_items=attuned,
    )
    await before(player, "Mage Armor on Mira")
    assert f"AC {expected}" in await row(player, "Mira")
    rolls: dict[int, str] = {}
    for seed in range(1, 40):
        dice(seed)
        text = await fight(player, *["goblin warrior"] * 4, distance_ft=5)
        text += await player.play("end_fight")
        found = re.findall(r"attacks Mira: rolls (\d+), (hits|misses)", text)
        rolls |= {int(total): outcome for total, outcome in found if int(total) < 24}
        await player.play("change_hp", character="Mira", kind="healing", amount="99")
    assert {rolls[total] for total in rolls if total < expected} == {"misses"}
    assert {expected - 1, expected - 2} & rolls.keys()
    assert {rolls[total] for total in rolls if total >= expected} == {"hits"}


@pytest.mark.parametrize(
    ("spell", "foe", "hurt"),
    [("stoneskin", "goblin warrior", "slashing"), ("protection from energy fire", "imp", "")],
)
async def test_resistance_from_before_counts(
    player: Player, dice: Dice, spell: str, foe: str, hurt: str
) -> None:
    await player.begin(MIRA)
    await before(player, spell)
    sheet = await player.play("get_campaign")
    kinds = hurt or "fire"
    assert kinds in re.findall(r"Resistant to: (.*)", sheet)[0]
    if not hurt:
        text = await player.play(
            "change_hp", character="Mira", kind="damage", amount="9", damage_type="fire"
        )
        assert "takes 4 fire damage" in text
        return
    for seed in range(1, 9):
        dice(seed)
        text = await fight(player, foe, distance_ft=5) + await player.play("end_fight")
        if hits := re.findall(rf"{hurt} damage(.*)", text):
            assert all("Resistance" in hit for hit in hits)
            return
    raise AssertionError("no hit")


async def test_a_spell_cast_in_a_fight_goes_on_after_it(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA)
    await fight(player, distance_ft=60)
    await turn_of(player, "Mira")
    await cast(player, "mage armor", "Mira")
    assert "count in the next fight too: Mage Armor on Mira." in await player.play("end_fight")
    assert "AC 15" in await row(player, "Mira")
    assert "count in it: Mage Armor on Mira." in await fight(player)


async def test_a_cast_in_a_fight_has_its_hours_anew(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA)
    await before(player, "mage armor")
    for _ in range(6):
        await player.play("take_rest", kind="short")
    left = "Mage Armor on Mira: cast by Mira; at most {} hours left"
    assert left.format(2) in await player.play("get_campaign")
    await fight(player, distance_ft=60)
    await player.play("end_fight")
    # A fight is no time of theirs.
    assert left.format(2) in await player.play("get_campaign")
    await fight(player, distance_ft=60)
    await turn_of(player, "Mira")
    await cast(player, "mage armor", "Mira")
    await player.play("end_fight")
    assert left.format(8) in await player.play("get_campaign")


async def test_mage_armor_in_a_fight_is_refused_for_somebody_in_armor(
    player: Player, dice: Dice
) -> None:
    dice(4)
    await player.begin(MIRA, BROM)
    await fight(player, distance_ft=60)
    await turn_of(player, "Mira")
    whole = await player.play("get_campaign")
    said = await no_cast(player, "mage armor", "Brom")
    assert "Brom wears armor, and Mage Armor is for somebody who doesn't. Nothing was" in said
    assert await player.play("get_campaign") == whole


@pytest.mark.parametrize("spell", ["aid", "death ward", "mage armor", "stoneskin"])
async def test_cast_in_a_fight_they_leave_nothing_to_the_table(
    player: Player, dice: Dice, spell: str
) -> None:
    dice(4)
    await player.begin(MIRA)
    await fight(player, distance_ft=60)
    await turn_of(player, "Mira")
    text = await cast(player, spell, "Mira")
    assert "takes effect on Mira" in text
    assert BY_HAND not in text


# ── Aid ──────────────────────────────────────────────────────────────────────


async def test_aid_raises_the_maximum_through_two_fights(player: Player, dice: Dice) -> None:
    """Once: not again as a fight starts, and not lost as it ends."""
    dice(4)
    await player.begin(MIRA, BROM)
    await player.play("save_npc", name="Mother Hild", stat_block="priest", attitude="friendly")
    await player.play("change_hp", character="Brom", kind="damage", amount="10")
    text = await before(player, "Aid on Brom, Mira and Mother Hild")
    assert "Aid on Brom (39/49 HP), Mira (49/49 HP) and Mother Hild." in text
    assert "Nobody is healed yet" not in text
    for _ in range(2):
        text = await fight(player, allies=["Mother Hild"], distance_ft=60)
        assert "- Brom: 39/49 HP" in text
        assert "- Mira: 49/49 HP" in text
        assert "- Mother Hild: 43/43 HP" in text
        text = await player.play("end_fight")
        assert "39/49 HP" in text
        assert "count in the next fight too: Aid on Mira, Brom and Mother Hild." in text
    assert "43/43 HP" in await player.play("get_campaign", npc="Mother Hild")
    text = await player.play("cast_or_use", character="Mira", spell="end Aid")
    assert "Aid on Brom (now 39/44 HP)" in text
    assert "Aid on Mira (now 44/44 HP)" in text
    assert "38/38 HP" in await player.play("get_campaign", npc="Mother Hild")
    assert "44/44 HP" in await row(player, "Mira")


async def test_aid_twice_keeps_the_higher_and_heals_each_time(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="30")
    assert "(24/54 HP)" in await before(player, "aid", slot_level=3)
    assert "(29/54 HP)" in await before(player, "aid", slot_level=2)
    assert await still_on(player) == ["Aid on Mira"]


async def test_a_level_and_a_correction_leave_aid_as_it_is(player: Player) -> None:
    await player.begin(BROM, MIRA)
    await before(player, "Aid on Brom")
    await player.play("add_character", replaces="Brom", new_name="Bromm")
    assert "49/49 HP" in await row(player, "Bromm")
    await player.play("level_up", character="Bromm", choices=["asi:fighter:6:strength+2"])
    assert "57/57 HP" in await row(player, "Bromm")
    await player.play("add_character", replaces="Mira", new_name="Mirabel")
    assert "cast by Mirabel;" in await player.play("get_campaign")
    await player.play("cast_or_use", character="Mirabel", spell="end Aid")
    assert "52/52 HP" in await row(player, "Bromm")


async def test_an_npc_who_joins_the_party_keeps_the_spell(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("save_npc", name="Tomas Reed", stat_block="guard", attitude="friendly")
    await before(player, "Aid on Tomas Reed")
    tomas = {key: value for key, value in BROM.items() if key != "name"}
    await player.play("add_character", replaces="Tomas Reed", **tomas)
    assert "49/49 HP" in await row(player, "Tomas Reed")


# ── on whom ──────────────────────────────────────────────────────────────────


async def test_whoever_is_named_gets_it(player: Player) -> None:
    await player.begin(BROM, MIRA)
    await before(player, "Longstrider on Brom and herself", slot_level=2)
    assert await still_on(player) == ["Longstrider on Brom", "Longstrider on Mira"]


async def test_without_a_name_the_server_asks_and_spends_nothing(player: Player) -> None:
    await player.begin(MIRA, BROM)
    whole = await row(player, "Mira")
    said = await not_before(player, "longstrider")
    assert "On whom?" in said
    assert "one creature" in said
    assert "'Longstrider on Mira'" in said
    assert "A first name is enough." in said
    said = await not_before(player, "Longstrider on Mira and Brom")
    assert "one creature" in said
    assert "acid, cold, fire" in await not_before(player, "protection from energy on Brom")
    assert "Brom wears armor" in await not_before(player, "Mage Armor on Brom")
    assert "No character 'Nobody'" in await not_before(player, "Aid on Nobody")
    assert await row(player, "Mira") == whole
    # Everybody has room: nothing to ask.
    assert "Aid on Mira (49/49 HP) and Brom (49/49 HP)" in await before(player, "aid")
    # The only one without armor.
    assert "Mage Armor on Mira" in await before(player, "mage armor")


async def test_whole_names_that_are_too_long_are_told_of_first_names(player: Player) -> None:
    names = ["Bromwald Ironhand of the Hills", "Mirabel Underbough of Hollow"]
    await player.begin(MIRA, *(BROM | {"name": name} for name in names))
    said = await not_before(player, f"Protection from Poison on {' and '.join(names)}")
    assert "`spell` must have at most 80 characters. First names are enough" in said
    assert "First names" not in await not_before(player, "x" * 81)
    text = await before(player, "Aid on Bromwald, Mirabel and Mira")
    assert "Aid on" in text


async def test_armor_of_shadows_is_for_the_warlock_alone(player: Player) -> None:
    await player.begin(WARLOCK, MIRA)
    whole = await row(player, "Vex")
    for spell in ("mage armor", "mage armor on herself"):
        text = await player.play("cast_or_use", character="Vex", spell=spell)
        assert "Mage Armor on Vex (AC 15)" in text
    said = await player.denied("cast_or_use", character="Vex", spell="mage armor on Mira")
    assert "Vex can cast Mage Armor on themself alone" in said
    assert (await row(player, "Vex")).replace("AC 15", "AC 12") == whole


async def test_a_target_after_any_other_spell_is_read_over(player: Player) -> None:
    await player.begin(MIRA, BROM)
    text = await before(player, "Haste on Brom")
    assert "Mira casts Haste" in text
    assert "a fight starts without it" in text
    assert await still_on(player) == []


# ── how they end ─────────────────────────────────────────────────────────────


async def test_rests_are_the_only_clock(player: Player) -> None:
    await player.begin(MIRA)
    await before(player, "longstrider")
    await before(player, "aid")
    text = await player.play("take_rest", kind="short")
    assert "Their time is over: Longstrider on Mira." in text
    assert "Aid on Mira: cast by Mira; at most 7 hours left" in await player.play("get_campaign")
    text = await player.play("take_rest", kind="long")
    assert "Their time is over: Aid on Mira (now 44/44 HP)." in text
    assert "Mira: Elf, High, Wizard 7. 44/44 HP" in text
    assert await still_on(player) == []


async def test_an_npc_who_rests_after_the_heroes_ends_nothing(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("save_npc", name="Tomas Reed", stat_block="guard", attitude="friendly")
    await before(player, "mage armor")
    await player.play("take_rest", kind="long", characters=["Tomas Reed"])
    assert await still_on(player) == ["Mage Armor on Mira"]


async def test_putting_armor_on_ends_mage_armor(player: Player) -> None:
    await player.begin(MIRA)
    await before(player, "mage armor")
    text = await player.play(
        "change_inventory", character="Mira", gain={"leather armor": 1, "shield": 1}
    )
    assert "ends" not in text
    text = await player.play("change_inventory", character="Mira", wear=["leather armor"])
    assert "That ends Mage Armor on Mira." in text
    assert "AC 13" in text


async def test_armor_from_a_correction_or_on_joining_ends_mage_armor(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("save_npc", name="Tomas Reed", stat_block="mage", attitude="friendly")
    await before(player, "Mage Armor on Tomas Reed")
    tomas = {key: value for key, value in BROM.items() if key != "name"}
    text = await player.play("add_character", replaces="Tomas Reed", **tomas)
    assert "Tomas Reed wears armor. That ends Mage Armor on Tomas Reed." in text
    await before(player, "Mage Armor on Mira")
    text = await player.play(
        "add_character", replaces="Mira", equipment=["quarterstaff", "leather armor"]
    )
    assert "That ends Mage Armor on Mira." in text
    assert await still_on(player) == []
    assert "AC 13" in await row(player, "Mira")


async def test_ending_one_in_a_fight_says_what_to_do(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA)
    await before(player, "mage armor")
    await fight(player, distance_ft=60)
    said = await not_before(player, "end mage armor")
    assert "lets go of it with drop_concentration" in said
    assert "call end_fight, then this again, and start_fight" in said
    assert "end_fight" not in await not_before(player, "mage armor")
    await player.play("end_fight")
    assert "Ended: Mage Armor on Mira." in await before(player, "end mage armor")


async def test_ending_what_is_not_on_says_what_is(player: Player) -> None:
    await player.begin(MIRA, BROM)
    assert "No spell is." in await not_before(player, "end aid")
    await before(player, "Longstrider on Brom")
    said = await not_before(player, "end Longstrider on Mira")
    assert "Still on: Longstrider on Brom." in said
    text = await player.play("cast_or_use", character="Brom", spell="dismiss longstrider")
    assert text == "Ended: Longstrider on Brom."


async def test_concentration_holds_one_spell_at_a_time(player: Player) -> None:
    await player.begin(MIRA, BROM)
    await before(player, "Stoneskin on Brom")
    assert "cast by Mira, who concentrates on it" in await player.play("get_campaign")
    text = await before(player, "Protection from Energy (cold) on Mira")
    assert "Mira lets go of a spell to concentrate on Protection from Energy: Stoneskin" in text
    await before(player, "Haste on Brom")
    assert await still_on(player) == []


async def test_damage_outside_a_fight_asks_for_the_save(player: Player) -> None:
    await player.begin(MIRA, BROM)
    await before(player, "Stoneskin on Brom")
    hurt = {"character": "Mira", "kind": "damage"}
    text = await player.play("change_hp", **hurt, amount="26")
    assert "Constitution saving throw with make_check, DC 13" in text
    assert "'end concentration'" in text
    assert await still_on(player) == ["Stoneskin on Brom"]
    text = await player.play("change_hp", **hurt, amount="26")
    assert "Mira lets go of a spell as they fall: Stoneskin on Brom." in text
    assert await still_on(player) == []


async def test_a_held_spell_is_held_in_the_fight_too(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA, BROM)
    await before(player, "Stoneskin on Brom")
    text = await fight(player, distance_ft=60)
    assert "concentrating on Stoneskin" in text
    await turn_of(player, "Mira")
    await cast(player, "haste", "Mira")
    assert await still_on(player) == []


async def test_a_held_spell_ends_on_somebody_who_stayed_away(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(MIRA, BROM)
    await before(player, "Stoneskin on Brom")
    await fight(player, distance_ft=60, characters=["Mira"])
    assert await still_on(player) == ["Stoneskin on Brom"]
    await turn_of(player, "Mira")
    await cast(player, "haste", "Mira")
    assert await still_on(player) == []


async def test_who_dies_has_no_spells_left(player: Player) -> None:
    await player.begin(MIRA)
    await before(player, "aid")
    await player.play("change_hp", character="Mira", kind="damage", amount="150")
    assert await still_on(player) == []


# ── the choice of spells ─────────────────────────────────────────────────────


def test_every_long_spell_that_a_fight_could_play_is_kept_or_named_here() -> None:
    left_out = {
        "contingency",  # a name, and no number
        *("dream", "magic-jar"),  # their caster lies in a trance
        "foresight",  # its Advantage on attacks isn't played
        "gaseous-form",  # a cloud doesn't fight
        "magic-weapon",  # on a weapon
        "warding-bond",  # the damage its caster shares isn't played
        "wind-walk",  # a cloud doesn't fight
    }
    found = set()
    for kind, slug, _ in srd.index():
        spell = srd.lookup("spells", slug) if kind == "spells" else None
        if spell is None or spell.duration.units in ("inst", "round", "turn", "minute", "dstr"):
            continue
        for passive in spell.passive_effects:
            effect = passive_effect_to_active_effect(passive, target_id="", caster_id="")
            effect.source = EffectSource(kind="spell", id=slug, name=spell.name)
            if {change.key for change in effect.changes} - set(unread_changes(effect)):
                found.add(slug)
    # Death Ward's effect is a bare name, and the engine knows it by the spell.
    assert found | {"death-ward"} == lasting.SPELLS | left_out
