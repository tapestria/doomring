"""The three fight tools: start one, act in it, close it."""

from __future__ import annotations

import re
import secrets
from collections.abc import AsyncIterator, Collection, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager
from itertools import count, takewhile
from string import ascii_lowercase, ascii_uppercase
from typing import Any, Literal, cast

from dnd5e_engine import (
    REACTION_FEATURES,
    Adjudication,
    CombatEvent,
    EncounterMemberSpec,
    IntentRejectedError,
    LiveCombatView,
    PlayerIntent,
    ReactionOffer,
    can_use_mastery,
    get_actor_active_effects,
    movement_by_cell,
    open_bonus_attacks,
    parse_cell,
    preview_area,
)
from dnd5e_engine.activities.attack import is_monk_weapon
from dnd5e_engine.activities.conjuration import CONSTRUCTS, SUMMONS
from dnd5e_engine.activities.effects import hides_until_it_acts
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    ActionOutcomeText,
    ActorMoved,
    AttackRolled,
    CombatantMoved,
    ConcentrationDropped,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    Death,
    DeathSaveRolled,
    DeathSaveStarted,
    EffectApplied,
    EffectExpired,
    HealingApplied,
    IntentSubmitted,
    SaveRolled,
    SpellCast,
    Stabilized,
    TurnStarted,
    Unconscious,
)
from dnd5e_engine.rest import (
    FEATURE_USE_COUNTER_PREFIX,
    ITEM_USE_COUNTER_PREFIX,
    SLOTLESS_CAST_COUNTER_PREFIX,
)
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.rules.skills import SKILL_DISPLAY_NAMES
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import (
    LEAPS_FT,
    lasting_emanation,
    lasting_ground,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect
from dnd5e_engine.views import BURNING, EmanationView, GroundView, WayOut
from nat20_bridge.encounter import monster_member
from nat20_bridge.models import full_ability
from nat20_bridge.narrate import act_names, narrate

from glitnir_mcp import (
    adventures,
    gear,
    grants,
    lasting,
    leftovers,
    npcs,
    picks,
    shields,
    srd,
    using,
)
from glitnir_mcp import monsters as stat_blocks
from glitnir_mcp import story as plot
from glitnir_mcp.actions import (
    NOT_PLAYED,
    OPEN_HAND,
    THROWN,
    TURN_UNDEAD,
    UNARMED,
    Request,
    Scene,
    block_attacks,
    build_intent,
    called,
    find_creature,
    over_an_edge,
    stat_block_of,
    the_long_way,
    what_a_smite_needs,
)
from glitnir_mcp.battle import Battle, Decision, ReplayError, replayed, rules_version
from glitnir_mcp.campaign import (
    MAX_LIVING,
    Campaign,
    Character,
    Command,
    Fight,
    Lasting,
    Npc,
    meant,
)
from glitnir_mcp.errors import GameError
from glitnir_mcp.kept import SHELF
from glitnir_mcp.map_file import map_code, read_map_file
from glitnir_mcp.maps import MapName, battle_map, draw, level, places, span
from glitnir_mcp.names import matching, several
from glitnir_mcp.prose import plain
from glitnir_mcp.roster import (
    WAKES,
    ac_on_top,
    barred_by_armor,
    castable,
    derive,
    discard_used_up,
    member_spec,
    sheet_of,
    summary,
)
from glitnir_mcp.sheets import unasked_reactions

MAX_FOES = 12
# Heroes and allies together. Every map has as many start cells for the party.
MAX_AT_PARTY_SIDE = MAX_LIVING
MAX_COMMANDS = 300
# Characters of what happened in one reply. Twelve foes between two heroes' turns take less.
_MOST_TOLD = 12_000

_ONLY_A_DASH = "The Dash only added movement: `move` with the same `targets` goes there."
# The engine's reason for a spell, item or feature it can't resolve at all.
_NOT_WORKED_OUT = "unsupported_activity"
_SAID_ANYWAY = frozenset({"attack", "cast_spell", "move", "pass", "use_feature", "use_item"})
_ENDINGS: dict[Decision, str] = {
    "victory": "The fight is over: every foe is down.",
    "defeat": "The fight is over: the whole party is down.",
    "stalled": "The fight is closed: neither side can finish it.",
}
# Why a recorded fight can't go on.
_UPDATED = "the rules were updated since it began"
_MISMATCHED = "its record no longer matches the characters"
_BROKEN = "its record no longer plays back"


# Said once, when a fight starts on a map from the map server.
_NOT_PLAYED_THERE = (
    "On a map from make_map, doors stand open, and things that block the way also block sight. "
    "Light, traps and the harm of fire or lava aren't played. make_ruling covers those."
)
# The answer to a start without a map. Here, not in the list of tools, which every chat reads.
CHOOSE_MAP = (
    "No fight yet: nothing was started or rolled. Choose the map closest to the scene, open-field "
    "if there is nothing around, and call start_fight again with the same arguments and it as "
    "`map`."
)
_RUNNING = "A fight is already running. Act in it, or close it with end_fight."
_WITH_HEIGHTS = (
    "This map has heights. One goes up and down by the steps only. Distance counts the height, and "
    "higher ground hides what is behind it. Climbing, flying, jumping down and falling aren't "
    "played, and a push stops at the edge. make_ruling can deal the damage of a fall, but it can't "
    "move anybody."
)

# ── starting ─────────────────────────────────────────────────────────────────


async def start(
    campaign: Campaign,
    *,
    monsters: Sequence[str],
    allies: Sequence[str],
    characters: Sequence[str] | None,
    distance: int,
    map_name: str,
    surprised: Literal["party", "foes"] | None,
    map_file: Any = None,
) -> str:
    """Start a fight on the built-in map of this name, or on the map server's ``map_file``."""
    check_no_fight(campaign)
    plot.meet(campaign, [*monsters, *allies])
    if not 1 <= len(monsters) <= MAX_FOES:
        raise GameError(f"Name 1 to {MAX_FOES} monsters, one entry for each.")
    party = _fighters(campaign, characters)
    if len(party) + len(allies) > MAX_AT_PARTY_SIDE:
        raise GameError(
            f"At most {MAX_AT_PARTY_SIDE} fight on the party's side, heroes and allies together."
        )
    _once_each(campaign, [*monsters, *allies])
    together = len(party) + len(allies)
    if map_file is None:
        field = battle_map(cast(MapName, map_name), distance_ft=distance)
        ours, theirs = places(field.party, together), places(field.foes, len(monsters))
    else:
        field = read_map_file(map_file, party=together, foes=len(monsters))
        # In the map's own order, which gives everyone the letter they have on its picture.
        ours, theirs = [*field.party[:together]], [*field.foes[: len(monsters)]]
    # Each side has numbers of its own: an ally's would tell the players how many foes there are.
    numbers = count(1)
    helpers = [
        _member(campaign, name, numbers, cell, "party", surprised)
        for cell, name in zip(ours[len(party) :], allies, strict=True)
    ]
    numbers, taken = count(1), {ally.entity_id for ally in helpers}
    foes = [
        _member(campaign, name, numbers, cell, "encounter", surprised, taken)
        for cell, name in zip(theirs, monsters, strict=True)
    ]
    ids = {member.entity_id for member in (*foes, *helpers)}
    fighting: list[Character | Npc] = [*party, *(npc for npc in campaign.npcs if npc.id in ids)]
    campaign.fight = Fight(
        rules=rules_version(),
        seed=secrets.randbits(32),
        party=[
            member_spec(
                character,
                zone_id=cell,
                is_surprised=surprised == "party",
            )
            for cell, character in zip(ours[: len(party)], party, strict=True)
        ],
        scene=field.scene,
        map_name=None if map_file is not None else map_name,
        look="" if map_file is not None else adventures.look_of(campaign, map_name),
        map_code=map_code(map_file),
        effects=[
            *(effect for c in party for effect in gear.roll_bonuses(c.id, c.build)),
            *(effect for who in fighting for effect in lasting.into_a_fight(who)),
            *lasting.held_on_others(campaign, fighting),
            *(effect for member in (*foes, *helpers) for effect in _lasting(member)),
        ],
        foes=[*foes, *helpers],
        # Whom the campaign keeps is somebody of the story: no stray blow ends them.
        spared=[who.id for who in fighting if isinstance(who, Npc)],
        on_top={c.id: ac_on_top(c) for c in party},
        used={who.id: dict(who.uses) for who in fighting if isinstance(who, Npc) and who.uses},
    )
    async with replayed(campaign.fight) as battle:
        lead = [_initiative(battle, surprised), *_allies(battle, helpers), *_ways(party)]
        lead += [*_traits((*foes, *helpers)), *_worn_texts(party)]
        if spells := lasting.told(campaign, battle.names):
            lead.append(f"Spells from before the fight that count in it: {spells}.")
        if map_file is not None:
            lead.append(_NOT_PLAYED_THERE)
        else:
            # A map that the player saved can have the same name.
            lead.append(f"On the built-in map {map_name}.")
        if battle.ground.has_heights:
            lead.append(_WITH_HEIGHTS)
        return _report(campaign, battle, lead="\n".join(filter(None, lead)), whole=True)


def check_no_fight(campaign: Campaign) -> None:
    if campaign.fight is not None:
        raise GameError(_RUNNING)


def _once_each(campaign: Campaign, names: Sequence[str]) -> None:
    seen: set[str] = set()
    for npc in filter(None, map(campaign.called_npc, names)):
        if npc.id in seen:
            raise GameError(f"{npc.name} is named twice. An NPC fights once, on one side.")
        seen.add(npc.id)


def _member(
    campaign: Campaign,
    name: str,
    numbers: Iterator[int],
    cell: str,
    side: Literal["party", "encounter"],
    surprised: Literal["party", "foes"] | None,
    taken: Collection[str] = (),
) -> EncounterMemberSpec:
    """Whoever a stat block plays: an NPC by name, or else a new creature of the block, whose
    id isn't ``taken``."""
    late = surprised == ("party" if side == "party" else "foes")
    npc = campaign.called_npc(name)
    if npc is None:
        block = srd.lookup("monsters", _stat_block(campaign, name))
        while True:
            member = monster_member(
                block, number=next(numbers), zone_id=cell, side=side, is_surprised=late
            )
            # Two of one name in a fight, and an attack on one could hit the other.
            named = campaign.hero(member.name) or campaign.npc(member.name)
            if not named and member.entity_id not in taken:
                return member
    if npc.dead:
        raise GameError(f"{npc.name} is dead.")
    block = npcs.needed_block(npc)
    # The type stays "Monster": the engine works out an "NPC"'s spell numbers otherwise.
    member = monster_member(block, number=1, zone_id=cell, side=side, is_surprised=late)
    return member.model_copy(
        update={"entity_id": npc.id, "name": npc.name, "hp_current": npcs.hp(npc, block)}
    )


def _lasting(member: EncounterMemberSpec) -> list[ActiveEffect]:
    block = srd.lookup("monsters", member.monster_template_slug or "")
    return stat_blocks.lasting(member.entity_id, block)


_NO_BONUS = "It can't give Advantage, Disadvantage or a bonus: the server's rolls go without them."


def _traits(members: Sequence[EncounterMemberSpec]) -> list[str]:
    """What the engine doesn't play of the stat blocks' traits, once for each."""
    told = []
    for slug in dict.fromkeys(member.monster_template_slug or "" for member in members):
        block = srd.lookup("monsters", slug)
        if traits := stat_blocks.traits_to_play(block):
            told.append(
                f"The rules engine doesn't play these traits of {block.name}, so watch for them. "
                "make_ruling records the Hit Points and conditions they change, with the "
                f"creature as `rule`. {_NO_BONUS} {' '.join(traits)}"
            )
    return told


def _worn_texts(party: Sequence[Character]) -> list[str]:
    """The magic a hero wears that the engine has nothing of."""
    return [
        f"The rules engine doesn't play {hero.name}'s {item.name}, so apply it yourself. "
        f"make_ruling records the Hit Points and conditions it changes. {_NO_BONUS} "
        f"{' '.join(srd.text_of('items', item.slug).split())}"
        for hero in party
        for item in gear.working(hero.build)
        if gear.only_a_text(item.slug)
    ]


def _stat_block(campaign: Campaign, name: str) -> str:
    """The slug of the monster called ``name``, or a refusal that says who else there is."""
    try:
        return srd.find("monsters", name)
    except GameError as exc:
        if hero := meant(name, campaign.characters):
            raise GameError(
                f"{hero.name} is one of the players' characters: `characters` says which of them "
                "fight."
            ) from exc
        kept = f" NPCs: {campaign.npc_names()}." if campaign.npcs else ""
        raise GameError(f"{exc}{kept}") from exc


def _allies(battle: Battle, helpers: Sequence[EncounterMemberSpec]) -> list[str]:
    """Who else is on the party's side, and what of their stat blocks goes unused."""
    if not helpers:
        return []
    names = ", ".join(battle.names[ally.entity_id] for ally in helpers)
    said = [f"At the party's side, played by the server: {names}."]
    for ally in helpers:
        block = srd.lookup("monsters", ally.monster_template_slug or "")
        if block.legendary_action_uses or block.legendary_resistance_uses:
            said.append(
                f"{battle.names[ally.entity_id]} uses no Legendary Actions and no Legendary "
                "Resistance as an ally."
            )
    return said


# Class features that take a word nobody would guess, told once as a fight starts.
_WAYS = {
    "monks-focus": (
        "Patient Defense and Step of the Wind are free, and with `option` 'Focus Point' they "
        "spend one and do more"
    ),
    "reckless-attack": (
        "Reckless Attack goes with the first attack of a turn: `attack` with `feature` 'reckless "
        "attack'"
    ),
    "brutal-strike": (
        "Brutal Strike goes with a Reckless Attack, or a later attack of that turn: `attack` with "
        "`feature` 'brutal strike' and `option` naming its effect. `cell` is where to follow a "
        "Forceful Blow"
    ),
    "blessed-strikes-divine-strike": (
        "Divine Strike counts by itself, on the first hit with a weapon each turn. `damage_type` "
        "on `attack` chooses radiant or necrotic, and without it the damage is radiant"
    ),
    "elemental-fury-primal-strike": (
        "Primal Strike counts by itself, on the first hit each turn. `damage_type` on `attack` "
        "chooses cold, fire, lightning or thunder, and without it the damage is cold"
    ),
    "agonizing-blast": (
        "Agonizing Blast counts by itself with Eldritch Blast. If the player chose another cantrip "
        "for it, add the damage with make_ruling"
    ),
    "quickened-spell": "Quickened Spell goes with `cast_spell`, as `feature`",
    OPEN_HAND: (
        "after each hit of Flurry of Blows, Open Hand Technique can Addle, Push or Topple: "
        "`use_feature` with `option` and `targets`"
    ),
    "repelling-blast": (
        "Repelling Blast counts by itself with Eldritch Blast: every beam that hits a Large or "
        "smaller creature pushes it 10 ft straight away. `spare` names whom the player doesn't "
        "want to push. If they chose another cantrip for it, that one pushes nobody"
    ),
    "alert": (
        "Alert is counted in the Initiative roll. The swap of Initiative with a willing ally isn't "
        "played"
    ),
}


def _ways(party: Sequence[Character]) -> list[str]:
    said = []
    for hero in party:
        sheet = derive(hero.build)
        has = {*sheet.features, *sheet.feats}
        said += [f"{hero.name}: {how}." for slug, how in _WAYS.items() if slug in has]
        if unasked := [srd.name_of("features", slug) for slug in unasked_reactions(sheet)]:
            said.append(
                f"{hero.name}: no fight stops to ask about {_or(unasked)}. Say when it fits, and "
                "play it from its text, with roll_dice and with make_ruling, which takes its name "
                "as `rule`."
            )
        if for_what := _reactions_of(hero):
            said.append(
                f"{hero.name}: Opportunity Attacks are made at once, and each takes the "
                f"Reaction from {_or(for_what)}. {_how_to_hold_back(hero)}"
            )
    return said


def _initiative(battle: Battle, surprised: Literal["party", "foes"] | None) -> str:
    """SRD 5.2 Surprise: "that combatant has Disadvantage on their Initiative roll"."""
    order = ", ".join(f"{battle.names[c.entity_id]} {c.initiative}" for c in battle.view.initiative)
    late = {"party": "The party is", "foes": "The foes are"}.get(surprised or "", "")
    return f"Initiative: {order}." + (
        f" {late} surprised and rolled with Disadvantage." if late else ""
    )


def _fighters(campaign: Campaign, wanted: Sequence[str] | None) -> list[Character]:
    if not campaign.living():
        raise GameError("This campaign has no living character. Add one with add_character.")
    if wanted is None:
        standing = [c for c in campaign.living() if c.hp > 0]
        if not standing:
            raise GameError("Every character is at 0 HP. Heal one before a fight.")
        return standing
    chosen = {c.id: c for c in map(campaign.character, wanted)}
    if not chosen:
        raise GameError("Can't fight: nobody was named.")
    if dead := [c.name for c in chosen.values() if c.dead]:
        raise GameError(
            f"Can't fight: {', '.join(dead)}. Dead. What brings back the dead in the story is a "
            "make_ruling with kind revive."
        )
    if down := [c.name for c in chosen.values() if c.hp == 0]:
        raise GameError(
            f"Can't fight: {', '.join(down)}. Unconscious at 0 HP: heal them with change_hp, "
            "cast_or_use or a rest first."
        )
    return list(chosen.values())


# ── acting ───────────────────────────────────────────────────────────────────


async def act(campaign: Campaign, character: str | None, request: Request) -> str:
    fight = _running(campaign)
    try:
        async with replayed(fight) as battle:
            if why := _why_not(campaign, battle):
                return _lost(campaign, why)
            if request.action not in ("react", "no_reaction"):
                _nothing_asked(battle)
                if len(fight.commands) >= MAX_COMMANDS:
                    raise GameError(
                        f"A fight takes {MAX_COMMANDS} actions. Close it with end_fight."
                    )
                return await _take(campaign, fight, battle, character, request)
            if battle.question is None:
                return _hold_back(campaign, fight, battle, character, request.action)
            asked = _asked(character, battle.question, battle)
            told = len(battle.events)
            answered = [*fight.reactions, request.action == "react"]
            chosen = dict(fight.chosen)
            if request.action == "react" and (whom := _chosen(request, asked, battle)):
                chosen[len(fight.reactions)] = whom
        async with replayed(
            fight.model_copy(update={"reactions": answered, "chosen": chosen})
        ) as battle:
            fight.reactions, fight.chosen = answered, chosen
            battle.told(told)
            free = request.action == "react" and asked.spell_id and asked.slot_level is None
            note = _free_cast(campaign, battle, _reactor(battle, asked)) if free else ""
            if request.action == "react" and asked.trigger == "attack_deflected":
                note = f"{_count((asked.uses_left or 1) - 1, 'Focus Point')} left."
            return _report(campaign, battle, note=note)
    except ReplayError:
        return _lost(campaign, _or_updated(_BROKEN, fight))


def _nothing_asked(battle: Battle) -> None:
    if battle.question is not None:
        raise GameError(
            f"Not now: a player has to answer first.\n{_question(battle, battle.question)}"
        )


def _asked(character: str | None, asked: ReactionOffer, battle: Battle) -> ReactionOffer:
    """The open question, if it is ``character``'s to answer."""
    who = battle.names[asked.reactor_id]
    if character is not None and not _means(character, asked.reactor_id, battle):
        raise GameError(f"This Reaction is {who}'s to answer, not {character[:60]}'s.")
    return asked


def _hold_back(
    campaign: Campaign, fight: Fight, battle: Battle, character: str | None, action: str
) -> str:
    """``no_reaction`` while nothing is asked: the character makes no Opportunity Attacks, until
    ``react`` allows them again."""
    who = (
        battle.current().entity_id
        if character is None
        else find_creature(character, battle.view, battle.names)
    )
    name = battle.names[who]
    if who not in battle.characters:
        raise GameError(f"{name} isn't a player's character: the server decides its Reactions.")
    held = {c.entity_id for c in battle.view.initiative if c.holds_opportunity_attacks}
    if action == "react" and who not in held:
        raise GameError(
            "No Reaction is being asked about. The fight stops by itself and asks when a "
            "character could use Shield, Counterspell, Deflect Attacks, Uncanny Dodge, Stone's "
            "Endurance or Superior Hunter's Defense. "
            "Another Reaction is yours to judge: make_ruling records what it changes."
        )
    held = held - {who} if action == "react" else held | {who}
    fight.holding[len(fight.commands)] = sorted(held)
    battle.hold_back(held)
    battle.begin()
    if action == "react":
        return _report(campaign, battle, note=f"{name} makes Opportunity Attacks again.")
    for_what = _reactions_of(campaign.character(name))
    kept = f" and keeps the Reaction for {_or(for_what)}" if for_what else ""
    note = (
        f"{name} makes no Opportunity Attacks from now on{kept}. It costs nothing, and react with "
        f"character {name} allows them again."
    )
    return _report(campaign, battle, note=note)


def _chosen(request: Request, asked: ReactionOffer, battle: Battle) -> str | None:
    """Whom the player wants a deflected attack thrown back at, if they say."""
    if not asked.target_ids or not request.targets:
        return None
    named = [find_creature(target, battle.view, battle.names) for target in request.targets]
    if len(named) > 1 or named[0] not in asked.target_ids:
        may = ", ".join(battle.names[i] for i in asked.target_ids)
        raise GameError(
            f"It is thrown at one of these: {may}. Others are too far away or can't be seen: a "
            "melee attack is thrown back within 5 ft, a ranged one within 60 ft. Nothing was "
            "spent, and the question is still open."
        )
    return named[0]


async def rule(
    campaign: Campaign, target: str, decided: dict[str, Any], text: str | None, *, most: int
) -> str:
    """Change the creature called ``target`` as ``decided`` (a ``Adjudication``'s
    fields). Ending a condition is always open, so that no ruling is for good, and so is
    what the ``text`` of something in the fight does, which the server left to the
    assistant."""
    fight = _running(campaign)
    made = [ruling for ruling in _rulings(fight) if ruling.kind != "end_condition"]
    ends = decided["kind"] == "end_condition"
    by_a_text = not ends and text is not None and _is_here(text, campaign, fight)
    if not (ends or by_a_text) and len(made) - fight.by_a_text >= most:
        raise GameError(
            f"This fight has had its {most} rulings. Go on with what the rules give, or close it "
            "with end_fight. One that applies the text of a creature, spell, item or feature of "
            "this fight isn't counted: name that as `rule`."
        )
    try:
        async with replayed(fight) as battle:
            if why := _why_not(campaign, battle):
                return _lost(campaign, why)
            _nothing_asked(battle)
            target_id = find_creature(target, battle.view, battle.names)
            ruling = Adjudication.model_validate({**decided, "target_id": target_id})
            try:
                await battle.rule(ruling)
            except IntentRejectedError as exc:
                raise GameError(f"This ruling changes nothing: {exc.detail}.") from exc
            fight.commands.append(ruling)
            fight.by_a_text += by_a_text
            battle.keep(fight, len(fight.commands))
            return _report(campaign, battle)
    except ReplayError:
        return _lost(campaign, _or_updated(_BROKEN, fight))


def _is_here(rule: str, campaign: Campaign, fight: Fight) -> bool:
    """Whether the entry ``rule``, such as "monsters/giant-spider", is a creature of the fight,
    or a spell, an item or a feature that somebody in it has, or a spell that such an item
    casts."""
    here: set[str] = set()
    for foe in fight.foes:
        block = srd.lookup("monsters", foe.monster_template_slug or "")
        here |= {block.slug, *stat_blocks.spells_of(block)}
    fighting = {member.entity_id for member in fight.party}
    for hero in campaign.characters:
        if hero.id in fighting:
            here |= {*hero.build.equipment, *castable(hero), *derive(hero.build).features}
            here |= {
                spell
                for item in {*hero.build.equipment}
                for spell in using.spells_in(srd.lookup("items", item))
            }
    return rule.partition("/")[2] in here


def _rulings(fight: Fight) -> list[Adjudication]:
    return [step for step in fight.commands if isinstance(step, Adjudication)]


def _running(campaign: Campaign) -> Fight:
    if campaign.fight is None:
        raise GameError(
            "No fight is running. Start one with start_fight. To cast a spell or use an item "
            "outside a fight, call cast_or_use."
        )
    return campaign.fight


async def _take(
    campaign: Campaign, fight: Fight, battle: Battle, character: str | None, request: Request
) -> str:
    scene = _scene(campaign, battle)
    if character is not None:
        _check_turn(character, scene, battle)
    hero = next((c for c in campaign.characters if c.id == scene.actor.entity_id), None)
    shield = hero and shields.changed(request, hero, scene.actor)
    intent = shield[1] if shield else build_intent(request, scene)
    command = Command(actor=scene.actor.entity_id, intent=intent)
    caught = _who_is_caught(command.intent, scene, battle)
    if request.preview:
        if caught is None:
            if _spares_too_many(command.intent, scene, battle):
                raise GameError(
                    _refused(scene, _whom_to_spare(command.intent, scene), _left(scene.actor))
                )
            where = _why_not_there(command.intent, scene, far=True)
            raise GameError(
                "The rules engine can't show whom this would catch: it works out no area for it, "
                f"or not there. Nothing was spent.{where}"
            )
        await _try(command, scene, battle)
        caught += _to_spare(command.intent, scene, caught)
        return (
            f"{caught} Nothing was done or spent yet: leave `preview` out to do it."
            f"{_ends_the_turn(command.intent, scene)} "
            f"{scene.names[scene.actor.entity_id]} {_left(scene.actor)}."
        )
    free = scene.casts_free(command.intent.spell_id or "")
    moving = scene.view.marks_to_move.get(command.actor, frozenset())
    await _try(command, scene, battle)
    fight.commands.append(command)
    battle.keep(fight, len(fight.commands))
    if hero and shield:
        hero.build, hero.stowed = shield[0].build, shield[0].stowed
    notes = [
        f"{hero.name}'s sheet: Armor Class {sheet_of(hero).ac}." if hero and shield else "",
        _free_cast(campaign, battle, scene.actor, moving=moving) if free else "",
        _ONLY_A_DASH if command.intent.intent_type == "dash" and request.targets else "",
        _fell_short(request, scene, battle),
        _no_frenzy(request, scene),
        _mastered(command.intent, scene, battle),
        _power_of_the_hit(command.intent, scene, battle),
        leftovers.of_the_action(command.intent, command.actor, battle),
        _monks_focus(campaign, request, command.intent, scene, battle),
        _what_now(command.intent, scene, battle),
        _brutal_strike(command.intent, scene, battle),
        _not_pushed(command.intent, scene, battle),
        _tactical_shift(command.intent, scene),
        _sacred_weapon(campaign, command.intent, scene, battle),
        _quickened(campaign, command.intent, scene, battle),
        _stunning_strike(campaign, command.intent, scene, battle),
        _open_hand(command.intent, scene, battle),
        _turn_undead(campaign, command.intent, scene, battle),
    ]
    return _report(
        campaign, battle, lead=_used(command.intent, scene), note="\n".join(filter(None, notes))
    )


def _ends_the_turn(intent: PlayerIntent, scene: Scene) -> str:
    """For a spell that surrounds its caster and moves along, so that a walk comes first."""
    spell = srd.library().get_spell(intent.spell_id or "")
    if spell is None or lasting_emanation(spell) is None or intent.feature_id == "quickened-spell":
        return ""
    if not (scene.actor.movement_remaining or scene.actor.bonus_action_available):
        return ""
    return " The cast ends the turn: move and use the Bonus Action first."


def _tactical_shift(intent: PlayerIntent, scene: Scene) -> str:
    if intent.feature_id != "second-wind" or "tactical-shift" not in scene.features:
        return ""
    return (
        "Tactical Shift isn't played: a move takes from the movement left and provokes "
        "Opportunity Attacks as always."
    )


def _fell_short(request: Request, scene: Scene, battle: Battle) -> str:
    """Of a move to a creature that looked near enough and wasn't: the distance shown is as the
    crow flies."""
    me = scene.actor.entity_id
    steps = [e for e in battle.events if isinstance(e, ActorMoved) and e.actor_id == me]
    if request.action != "move" or request.cell or not steps or battle.current().entity_id != me:
        return ""
    target = find_creature(request.targets[0], battle.view, battle.names)
    there = battle.view.actor_zone[target]
    shown, away = (
        battle.ground.distance_ft(cell, there) or 0
        for cell in (steps[0].from_zone, steps[-1].to_zone)
    )
    if away <= 5 or sum(step.distance_ft for step in steps) + 5 < shown:
        return ""
    return (
        f"{scene.names[me]} hasn't reached {battle.names[target]}, still {away} ft away: the way "
        "round is longer than the distance shown."
    )


def _no_frenzy(request: Request, scene: Scene) -> str:
    if request.action != "attack" or srd.key(request.feature or "") != "frenzy":
        return ""
    if scene.actor.reckless:
        return ""
    return (
        "No Frenzy in this attack: it follows Reckless Attack while raging, which is named in "
        "`feature` with the first attack of a turn."
    )


async def _try(command: Command, scene: Scene, battle: Battle) -> None:
    """Take the action in ``battle``, or say why the rules refuse it."""
    # What the action would have changed by the time the reply is written.
    left = _left(scene.actor)
    try:
        await battle.act(command)
    except IntentRejectedError as exc:
        why = _why_no_help(command.intent, scene) or _in_plain_words(exc.detail, scene)
        raise GameError(_refused(scene, why, left), why=f"fight:{exc.reason}") from exc
    if battle.refused():
        intent = command.intent
        reasons = {getattr(event, "reason", "") for event in battle.events}
        said = narrate(battle.events, battle.names)
        there = _why_not_there(intent, scene, far="out of range" in said)
        if "Behind " in there:
            said = said.replace("out of range", "no clear line to it")
        told = [said + there]
        told += _on_the_way(intent, scene, reasons)
        told += [_what_stands_in_the_way(reason, intent, scene) for reason in sorted(reasons)]
        raise GameError(
            _refused(scene, " ".join(filter(None, told)), left),
            why=f"fight:{min(filter(None, reasons), default='refused')}",
        )


def _why_no_help(intent: PlayerIntent, scene: Scene) -> str:
    """Why nobody can be helped who isn't within reach, or needs none."""
    zones, target = scene.view.actor_zone, intent.target_id
    if intent.intent_type != "help" or target not in zones or not scene.actor.action_available:
        return ""
    there = zones[target]
    away = scene.ground.distance_ft(zones[scene.actor.entity_id], there) or 0
    if away > 5:
        return f"Help reaches 5 ft: {scene.names[target]}, at {there}, is {away} ft away."
    return (
        "Help is for a foe who still stands, for somebody dying or burning, or for somebody a "
        f"spell holds, and {scene.names[target]} is none of these."
    )


def _on_the_way(intent: PlayerIntent, scene: Scene, reasons: Collection[str]) -> list[str]:
    """What kept a move from its cell."""
    if intent.intent_type != "move":
        return []
    cell = intent.target_zone_id or ""
    edge = over_an_edge(cell, scene) if scene.ground.has_heights else ""
    if "insufficient_movement" not in reasons:
        return [edge]
    return [edge or the_long_way(cell, scene), _slowed(scene)]


def _slowed(scene: Scene) -> str:
    """What halves the Speed of the one whose turn it is on a part of the map."""
    halving = [
        f"the {srd.name_of('spells', e.spell_id)} of {scene.names[e.owner_id]}"
        for e in scene.view.emanations.values()
        if e.halves_speed and scene.actor.entity_id not in e.spared_ids
    ]
    if not halving:
        return ""
    return (
        f"Speed is halved in {' and in '.join(halving)}, and what was walked before counts "
        "against the half."
    )


def _in_plain_words(detail: str, scene: Scene) -> str:
    """What the engine says of a refusal, with names in place of its ids."""
    said = re.sub(
        r"(?:\w+_id=)?'([^']+)'",
        lambda found: scene.names.get(found[1], re.sub("[_-]", " ", found[1])),
        detail,
    )
    return f"{said}."


# Why a class feature was refused, by the engine's one word for it.
_WHY_NOT_NOW = {
    "not_first_attack": (
        "Reckless Attack, which a Brutal Strike needs too, is decided with the first attack roll "
        "of a turn: leave it out."
    ),
    "used_this_turn": "A turn has one Brutal Strike: attack without it.",
    "no_strength_attack": (
        "A Brutal Strike takes Strength: attack with a Melee weapon or one with Finesse."
    ),
    "already_moved": "Steady Aim is for a turn without movement: use it before moving.",
    "invalid_weapon": "Sacred Weapon takes a Melee weapon that is carried: name it as `weapon`.",
    "no_attack_action": (
        "Sacred Weapon goes with the Attack action: use it before the attack that ends the action."
    ),
    "no_qualifying_hit": (
        "Stunning Strike follows a hit with a Monk weapon or an Unarmed Strike: attack first, "
        "and name the creature just hit."
    ),
    "no_flurry_hit": (
        "Open Hand Technique follows a strike of Flurry of Blows that hit, once for each hit: "
        "use Flurry of Blows, attack with an Unarmed Strike, and name the creature just hit."
    ),
    "not_an_action_spell": "Quickened Spell is for a spell that takes an action to cast.",
    "leveled_spell_cast": (
        "No Quickened Spell after a level 1+ spell in the same turn. To cast two spells, "
        "quicken first: a spell cast with the Action ends the turn."
    ),
    "slot_spent_this_turn": (
        "A turn has room for one spell slot, and this turn's is spent. A cantrip, or a spell cast "
        "without a slot, can follow."
    ),
    "quickened_this_turn": "A spell was quickened this turn, so only a cantrip can follow.",
}


def _why_not_now(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    """Why a Speed of 0, or a class feature, stands in the way."""
    if reason == "speed_zero" and scene.actor.speed_held:
        return "Steady Aim: the Speed is 0 until this turn ends."
    if reason == "leveled_spell_cast" and scene.actor.quickened_this_turn:
        reason = "quickened_this_turn"
    if reason == "no_qualifying_hit" and intent.feature_id == OPEN_HAND:
        reason = "no_flurry_hit"
    way = _own_way_out(scene.view, scene.actor.entity_id)
    if reason == "speed_zero" and way is not None and way.spell_id != BURNING:
        return f"{_held_by(way)}: use escape_grapple first."
    return _WHY_NOT_NOW.get(reason, "")


def _why_the_rider_failed(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    """What is missing for the feature named with an attack or a cast."""
    if intent.feature_id not in ("reckless-attack", "quickened-spell"):
        return ""
    name = srd.name_of("features", intent.feature_id)
    who = scene.names[scene.actor.entity_id]
    if reason == "feature_not_granted":
        return f"{who} doesn't have {name}: leave `feature` out."
    if reason == "no_uses_remaining":
        return (
            f"{name} costs 2 Sorcery Points, more than {who} has left. Without `feature` "
            "the spell is cast as usual."
        )
    return ""


def _why_the_item_is_gone(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    if reason not in ("no_uses_remaining", "no_charges_remaining") or not intent.item_id:
        return ""
    return (
        f"{scene.names[scene.actor.entity_id]} has used up every "
        f"{srd.name_of('items', intent.item_id)} they carry. One that somebody else carries is "
        "for that hero's turn: use_item with `targets`."
    )


def _how_much_there_is(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    """What `amount` can be, once it was more than the pool or the item gives."""
    if reason != "invalid_charge_spend":
        return ""
    who = scene.names[scene.actor.entity_id]
    counters = scene.view.custom_counters_by_entity.get(scene.actor.entity_id, {})
    if feature := intent.feature_id:
        spent = counters.get(FEATURE_USE_COUNTER_PREFIX + feature, {}).get("spent", 0)
        left = scene.uses.get(feature, 0) - spent
        if (intent.pool_points or 0) > left:
            name = srd.name_of("features", feature)
            if left < 1:
                return f"{who} has nothing left of {name} until a rest brings it back."
            return f"{who} has {left} left of {name}: `amount` {left}."
        return _NO_AMOUNT
    item = srd.lookup("items", intent.item_id or "")
    limit = next(
        (using.most_charges(a) for a in item.activities if a.id == intent.activity_id), None
    )
    if limit is None or item.uses is None:
        return _NO_AMOUNT
    spent = counters.get(ITEM_USE_COUNTER_PREFIX + item.slug, {}).get("spent", 0)
    # Of what isn't used up the engine counts one, however many are carried.
    copies = scene.equipment.count(item.slug)
    left = int(item.uses.max) * (copies if item.uses.auto_destroy else 1) - spent
    most = min(limit or left, left)
    one = ""
    if copies > 1 and not item.uses.auto_destroy:
        one = f" Carrying {copies} of them counts as one."
    if left < 1:
        return f"No charges are left until they come back.{one}"
    if left == 1:
        return f"1 charge is left: `amount` 1.{one}"
    upto = f"1 to {most}" if most > 1 else "1"
    return (
        f"One use takes up to {most} charge{'s' if most > 1 else ''}, and {left} are left: "
        f"`amount` {upto}.{one}"
    )


_NO_AMOUNT = "`amount` changes nothing about this: leave it out."


# Of features played by hand, what no tool can record.
_BEYOND_A_RULING = {
    "uncanny-metabolism": " No tool gives Focus Points back: only the healing can be recorded.",
}


def _what_stands_in_the_way(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    """What to know or to do about a refusal that the engine gives one word for."""
    if why := (
        _why_not_now(reason, intent, scene)
        or _why_the_rider_failed(reason, intent, scene)
        or _why_the_item_is_gone(reason, intent, scene)
        or _how_much_there_is(reason, intent, scene)
    ):
        return why
    me = scene.actor.entity_id
    if reason == "out_of_range" and intent.intent_type == "attack" and intent.spell_id:
        force, spec = scene.view.constructs, CONSTRUCTS[intent.spell_id]
        cell = next(f.zone_id for f in force.values() if f.owner_id == me)
        return (
            f"{srd.name_of('spells', intent.spell_id)} is at {cell}. It moves up to "
            f"{spec.move_ft} ft and strikes a creature within {spec.reach_ft} ft of it."
        )
    if reason in ("out_of_range", "target_invalid"):
        return _what_its_target_needs(intent, scene, far=reason == "out_of_range")
    if reason == _NOT_WORKED_OUT:
        how = NOT_PLAYED.format("this").partition(". ")[2]
        return how + _BEYOND_A_RULING.get(intent.feature_id or "", "")
    if reason == "no_action_economy":
        return _what_was_used(intent, scene)
    if reason == "no_spellcasting" and me in scene.view.transformations:
        return "Nobody casts spells in the form of a Beast."
    if reason == "no_spellcasting" and "rage" in scene.features:
        return "Nobody casts spells while raging."
    if reason == "invalid_form" and intent.spell_id:
        return (
            "`form` takes a Beast whose Challenge Rating is no higher than the target's, or than "
            "the level of a target without one. find_monsters lists Beasts."
        )
    if reason == "invalid_form":
        return (
            "`form` takes a Beast that the Druid's level allows: its text gives the highest "
            "Challenge Rating, and from which level it may fly."
        )
    return ""


def _what_was_used(intent: PlayerIntent, scene: Scene) -> str:
    if intent.item_id in THROWN and scene.actor.attacks_remaining:
        return (
            "One attack of the Attack action can be replaced so, and that was done. "
            "Another attack is left."
        )
    return "What it takes was used this turn already."


def _what_its_target_needs(intent: PlayerIntent, scene: Scene, *, far: bool) -> str:
    """Why the engine turned down whom an action was aimed at."""
    if intent.excluded_target_ids:
        return _whom_to_spare(intent, scene)
    if intent.target_ids and (leap := LEAPS_FT.get(intent.spell_id or "")):
        first = scene.names[intent.target_ids[0]]
        return f"It leaps to the others from the first one named: up to {leap} ft from {first}."
    if not far and (intent.spell_id == "spare-the-dying" or intent.item_id == "healers-kit"):
        return "It is for a character at 0 HP who is neither dead nor stable."
    return what_a_smite_needs(intent.spell_id)


_SCULPTS = "sculpt-spells"


def _whom_to_spare(intent: PlayerIntent, scene: Scene) -> str:
    """What `spare` takes, and what is missing for it here."""
    rule = (
        "`spare` is for a spell that lets its caster choose, and for the Evocation spells of "
        "someone with Sculpt Spells: up to 1 + the spell's level creatures that they see."
    )
    spell = srd.library().get_spell(intent.spell_id or "")
    if spell is None:
        return rule
    if str(spell.school) != "evo":
        return f"{rule} {spell.name} is no Evocation spell."
    if _SCULPTS in scene.features:
        return rule
    evoker = srd.lookup("subclasses", "evoker")
    level = next(grant.level for grant in evoker.granted_features if grant.slug == _SCULPTS)
    name = scene.names[scene.actor.entity_id]
    return f"{rule} {name} doesn't have Sculpt Spells: an Evoker gets it at Wizard level {level}."


def _spares_too_many(intent: PlayerIntent, scene: Scene, battle: Battle) -> bool:
    """Whether the engine places the area once nobody is left out of it."""
    if not intent.excluded_target_ids:
        return False
    for_all = intent.model_copy(update={"excluded_target_ids": None, "target_ids": None})
    return preview_area(battle.handle, scene.actor.entity_id, for_all) is not None


def _to_spare(intent: PlayerIntent, scene: Scene, caught: str) -> str:
    """Tell an Evoker that a friend in the area can be kept safe."""
    spell = srd.library().get_spell(intent.spell_id or "")
    if (
        spell is None
        or str(spell.school) != "evo"
        or _SCULPTS not in scene.features
        or "(a friend)" not in caught
    ):
        return ""
    return " Sculpt Spells can keep friends safe: name them in `spare`."


def _free_cast(
    campaign: Campaign, battle: Battle, actor: Combatant, *, moving: Collection[str] = ()
) -> str:
    """The engine reports a spell cast without a slot, as Magic Initiate gives, with
    the level of a slot. Take that level off the story and say what paid for it.
    ``moving``: the spells that ``actor`` can put on a new creature."""
    for place, event in enumerate(battle.events):
        if not isinstance(event, SpellCast) or event.actor_id != actor.entity_id:
            continue
        spell = srd.lookup("spells", event.spell_id)
        if event.slot_level != spell.level or spell.level == 0:
            return ""
        battle.events[place] = event.model_copy(update={"slot_level": None})
        if spell.slug in moving:
            # The engine tells the old hold's end as Concentration lost, and it goes on.
            battle.events[:] = [e for e in battle.events if not isinstance(e, ConcentrationDropped)]
            return f"No slot was spent: {spell.name} moved on from a creature at 0 HP."
        counters = battle.view.custom_counters_by_entity.get(actor.entity_id, {})
        spent = counters.get(SLOTLESS_CAST_COUNTER_PREFIX + spell.slug, {}).get("spent", 0)
        total = 0 if spell.slug in actor.at_will_casts else actor.slotless_casts.count(spell.slug)
        chosen = next((c.picks for c in campaign.characters if c.id == actor.entity_id), [])
        return f"{spell.name} was cast {grants.slotless(chosen, spell.slug, total, spent)}."
    return ""


# What a feature leaves for the rest of the turn or longer, which no event tells.
_WHAT_NOW = {
    "steady-aim": (
        "{who} has Advantage on the next attack roll this turn, and can't move for the rest of it."
    ),
    "reckless-attack": (
        "{who} attacks recklessly: attack rolls against them have Advantage until their next turn."
    ),
}


def _sacred_weapon(campaign: Campaign, intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """What Sacred Weapon gives its weapon, which no event tells."""
    if intent.feature_id != "sacred-weapon":
        return ""
    owner = next(c for c in campaign.characters if c.id == scene.actor.entity_id)
    left, most = _uses_left("channel-divinity-paladin", campaign, scene, battle)
    bonus = max(1, derive(owner.build).ability_modifiers["charisma"])
    return (
        f"{srd.name_of('items', intent.weapon_id or '')} is a Sacred Weapon until the fight ends "
        f"or the feature is used again: +{bonus} to attack rolls with it, and an attack with "
        "`damage_type` 'radiant' deals that in place of its normal damage. "
        f"{left} of {most} Channel Divinity left."
    )


def _quickened(campaign: Campaign, intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    if intent.feature_id != "quickened-spell":
        return ""
    left, most = _uses_left("font-of-magic", campaign, scene, battle)
    return (
        "Quickened Spell: cast with the Bonus Action. Only a cantrip can follow this turn. "
        f"{left} of {most} Sorcery Points left."
    )


def _stunning_strike(campaign: Campaign, intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """What a Stunning Strike left that no event tells, and after a hit that it is open."""
    if "stunning-strike" not in scene.features:
        return ""
    name = scene.names[scene.actor.entity_id]
    if intent.feature_id == "stunning-strike":
        target = scene.names[intent.target_id or ""]
        saved = any(isinstance(event, SaveRolled) and event.succeeded for event in battle.events)
        struck = next(c for c in battle.view.initiative if c.entity_id == intent.target_id)
        if saved:
            after = (
                f"{target} saved: until {name}'s next turn its Speed is halved, and the next "
                "attack roll against it has Advantage."
            )
        elif "stunned" in struck.condition_immunities:
            after = f"{target} is immune to being Stunned: the failed save does nothing to it."
        else:
            after = f"{target} is Stunned until {name}'s next turn."
        left, most = _uses_left("monks-focus", campaign, scene, battle)
        return f"{after} {left} of {most} Focus Points left."
    if intent.intent_type != "attack" or scene.actor.stunning_strike_used_this_turn:
        return ""
    hit = [
        battle.names[event.target_id]
        for event in battle.events
        if isinstance(event, AttackRolled)
        and event.attacker_id == scene.actor.entity_id
        and event.is_hit
        and is_monk_weapon(srd.library().get_weapon(event.weapon_id or ""))
        and event.target_id not in battle.view.dead_ids
    ]
    if not hit or not _uses_left("monks-focus", campaign, scene, battle)[0]:
        return ""
    return f"Stunning Strike is open on {hit[-1]}: `use_feature` with `targets`, this turn."


def _open_hand(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """After a hit of a Flurry of Blows, that Open Hand Technique is open, and what no
    event tells: what Addle left, and that a Push had nowhere to go."""
    if OPEN_HAND not in scene.features:
        return ""
    if intent.feature_id == OPEN_HAND:
        target = battle.names[intent.target_id or ""]
        addled = any(
            isinstance(event, EffectApplied) and event.effect.name == "Addled"
            for event in battle.events
        )
        if addled:
            return f"{target} makes no Opportunity Attacks until its next turn."
        stuck = any(
            isinstance(event, SaveRolled) and event.ability == "str" and not event.succeeded
            for event in battle.events
        ) and not any(isinstance(event, CombatantMoved) for event in battle.events)
        return f"{target} stays where it is: the way behind it isn't free." if stuck else ""
    me = next(c for c in battle.view.initiative if c.entity_id == scene.actor.entity_id)
    if (
        intent.intent_type != "attack"
        or me.open_hand_on is None
        or me.open_hand_on in battle.view.dead_ids
    ):
        return ""
    return (
        f"Open Hand Technique is open on {battle.names[me.open_hand_on]}: `use_feature` with "
        "`option` Addle, Push or Topple and `targets`, before the next strike."
    )


def _turn_undead(campaign: Campaign, intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """How long the turned stay turned, which no event tells."""
    if intent.activity_id != TURN_UNDEAD:
        return ""
    me = scene.actor.entity_id
    turned = [battle.names[i] for i, by in battle.view.turned_by_entity.items() if me in by]
    sears = "sear-undead" in scene.features
    lasts = (
        f"Turned for a minute: {', '.join(turned)}. On their turns they run from "
        f"{scene.names[me]} and do nothing else, and they make no Opportunity Attacks. "
        f"{'Any damage but that of Sear Undead' if sears else 'Any damage'} ends it, and so does "
        f"{scene.names[me]} being Incapacitated or dying. "
        if turned
        else ""
    )
    left, most = _uses_left("channel-divinity-cleric", campaign, scene, battle)
    return f"{lasts}{left} of {most} Channel Divinity left."


def _what_now(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    said = _WHAT_NOW.get(intent.feature_id or "", "")
    me = scene.actor.entity_id
    ended = (
        intent.feature_id == "reckless-attack"
        and not next(c for c in battle.view.initiative if c.entity_id == me).reckless
    )
    if ended:
        said = (
            "{who} attacked recklessly: attack rolls against them had Advantage until this "
            "turn of theirs began."
        )
    if intent.feature_id == "reckless-attack" and not any(
        not {"Reckless Attack", "Brutal Strike"}.isdisjoint(event.causes)
        for event in battle.events
        if isinstance(event, AttackRolled) and event.attacker_id == me
    ):
        said += " This attack didn't use Strength, so it got no Advantage from it."
    return said.format(who=scene.names[me])


# What a Brutal Strike leaves on the creature it hit, by the engine's name for it.
_AFTER_A_BLOW = {
    "Hamstrung": "{foe}'s Speed is 15 ft less until {who}'s next turn.",
    "Staggered": "{foe} has Disadvantage on its next saving throw.",
    "Off Balance": "{foe} makes no Opportunity Attacks until {who}'s next turn.",
    "Sundered": (
        "The next attack roll of somebody other than {who} against {foe} gets +5, until {who}'s "
        "next turn."
    ),
}


def _brutal_strike(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """What no event tells of a Brutal Strike: what its effect does, that the way after a
    Forceful Blow wasn't open, and that the roll was none."""
    if not intent.brutal_strike:
        return ""
    me = scene.actor.entity_id
    who = battle.names[me]
    roll = next(
        (e for e in battle.events if isinstance(e, AttackRolled) and e.attacker_id == me), None
    )
    if roll is None:
        return ""
    if "Brutal Strike" not in roll.causes:
        why = "had Disadvantage" if roll.disadvantage_sources else "didn't use Strength"
        return f"This attack {why}, so it was no Brutal Strike, and this turn's isn't spent."
    left = {e.effect.name for e in battle.events if isinstance(e, EffectApplied)}
    foe = battle.names[roll.target_id]
    said = [text.format(who=who, foe=foe) for name, text in _AFTER_A_BLOW.items() if name in left]
    followed = any(isinstance(e, ActorMoved) and e.actor_id == me for e in battle.events)
    if roll.is_hit and intent.target_zone_id and not followed:
        said.append(
            f"{who} doesn't follow: {intent.target_zone_id} isn't free, or is more than half "
            f"their Speed away, or not straight toward {foe}."
        )
    return " ".join(said)


def _not_pushed(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """Whom a shove, a Forceful Blow or Repelling Blast hit and didn't move, which no event
    tells."""
    own = [*takewhile(lambda event: event.type != "turn_ended", battle.events)]
    moved = {e.actor_id for e in own if isinstance(e, CombatantMoved)}
    free = "the way straight behind it isn't free"
    if scene.ground.has_heights:
        free += ", or there is an edge"
    if intent.intent_type == "shove" and intent.shove_push:
        failed = [e.target_id for e in own if isinstance(e, SaveRolled) and not e.succeeded]
        return "\n".join(
            f"{battle.names[who]} isn't pushed: {free}." for who in failed if who not in moved
        )
    blast = intent.spell_id == "eldritch-blast" and "repelling-blast" in scene.features
    if not blast and "forceful-blow" not in intent.brutal_strike:
        return ""
    hit = dict.fromkeys(
        e.target_id
        for e in own
        if isinstance(e, AttackRolled)
        and e.attacker_id == scene.actor.entity_id
        and e.is_hit
        and (blast or "Brutal Strike" in e.causes)
    )
    out = moved | battle.view.dead_ids | {*(intent.excluded_target_ids or ())}
    why = "it is larger than Large, or " if blast else ""
    return "\n".join(
        f"{battle.names[who]} isn't pushed: {why}{free}." for who in hit if who not in out
    )


# Monk's Focus by the engine's name for each way that costs a point: what it does.
_WITH_A_POINT = {
    "Patient Defense (Focus Point)": "Patient Defense with a Focus Point: Disengage and Dodge",
    "Step of the Wind": "Step of the Wind with a Focus Point: Disengage and Dash",
}


def _monks_focus(
    campaign: Campaign, request: Request, intent: PlayerIntent, scene: Scene, battle: Battle
) -> str:
    """Which way of Patient Defense or Step of the Wind was taken, and the points left."""
    free = request.action == "use_feature" and intent.intent_type in ("dash", "disengage")
    if free:
        name, does, adds = (
            ("Step of the Wind", "the Dash", "Disengage")
            if intent.intent_type == "dash"
            else ("Patient Defense", "the Disengage", "Dodge")
        )
        way = (
            f"{name} without a Focus Point: {does}, as a Bonus Action. With one (`option`: "
            f"'Focus Point') it is the {adds} action as well."
        )
    elif intent.feature_id == "monks-focus":
        activities = srd.lookup("features", "monks-focus").activities
        chosen = next((a.name for a in activities if a.id == intent.activity_id), "")
        if chosen not in _WITH_A_POINT:
            return ""
        way = f"{_WITH_A_POINT[chosen]}, as one Bonus Action."
    else:
        return ""
    left, most = _uses_left("monks-focus", campaign, scene, battle)
    return f"{way} {left} of {most} Focus Points left."


def _uses_left(pool: str, campaign: Campaign, scene: Scene, battle: Battle) -> tuple[int, int]:
    """What is left of the uses of ``pool`` to the one whose turn it was, and the most."""
    owner = next(c for c in campaign.characters if c.id == scene.actor.entity_id)
    most = grants.feature_uses(owner.build, derive(owner.build))[pool]
    counters = battle.view.custom_counters_by_entity.get(owner.id, {})
    spent = counters.get(FEATURE_USE_COUNTER_PREFIX + pool, {}).get("spent", 0)
    return most - spent, most


# What a hit with the weapon left behind, in the numbers of a later turn.
_MARKS = {
    "sap": "has Disadvantage on its next attack roll",
    "slow": "moves 10 ft less until {who}'s next turn",
    "vex": "gives {who} Advantage on the next attack roll against it",
}


def _mastered(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """The masteries that change only a later roll or move, which the engine
    applies and reports nowhere."""
    if intent.intent_type != "attack" or intent.weapon_id is None:
        return ""
    weapon = srd.library().get_weapon(intent.weapon_id)
    if weapon is None or weapon.mastery is None or not can_use_mastery(scene.actor, weapon):
        return ""
    mark = _MARKS.get(str(weapon.mastery))
    own = list(takewhile(lambda event: event.type != "turn_ended", battle.events))
    me = scene.actor.entity_id
    rolls = [e for e in own if isinstance(e, AttackRolled) and e.attacker_id == me]
    if mark is None or not rolls or not rolls[0].is_hit:
        return ""
    hit = rolls[0].target_id
    hurt = any(isinstance(e, DamageApplied) and e.target_id == hit and e.amount for e in own)
    if hit in battle.view.dead_ids or not (hurt or weapon.mastery == "sap"):
        return ""
    who = scene.names[me]
    return f"{str(weapon.mastery).title()}: {scene.names[hit]} {mark.format(who=who)}."


def _power_of_the_hit(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """The power that a weapon has for a hit, where the engine leaves it to the table."""
    if intent.intent_type != "attack" or intent.weapon_id is None:
        return ""
    me = scene.actor.entity_id
    own = takewhile(lambda event: event.type != "turn_ended", battle.events)
    hits = [e for e in own if isinstance(e, AttackRolled) and e.attacker_id == me and e.is_hit]
    weapon = srd.lookup("items", intent.weapon_id)
    return using.after_a_hit(weapon) if hits and weapon is not None else ""


def _scene(campaign: Campaign, battle: Battle) -> Scene:
    actor = battle.current()
    owner = next((c for c in campaign.characters if c.id == actor.entity_id), None)
    sheet = derive(owner.build) if owner else None
    return Scene(
        view=battle.view,
        grid=_running(campaign).scene,
        ground=battle.ground,
        names=battle.names,
        actor=actor,
        equipment=owner.build.equipment if owner else (),
        spells=tuple(castable(owner)) if owner else (),
        forms=tuple(picks.named(owner.picks, "form")) if owner else (),
        on_oneself=frozenset(grants.on_oneself(sheet) if sheet else ()),
        features=tuple(sheet.features) if sheet else (),
        uses=grants.feature_uses(owner.build, sheet) if owner and sheet else {},
        movement=movement_by_cell(battle.handle, actor.entity_id),
        barred=barred_by_armor(owner) if owner else "",
        huge=_huge(campaign, battle),
    )


def _huge(campaign: Campaign, battle: Battle) -> frozenset[str]:
    blocks = {m.entity_id: m.monster_template_slug for m in _running(campaign).foes}
    blocks |= {i: stat_block_of(battle.view, i) or blocks.get(i) for i in battle.names}
    return frozenset(
        i
        for i, slug in blocks.items()
        if slug and str(srd.lookup("monsters", slug).creature_size) in ("huge", "gargantuan")
    )


def _check_turn(character: str, scene: Scene, battle: Battle) -> None:
    name = scene.names[scene.actor.entity_id]
    if not _means(character, scene.actor.entity_id, battle):
        raise GameError(f"It is {name}'s turn, not {character[:60]}'s.")


def _means(wanted: str, entity_id: str, battle: Battle) -> bool:
    """Whether ``wanted`` names this creature of the players. Refused when it fits another of
    theirs too. A part of a name is never a foe's here: "Stone" is Mira Stone, whatever Stone
    Giant she fights."""
    names, view = battle.names, battle.view
    played = {i: name for i, name in names.items() if battle.controlled(view, i)}
    found = matching(wanted, names, part=False) or matching(wanted, played)
    if entity_id in found and len(found) > 1:
        raise several(wanted, [names[i] for i in found])
    return entity_id in found


def _refused(scene: Scene, why: str, left: str) -> str:
    return (
        f"Not possible, and nothing was spent. {why}\n"
        f"It is still {scene.names[scene.actor.entity_id]}'s turn: {left}."
    )


def _who_is_caught(intent: PlayerIntent, scene: Scene, battle: Battle) -> str | None:
    """Everyone the area would catch, friends too, or ``None`` for an action without
    an area or with one the engine will refuse. Refuses an area that misses a creature
    or the cell the assistant named: a Cone too short, a Sphere that doesn't reach the
    second."""
    me = scene.actor.entity_id
    named = {*(intent.target_ids or filter(None, [intent.target_id]))} - {me}
    # A spell for "up to six creatures" in its area takes the ones named.
    area = preview_area(battle.handle, me, intent.model_copy(update={"target_ids": None}))
    if area is None:
        return None
    aimed_at = {scene.names[i]: scene.view.actor_zone[i] for i in named}
    if cell := intent.target_zone_id:
        aimed_at[cell] = cell
    missed = [name for name, zone in aimed_at.items() if zone not in area.cells]
    ground = scene.ground
    where = f"{area.size_ft}-ft {area.shape} from {area.origin}{_height(area.origin, ground)}"
    if missed:
        behind = scene.behind(area.origin, {name: aimed_at[name] for name in missed})
        solid = {"a wall": "something solid stands", "higher ground": "higher ground lies"}
        between = " and ".join(
            f"{solid[what]} between {area.origin} and {', '.join(sorted(names))}"
            for what, names in behind.items()
        )
        between = between and f": {between}"
        if area.shape == "emanation":
            instead = "Move first, or leave that name out."
        elif area.direction is not None:
            instead = (
                "It points in one of eight directions from its user. Move first, or name only "
                "creatures or a `cell` that it can reach."
            )
        else:
            instead = "Aim it at a `cell` that catches everyone meant, or leave that name out."
        raise GameError(
            _refused(
                scene,
                f"The {where} wouldn't reach {', '.join(sorted(missed))}{between}. {instead}",
                _left(scene.actor),
            )
        )
    caught = [
        f"{scene.names[i]} ({'the caster' if i == me else 'a friend'})"
        if i in scene.friends
        else scene.names[i]
        for i in area.affected_ids
    ]
    spared = [scene.names[i] for i in area.spared_ids]
    return (
        f"The {where} would catch {', '.join(caught) or 'no one'}"
        f"{f', and spare {", ".join(spared)}' if spared else ''}."
    )


def _why_not_there(intent: PlayerIntent, scene: Scene, *, far: bool) -> str:
    """What is in the way of the place or the creatures it was aimed at: the engine
    calls all of it out of range (``far``) or an invalid target."""
    zones, ground = scene.view.actor_zone, scene.ground
    here = zones[scene.actor.entity_id]
    targets = intent.target_ids or filter(None, [intent.target_id])
    aimed_at = {scene.names[t]: zones[t] for t in targets if t != scene.actor.entity_id}
    said = []
    if (cell := intent.target_zone_id) is not None:
        aimed_at[cell] = cell
        standing = [
            scene.names[c.entity_id]
            for c in scene.view.initiative
            if c.is_alive and zones[c.entity_id] == cell
        ]
        height = _height(cell, ground)
        said.append(f"{cell}{height and f'{height},'} is {ground.distance_ft(here, cell)} ft away.")
        said += [f"{name} stands at {cell}." for name in standing]
        if "blinded" in scene.view.active_conditions.get(scene.actor.entity_id, set()) and (
            _must_be_seen(intent)
        ):
            said.append(f"{scene.names[scene.actor.entity_id]} is Blinded and can't see it.")
    told = far or len(aimed_at) > 1
    for name, zone in aimed_at.items():
        if name != cell and (told or ground.elevation_ft(zone) != ground.elevation_ft(here)):
            away = ground.distance_ft(here, zone)
            said.append(f"{name}, at {zone}{_height(zone, ground)}, is {away} ft away.")
    for what, hidden in scene.behind(here, aimed_at).items():
        said.append(f"Behind {what} from here: {', '.join(hidden)}.")
    return "".join(f" {line}" for line in said)


def _must_be_seen(intent: PlayerIntent) -> bool:
    """Whether it goes to a place its user "can see", as a teleport and a conjured
    creature do."""
    slug = intent.spell_id or intent.feature_id or ""
    teleport = TELEPORT_SPELLS.get(slug) or TELEPORT_FEATURES.get(slug)
    return slug in SUMMONS or (teleport is not None and teleport.seen)


def _used(intent: PlayerIntent, scene: Scene) -> str:
    if intent.intent_type not in ("use_item", "use_feature"):
        return ""
    category, slug = leftovers.source(intent)
    mark = " (homebrew)" if srd.is_own(category, slug) else ""
    used = srd.shown(srd.lookup(category, slug).name)
    return f"{scene.names[scene.actor.entity_id]} uses {used}{mark}."


# ── reporting ────────────────────────────────────────────────────────────────


def _story(campaign: Campaign, battle: Battle) -> str:
    """What happened, one sentence each: a creature's steps joined into one
    move, and no line for what the next line says anyway."""
    told: list[CombatEvent] = []
    quoted: set[str] = set()
    for event in _worth_telling(battle, _dropped_once(_with_curses(battle))):
        if isinstance(event, ActionOutcomeText):
            told.append(_in_words(event, campaign, battle, quoted))
            continue
        last = told[-1] if told else None
        if event.type == "turn_ended" or (
            isinstance(event, IntentSubmitted)
            and event.intent_type in _SAID_ANYWAY
            and not _stands_idle(event, last, battle)
        ):
            continue
        if not narrate([event], battle.names):
            continue  # nothing to say, so it doesn't make a turn look used
        if (
            isinstance(event, ActorMoved | CombatantMoved)
            and isinstance(last, type(event))
            and last.actor_id == event.actor_id
        ):
            told[-1] = event.model_copy(
                update={
                    "from_zone": last.from_zone,
                    "distance_ft": last.distance_ft + event.distance_ft,
                }
            )
            continue
        if _idle_turn(event, last):
            told.pop()
        told.append(event)
    if _ended_with_its_round(battle):
        del told[max(i for i, event in enumerate(told) if event.type == "round_started") :]
    told = [_with_heights(event, battle.ground) for event in told]
    if told and told[-1].type == "turn_started":
        told.pop()  # the line under the story says whose turn it is
    blocks = [foe.monster_template_slug or "" for foe in _running(campaign).foes]
    story = _shortened(narrate(told, battle.names | act_names(blocks)))
    return f"{story}\n{_YOURS}" if quoted else story


def _worth_telling(battle: Battle, events: Iterable[CombatEvent]) -> Iterator[CombatEvent]:
    """The ``events`` without what no player asks about: which conditions and effects leave the
    dead, that their place in the order comes up, and 0 damage where a save says that all of
    it was avoided."""
    dead = battle.view.dead_ids - {e.target_id for e in battle.events if isinstance(e, Death)}
    saved = ""
    for event in events:
        match event:
            case Death():
                dead.add(event.target_id)
            case TurnStarted() if event.actor_id in dead:
                continue
            case EffectApplied() if event.effect.target_id in dead:
                continue
            case ConditionApplied() | ConditionRemoved() | EffectExpired() if (
                event.target_id in dead
            ):
                continue
            case EffectExpired(reason="concentration_drop") if (
                event.source is not None and event.name == event.source.name
            ):
                continue  # what only marked the concentration, whose end is told
            case DamageApplied(amount=0, adjustments=()) if event.target_id == saved:
                continue
        saved = event.target_id if isinstance(event, SaveRolled) and event.succeeded else ""
        yield event


def _stands_idle(event: IntentSubmitted, last: CombatEvent | None, battle: Battle) -> bool:
    """Whether a creature that the server plays lets its whole turn go by, as one that is
    Stunned does."""
    who = event.actor_id
    return (
        event.intent_type == "pass"
        and isinstance(last, TurnStarted)
        and last.actor_id == who
        and who not in battle.view.dead_ids
        and not _at_zero(who, battle)
        and not battle.controlled(battle.view, who)
    )


def _with_heights(event: CombatEvent, ground: GridTopology) -> CombatEvent:
    """A move from one height to another says how high it ends."""
    if not isinstance(event, ActorMoved | CombatantMoved):
        return event
    before, now = map(ground.elevation_ft, (event.from_zone, event.to_zone))
    if before == now:
        return event
    height = level(now) if now else "height 0 ft"
    return event.model_copy(update={"to_zone": f"{event.to_zone}, {height}"})


def _dropped_once(events: Iterable[CombatEvent]) -> Iterator[CombatEvent]:
    """The ``events`` with a lost concentration once: the engine tells it for each creature
    the spell was on."""
    dropped: set[tuple[str, str]] = set()
    for event in events:
        if isinstance(event, SpellCast):
            dropped.clear()
        elif isinstance(event, ConcentrationDropped):
            spell = event.source.id if event.source is not None else event.effect_name
            if (lost := (event.target_id, spell)) in dropped:
                continue
            dropped.add(lost)
        yield event


_WHEN_CURSED_FALL = re.compile(r"If the cursed target drops to 0 Hit Points,[^.]*\.")


def _with_curses(battle: Battle) -> Iterator[CombatEvent]:
    """What happened, and after the fall of a hero whom a lycanthrope cursed, what its text
    says of that. The curse can be many turns old."""
    curses: dict[str, ActionOutcomeText] = {}
    down: set[str] = set()
    old = len(battle.earlier)
    for place, event in enumerate([*battle.earlier, *battle.events]):
        if place >= old:
            yield event
        if isinstance(event, HealingApplied):
            down.discard(event.target_id)
        elif isinstance(event, Unconscious):
            down.add(event.target_id)
            curse = curses.pop(event.target_id, None)
            if curse and place >= old:
                yield curse
        elif isinstance(event, ActionOutcomeText):
            said = _WHEN_CURSED_FALL.findall(" ".join(event.text))
            # The bite that fells the hero quotes all of it.
            for target in {*event.target_ids} - down if said else ():
                curses[target] = event.model_copy(update={"target_ids": [target], "text": said})


def _shortened(story: str) -> str:
    """The start and the end of a story too long for one reply: once the heroes are down,
    their allies can fight on for many rounds."""
    if len(story) <= _MOST_TOLD:
        return story
    half = _MOST_TOLD // 2
    start, end = story[:half].rpartition("\n")[0], story[-half:].partition("\n")[2]
    cut = story.count("\n") - start.count("\n") - end.count("\n") - 1
    return f"{start}\n({cut} lines are left out here. What they changed is counted.)\n{end}"


# Under a story that quotes the text of a stat block.
_YOURS = (
    "What the story tells is applied. A stat block's text (also says) is yours to judge for what "
    "the story doesn't tell yet: where it holds, tell it, and record Hit Points and conditions "
    "with make_ruling."
)


def _in_words(
    event: ActionOutcomeText, campaign: Campaign, battle: Battle, quoted: set[str]
) -> ActionOutcomeText:
    """The event with its text written out, the first time ``quoted`` sees it."""
    foes = {f.entity_id: f.monster_template_slug for f in _running(campaign).foes}
    slug = stat_block_of(battle.view, event.actor_id) or foes.get(event.actor_id)
    said = "\n".join(event.text)
    text = plain(said)
    if slug and (monster := srd.library().get_monster(slug)):
        for act in (*monster.actions, *monster.legendary_actions):
            if act.slug == event.action_slug:
                text = srd.act_text(monster, act, said)
    seen = text in quoted
    quoted.add(text)
    return event.model_copy(update={"text": ["as above." if seen else text]})


def _idle_turn(event: CombatEvent, last: CombatEvent | None) -> bool:
    """A turn that ends without a word: a dead creature's, or a pass."""
    return (
        last is not None
        and last.type == "turn_started"
        and event.type in ("turn_started", "round_started")
    )


def _why_not(campaign: Campaign, battle: Battle) -> str | None:
    """Why the fight can't go on, or ``None`` when the replay stands where the last call left
    it. By newer rules it does so too, unless they change something that happened in it."""
    fight = _running(campaign)
    if fight.stands != battle.stands():
        return _or_updated(_BROKEN, fight)
    return None if _matches(campaign, battle) else _MISMATCHED


def _or_updated(why: str, fight: Fight) -> str:
    return why if fight.rules == rules_version() else _UPDATED


def _matches(campaign: Campaign, battle: Battle) -> bool:
    """The characters are as the fight has them."""
    hp = battle.view.tracked_hp
    return all(hp.get(c.id, c.hp) == c.hp for c in campaign.characters) and all(
        (npc.wounds, npc.dead) == _hurt_in(npc, foe, battle.view)
        for npc, foe in _fighting_npcs(campaign)
    )


def _fighting_npcs(campaign: Campaign) -> list[tuple[Npc, EncounterMemberSpec]]:
    foes = {foe.entity_id: foe for foe in _running(campaign).foes}
    return [(npc, foes[npc.id]) for npc in campaign.npcs if npc.id in foes]


def _hurt_in(npc: Npc, foe: EncounterMemberSpec, view: LiveCombatView) -> tuple[int, bool]:
    """An NPC's Hit Points lost, and whether they died, as the fight stands. Aid alone gives
    more than the stat block's."""
    left = max(0, view.tracked_hp.get(foe.entity_id, foe.hp_current))
    above = lasting.hp_raise(npc.lasting)
    return max(-above, foe.hp_max - left), foe.entity_id in view.dead_ids


def _report(
    campaign: Campaign, battle: Battle, *, lead: str = "", note: str = "", whole: bool = False
) -> str:
    """Save where the characters stand and write out what happened. A decided
    fight closes itself."""
    fight = _running(campaign)
    fight.rules, fight.stands = rules_version(), battle.stands()
    _save_characters(campaign, battle)
    story = [
        lead,
        _story(campaign, battle),
        note,
        *leftovers.of_the_others(battle),
        _reactions_spent(campaign, battle),
        _unseen(campaign, battle),
    ]
    if battle.question is not None and not whole:
        return "\n".join(filter(None, [*story, _question(battle, battle.question)]))
    decision = battle.decision()
    if decision is not None:
        return "\n".join(filter(None, [*story, _close(campaign, battle, _ENDINGS[decision])]))
    return "\n".join(filter(None, [*story, _standing(campaign, battle, whole=whole)]))


# The Reactions that a hero's Opportunity Attack leaves no room for.
_REACTION_SPELLS = ("shield", "counterspell")


def _reactions_spent(campaign: Campaign, battle: Battle) -> str:
    """Of a hero whose Reaction went on an Opportunity Attack, which the server makes for them:
    what it left them no Reaction for. Their next turn, which brings it back, may be here."""
    struck = {
        e.attacker_id
        for e in battle.events
        if isinstance(e, AttackRolled) and e.is_opportunity_attack
    }
    heroes = {c.id: c for c in campaign.characters}
    lines = []
    for creature in battle.view.initiative:
        hero = heroes.get(creature.entity_id)
        if hero is None or hero.id not in struck:
            continue
        if missed := _reactions_of(hero):
            verb = "was" if creature.reaction_available else "is"
            lines.append(
                f"{hero.name}'s Reaction went on the Opportunity Attack: until their next turn "
                f"there {verb} none for {_or(missed)}. {_how_to_hold_back(hero)}"
            )
    return "\n".join(lines)


# What ends the Invisible condition. SRD 5.2 Invisibility and its Potion: "makes an attack roll,
# deals damage, or casts a spell"; Hide: "you make a sound louder than a whisper, an enemy finds
# you, you make an attack roll, or you cast a spell with a Verbal component".
_SHOWN = "they make an attack roll, deal damage or cast a spell."
_FOUND_OUT = (
    "they make an attack roll or cast a spell with a Verbal component, or until they make a sound "
    "louder than a whisper or an enemy finds them. The last two are for the game master to say: "
    "make_ruling ends it with `kind` end_condition."
)


def _unseen(campaign: Campaign, battle: Battle) -> str:
    """Of a hero who has just become Invisible until they attack, or stopped being so by an
    Opportunity Attack: that the server makes those, and how to hold them back."""
    struck, hiding, now, over = "", "", dict[str, str](), set[str]()
    for event in battle.events:
        match event:
            case AttackRolled(is_opportunity_attack=True):
                struck = event.attacker_id
            case IntentSubmitted():
                struck, hiding = "", event.actor_id if event.intent_type == "hide" else ""
            case TurnStarted():
                struck = hiding = ""
            case ConditionApplied(condition="invisible"):
                now[event.target_id] = _FOUND_OUT if event.target_id == hiding else _SHOWN
            case ConditionRemoved(condition="invisible"):
                now.pop(event.target_id, None)
                over |= {event.target_id} & {struck}
    lines = []
    for hero in campaign.characters:
        lasts = any(
            "invisible" in effect.statuses and not hides_until_it_acts(effect)
            for effect in get_actor_active_effects(battle.handle, hero.id)
        )
        if hero.id in over:
            lines.append(
                f"{hero.name}'s Opportunity Attack ended their Invisible condition. "
                f"{_how_to_hold_back(hero)}"
            )
        elif hero.id in now and not lasts:
            lines.append(
                f"{hero.name} stays Invisible until {now[hero.id]} An Opportunity Attack "
                f"counts, and is made at once. {_how_to_hold_back(hero)}"
            )
    return "\n".join(lines)


def _reactions_of(hero: Character) -> list[str]:
    """What the fight asks ``hero`` about, which an Opportunity Attack leaves no Reaction for."""
    features = derive(hero.build).features
    known = castable(hero)
    return [
        *(srd.name_of("features", f) for f in features if f in REACTION_FEATURES),
        *(srd.name_of("spells", s) for s in _REACTION_SPELLS if s in known),
    ]


def _or(names: Sequence[str]) -> str:
    return " or ".join(names)


def _how_to_hold_back(hero: Character) -> str:
    return (
        f"To hold them back, call fight_action with action no_reaction and character {hero.name} "
        "at any time: it costs nothing, and react allows them again."
    )


def _question(battle: Battle, asked: ReactionOffer) -> str:
    """The Reaction the fight stopped at, and what each answer does."""
    view, who = battle.view, battle.names[asked.reactor_id]
    health = health_of(battle, _reactor(battle, asked))
    foe = battle.names[asked.triggering_actor_id]
    if asked.spell_id is None:
        return _asked_of_a_feature(battle, asked, f"{who} ({health})", foe)
    spell = srd.lookup("spells", asked.spell_id).name
    if asked.trigger == "hit_by_attack":
        happens = f"{foe}'s attack roll of {asked.attack_total} hits {who}'s AC {asked.armor_class}"
        does = f"+5 AC until the start of {who}'s next turn, so this attack misses"
    else:
        cast = srd.lookup("spells", asked.triggering_spell_id or "").name
        happens = f"{foe} is casting {cast}"
        does = f"{foe} makes a Constitution saving throw, and on a failure the spell is wasted"
        if asked.trigger == "targeted_by_magic_missile":
            happens += f" at {who}"
            does = f"no damage from it, and +5 AC until the start of {who}'s next turn"
    pays = "without a slot"
    if asked.slot_level is not None:
        pools = (view.spell_slots_by_entity, view.pact_slots_by_entity)
        left = sum(pool.get(asked.reactor_id, {}).get(asked.slot_level, 0) for pool in pools)
        pays = f"a level {asked.slot_level} slot, {left} left"
    return (
        f"THE FIGHT WAITS FOR A PLAYER. {happens}.\n"
        f"{who} ({health}) can cast {spell} as a Reaction ({pays}): {does}.\n"
        f"Ask {who}'s player and wait for the answer. Then call fight_action with action react to "
        "cast it, or no_reaction to let it happen."
    )


def _asked_of_a_feature(battle: Battle, asked: ReactionOffer, who: str, foe: str) -> str:
    actor = _reactor(battle, asked)
    name = battle.names[asked.reactor_id]
    if asked.trigger == "attack_deflected":
        first, *others = [battle.names[i] for i in asked.target_ids]
        others_too = (
            f", or in `targets` one of these instead: {', '.join(others)}" if others else ""
        )
        return (
            f"THE FIGHT WAITS FOR A PLAYER. Nothing is left of {foe}'s attack.\n"
            f"{who} can throw it back for a Focus Point ({asked.uses_left} left): a Dexterity "
            "saving throw, or damage of two Martial Arts dice + the Dexterity modifier.\n"
            f"Ask {name}'s player and wait for the answer. Then call fight_action with action "
            f"react to throw it at {first}{others_too}. no_reaction keeps the point."
        )
    damage = asked.damage or {}
    kinds = " and ".join(f"{amount} {kind}" for kind, amount in damage.items())
    if asked.feature_id == "stones-endurance":
        bonus = ability_modifier(actor.constitution)
        does = f"1d12 {bonus:+} less damage, {_count(asked.uses_left or 0, 'use')} left"
    elif asked.feature_id == "uncanny-dodge":
        does = f"half of the damage, rounded down: {sum(damage.values()) // 2}"
    elif asked.feature_id == "superior-hunters-defense":
        does = f"Resistance to {' '.join(damage)} damage until the end of this turn"
    else:
        level = actor.classes.get("monk", actor.character_level)
        does = f"1d10 {ability_modifier(actor.dexterity) + level:+} less damage"
    called = srd.name_of("features", asked.feature_id or "")
    return (
        f"THE FIGHT WAITS FOR A PLAYER. {foe} is about to deal {name} {kinds} damage.\n"
        f"{who} can take a Reaction, {called} ({does}).\n"
        f"Ask {name}'s player and wait for the answer. Then call fight_action with action react "
        "to take it, or no_reaction to let it happen."
    )


def _count(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def _reactor(battle: Battle, asked: ReactionOffer) -> Combatant:
    return next(c for c in battle.view.initiative if c.entity_id == asked.reactor_id)


def _save_characters(campaign: Campaign, battle: Battle) -> None:
    view = battle.view
    fighting = _fighting_npcs(campaign)
    _save_spells(campaign, battle, {npc.id for npc, _ in fighting} | battle.characters)
    for npc, foe in fighting:
        npc.wounds, npc.dead = _hurt_in(npc, foe, view)
        _save_uses(npc, view)
    for character in campaign.characters:
        if character.id not in battle.characters:
            continue
        character.hp = max(0, view.tracked_hp[character.id])
        character.dead = character.id in view.dead_ids
        character.spell_slots = dict(view.spell_slots_by_entity.get(character.id, {}))
        character.pact_slots = dict(view.pact_slots_by_entity.get(character.id, {}))
        character.counters = {
            key: dict(count)
            for key, count in view.custom_counters_by_entity.get(character.id, {}).items()
        }


def _save_uses(npc: Npc, view: LiveCombatView) -> None:
    """What the NPC has used up of the stat block's N/Day. In another form they use that one's."""
    block = npcs.block_of(npc)
    if block is None or npc.id in view.transformations:
        return
    left = {
        key: count
        for uses in view.monster_action_uses_by_entity.get(npc.id, {}).values()
        for key, count in uses.uses_remaining.items()
    }
    used = {key: most - left.get(key, most) for key, most in npcs.uses_a_day(block).items()}
    npc.uses = {key: count for key, count in used.items() if count}


def _save_spells(campaign: Campaign, battle: Battle, fighting: Collection[str]) -> None:
    """Which spells are on whom, for after the fight."""
    for who in lasting.everyone(campaign):
        if who.id in battle.view.dead_ids:
            who.lasting = []
        elif who.id in fighting:
            effects = get_actor_active_effects(battle.handle, who.id)
            who.lasting = lasting.after_a_fight(who.lasting, effects)
        else:
            # On somebody who isn't here, but held by a caster who is and may have let go.
            who.lasting = [
                one
                for one in who.lasting
                if not lasting.is_held(one) or one.by not in fighting or _still_holds(battle, one)
            ]


def _still_holds(battle: Battle, one: Lasting) -> bool:
    return any(
        lasting.is_for_another(effect) and effect.origin == one.effect.origin
        for effect in get_actor_active_effects(battle.handle, one.by)
    )


def _close(campaign: Campaign, battle: Battle | None, ending: str) -> str:
    """End the fight: the characters keep what they have left."""
    fight = _running(campaign)
    lying = {npc.id for npc in campaign.npcs if campaign.lies(npc)}
    campaign.fight = None
    SHELF.forget(fight)
    lines = [ending]
    if battle is not None:
        rounds = battle.view.round_number - _ended_with_its_round(battle)
        lines[0] += f" It took {rounds} round{'s' if rounds > 1 else ''}. Dice seed {fight.seed}."
    else:
        lines.append(_began_against(fight))
    if rulings := _rulings(fight):
        lines.append("Rulings in this fight, not from the rules engine:")
        lines += [f"- {ruling.reason}" for ruling in rulings]
    fought = {member.entity_id for member in fight.party}
    others = {foe.entity_id for foe in fight.foes}
    conditions = False
    for character in campaign.characters:
        if character.id in fought:
            used = discard_used_up(character)
            gone = f" Used up: {', '.join(map(srd.marked, used))}." if used else ""
            left = [] if character.dead else _left_with(character.id, not character.hp, battle)
            had = f" Still {', '.join(left)}." if left else ""
            told = f"{_down(character, battle)}{gone}{_thrown(character, battle)}{had}"
            lines.append(f"- {summary(character)}{told}")
            conditions = conditions or bool(left)
    for npc in campaign.npcs:
        if npc.id in others:
            out = battle is not None and npc.id in battle.view.knocked_out_ids
            down = npc.id in lying
            left = [] if npc.dead else _left_with(npc.id, out or down, battle)
            had = f" Still {', '.join(left)}." if left else ""
            fate = _KNOCKED_OUT if out else _FALLEN if down else _fate(npc)
            lines.append(f"- {npc.name} (NPC): {fate}{had}")
            conditions = conditions or bool(left)
    if conditions:
        lines.append(_AFTERWARDS)
    if spells := lasting.told(campaign, fought | others):
        lines.append(f"Spells still on, which count in the next fight too: {spells}.")
    lines.append(plot.after_fight(campaign))
    return "\n".join(filter(None, lines))


# SRD 5.2 Knocking Out a Creature.
_KNOCKED_OUT = (
    "knocked out, with 1 HP. They start a Short Rest, and stay Unconscious until they regain any "
    "Hit Points or someone uses an action for first aid (a DC 10 Wisdom (Medicine) check)."
)


# Of an NPC at 0 Hit Points whose death saves the fight didn't finish. SRD 5.2: a Stable
# creature "regains 1 Hit Point after 1d4 hours".
_FALLEN = (
    "down and Unconscious, not dead, and kept with 1 HP. They come round when somebody tends them, "
    "or by themselves after 1d4 hours. If they die after all, record it with change_hp."
)


def _thrown(character: Character, battle: Battle | None) -> str:
    """Whoever threw a weapon may pick it up again, so the sheet keeps it."""
    thrown = {
        event.weapon_id
        for event in ((*battle.earlier, *battle.events) if battle else ())
        if isinstance(event, AttackRolled) and event.thrown and event.attacker_id == character.id
    }
    names = ", ".join(srd.marked(slug) for slug in sorted(filter(None, thrown)))
    return f" Thrown, and still on the sheet: {names}." if names else ""


def _at_zero(entity_id: str, battle: Battle) -> bool:
    return battle.view.tracked_hp.get(entity_id, 1) <= 0


_DEATH_SAVES = (DeathSaveStarted, DeathSaveRolled, Stabilized)


def _ended_with_its_round(battle: Battle) -> bool:
    """Whether the blow that won the fight also ended its round, so that the engine has begun
    another that nobody plays."""
    if battle.decision() != "victory" or battle.view.round_number == 1:
        return False
    starts = [i for i, event in enumerate(battle.events) if event.type == "round_started"]
    foes = battle.view.encounter_ids
    # A foe that lies at 0 Hit Points has lost already. A hero's death save counts after the end.
    return bool(starts) and all(
        event.type in leftovers.NO_EFFECT
        or (isinstance(event, _DEATH_SAVES) and event.target_id in foes)
        for event in battle.events[starts[-1] + 1 :]
    )


def _fate(npc: Npc) -> str:
    return f"{npcs.state(npc) or 'their stat block is out of use'}."


def _down(character: Character, battle: Battle | None) -> str:
    """What a character at 0 Hit Points needs as the fight ends. SRD 5.2: a Stable
    creature "regains 1 Hit Point after 1d4 hours"."""
    if character.dead or character.hp:
        return ""
    creature = battle and next(c for c in battle.view.initiative if c.entity_id == character.id)
    state = _dying(creature) if creature else "dying"
    return (
        f" At 0 HP and {state}: change_hp when somebody heals them. They can't rest before that."
        f"{f' {WAKES}' if state == 'stable' else ''}"
    )


# Under a closed fight that somebody left with a condition.
_AFTERWARDS = (
    "Conditions aren't kept outside a fight, and the next one starts without them. Tell the "
    "players how each ends. One that its cause gives no end, as Petrified often is, stays until "
    "something in the story ends it."
)


def _left_with(entity_id: str, out: bool, battle: Battle | None) -> list[str]:
    """The conditions somebody still has as the fight ends, besides Prone, which standing
    up ends, and those of being ``out``: at 0 Hit Points or knocked out."""
    if battle is None:
        return []
    told = {"prone", "unconscious", "incapacitated"} if out else {"prone"}
    return sorted(battle.view.active_conditions.get(entity_id, set()) - told)


def _lost(campaign: Campaign, why: str) -> str:
    text = _close(campaign, None, f"The fight had to be closed: {why}.")
    return (
        f"{text}\nThis action was not taken. The characters stand as they did after the last "
        "one. Tell the players how the fight ends, or start it again with the foes left."
    )


def _began_against(fight: Fight) -> str:
    """The foes of a fight that can't be played again, for whoever wants to start another."""
    foes = ", ".join(foe.name for foe in fight.foes if foe.side != "party")
    return f"It began against {foes}. Which of them have fallen can't be told any more."


# The lines below still say where everyone is. Another chat may have moved somebody before.
_NOT_DRAWN = "not drawn: nobody's place changed in this action"


def _standing(campaign: Campaign, battle: Battle, *, whole: bool) -> str:
    """Whose turn it is, what they can still do, and where everyone is. The map is drawn once
    a round and when somebody moved, and all of it, however big, for ``whole``. While a
    Reaction is asked about, the distances are from whoever may take it."""
    view, actor, asked = battle.view, battle.current(), battle.question
    here = view.actor_zone[asked.reactor_id if asked else actor.entity_id]
    turn = f"Round {view.round_number}, {battle.names[actor.entity_id]}'s turn"
    lines = [_question(battle, asked), f"{turn}."] if asked else [f"{turn}: {_left(actor)}."]
    lines += [] if asked else _open_to(campaign, battle)
    grid = _running(campaign).scene
    homebrew = _homebrew(_running(campaign))
    present = [c for c in view.initiative if c.entity_id not in view.dead_ids]
    letters = letters_of(battle, present)
    bad = {*grid.difficult_terrain_cells}.union(*(g.cells for g in view.grounds if g.difficult))
    drawing = draw(grid, {view.actor_zone[i]: letter for i, letter in letters.items()}, whole=whole)
    code = _running(campaign).map_code
    known = drawing and not whole and battle.shows_the_same_map()
    about = _NOT_DRAWN if known else "column,row; one cell is 5 ft"
    lines.append(f"On the map{f' {code}' if code else ''} ({about}):")
    lines += [] if known else drawing
    for creature in present:
        mark = f" ({letters[creature.entity_id]})" if drawing else ""
        placed = _placed(battle, creature, here, mark)
        # Its letter hides the ground below it on the map.
        rough = view.actor_zone[creature.entity_id] in bad
        lines.append(
            f"{placed}{', on rough ground' if rough else ''}"
            f"{', homebrew' if creature.entity_id in homebrew else ''}"
        )
    lines += [
        f"- {srd.name_of('spells', f.spell_id)} of {battle.names[f.owner_id]}: at {f.zone_id}"
        f"{_height(f.zone_id, battle.ground)}"
        for f in view.constructs.values()
    ]
    lines += [_around(battle, e) for e in view.emanations.values()]
    lines += [_lying(battle, g) for g in view.grounds]
    # Dead foes are no news. A dead hero always counts.
    if whole or not battle.nobody_fell() or view.dead_ids & view.party_ids:
        fallen = ", ".join(battle.names[i] for i in sorted(view.dead_ids))
        lines += [f"Dead: {fallen}."] if fallen else []
    out = view.dead_ids | view.knocked_out_ids
    foes = [
        c
        for c in present
        if c.entity_id in view.encounter_ids - out and not _at_zero(c.entity_id, battle)
    ]
    turned = [c for c in foes if c.entity_id in view.turned_by_entity]
    if foes and all(c.has_fled or c in turned for c in foes):
        what = "turned or fleeing" if turned else "fleeing"
        lines.append(f"Every foe left is {what}: if nobody goes after them, end_fight fits.")
    return "\n".join(lines)


def _open_to(campaign: Campaign, battle: Battle) -> list[str]:
    """What the creature whose turn it is can do now, besides what anybody can."""
    view, actor = battle.view, battle.current()
    lines = []
    block = stat_block_of(view, actor.entity_id)
    if block is not None:
        lines.append(f"Attacks in this form: {', '.join(block_attacks(block).values())}.")
    if weapons := _bonus_weapons(campaign, battle):
        lines.append(
            f"A bonus attack is open with {', '.join(map(srd.marked, weapons))}: attack with "
            "bonus_action true."
        )
    lines += _marks(battle)
    if actor.action_available:
        lines += _ways_out(battle)
    return lines


def _around(battle: Battle, emanation: EmanationView) -> str:
    """The line of the area that a spell keeps around its caster."""
    names = battle.names
    inside = [
        names[c.entity_id] for c in battle.view.initiative if c.entity_id in emanation.affected_ids
    ]
    spell = srd.name_of("spells", emanation.spell_id)
    owner = names[emanation.owner_id]
    return (
        f"- {spell} within {emanation.size_ft} ft of {owner} on every side: it moves along"
        f"{', and halves Speed there' if emanation.halves_speed else ''}. "
        f"In it now: {', '.join(inside) or 'nobody it affects'}."
    )


def _lying(battle: Battle, ground: GroundView) -> str:
    """The line of the area that a spell keeps on the ground."""
    names = battle.names
    does = lasting_ground(srd.lookup("spells", ground.spell_id))
    assert does is not None  # nosec B101  # the ground is of it
    owner = names[ground.owner_id]
    says = ["Difficult Terrain"] if does.difficult else []
    if "step" in does.caught:
        says.append("damage for every 5 ft gone in it")
    if "enter" in does.caught:
        when = "starts" if "start" in does.caught else "ends"
        says.append(f"a save for whoever comes in or {when} a turn there")
    if does.drifts_ft:
        says.append(f"it drifts {does.drifts_ft} ft away as each turn of {owner} starts")
    inside = [
        names[c.entity_id] for c in battle.view.initiative if c.entity_id in ground.inside_ids
    ]
    return (
        f"- {srd.name_of('spells', ground.spell_id)} of {owner}: the {ground.size_ft}-ft "
        f"{ground.shape} from {ground.origin}, {_squares(ground.cells)}: {', '.join(says)}. "
        f"In it now: {', '.join(inside) or 'nobody'}."
    )


def _squares(cells: Collection[str]) -> str:
    """Which squares an area covers: "columns 2 to 5, rows 3 to 6"."""
    columns, rows = map(set, zip(*map(parse_cell, cells), strict=True))
    said = f"{span('column', columns)}, {span('row', rows)}"
    return said if len(cells) == len(columns) * len(rows) else f"within {said}"


def _homebrew(fight: Fight) -> set[str]:
    """The creatures with a stat block that isn't from the SRD."""
    return {
        foe.entity_id
        for foe in fight.foes
        if srd.is_own("monsters", foe.monster_template_slug or "")
    }


def letters_of(battle: Battle, present: list[Combatant]) -> dict[str, str]:
    """A letter for each creature on the map: capitals for the players' side,
    in an order that stays the same as others fall."""
    ours, theirs = iter(ascii_uppercase), iter(ascii_lowercase)
    marks = {
        entity_id: next(ours if battle.with_the_party(battle.view, entity_id) else theirs, "?")
        for entity_id in battle.names
    }
    return {creature.entity_id: marks[creature.entity_id] for creature in present}


def _bonus_weapons(campaign: Campaign, battle: Battle) -> list[str]:
    """The carried weapons a bonus attack could be made with now."""
    actor = battle.current().entity_id
    owner = next((c for c in campaign.characters if c.id == actor), None)
    if owner is None:
        return []
    carried = {*owner.build.equipment, UNARMED}
    opened = open_bonus_attacks(battle.handle, actor)
    return sorted({slug for attack in opened for slug in attack.weapon_ids} & carried)


def _marks(battle: Battle) -> list[str]:
    """The Hex or Hunter's Mark of the current creature that has nobody standing to be on."""
    view, me = battle.view, battle.current()
    now = view.marks_to_move.get(me.entity_id, frozenset())
    later = view.marks_to_move_later.get(me.entity_id, frozenset())
    who = battle.names[me.entity_id]
    return [
        f"{who} can move {srd.name_of('spells', slug)} to a new creature now: cast_spell takes the "
        "Bonus Action and no slot."
        for slug in sorted(now)
        if me.bonus_action_available
    ] + [
        f"{who} can move {srd.name_of('spells', slug)} to a new creature from their next turn on, "
        "without a slot. Cast in this turn it takes one."
        for slug in sorted(later)
    ]


def _own_way_out(view: LiveCombatView, entity_id: str) -> WayOut | None:
    """What escape_grapple tries for this creature."""
    return next((w for w in view.ways_out_by_entity.get(entity_id, []) if w.by_itself), None)


def _held_by(way: WayOut) -> str:
    if way.spell_id == BURNING:
        return "Burning, 1d4 Fire damage as each turn starts"
    return f"Held by {srd.name_of('spells', way.spell_id)}" if way.spell_id else "Grappled"


def _ways_out(battle: Battle) -> list[str]:
    """What the current creature can do about what holds it, or an ally of it."""
    view, me = battle.view, battle.current().entity_id
    own = _one_of_each(w for w in view.ways_out_by_entity.get(me, []) if w.by_itself)
    lines = [
        f"{_held_by(way)}: escape_grapple{f' (`option` {called(way)!r})' if len(own) > 1 else ''} "
        f"takes the action for {_roll_against(way)}."
        for way in own
    ]
    for entity_id, ways in view.ways_out_by_entity.items():
        if entity_id == me or not battle.with_the_party(view, entity_id):
            continue
        others = _one_of_each(w for w in ways if w.by_others)
        dying = _at_zero(entity_id, battle)
        lines += [
            _freed_by_help(battle, entity_id, way, named=dying or len(others) > 1) for way in others
        ]
    return lines


def _one_of_each(ways: Iterable[WayOut]) -> list[WayOut]:
    """The first way out of each spell, which is the one the engine takes."""
    first: dict[str | None, WayOut] = {}
    for way in ways:
        first.setdefault(way.spell_id, way)
    return [*first.values()]


def _freed_by_help(battle: Battle, entity_id: str, way: WayOut, *, named: bool) -> str:
    """What somebody beside a held or burning friend can do. ``named``: `help` alone would do
    something else."""
    who = battle.names[entity_id]
    helped = f"help with `option` {called(way)!r}" if named else "help"
    if way.spell_id == BURNING:
        dying = " and a failed death save each time" if _at_zero(entity_id, battle) else ""
        return (
            f"{who} is burning, 1d4 Fire damage as each of their turns starts{dying}: {helped} "
            "from someone within 5 ft of them takes the action and puts the flames out."
        )
    frees = f"{_roll_against(way)} that frees them" if way.ability else "freeing them"
    return (
        f"{who} is held by {srd.name_of('spells', way.spell_id or '')}: {helped} from someone "
        f"within 5 ft of them takes the action for {frees}."
    )


def _roll_against(way: WayOut) -> str:
    if way.spell_id == BURNING:
        return "rolling on the ground, which leaves them Prone and puts it out"
    ability = full_ability(way.ability or "").title()
    skill = f" ({SKILL_DISPLAY_NAMES[way.skill]}) check" if way.skill else " saving throw"
    return f"{'an' if ability[0] in 'AI' else 'a'} {ability}{skill} against DC {way.dc}"


def _left(actor: Combatant) -> str:
    parts = [
        "action" if actor.action_available else "",
        "additional action (not for a spell)" if actor.extra_actions_remaining else "",
        "bonus action" if actor.bonus_action_available else "",
        f"{actor.movement_remaining} ft of movement" if actor.movement_remaining else "",
        "reaction" if actor.reaction_available else "",
    ]
    text = f"has {', '.join(filter(None, parts)) or 'nothing'} left"
    if actor.attack_action_engaged and actor.attacks_remaining:
        more = actor.attacks_remaining
        text += f", with {more} more attack{'s' if more > 1 else ''} in the Attack action"
    if strikes := actor.flurry_strikes_remaining:
        text += f", with {strikes} Unarmed Strike{'s' if strikes > 1 else ''} of Flurry of Blows"
    if actor.spent_slot_this_turn:
        text += ", and no second spell slot this turn"
    return text


def _placed(battle: Battle, creature: Combatant, here: str, mark: str) -> str:
    view, entity_id = battle.view, creature.entity_id
    zone = view.actor_zone[entity_id]
    ground = battle.ground
    away = ground.distance_ft(here, zone)
    parts = [
        health_of(battle, creature),
        *(["ally"] if is_ally(battle, entity_id) else []),
        f"at {zone}{_height(zone, ground)}" + (f", {away} ft away" if away else ""),
        *_hidden(here, zone, battle),
        *sorted(view.active_conditions.get(entity_id, set())),
        *_left_on(battle, creature),
        *(["fleeing"] if creature.has_fled and not _at_zero(entity_id, battle) else []),
    ]
    if entity_id in view.knocked_out_ids:
        parts.append("knocked out")
    return f"- {battle.names[entity_id]}{mark}: {', '.join(parts)}"


def _left_on(battle: Battle, creature: Combatant) -> list[str]:
    """What lasts on a creature and is no condition."""
    view, spell = battle.view, _concentrates_on(battle, creature)
    weapon = view.sacred_weapons.get(creature.entity_id)
    unseen = "invisible" in view.active_conditions.get(creature.entity_id, set())
    told = {
        "a spell's light shows it (Invisible gives it nothing)": unseen
        and battle.outlined(creature.entity_id),
        "burning": any(
            way.spell_id == BURNING for way in view.ways_out_by_entity.get(creature.entity_id, ())
        ),
        "raging": creature.entity_id in view.raging_ids,
        "turned (runs, until damaged)": creature.entity_id in view.turned_by_entity,
        "reckless (attacks against them have Advantage)": creature.reckless,
        "dodging": creature.dodging,
        "no Opportunity Attacks": creature.holds_opportunity_attacks,
        f"concentrating on {spell}": bool(spell),
        "Speed halved": creature.speed_halved_by is not None,
        "the next attack on it has Advantage": creature.open_to_attack_by is not None
        or creature.lit_by_guiding_bolt,
    }
    left = [text for text, holds in told.items() if holds]
    if weapon is not None:
        left.append(f"Sacred Weapon on {srd.name_of('items', weapon)} (`damage_type` 'radiant')")
    return left


def _concentrates_on(battle: Battle, creature: Combatant) -> str:
    """The name of the spell that a creature concentrates on, or "" for one that doesn't."""
    if creature.concentration_effect_id is None:
        return ""
    for target, held, _ in battle.view.concentration_chain.get(creature.entity_id, []):
        for effect in get_actor_active_effects(battle.handle, target):
            if effect.id == held and effect.source is not None:
                return effect.source.name
    return "a spell"


def _height(zone: str, ground: GridTopology) -> str:
    """How high a place lies, unless it is the map's ground."""
    feet = ground.elevation_ft(zone)
    return f", {level(feet)}" if feet else ""


def is_ally(battle: Battle, entity_id: str) -> bool:
    """On the party's side and played by the server."""
    view = battle.view
    return battle.with_the_party(view, entity_id) and not battle.controlled(view, entity_id)


def _hidden(here: str, zone: str, battle: Battle) -> list[str]:
    if not battle.ground.has_line_of_sight(here, zone):
        return ["out of sight"]
    return ["behind half cover"] if battle.ground.cover_between(here, zone) == "half" else []


def health_of(battle: Battle, creature: Combatant) -> str:
    """The players' own creatures by the number, a foe as the players see it.
    SRD 5.2 Bloodied: "at half its Hit Points or fewer"."""
    view, entity_id = battle.view, creature.entity_id
    hp = view.tracked_hp.get(entity_id, creature.hp_current)
    saves = entity_id in battle.characters or creature.like_a_character
    dying = f", {_dying(creature)}" if hp <= 0 and saves else ""
    if battle.with_the_party(view, entity_id):
        extra = view.tracked_temp_hp.get(entity_id, 0)
        return f"{hp}/{creature.hp_max} HP{f' (+{extra} temporary)' if extra else ''}{dying}"
    if hp <= 0:
        return f"down{dying}"
    if hp * 2 <= creature.hp_max:
        return "Bloodied"
    return "hurt" if hp < creature.hp_max else "unhurt"


def _dying(creature: Combatant) -> str:
    saves = DeathSaveState.from_dict(creature.death_saves)
    if saves.is_stable:
        return "stable"
    return f"dying with {saves.successes} of 3 death saves made and {saves.failures} of 3 failed"


# ── looking and closing ──────────────────────────────────────────────────────


@asynccontextmanager
async def as_it_stands(campaign: Campaign, *, keeps: bool = True) -> AsyncIterator[Battle | None]:
    """The running fight, for looking at, or ``None``. ``keeps`` as in ``replayed``."""
    fight = campaign.fight
    if fight is None:
        yield None
        return
    try:
        async with replayed(fight, keeps=keeps) as battle:
            why = _why_not(campaign, battle)
            if why is None:
                yield battle
                return
    except ReplayError:
        why = _or_updated(_BROKEN, fight)
    raise GameError(
        f"A fight is open and can't go on: {why}. Close it with end_fight. The characters stand "
        "as they did after the last action, so it can be started again. "
        f"{_began_against(fight)}"
    )


async def show(campaign: Campaign) -> str:
    """Where a running fight stands, without changing anything."""
    _running(campaign)
    try:
        async with as_it_stands(campaign) as battle:
            return _standing(campaign, battle, whole=True) if battle is not None else ""
    except GameError as exc:
        return str(exc)


async def end(campaign: Campaign) -> str:
    """Close a fight the rules haven't decided: foes that flee, a truce."""
    ending = "The fight is closed."
    try:
        async with as_it_stands(campaign) as battle:
            return _close(campaign, battle, ending)
    except GameError:  # it can't go on
        return _close(campaign, None, ending)


__all__ = [
    "MAX_AT_PARTY_SIDE",
    "MAX_FOES",
    "act",
    "as_it_stands",
    "end",
    "health_of",
    "is_ally",
    "letters_of",
    "rule",
    "show",
    "start",
]
