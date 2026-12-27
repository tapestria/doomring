"""What a second look at the fights found: replies that promised something else than what
happens, and ways out that nobody was told of."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_class_features import FINN, SHRIEKER, crush
from tests.test_told_in_a_fight import Dice, turn_of
from tests.test_what_a_desert_and_a_deep_evening_found import TOR, act, fight, no_act

FIRE = {"item": "alchemist's fire"}
FLAMES_OUT = "drops to the ground and rolls to put out the flames"


async def _hide(player: Player, **how: Any) -> str:
    """The reply to Finn's Hide, "" where the commoner sees him."""
    await player.begin(FINN)
    await player.play("start_fight", map="dungeon-rooms", monsters=["commoner"], surprised="foes")
    await turn_of(player, "Finn")
    result = await player.client.call_tool(
        "fight_action", {"campaign": player.code, "action": "hide", **how}
    )
    text = str(result.content[0].text)
    if result.is_error:
        assert "Hide requires" in text
        return ""
    return text


async def test_a_hide_with_the_bonus_action_leaves_the_action(player: Player, dice: Dice) -> None:
    """SRD 5.2 Cunning Action: "you can take one of the following actions as a Bonus Action:
    Dash, Disengage, or Hide"."""
    for seed in range(1, 20):
        dice(seed)
        text = await _hide(player, bonus_action=True)
        if "is now invisible" in text:
            break
    else:
        pytest.fail("Finn never hid")
    assert "has action, 30 ft of movement, reaction left" in text
    assert "Hide takes an action" not in text
    dice(seed)
    assert "leave the action of this turn unused" in await _hide(player)


# ── on fire ──────────────────────────────────────────────────────────────────


async def _burning(player: Player, dice: Dice, whom: str, *foes: str, feet: int = 20) -> None:
    """Tor sets ``whom`` on fire, whose friend he is or who he is himself."""
    for seed in range(1, 40):
        dice(seed)
        await player.begin(TOR, MIRA | {"spells": ["fire bolt", "sleep"]})
        await fight(player, *(foes or (SHRIEKER,)), feet=feet)
        await turn_of(player, "Tor")
        text = await act(player, "use_item", targets=[whom], **FIRE)
        if f"Burning takes effect on {whom}." in text:
            return
    pytest.fail("nobody caught fire")


async def test_who_is_grappled_and_burning_chooses_what_to_end(player: Player, dice: Dice) -> None:
    """SRD 5.2 Burning: "As an action, you can extinguish fire on yourself by giving yourself
    the Prone condition and rolling on the ground"."""
    await _burning(player, dice, "Tor", "giant crab", feet=5)
    for _ in range(12):
        text = await turn_of(player, "Tor")
        if re.search(r"- Tor[^\n]*, burning, grappled|- Tor[^\n]*, grappled[^\n]*burning", text):
            break
        await act(player, "end_turn")
    else:
        pytest.fail("the crab never held Tor")
    assert re.search(r"Grappled: escape_grapple \(`option` 'grapple'\) takes the action", text)
    assert re.search(r"Burning, [^\n]*: escape_grapple \(`option` 'flames'\) takes", text)
    refused = await no_act(player, "escape_grapple", option="web")
    assert "'grapple' or 'flames'" in refused and "Nothing was spent" in refused
    text = await act(player, "escape_grapple", option="flames")
    assert f"Tor {FLAMES_OUT}" in text and "Tor is now prone" in text
    assert not re.search(r"- Tor[^\n]*burning", text)


async def _down(player: Player, name: str) -> None:
    """Bring somebody to 0 Hit Points, and end the turn."""
    hit = {"kind": "damage", "dice": "32", "damage_type": "force", "rule": "shrieker fungus"}
    await player.play("make_ruling", target=name, reason="The fungus bursts beside them.", **hit)
    await act(player, "end_turn")


async def test_someone_beside_the_burning_puts_the_flames_out(player: Player, dice: Dice) -> None:
    """SRD 5.2 Burning: "The fire also goes out if it is doused, submerged, or suffocated"."""
    await _burning(player, dice, "Mira")
    await _down(player, "Mira")
    text = await turn_of(player, "Tor")
    assert "Mira is burning" in text and "a failed death save each time" in text
    assert "help with `option` 'flames'" in text
    text = await act(player, "help", targets=["Mira"], option="flames")
    assert "Tor smothers the flames on Mira." in text
    assert "(medicine) check" not in text and "Tor is now prone" not in text
    assert "damage from burning" not in text and not re.search(r"- Mira[^\n]*burning", text)


async def test_help_without_a_word_still_makes_the_dying_stable(player: Player, dice: Dice) -> None:
    await _burning(player, dice, "Mira")
    await _down(player, "Mira")
    await turn_of(player, "Tor")
    refused = await no_act(player, "help", targets=["Mira"], option="web")
    assert "'flames'" in refused and "Nothing was spent" in refused
    assert "(medicine) check" in await act(player, "help", targets=["Mira"])


# ── what the start of a fight says of Reactions ──────────────────────────────

HALVES = "half of the damage told"


@pytest.mark.parametrize(
    ("levels", "subclass", "names", "halved"),
    [
        ({"barbarian": 10}, "berserker", "Retaliation", ""),
        ({"bard": 7}, "college-of-lore", "Countercharm or Cutting Words", ""),
        ({"monk": 4}, "warrior-of-the-open-hand", "Slow Fall", ""),
        ({"rogue": 5}, "thief", "Uncanny Dodge", "Uncanny Dodge"),
        ({"ranger": 15}, "hunter", "Superior Hunter's Defense", "Superior Hunter's Defense"),
    ],
)
async def test_each_reaction_is_told_by_its_own_text(
    player: Player, levels: dict[str, int], subclass: str, names: str, halved: str
) -> None:
    """SRD 5.2 Retaliation: "you can take a Reaction to make one melee attack"; Uncanny Dodge:
    "halve the attack's damage against you (round down)"."""
    hero = FINN | {"class_levels": levels, "subclass": subclass, "equipment": ["shortbow"]}
    await player.begin(hero)
    text = await fight(player, "ogre", feet=60)
    assert "Finn: no fight stops to ask about " in text
    for name in names.split(" or "):
        assert name in text
    assert "play it from its text" in text
    assert (HALVES in text) == bool(halved)
    if halved:
        assert f"{halved} gives back {HALVES}, rounded up" in text


# ── rulings ──────────────────────────────────────────────────────────────────


async def test_the_spell_of_an_item_is_not_one_of_the_five(player: Player) -> None:
    potions = ["potion of speed", "potion of growth", "wind fan"]
    cloak = {"equipment": ["cloak of arachnida", *potions]}
    await player.begin(BROM | cloak)
    await fight(player, "ogre", feet=60)
    held = {"target": "Ogre 1", "kind": "damage", "dice": "1", "damage_type": "fire"}
    held["reason"] = "The webs burn around the ogre."
    for _ in range(6):
        await player.play("make_ruling", rule="web", **held)
    for _ in range(5):
        await crush_a_little(player)
    # Each is the spell of an item that Brom carries.
    for rule in ("haste", "enlarge/reduce", "gust of wind"):
        await player.play("make_ruling", rule=rule, **held)
    assert "has had its 5 rulings" in await player.denied("make_ruling", rule="fireball", **held)


async def crush_a_little(player: Player) -> None:
    pebble = {"kind": "damage", "dice": "1d4", "damage_type": "bludgeoning"}
    await player.play("make_ruling", target="Ogre 1", reason="A pebble falls on it.", **pebble)


# ── a curse and a mark that move ─────────────────────────────────────────────

WARLOCK = MIRA | {
    "class_levels": {"warlock": 5},
    "subclass": None,
    "choices": [],
    "spells": ["hex", "eldritch blast"],
}
RANGER = BROM | {
    "name": "Rue",
    "class_levels": {"ranger": 5},
    "subclass": "hunter",
    "choices": [],
    "spells": ["hunter's mark"],
    "equipment": ["longbow", "leather armor"],
}


async def _curse(player: Player, number: int, **how: Any) -> str:
    on = [f"Shrieker Fungus {number}"]
    return await act(player, "cast_spell", spell="hex", option="Strength", targets=on, **how)


async def test_a_curse_moves_on_a_later_turn_and_costs_no_slot(player: Player) -> None:
    """SRD 5.2 Hex: "you can take a Bonus Action on a later turn to curse a new creature"."""
    await player.begin(WARLOCK)
    await fight(player, *[SHRIEKER] * 4)
    await turn_of(player, "Mira")
    await _curse(player, 1)
    text = await crush(player, "Shrieker Fungus 1")
    assert "can move Hex to a new creature from their next turn on" in text
    text = await turn_of(player, "Mira")
    assert "from their next turn on" in text
    await act(player, "end_turn")
    text = await turn_of(player, "Mira")
    assert "can move Hex to a new creature now: cast_spell" in text and "no slot" in text
    text = await _curse(player, 2, slot_level=3)
    assert "No slot was spent: Hex moved on from a creature at 0 HP." in text
    assert "with a level" not in text and "concentrating on Hex" in text
    assert "can move Hex" not in text


async def test_a_curse_cast_again_in_the_turn_its_creature_fell_takes_a_slot(
    player: Player,
) -> None:
    await player.begin(WARLOCK)
    await fight(player, *[SHRIEKER] * 3)
    await turn_of(player, "Mira")
    await _curse(player, 1)
    await act(player, "end_turn")
    await turn_of(player, "Mira")
    await crush(player, "Shrieker Fungus 1")
    text = await _curse(player, 2)
    assert "Mira casts Hex with a level 3 slot." in text and "No slot was spent" not in text


async def test_a_mark_moves_in_the_same_turn_whatever_slot_is_named(player: Player) -> None:
    """SRD 5.2 Hunter's Mark: "you can take a Bonus Action to move the mark"."""
    await player.begin(RANGER)
    await fight(player, *[SHRIEKER] * 3)
    await turn_of(player, "Rue")

    async def mark(number: int) -> str:
        on = [f"Shrieker Fungus {number}"]
        return await act(player, "cast_spell", spell="hunter's mark", targets=on, slot_level=2)

    assert "with a level 2 slot" in await mark(1)
    await act(player, "end_turn")
    await turn_of(player, "Rue")
    text = await crush(player, "Shrieker Fungus 1")
    assert "can move Hunter's Mark to a new creature now" in text
    text = await mark(2)
    assert "No slot was spent: Hunter's Mark moved on" in text and "level 2 slot" not in text


# ── how much there is ────────────────────────────────────────────────────────


async def test_two_wands_have_the_charges_that_the_refusal_names(player: Player) -> None:
    wand = "wand of magic missiles"
    await player.begin(MIRA | {"equipment": [wand, wand]})
    await fight(player, *[SHRIEKER] * 2)
    zap = {"item": wand, "targets": ["Shrieker Fungus 1"]}
    for _ in range(2):
        await turn_of(player, "Mira")
        await act(player, "use_item", amount=3, **zap)
    await turn_of(player, "Mira")
    refused = await no_act(player, "use_item", amount=3, **zap)
    assert "1 charge is left: `amount` 1" in refused and "counts as one" in refused
    await act(player, "use_item", amount=1, **zap)


async def test_an_empty_pool_offers_no_amount(player: Player) -> None:
    await player.begin(BROM | {"class_levels": {"paladin": 2}, "name": "Pal", "subclass": None})
    await fight(player, SHRIEKER)
    await turn_of(player, "Pal")
    heal = {"feature": "lay on hands", "option": "Lay on Hands", "targets": ["Pal"]}
    await player.play(
        "make_ruling",
        target="Pal",
        kind="damage",
        dice="12",
        damage_type="cold",
        rule="shrieker fungus",
        reason="Cold spores burst over Pal.",
    )
    await act(player, "use_feature", amount=10, **heal)
    await turn_of(player, "Pal")
    refused = await no_act(player, "use_feature", amount=5, **heal)
    assert "nothing left of Lay on Hands" in refused and "`amount`" not in refused


# ── what ends the Invisible condition ────────────────────────────────────────


async def test_each_invisibility_is_told_with_its_own_end(player: Player, dice: Dice) -> None:
    """SRD 5.2 Potion of Invisibility: "if you make an attack roll, deal damage, or cast a
    spell"; Hide: "you make a sound louder than a whisper, an enemy finds you"."""
    dice(1)
    await player.begin(TOR | {"equipment": [*TOR["equipment"], "potion of invisibility"]})
    await fight(player, "ogre", feet=5)
    await turn_of(player, "Tor")
    text = await act(player, "use_item", item="potion of invisibility")
    assert "Tor stays Invisible until they make an attack roll, deal damage or cast a spell" in text
    for seed in range(1, 20):
        dice(seed)
        text = await _hide(player)
        if "is now invisible" in text:
            break
    assert (
        "Finn stays Invisible until they make an attack roll or cast a spell with a Verbal" in text
    )
    assert "louder than a whisper" in text and "an enemy finds them" in text
    assert "deal damage" not in text


# ── outside a fight ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "item", ["tome of understanding", "tome of leadership and influence", "sun"]
)
async def test_what_no_fight_plays_is_not_sent_there(player: Player, item: str) -> None:
    await player.begin(BROM | {"equipment": [item]})
    text = await player.play("cast_or_use", character="Brom", item=item)
    assert "keep track of it yourself" in text and "has to be used there" not in text


async def test_a_potion_of_mind_reading_is_drunk_once(player: Player) -> None:
    potion = "potion of mind reading"
    await player.begin(BROM | {"equipment": [potion]})
    assert "0 left" in await player.play("cast_or_use", character="Brom", item=potion)
    assert "doesn't carry" in await player.denied("cast_or_use", character="Brom", item=potion)
