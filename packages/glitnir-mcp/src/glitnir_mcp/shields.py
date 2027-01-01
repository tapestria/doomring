"""A Shield put on or taken off in a fight, which SRD 5.2 has take the Utilize action."""

from __future__ import annotations

from dnd5e_engine import Defenses, PlayerIntent
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import inventory, srd, using
from glitnir_mcp.actions import Request
from glitnir_mcp.campaign import Character
from glitnir_mcp.errors import GameError
from glitnir_mcp.roster import ac_on_top, sheet_of


def is_shield(slug: str) -> bool:
    armor = srd.library().get_armor(slug)
    return armor is not None and armor.armor_category == "shield"


def changed(
    request: Request, hero: Character, me: Combatant
) -> tuple[Character, PlayerIntent] | None:
    """``hero`` once the Shield that ``use_item`` names is on, or off if it was on, and the
    engine's intent for it. ``None`` for anything else, the powers of a Shield among it: one that
    has any comes off with ``option`` "take off". ``me``: the hero in the fight."""
    if request.action != "use_item" or request.item is None:
        return None
    slug = srd.find("items", request.item)
    worn = slug in hero.build.equipment
    if not is_shield(slug) or not (worn or slug in hero.stowed):
        return None
    comes_off = "off" in srd.key(request.option or "").split()
    if worn and not comes_off and using.ways(srd.lookup("items", slug)):
        return None
    if request.bonus_action:
        raise GameError(
            f"{srd.name_of('items', slug)} takes the action, not the Bonus Action. Nothing was "
            "spent: leave `bonus_action` out to use the action for it."
        )
    if not worn and (other := next(filter(is_shield, hero.build.equipment), None)):
        raise GameError(
            f"{hero.name} has {srd.name_of('items', other)} on. Nothing was spent: it has to come "
            "off first, which takes an action of its own."
        )
    after, attuned = hero.model_copy(deep=True), hero.build.attuned_items
    inventory.change(
        after,
        gain={},
        lose={},
        gold=0,
        wear=[] if worn else [slug],
        take_off=[slug] if worn else [],
        # Attunement outlasts taking it off, and the sheet keeps it only for what is worn.
        attuned_items=None if worn or slug not in me.attuned_items else [*attuned, slug],
    )
    sheet = sheet_of(after)
    return after, PlayerIntent(
        intent_type="doff_shield" if worn else "don_shield",
        item_id=slug,
        defenses=Defenses(ac=sheet.ac, ac_on_top=ac_on_top(after), base_speed=sheet.base_speed),
    )


__all__ = ["changed", "is_shield"]
