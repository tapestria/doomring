"""NPCs: the people a campaign keeps besides the players' characters.

SRD 5.2: "A nonplayer character (NPC) is a monster that has a personal name and a distinct
personality". So an NPC is a name, a stat block, and what the campaign remembers about them.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

from dnd5e_srd_data.schema.monster import Monster
from nat20_bridge.models import slugify

from glitnir_mcp import lasting, monsters, srd
from glitnir_mcp.campaign import MAX_NPCS, Attitude, Campaign, Npc, free_id
from glitnir_mcp.dice import roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.prose import coins, joined
from glitnir_mcp.roster import check_damage_type, counted

_DESCRIPTION, _SECRETS = 300, 1000
FOR_THE_GAME_MASTER = (
    "FOR THE GAME MASTER ALONE. Don't read this out: the players learn of it as the story "
    "reveals it."
)


# ── their numbers ────────────────────────────────────────────────────────────


def block_of(npc: Npc) -> Monster | None:
    """The stat block, or ``None`` when the SRD or its base has lost it."""
    block: Monster | None = srd.lookup("monsters", npc.stat_block)
    return block


def needed_block(npc: Npc) -> Monster:
    block = block_of(npc)
    if block is None:
        raise GameError(
            f"{npc.name}'s stat block, {npc.stat_block}, is out of use. Give another with "
            "save_npc and stat_block."
        )
    return block


def hp(npc: Npc, block: Monster) -> int:
    # A stat block made anew with fewer Hit Points than were lost must not kill.
    return 0 if npc.dead else max(1, block.hp - npc.wounds)


def most_hp(npc: Npc, block: Monster) -> int:
    return block.hp + lasting.hp_raise(npc.lasting)


def state(npc: Npc, *, lies: bool = False) -> str:
    """How hurt they are, as anyone sees it. "" when the stat block is gone. ``lies``:
    ``Campaign.lies`` says so."""
    if npc.dead:
        return "dead"
    if lies:
        return "down at 0 HP"
    block = block_of(npc)
    if block is None:
        return ""
    left, most = hp(npc, block), most_hp(npc, block)
    if left * 2 <= most:
        return "Bloodied"
    return "hurt" if left < most else "unhurt"


def revive(npc: Npc) -> None:
    block = needed_block(npc)
    npc.dead, npc.wounds = False, block.hp - 1


# ── what they cast ───────────────────────────────────────────────────────────


class Known(NamedTuple):
    """A spell of a stat block: the entry, the level it is cast at, and what the engine counts
    its uses by. ``uses`` is "" for one cast at will."""

    spell: Any
    level: int
    uses: str


def _activity_uses(action: Any, activity: Any) -> str:
    return f"{action.slug}:{activity.id}" if activity.uses.max.strip().isdigit() else ""


def uses_a_day(block: Monster) -> dict[str, int]:
    """How often each N/Day of the block can be used, by the engine's keys: the action's
    slug, or that and the activity's id."""
    uses = {}
    for action in block.actions:
        if action.uses_per_day is not None:
            uses[action.slug] = action.uses_per_day
        for activity in action.activities:
            if key := _activity_uses(action, activity):
                uses[key] = int(activity.uses.max)
    return uses


def spells_of(block: Monster) -> list[Known]:
    found = []
    for action in block.actions:
        for activity in action.activities:
            if activity.kind != "cast":
                continue
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            if spell is not None:
                own = action.slug if action.uses_per_day is not None else ""
                uses = _activity_uses(action, activity) or own
                found.append(Known(spell, activity.spell.level or spell.level, uses))
    return found


def uses_left(npc: Npc, block: Monster, uses: str) -> tuple[int, int]:
    """How many are left, and of how many."""
    most = uses_a_day(block)[uses]
    return max(0, most - npc.uses.get(uses, 0)), most


def casts(npc: Npc, block: Monster) -> str:
    """ "light and thaumaturgy at will; bless and healing word 2/3 until a Long Rest"."""
    together: dict[str, list[str]] = {}
    for known in spells_of(block):
        together.setdefault(known.uses, []).append(known.spell.slug)
    said = []
    for uses, slugs in together.items():
        left = "{}/{} until a Long Rest".format(*uses_left(npc, block, uses)) if uses else "at will"
        said.append(f"{joined(slugs)} {left}")
    return "; ".join(said)


# ── saving and removing ──────────────────────────────────────────────────────


def save(
    campaign: Campaign,
    name: str,
    *,
    stat_block: str | None,
    attitude: Attitude | None,
    description: str | None,
    secrets: str | None,
    new_name: str | None,
) -> str:
    """Make an NPC, or change what is given of one. That takes the full name: secrets that are
    written over are gone, and somebody new can share a part of an NPC's name."""
    npc = campaign.npc(name)
    if npc is None:
        made, verb = _new(campaign, name, stat_block, new_name), "Kept"
    else:
        made, verb = npc.model_copy(), "Changed"
    renamed = None if new_name is None else _free_name(campaign, new_name, but=npc)
    slug = None if stat_block is None else srd.find("monsters", stat_block)
    fighting = campaign.fight is not None and any(
        foe.entity_id == made.id for foe in campaign.fight.foes
    )
    if fighting and (renamed not in (None, made.name) or slug not in (None, made.stat_block)):
        raise GameError(
            f"{made.name} is in the fight that is running. The stat block and the name can change "
            "when it is over."
        )
    changed: dict[str, Any] = {
        "name": renamed,
        "stat_block": slug,
        "attitude": attitude,
        "description": None if description is None else srd.clean_name(description, _DESCRIPTION),
        "secrets": None if secrets is None else srd.clean_name(secrets, _SECRETS),
    }
    if slug not in (None, made.stat_block):
        changed["uses"] = {}
    made = made.model_copy(update={k: v for k, v in changed.items() if v is not None})
    if npc is None:
        campaign.npcs.append(made)
    else:
        campaign.npcs = [made if other is npc else other for other in campaign.npcs]
    said = ", ".join(filter(None, [made.attitude, state(made, lies=campaign.lies(made))]))
    lines = [f"{verb}: {made.name} (NPC), {said}. {made.description}".rstrip()]
    # The secrets are never repeated: only that they are kept.
    kept = made.secrets if npc is None else secrets and made.secrets
    lines.append(
        " ".join(
            filter(
                None,
                [
                    "Secrets kept, for the game master alone." if kept else "",
                    "change_inventory gives them belongings." if npc is None else "",
                ],
            )
        )
    )
    if fighting and attitude is not None:
        lines.append(
            "They stay on their side in the running fight. For the other side, call end_fight and "
            "then start_fight: wounds are kept."
        )
    return "\n".join(filter(None, lines))


def _new(campaign: Campaign, name: str, stat_block: str | None, new_name: str | None) -> Npc:
    if stat_block is None or new_name is not None:
        raise GameError(
            f"No NPC here is called {name[:80]!r} in full. NPCs: {campaign.npc_names()}. For a new "
            "NPC, give a stat_block, such as commoner, guard or mage, and leave out new_name."
        )
    if len(campaign.npcs) >= MAX_NPCS:
        raise GameError(
            f"This campaign keeps {MAX_NPCS} NPCs, the most it can. Ask the player which one to "
            "give up, then call remove_creation."
        )
    shown = _free_name(campaign, name, but=None)
    npc_id = free_id("npc", shown, (n.id for n in campaign.npcs))
    return Npc(id=npc_id, name=shown, stat_block=srd.find("monsters", stat_block))


def _free_name(campaign: Campaign, name: str, *, but: Npc | None) -> str:
    """``name`` as it will show, if it can mean one individual and nothing else."""
    shown = srd.clean_name(name, monsters.MAX_NAME)
    if not slugify(shown):
        raise GameError("Give the NPC a name with letters in it.")
    # "guard" and "Guard 1" have to go on meaning the stat block and a creature in a fight.
    if srd.has("monsters", re.sub(r"\s*\d+$", "", shown)):
        raise GameError(
            f"{shown} is the name of an SRD stat block. Give this NPC a name of their own, such "
            f"as {shown.rstrip(' -#0123456789')} Tomas."
        )
    if hero := campaign.hero(shown):
        raise GameError(f"{hero.name} is one of the players' characters. Choose another name.")
    other = campaign.npc(shown)
    if other is not None and other is not but:
        raise GameError(f"There is an NPC called {other.name} already.")
    return shown


def remove(campaign: Campaign, name: str) -> str:
    npc = campaign.npc(name)
    if npc is None:
        raise GameError(
            f"No NPC here is called {name[:80]!r} in full. NPCs: {campaign.npc_names()}. Removing "
            "is for good, so it takes the full name."
        )
    if campaign.fight is not None and any(f.entity_id == npc.id for f in campaign.fight.foes):
        raise GameError(f"{npc.name} is in the fight that is running. Wait until it is over.")
    campaign.npcs = [other for other in campaign.npcs if other is not npc]
    return f"Removed {npc.name} from this campaign, with their notes and belongings."


# ── between fights ───────────────────────────────────────────────────────────


def change_hp(
    npc: Npc, *, healing: bool, amount: str, damage_type: str | None, rng: random.Random
) -> tuple[str, int]:
    """What came of it, and how much damage they took."""
    if npc.dead:
        raise GameError(
            f"{npc.name} is dead. Healing doesn't bring back the dead. If magic in the story "
            "does, use make_ruling with kind revive."
        )
    check_damage_type(damage_type)
    block = needed_block(npc)
    rolled = roll(amount, rng)
    total, before, most = max(0, rolled.total), hp(npc, block), most_hp(npc, block)
    if healing:
        now = min(most, before + total)
        npc.wounds = block.hp - now
        return (
            f"{npc.name} regains {now - before} HP (rolled {total}: {rolled.working}). "
            f"Now {now}/{most} HP."
        ), 0
    taken, why = _after_defenses(npc, block, total, damage_type)
    now = max(0, before - taken)
    warded = now == 0 and lasting.death_warded(npc)
    now = 1 if warded else now
    npc.wounds, npc.dead = block.hp - now, now == 0
    text = f"{npc.name} takes {taken} {damage_type or ''}".rstrip()
    text += f" damage (rolled {total}: {rolled.working}{why})."
    if npc.dead:
        return (
            f"{text} {npc.name} drops to 0 HP and dies. To spare them, call make_ruling with "
            "kind revive."
        ), taken
    if warded:
        text += f" Death Ward keeps {npc.name} at 1 HP, and ends."
    return f"{text} Now {now}/{most} HP.", taken


def _after_defenses(
    npc: Npc, block: Monster, amount: int, damage_type: str | None
) -> tuple[int, str]:
    """SRD 5.2 Order of Application: Resistance, then Vulnerability. Immunity leaves nothing."""
    if damage_type in block.damage_immunities:
        return 0, ", Immunity"
    why = ""
    if damage_type in (*block.damage_resistances, *lasting.resistances(npc.lasting)):
        amount, why = amount // 2, ", halved by Resistance"
    if damage_type in block.damage_vulnerabilities:
        amount, why = amount * 2, f"{why}, doubled by Vulnerability"
    return amount, why


def check_no_hit_dice(resting: Iterable[Npc]) -> None:
    """Refuse a Short Rest to NPCs, whose Hit Point Dice nobody counts."""
    if names := ", ".join(dict.fromkeys(npc.name for npc in resting)):
        raise GameError(
            f"The server doesn't count an NPC's Hit Point Dice. Leave {names} out of the Short "
            "Rest, and use change_hp for what they regain."
        )


def not_rested(npcs: Iterable[Npc], kind: Literal["short", "long"]) -> str:
    """The friends whom a rest of the heroes left out and who could do with one. Who was there is
    the story's: the reply asks, and doesn't assume."""
    friends = [
        npc.name
        for npc in npcs
        if npc.attitude == "friendly"
        and not npc.dead
        and (npc.wounds > 0 or (kind == "long" and npc.uses))
    ]
    if not friends:
        return ""
    said = f"Not rested: {', '.join(friends)}. If they rested too, "
    if kind == "short":
        return f"{said}use change_hp for what they regain: an NPC's Hit Point Dice aren't counted."
    quoted = ", ".join(f'"{name}"' for name in friends)
    return f"{said}call take_rest again with characters [{quoted}]."


def long_rest(npc: Npc) -> str:
    if npc.dead:
        raise GameError(f"{npc.name} is dead and can't rest.")
    npc.wounds = min(npc.wounds, 0)
    used, npc.uses = npc.uses, {}
    return f"{npc.name} (NPC): all HP{' and uses for each day' if used else ''} back."


# ── showing ──────────────────────────────────────────────────────────────────


def listed(campaign: Campaign) -> str:
    """What the players may read: no stat block, no numbers, no sign of a secret."""
    lines = []
    for npc in campaign.npcs:
        said = ", ".join(filter(None, [npc.attitude, state(npc, lies=campaign.lies(npc))]))
        if not npc.dead:
            lines.append(f"- {npc.name}: {said}. {npc.description}".rstrip())
    if lines:
        lines.insert(
            0, "NPCs, played by the server. Before you play one, read them in full with `npc`:"
        )
    if dead := [n.name for n in campaign.npcs if n.dead]:
        lines.append(f"Dead NPCs: {', '.join(dead)}.")
    return "\n".join(lines)


def in_full(npc: Npc, *, lies: bool = False) -> str:
    """One NPC with the game master's part, in a reply that says so first."""
    block = block_of(npc)
    if block is None:
        numbers = f"{npc.stat_block} is out of use. Give another with save_npc and stat_block."
    else:
        left = 0 if lies else hp(npc, block)
        numbers = (
            f"{srd.marked(npc.stat_block, 'monsters')}, {left}/{most_hp(npc, block)} HP, "
            f"AC {block.ac} (find_monsters shows it)"
        )
    rows = {
        "What the party knows": npc.description,
        "Secrets": npc.secrets,
        "Stat block": numbers,
        "Casts": casts(npc, block) if block else "",
        "Spells still on": ", ".join(map(lasting.name_of, npc.lasting)),
        "Carries": counted(npc.belongings) or "nothing",
        "Money": coins(npc.copper),
    }
    said = ", ".join(filter(None, [npc.attitude, state(npc, lies=lies)]))
    return "\n".join(
        [
            FOR_THE_GAME_MASTER,
            f"{npc.name} (NPC): {said}.",
            *(f"  {label}: {value}" for label, value in rows.items() if value),
        ]
    )


__all__ = [
    "FOR_THE_GAME_MASTER",
    "Known",
    "block_of",
    "casts",
    "change_hp",
    "hp",
    "in_full",
    "listed",
    "long_rest",
    "needed_block",
    "remove",
    "revive",
    "save",
    "spells_of",
    "state",
    "uses_a_day",
    "uses_left",
]
