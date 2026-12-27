"""What helps or hinders "the next attack roll" is spent on one attack of a Multiattack."""

from __future__ import annotations

from dnd5e_engine.events import AttackRolled
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, FOE, TROLL = "char:hero", "mon:foe", "mon:troll"


def test_sap_hinders_one_attack() -> None:
    """SRD 5.2 Sap: "Disadvantage on its next attack roll before the start of your next turn"."""
    fighter = {"class_slug": "fighter", "strength": 20, "weapon_masteries": ("longsword",)}
    hero = pc(HERO, hp_current=400, hp_max=400, **fighter)
    handle, live = start([hero], seed=0, encounter=[foe(monster_template_slug="troll", ac=11)])
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    monster_turn(handle)
    rolls = [roll for roll in events(live, AttackRolled) if roll.attacker_id == FOE]
    assert [roll.causes for roll in rolls] == [["Sap"], [], []]


def test_help_helps_one_attack() -> None:
    """SRD 5.2 Help: "giving Advantage to the next attack roll by one of your allies"."""
    ally = foe(
        entity_id=TROLL,
        monster_template_slug="troll",
        side="party",
        initiative=10,
        zone_id=cell_id(1, 1),
    )
    handle, live = start([pc(HERO)], seed=0, encounter=[foe(), ally])
    act(handle, HERO, intent_type="help", target_id=FOE)
    monster_turn(handle)
    rolls = [roll for roll in events(live, AttackRolled) if roll.attacker_id == TROLL]
    assert [roll.causes for roll in rolls] == [["Help"], [], []]
