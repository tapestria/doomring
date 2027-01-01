"""From what a player says to what the engine takes: one action as an intent."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise, takewhile
from typing import Any, Literal, cast, get_args

from dnd5e_engine import (
    REACTION_FEATURES,
    CastOption,
    GridScene,
    LiveCombatView,
    PlayerIntent,
    brutal_strike_choice,
    cast_options,
    cell_id,
    parse_cell,
    resolved_feature_activities,
)
from dnd5e_engine.activities.conjuration import CONSTRUCTS, SUMMONS
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS, Teleport
from dnd5e_engine.areas import area_activity, area_template, creature_count
from dnd5e_engine.events import DamageType, IntentType
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.rules.conditions import conditions_block_actions
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spell_clauses import (
    ITEMS_THAT_BIND,
    NOT_ON_THE_UNWILLING,
    ONLY_ON,
    can_be_bound,
)
from dnd5e_engine.spellcasting import (
    attack_count,
    counted_activity,
    creatures_affected,
    damage_choices,
    follows_a_hit,
    lasting_emanation,
    only_on_its_caster,
    resistance_choices,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.views import BURNING, WayOut

from glitnir_mcp import gear, lasting, picks, srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import kind_of
from glitnir_mcp.names import matching, several
from glitnir_mcp.srd import key
from glitnir_mcp.using import SHAPES, Way, check_on_a_turn, check_way_on_a_turn, pick, way

Action = Literal[
    "attack",
    "cast_spell",
    "use_item",
    "use_feature",
    "move",
    "dash",
    "dodge",
    "disengage",
    "hide",
    "help",
    "grapple",
    "shove",
    "stand_up",
    "escape_grapple",
    "drop_concentration",
    "end_turn",
    "react",
    "no_reaction",
]

UNARMED = "unarmed-strike"
_TOO_LONG = frozenset({"minute", "hour", "day"})
# Reactions the engine resolves as the action of the caster's next turn.
_ANSWERS = frozenset({"hellish-rebuke"})
_ENCHANTS_A_WEAPON = "magic-weapon"
_AIMED_KINDS = frozenset({"attack", "damage", "heal", "save"})
_ON_THE_MAP = frozenset({"cast_spell", "move", "use_feature", "use_item"})
_WITH_A_SAVE = frozenset({"cast_spell", "use_feature", "use_item"})
_AT_A_POINT = frozenset({"circle", "cube", "cylinder", "sphere", "square"})
NOT_PLAYED = (
    "The rules engine can't work out {}. Tell what happens from its text, which get_srd_entry "
    "gives, and record Hit Points and conditions with make_ruling."
)
# Spells that fill an area, of which the engine plays the save of one creature.
ONE_OF_ITS_AREA = frozenset(
    {
        "blade-barrier",
        "confusion",
        "conjure-celestial",
        "stinking-cloud",
        "wall-of-fire",
        "wall-of-thorns",
        "wind-wall",
    }
)
_NAMES_ITS_TARGET = {
    "grapple": "who to grapple",
    "help": "the foe next to the hero that an ally will attack, or who is dying there, to "
    "stabilize them, or whom a spell holds there, to free them, or who is burning there, to put "
    "the flames out",
    "shove": "who to shove",
}
# The features that go with an attack or a cast, and with which. The same call carries
# the targets and the weapon, or the spell.
_RIDERS = {"reckless-attack": "attack", "quickened-spell": "cast_spell"}
# The two ways to use a Monk's Focus that are also free. The plain name is the free one,
# so that no Focus Point is spent unasked: the action it is, and the engine's name for
# the way that costs a point.
_MONK_FORMS = {
    "patient defense": ("disengage", "Patient Defense (Focus Point)"),
    "step of the wind": ("dash", "Step of the Wind"),
}
# What says that one of them is to cost a Focus Point, or is not. Any other words are
# asked about, so that neither the point nor the Bonus Action goes on a guess.
_WITH_POINT_SAID = frozenset(
    f"{lead}focus point"
    for lead in ("", "1 ", "a ", "one ", "with ", "with a ", "spend a ", "spend 1 ", "use a ")
)
_FREE_SAID = frozenset(
    {"", "free", "no point", "no focus point", "without focus point", "without a focus point"}
)
# What a Brutal Strike is called, or an effect of one.
_BRUTAL = frozenset({"brutal", "forceful", "hamstring", "staggering", "sundering"})
# What players call the features that go with an attack or a cast.
_SHORT_FOR = {"reckless": "reckless-attack", "quickened": "quickened-spell"}
# What the engine does by itself with a feature that a player may want to use.
_BY_ITSELF = {
    "sneak-attack": "It counts by itself, once a turn, on a hit that qualifies: with a Finesse or "
    "a Ranged weapon, and with Advantage, or without Disadvantage and with an ally within 5 ft of "
    "the target who isn't Incapacitated. The story says when it did, so never add its dice again",
    **dict.fromkeys(
        ("extra-attack", "two-extra-attacks", "three-extra-attacks"),
        "It counts by itself: use attack again while the Attack action has attacks left",
    ),
    "frenzy": "It counts by itself, on the first hit with Strength after Reckless Attack made "
    "while raging. The story says when it did, so never add its dice again",
    "martial-arts": "It counts by itself with an Unarmed Strike or a Monk weapon. Its extra "
    "strike is an `attack` with `bonus_action`",
    **dict.fromkeys(
        REACTION_FEATURES,
        "It is a Reaction: when it would help, the fight stops and asks the player whether to "
        "take it",
    ),
    **dict.fromkeys(
        ("relentless-endurance", "relentless-rage"),
        "It counts by itself, when damage would bring the hero to 0 Hit Points",
    ),
    "potent-cantrip": "It counts by itself with every cantrip",
    **dict.fromkeys(
        ("agonizing-blast", "repelling-blast"), "It counts by itself with Eldritch Blast"
    ),
    "empowered-evocation": "It counts by itself, in one damage roll of each Wizard Evocation spell",
    "elemental-affinity": "It counts by itself, in one damage roll of each spell that deals the "
    "chosen damage type, and its Resistance does too",
    **dict.fromkeys(
        ("blessed-strikes-potent-spellcasting", "elemental-fury-potent-spellcasting"),
        "It counts by itself with every damaging cantrip of the class",
    ),
    **dict.fromkeys(
        ("blessed-strikes-divine-strike", "elemental-fury-primal-strike"),
        "It counts by itself, on the first hit of each of the hero's own turns. `damage_type` on "
        "the attack chooses its damage",
    ),
    "sculpt-spells": "Name whom it protects in `spare` as the spell is cast",
    "sear-undead": "It counts by itself when Turn Undead is used",
}
_SCULPTS = "sculpt-spells"
OPEN_HAND = "open-hand-technique"
# The way to use a Cleric's Channel Divinity that is Turn Undead.
TURN_UNDEAD = "aOptL5pMaj3WtR8S"
_TURNS_FT = 30
_STRIKES = frozenset({"attack", "grapple", "shove"})
# What no Bonus Action pays for.
_TAKES_THE_ACTION = frozenset({"dodge", "escape_grapple", "grapple", "help", "shove"})
_CREATURES = frozenset({"ally", "any", "creature", "creatureOrObject", "enemy", "willing"})


@dataclass(frozen=True)
class Request:
    """What the assistant asked for, still in the player's words."""

    action: Action
    targets: tuple[str, ...] = ()
    weapon: str | None = None
    spell: str | None = None
    item: str | None = None
    feature: str | None = None
    option: str | None = None
    slot_level: int | None = None
    amount: int | None = None
    damage_type: str | None = None
    form: str | None = None
    cell: str | None = None
    bonus_action: bool = False
    two_handed: bool = False
    knock_out: bool = False
    push: bool = False
    preview: bool = False
    # Whom an area leaves out, and which friends choose to fail their saving throw.
    spare: tuple[str, ...] | None = None
    willing: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scene:
    """Who is where, for reading a request."""

    view: LiveCombatView
    grid: GridScene
    ground: GridTopology
    names: dict[str, str]
    actor: Combatant
    equipment: tuple[str, ...]
    spells: tuple[str, ...]
    # The Beasts picked for Wild Shape. An older character has none recorded.
    forms: tuple[str, ...]
    # The spells a feature lets the character cast without a slot on themself alone.
    on_oneself: frozenset[str]
    features: tuple[str, ...]
    # The most uses, or points, of each feature that has any.
    uses: Mapping[str, int]
    # How far the actor can still walk, by the cell a step leads on from.
    movement: Callable[[str], int]
    # Why the actor can't cast spells in what they wear, or "".
    barred: str = ""
    # The foes and allies that are Huge or larger.
    huge: frozenset[str] = frozenset()

    def casts_free(self, spell: str) -> bool:
        """Whether the one whose turn it is can cast ``spell`` without a slot now."""
        counters = self.view.custom_counters_by_entity.get(self.actor.entity_id, {})
        spent = counters.get(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell}", {}).get("spent", 0)
        if spell in self.view.marks_to_move.get(self.actor.entity_id, ()):
            return True
        return spell in self.actor.at_will_casts or spent < self.actor.slotless_casts.count(spell)

    def casts_on_oneself(self, spell: str) -> bool:
        return spell in self.on_oneself and spell in self.actor.at_will_casts

    @property
    def friends(self) -> set[str]:
        """The side of the one whose turn it is, themself and what it summoned included."""
        view, me = self.view, self.actor.entity_id
        side = view.party_ids if me in view.party_ids else view.encounter_ids
        return side | {i for i, summon in view.summons.items() if summon.owner_id in side}

    def level_ground(self) -> GridTopology:
        """The same map with all of its ground at one height."""
        return GridTopology(self.grid.model_copy(update={"elevation_ft": {}, "stairs": []}))

    def behind(self, there: str, places: Mapping[str, str]) -> dict[str, list[str]]:
        """The names of the ``places`` that nobody sees from ``there``, by what hides them."""
        hidden = {n: at for n, at in places.items() if not self.ground.has_line_of_sight(there, at)}
        if not hidden or not self.ground.has_heights:
            return {"a wall": [*hidden]} if hidden else {}
        level = self.level_ground()
        by: dict[str, list[str]] = {}
        for name, at in hidden.items():
            what = "higher ground" if level.has_line_of_sight(there, at) else "a wall"
            by.setdefault(what, []).append(name)
        return by

    def in_the_way(self) -> tuple[set[str], set[str]]:
        """The cells of enemies, which the engine walks round, and what it walks over as over
        rough ground: those of who can't act, and what a spell has made so. It walks through
        friends."""
        view, me = self.view, self.actor.entity_id
        side = view.party_ids if me in view.party_ids else view.encounter_ids
        enemies: set[str] = set()
        slow = {cell for area in view.grounds if area.difficult for cell in area.cells}
        for other in view.initiative:
            if other.is_alive and other.entity_id not in side:
                down = conditions_block_actions([c.condition for c in other.conditions])
                (slow if down else enemies).add(view.actor_zone[other.entity_id])
        return enemies, slow


def build_intent(request: Request, scene: Scene) -> PlayerIntent:
    """The engine's intent. Raises ``GameError`` for a request that names
    something that isn't there; the rules themselves stay the engine's."""
    request, blows = _brutal_strike(request, scene)
    request, rider = _riding(_monk_form(request, scene), scene)
    follows = "forceful-blow" in blows and not request.preview
    if (request.cell or request.preview) and request.action not in _ON_THE_MAP and not follows:
        raise GameError(f"{request.action} takes no `cell` and no `preview`. Leave them out.")
    if (request.spare or request.willing) and request.action not in _WITH_A_SAVE:
        raise GameError(f"{request.action} takes no `spare` and no `willing`. Leave them out.")
    targets = _called(request.targets, scene)
    if dead := [scene.names[i] for i in targets if i in scene.view.dead_ids]:
        _check_wanted_dead(request, dead, scene)
    if not targets and request.action in _NAMES_ITS_TARGET:
        raise GameError(f"Name in `targets` {_NAMES_ITS_TARGET[request.action]}.")
    fields: dict[str, Any] = {
        "target_id": targets[0] if targets else None,
        "target_ids": targets if len(targets) > 1 else None,
        "use_bonus_action": request.bonus_action,
        "damage_type": _damage_type(request.damage_type),
        "excluded_target_ids": None if request.spare is None else _called(request.spare, scene),
        "willing_target_ids": _willing(request, scene),
        "brutal_strike": blows,
    }
    write = _FIELDS.get(request.action)
    if write is not None:
        fields |= write(request, scene, targets)
    if follows and request.cell:
        fields["target_zone_id"] = _named_cell(request.cell, scene.grid)
    if rider is not None:
        fields["feature_id"] = rider
    elif request.bonus_action:
        _check_bonus_action(request.action, fields)
    kind = "pass" if request.action == "end_turn" else request.action
    return PlayerIntent(intent_type=cast(IntentType, kind), **fields)


def _check_bonus_action(action: str, fields: dict[str, Any]) -> None:
    """Refuse the Bonus Action for what takes the action: the engine would take the action,
    and the turn with it. It judges an attack and Cunning Action itself."""
    takes = [action.replace("_", " ").capitalize()] if action in _TAKES_THE_ACTION else []
    if action == "cast_spell":
        spell = srd.lookup("spells", fields["spell_id"])
        takes += [spell.name] if spell.casting_time.unit == "action" else []
    elif action in ("use_item", "use_feature"):
        category: srd.Category = "items" if action == "use_item" else "features"
        entry = srd.lookup(category, fields["item_id" if category == "items" else "feature_id"])
        ways = [a for a in entry.activities if fields.get("activity_id") in (None, a.id)]
        if ways and all(a.activation.type == "action" for a in ways):
            takes.append(entry.name)
    if takes:
        raise GameError(
            f"{takes[0]} takes the action, not the Bonus Action. Nothing was spent: leave "
            "`bonus_action` out to use the action for it."
        )


def _monk_form(request: Request, scene: Scene) -> Request:
    """``request`` for Patient Defense or Step of the Wind as what the engine takes: the
    Bonus Action Disengage or Dash, or with a Focus Point the way of Monk's Focus."""
    if request.action != "use_feature":
        return request
    said, option = (
        (words or "").casefold().replace("-", " ") for words in (request.feature, request.option)
    )
    way, _, aside = said.partition(" (")
    if way not in _MONK_FORMS:
        way, _, aside = option.partition(" (")
        option = ""
        if way not in _MONK_FORMS or key(said) != "monks focus":
            return request
    if "monks-focus" not in scene.features:
        raise GameError(
            f"{way.capitalize()} comes with Monk's Focus, at Monk level 2: "
            f"{scene.actor.name} doesn't have it. Nothing was spent."
        )
    action, with_point = _MONK_FORMS[way]
    words = key(f"{aside} {option}")
    if words in _WITH_POINT_SAID:
        return replace(request, feature="monks-focus", option=with_point)
    if words not in _FREE_SAID and words != action:
        raise GameError(
            f"Nothing was spent. For {way.capitalize()} with a Focus Point, `option` is "
            "'Focus Point'; without one, leave `option` out."
        )
    plain = replace(request, feature=None, option=None, bonus_action=True)
    return replace(plain, action=cast(Action, action))


def _brutal_strike(request: Request, scene: Scene) -> tuple[Request, tuple[str, ...]]:
    """``request`` for a Brutal Strike as the attack it is, with Reckless Attack where that
    isn't in force yet, and the effects it names."""
    said = f"{key(request.feature or '')} {key(request.option or '')}".split()
    if request.action not in ("attack", "use_feature") or _BRUTAL.isdisjoint(said):
        return request, ()
    if "brutal-strike" not in scene.features:
        raise GameError(
            f"Brutal Strike comes at Barbarian level 9: {scene.actor.name} doesn't have it. "
            "Nothing was spent."
        )
    has, most = brutal_strike_choice(scene.features)
    blows = tuple(blow for blow in has if blow.partition("-")[0] in said)
    if not blows or len(blows) > most:
        names = ", ".join(blow.replace("-", " ").title() for blow in has)
        raise GameError(
            f"Nothing was spent. A Brutal Strike takes {'one or two' if most > 1 else 'one'} of "
            f"these as `option`: {names}."
        )
    reckless = None if scene.actor.reckless else "reckless attack"
    return replace(request, action="attack", feature=reckless, option=None), blows


def _riding(request: Request, scene: Scene) -> tuple[Request, str | None]:
    """``request`` as the attack or the cast it is, and the feature that goes with it:
    said as a use of the feature, or named beside the attack or cast."""
    if request.feature is None or request.action not in ("use_feature", *_RIDERS.values()):
        return request, None
    said, option = key(request.feature), key(request.option or "")
    if said == "metamagic" and option == "quickened spell":
        said, request = option, replace(request, option=None)
    slug = said.replace(" ", "-")
    slug = _SHORT_FOR.get(slug, slug)
    with_what = _RIDERS.get(slug)
    if with_what is None:
        if request.action == "use_feature":
            return request, None
        _check_beside(request, scene)
        return replace(request, feature=None), None
    if request.action not in ("use_feature", with_what):
        raise GameError(f"{srd.name_of('features', slug)} goes with `{with_what}`.")
    return replace(request, action=cast(Action, with_what), feature=None), slug


def _check_beside(request: Request, scene: Scene) -> None:
    """A feature named beside an attack or a cast that it doesn't go with. It passes where
    it counts there anyway, so that leaving `feature` out would change nothing."""
    slug, option = _feature_named(request.feature or "", scene)
    name, who = srd.name_of("features", slug), scene.actor.name
    if slug not in scene.features:
        raise GameError(f"{who} doesn't have {name}. Leave `feature` out: nothing was spent.")
    # Sculpt Spells does nothing for a friend who isn't named in `spare`.
    if slug in _BY_ITSELF and (slug != _SCULPTS or request.spare is not None):
        return
    flurry = option is not None and "flurry" in srd.key(option)
    if flurry and request.action == "attack" and scene.actor.flurry_strikes_remaining:
        return
    if slug == _SCULPTS:
        raise GameError(f"{name}: {_BY_ITSELF[slug]}. Nothing was spent.")
    as_use = replace(request, action="use_feature", feature=option or name, option=None)
    _check_usable(slug, as_use, scene)
    after = " after a hit" if slug in ("stunning-strike", OPEN_HAND) else " before or after"
    raise GameError(
        f"{request.action} takes no `feature` {name}: nothing was spent. Leave `feature` out, "
        f"and use {option or name} by itself,{after}, as `use_feature` (unless it is in force "
        "already)."
    )


def _check_wanted_dead(request: Request, dead: list[str], scene: Scene) -> None:
    """Refuse to strike the dead, which the engine would spend the turn on. A spell such
    as Gentle Repose is for them, and an area may be aimed at where one lies."""
    if request.action == "cast_spell":
        spell = srd.library().get_spell(srd.find("spells", request.spell or ""))
        if spell is None or _lands_on_a_cell("spells", spell.slug, None):
            return
        if not {a.kind for a in spell.activities} & {"attack", "damage", "save"}:
            return
    elif request.action == "use_feature":
        if not _harms_a_creature(request, scene):
            return
    elif request.action not in _STRIKES:
        return
    raise GameError(f"{_listed(dead)}: dead already. Name someone who still stands.")


def _harms_a_creature(request: Request, scene: Scene) -> bool:
    """Whether the use of a feature is against the creatures it names."""
    slug, option = _feature_named(request.feature or "", scene)
    option = srd.key(option or request.option or "")
    if slug == OPEN_HAND or "flurry" in option:
        return True
    return any(
        activity.kind in ("attack", "damage", "save")
        and not _lands_on_a_cell("features", slug, activity.id)
        for activity in srd.lookup("features", slug).activities
        if option in srd.key(activity.name)
    )


def _called(names: tuple[str, ...], scene: Scene) -> tuple[str, ...]:
    return tuple(find_creature(name, scene.view, scene.names) for name in names)


def _willing(request: Request, scene: Scene) -> tuple[str, ...]:
    """SRD 5.2 Saving Throws: "If you don't want to resist the effect, you can choose to
    fail the save without rolling." The players choose so for their own side alone."""
    willing = _called(request.willing, scene)
    if foes := [scene.names[i] for i in willing if i not in scene.friends]:
        raise GameError(f"{_listed(foes)}: only a friend can be `willing`. A foe rolls its save.")
    return willing


def find_creature(name: str, view: LiveCombatView, names: dict[str, str]) -> str:
    """The id of the creature called ``name``; "goblin" will do when only one
    goblin still stands. Whoever stands comes before the fallen, but for a full name."""
    here = {c.entity_id: names.get(c.entity_id, c.name) for c in view.initiative}
    out = view.dead_ids | view.knocked_out_ids
    standing = {i: title for i, title in here.items() if i not in out}
    exact = [i for i, title in here.items() if key(name) in (key(title), key(i))]
    found = exact or matching(name, standing) or matching(name, here)
    if len(found) > 1:
        raise several(name, [here[i] for i in found])
    if not found:
        raise GameError(
            f"Nobody here is called {name[:60]!r}. In this fight: {', '.join(here.values())}."
        )
    return found[0]


def _damage_type(name: str | None) -> str | None:
    if name is None or name.lower() in get_args(DamageType):
        return name.lower() if name else None
    raise GameError(f"No damage type {name[:40]!r}. Types: {', '.join(get_args(DamageType))}.")


# ── each kind of action ──────────────────────────────────────────────────────


def _attack(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.option:
        raise GameError(
            "attack takes no `option`. Nothing was spent. A feature that goes with an attack, such "
            "as Reckless Attack, is named in `feature`."
        )
    if not targets:
        raise GameError("Name the target of the attack.")
    if request.knock_out:
        _can_be_knocked_out(targets[0], scene)
    if request.spell is not None:
        return _strike_again(request.spell, scene, targets[0])
    fields: dict[str, Any] = {"two_handed": request.two_handed, "knock_out": request.knock_out}
    block = stat_block_of(scene.view, scene.actor.entity_id)
    if block is not None:
        return fields | {"stat_block_action_id": _block_attack(request.weapon, block)}
    weapon = _carried_weapon(request.weapon, scene)
    _check_hands(weapon, scene, both=request.two_handed)
    return fields | {"weapon_id": weapon}


def _check_hands(weapon: str, scene: Scene, *, both: bool) -> None:
    """SRD 5.2 Two-Handed: "requires two hands when you attack with it". An Animated Shield
    leaves the hands free."""
    if not scene.actor.shield_equipped or "animated-shield" in scene.equipment:
        return
    who, name = scene.actor.name, srd.name_of("items", weapon)
    if gear.takes_both_hands(weapon):
        free = [slug for slug in weapons_of(scene.equipment) if not gear.takes_both_hands(slug)]
        raise GameError(
            f"{name} takes both hands, and {who} has a Shield on. Nothing was spent. They can "
            f"attack with: {_listed(map(srd.marked, [*free, UNARMED]))}. Taking the Shield off "
            "is an action: use_item with it as `item` and `option` 'take off'."
        )
    if both:
        raise GameError(
            f"{who} has a Shield on, so only one hand is free for {name}. Nothing was spent: "
            "leave `two_handed` out."
        )


def _can_be_knocked_out(target: str, scene: Scene) -> None:
    """SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0 Hit Points"."""
    if scene.view.tracked_hp.get(target, 1) > 0 or target in scene.view.dead_ids:
        return
    name = scene.names[target]
    raise GameError(
        f"{name} lies at 0 HP already. Only a blow that brings a creature to 0 HP can knock it "
        f"out: this one could kill. Nothing was spent. To spare {name}, leave them be, or make "
        "them stable."
    )


def _strike_again(spell: str, scene: Scene, target: str) -> dict[str, Any]:
    """SRD 5.2 Spiritual Weapon: "As a Bonus Action on your later turns, you can move
    the force up to 20 feet and repeat the attack"."""
    slug, me = srd.find("spells", spell), scene.actor.entity_id
    force = next(
        (f for f in scene.view.constructs.values() if (f.owner_id, f.spell_id) == (me, slug)), None
    )
    if force is None:
        raise GameError(
            f"{srd.name_of('spells', slug)} isn't there to attack with. Use cast_spell to cast a "
            "spell."
        )
    there = scene.view.actor_zone[target]
    near = scene.ground.within_range(force.zone_id, there, 5)
    return {
        "spell_id": slug,
        "target_zone_id": force.zone_id if near else there,
        "use_bonus_action": True,
    }


def stat_block_of(view: LiveCombatView, entity_id: str) -> str | None:
    """The monster whose attacks this creature uses: a shape-shifted
    character's form, a summoned creature's stat block."""
    transformed = view.transformations.get(entity_id)
    if transformed is not None:
        return transformed.form_slug
    summoned = view.summons.get(entity_id)
    return summoned.stat_block_slug if summoned is not None else None


def block_attacks(block: str) -> dict[str, str]:
    """The attacks of a stat block, slug to name."""
    return {
        act.slug: act.name
        for act in srd.lookup("monsters", block).actions
        if any(activity.kind == "attack" for activity in act.activities)
    }


def _block_attack(weapon: str | None, block: str) -> str:
    attacks = block_attacks(block)
    wanted = (weapon or "").strip().casefold()
    for slug, name in attacks.items():
        if wanted in (slug, name.casefold()) or (not wanted and len(attacks) == 1):
            return slug
    raise GameError(f"Its attacks now are: {', '.join(attacks.values())}. Name one as `weapon`.")


def weapons_of(equipment: tuple[str, ...]) -> list[str]:
    return [slug for slug in dict.fromkeys(equipment) if srd.library().get_weapon(slug)]


# SRD 5.2 Net and the others: "When you take the Attack action, you can replace one of your
# attacks with throwing a Net."
THROWN = ("acid", "alchemists-fire", "holy-water", "net", "oil")


def _carried_weapon(weapon: str | None, scene: Scene) -> str:
    carried = weapons_of(scene.equipment)
    if weapon is None:
        if len(carried) == 1:
            return _with_dice(carried[0])
    elif (slug := srd.find("items", weapon)) in (*carried, UNARMED):
        return _with_dice(slug)
    elif slug in scene.equipment:
        how = " It takes the place of one attack of the Attack action." if slug in THROWN else ""
        raise GameError(
            f"{srd.name_of('items', slug)} is no weapon: use_item uses it, with it as `item`."
            f"{how} Nothing was spent."
        )
    raise GameError(
        f"{scene.actor.name} can attack with: {_listed(map(srd.marked, [*carried, UNARMED]))}. "
        "Name one as `weapon`."
    )


def _with_dice(weapon: str) -> str:
    """``weapon``, unless its entry is the magic alone and leaves the weapon to choose."""
    if why := srd.without_a_base(weapon):
        raise GameError(f"No attack with that. {why}")
    return weapon


def _cast(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.spell is None:
        raise GameError(f"Name the spell. {scene.actor.name} knows: {_listed(scene.spells)}.")
    slug = srd.find("spells", request.spell)
    if slug not in scene.spells:
        raise GameError(
            f"{scene.actor.name} doesn't have {srd.name_of('spells', slug)} prepared. "
            f"Known: {_listed(scene.spells)}."
        )
    if scene.barred:
        raise GameError(scene.barred)
    spell = srd.lookup("spells", slug)
    _check_castable(spell)
    fields: dict[str, Any] = {"form_id": _form(request)}
    if slug == _ENCHANTS_A_WEAPON:
        targets = targets or (scene.actor.entity_id,)
        fields |= {"weapon_id": _carried_weapon(request.weapon, scene), "target_id": targets[0]}
    if slug in CONSTRUCTS and not targets:
        raise GameError(f"Name in `targets` who {spell.name} attacks as it appears.")
    options = cast_options(spell)
    choice = _choice(request, options) if options and slug not in SHAPES else request.option
    if choice is not None and options:
        fields |= {"activity_id": pick(choice, {o.id: o.name for o in options})}
    slot = _slot(request, spell.level, slug, scene)
    freely = slot in (None, spell.level) and scene.casts_on_oneself(slug)
    if freely or only_on_its_caster(spell):
        if targets not in ((), (scene.actor.entity_id,)):
            without = " without a slot" if freely else ""
            raise GameError(
                f"{scene.actor.name} casts {spell.name}{without} on themself only. Leave "
                "`targets` out."
            )
        targets = (scene.actor.entity_id,)
        fields |= {"target_id": targets[0]}
    # Of what a spell offers the engine does the one named, else the first. Some
    # offer a choice of effects, which one activity gives.
    done = fields.get("activity_id") or next((o.id for o in options), None)
    activity = done if done in {a.id for a in spell.activities} else None
    aim = _aim("spells", slug, request, scene, targets, activity)
    _ask_damage_type(damage_choices(spell), request)
    _check_types(slug, scene, targets)
    if slug == lasting.MAGE_ARMOR:
        _check_unarmored(scene, targets or (scene.actor.entity_id,))
    _check_count(spell, slot or spell.level, scene, targets, activity)
    return fields | aim | {"spell_id": slug, "slot_level": slot}


def _check_castable(spell: Any) -> None:
    if why := why_not_in_a_fight(spell):
        raise GameError(f"{why} Nothing was spent. {_instead_of(spell)}".rstrip())


def why_not_in_a_fight(spell: Any) -> str:
    """Why nobody casts the spell on their turn of a fight, from an item either, or ""."""
    casting = spell.casting_time
    if str(casting.unit) in _TOO_LONG:
        long = f"{casting.value} {casting.unit}{'s' if casting.value > 1 else ''}"
        return f"{spell.name} takes {long} to cast: too long for a fight."
    if str(casting.unit) == "reaction" and spell.slug not in _ANSWERS:
        return f"{spell.name} is a Reaction: on one's own turn it would only be wasted."
    if spell.slug == "true-strike":
        return "The rules engine doesn't play True Strike."
    if spell.slug == "sorcerous-burst":
        return NOT_PLAYED.format(spell.name)
    return ""


def what_a_smite_needs(slug: str | None) -> str:
    """What comes before a spell that goes with a hit, or "" for any other."""
    spell = srd.library().get_spell(slug or "")
    needed = follows_a_hit(spell) if spell else None
    if spell is None or needed is None:
        return ""
    weapon = "a Melee weapon or an Unarmed Strike" if needed == "melee" else "a weapon"
    return (
        f"{spell.name} goes with a hit: attack with {weapon} first, and once that hits, cast it "
        "on the creature hit, before anything else."
    )


def _instead_of(spell: Any) -> str:
    if spell.slug == "true-strike":
        return "Use attack with the weapon instead, or let the caster choose another spell."
    if str(spell.casting_time.unit) != "reaction":
        return ""
    if spell.slug in ("shield", "counterspell"):
        return "When it would help, the fight stops and asks the player whether to cast it."
    return "These fights don't play it."


def _check_types(slug: str, scene: Scene, targets: tuple[str, ...], power: str = "") -> None:
    """Refuse a target that the text of the spell or item leaves out (``can_affect``), or
    that of the item's ``power``."""
    allowed = ONLY_ON.get(slug) or ONLY_ON.get(f"{slug}:{power}")
    name = srd.shown((srd.library().get_spell(slug) or srd.lookup("items", slug)).name)
    for creature in scene.view.initiative:
        if creature.entity_id not in targets:
            continue
        who = scene.names[creature.entity_id]
        # A character has none here: every species of the SRD is Humanoid.
        kind = creature.creature_type or "humanoid"
        if allowed is not None and kind not in allowed:
            types = " or ".join(one.title() for one in sorted(allowed))
            article = "an" if types[0] in "AEIOU" else "a"
            raise GameError(
                f"{name} affects only {article} {types}, and {who} is of the type {kind.title()}. "
                "Nothing was spent."
            )
        if slug in NOT_ON_THE_UNWILLING and creature.entity_id not in scene.friends:
            raise GameError(
                f"{name} affects only a willing creature, and {who} is a foe. Nothing was spent."
            )


def _check_unarmored(scene: Scene, targets: tuple[str, ...]) -> None:
    for creature in scene.view.initiative:
        if creature.entity_id in targets and creature.worn_armor is not None:
            raise GameError(lasting.for_the_unarmored(scene.names[creature.entity_id]))


def _check_count(
    spell: Any, level: int, scene: Scene, targets: tuple[str, ...], activity_id: str | None
) -> None:
    """The engine would leave out who is named beyond what the spell affects."""
    _check_rays(spell, level, scene, targets)
    if len(targets) > 1 and spell.slug in ONE_OF_ITS_AREA:
        raise GameError(
            f"The rules engine plays {spell.name} for one creature. Name that one in `targets`. "
            "The reply gives the text to apply to the others."
        )
    activities = [a for a in spell.activities if activity_id in (None, a.id)]
    if (
        len(targets) <= 1
        or not activities
        or area_activity(activities) is not None
        or attack_count(spell, cast_level=level, caster_level=scene.actor.character_level)
        or spell.slug in TELEPORT_SPELLS
    ):
        return
    counted = counted_activity(spell, activities)

    def most_at(cast_level: int) -> int:
        return creatures_affected(spell, counted, cast_level=cast_level) if counted else 1

    most = most_at(level)
    if len(targets) <= most:
        if counted and counted.kind != "damage" and len(set(targets)) < len(targets):
            raise GameError(f"{spell.name} affects each creature once. Name nobody twice.")
        return
    enough = next((at for at in range(level + 1, 10) if len(targets) <= most_at(at)), None)
    higher = f", or cast it with `slot_level` {enough}" if enough and spell.level else ""
    raise GameError(
        f"{spell.name} affects {most} creature{'s' if most > 1 else ''} here. Name at most "
        f"{most} in `targets`{higher}."
    )


def _check_rays(spell: Any, level: int, scene: Scene, targets: tuple[str, ...]) -> None:
    rays = attack_count(spell, cast_level=level, caster_level=scene.actor.character_level)
    if rays is not None and len(targets) > rays:
        raise GameError(
            f"{spell.name} makes {rays} attacks here. Name at most {rays} in `targets`: the same "
            "name twice sends two there."
        )


def _choice(request: Request, options: tuple[CastOption, ...]) -> str:
    """The option asked for. A spell that offers several does one of them, and
    which is the player's to say."""
    if request.option is None:
        raise GameError(
            f"The caster chooses one. Say which, as `option`: {_listed(o.name for o in options)}."
        )
    return request.option


def _slot(request: Request, level: int, slug: str, scene: Scene) -> int | None:
    """The slot to spend: the one asked for, else the lowest that will do. A
    Warlock's slots are all of one level, above most spells' own. A mark that moves on
    from the fallen takes none, whichever was asked for."""
    me = scene.actor.entity_id
    if slug in scene.view.marks_to_move.get(me, ()):
        return None
    if request.slot_level is not None or level == 0 or scene.casts_free(slug):
        return request.slot_level
    pools = (scene.view.spell_slots_by_entity, scene.view.pact_slots_by_entity)
    open_slots = [at for pool in pools for at, left in pool.get(me, {}).items() if left > 0]
    return min((at for at in open_slots if at >= level), default=None)


def _form(request: Request) -> str | None:
    return None if request.form is None else picks.form(request.form)


def _use_item(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.item is None:
        raise GameError(f"Name the item. {scene.actor.name} carries: {_belongings(scene)}.")
    slug = srd.find("items", request.item)
    if slug not in scene.equipment:
        raise GameError(
            f"{scene.actor.name} doesn't carry {srd.name_of('items', slug)}. They carry: "
            f"{_belongings(scene)}."
        )
    entry = srd.lookup("items", slug)
    check_on_a_turn(entry, request.option)
    fields: dict[str, Any] = {"item_id": slug, "charges_to_spend": request.amount}
    resisted = tuple(resistance_choices(entry))
    named = key(request.option or "").removesuffix(" damage")
    if named in resisted:
        request = replace(request, option=None, damage_type=request.damage_type or named)
        fields["damage_type"] = _damage_type(request.damage_type)
    used = way(entry, request.option)
    if used is None:
        return fields | _aim("items", slug, request, scene, targets)
    check_way_on_a_turn(used, entry)
    drinks = kind_of(entry) == "potion"
    me = scene.actor.entity_id
    alone = used.activity.target.affects.type == "self" and not drinks
    if alone and set(targets) - {me}:
        raise GameError(
            f"{entry.name} works on whoever uses it alone. Leave `targets` out. Nothing was spent."
        )
    if (alone or drinks) and not targets and not request.cell:
        targets = (me,)
        fields |= {"target_id": me}
    if used.spell is not None:
        _check_cast_from(used, request, scene, targets)
    _ask_damage_type(resisted, request)
    _check_types(slug, scene, targets, power=used.activity.id)
    _check_hold(used, slug, scene, targets)
    if used.spell is not None and (drinks or targets == (me,)):
        # Whoever drinks, or turns it on themself, wants what the spell does.
        friends = [i for i in targets if i in scene.friends]
        willing = dict.fromkeys((*_willing(request, scene), *friends))
        fields |= {"willing_target_ids": tuple(willing)}
    fields |= {
        "activity_id": used.activity.id,
        "spell_option_id": used.option.id if used.option else None,
    }
    if fields.get("target_id") == me and not request.cell:
        return fields
    return fields | _aim("items", slug, request, scene, targets, used.activity.id)


def _check_cast_from(used: Way, request: Request, scene: Scene, targets: tuple[str, ...]) -> None:
    if why := why_not_in_a_fight(used.spell):
        raise GameError(f"{why} Nothing was spent.")
    _ask_damage_type(damage_choices(used.spell), request)
    _check_types(used.spell.slug, scene, targets)


def _check_hold(used: Way, slug: str, scene: Scene, targets: tuple[str, ...]) -> None:
    """Refuse a Net on somebody too large for it, and Manacles or a Chain on somebody that
    nothing holds yet."""
    if (slug, used.activity.id) in ITEMS_THAT_BIND:
        for creature in scene.view.initiative:
            if creature.entity_id in targets and not can_be_bound(creature):
                raise GameError(
                    f"{srd.name_of('items', slug)} binds only a creature that is Grappled, "
                    f"Incapacitated or Restrained already, and "
                    f"{scene.names[creature.entity_id]} is not. Nothing was spent."
                )
    if slug != "net":
        return
    for target in targets:
        if target in scene.huge:
            raise GameError(
                f"{scene.names[target]} is too large: a Net never holds anyone Huge or larger. "
                "Nothing was spent."
            )


def _use_feature(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.feature is None:
        raise GameError("Name the feature, such as second-wind.")
    slug, option = _feature_named(request.feature, scene)
    request = replace(request, option=request.option or option)
    _check_usable(slug, request, scene)
    usable = {activity for feature, activity in resolved_feature_activities() if feature == slug}
    feature = srd.lookup("features", slug)
    options = {a.id: a.name or feature.name for a in feature.activities if a.id in usable}
    activity = pick(request.option, options)
    if activity is None and options and len(feature.activities) > 1:
        # The engine asks which, even where it plays only one of them.
        raise _which_way(feature, options)
    aim: dict[str, Any] = {}
    if activity == TURN_UNDEAD and slug in scene.features:
        aim = _turn_undead(request, scene, targets)
    elif used := activity or next(iter(options), None):
        _check_damage_type(slug, used, request)
        aim = _aim("features", slug, request, scene, targets, used, called=options[used])
    form = _form(request)
    if slug == "wild-shape" and form and scene.forms and form not in scene.forms:
        raise GameError(
            f"{scene.actor.name} doesn't know the form {srd.name_of('monsters', form)}. Known: "
            f"{_listed(scene.forms)}."
        )
    return {
        "feature_id": slug,
        "activity_id": activity,
        "pool_points": request.amount,
        "form_id": form,
        **_imbued(slug, request, scene),
        **aim,
    }


def _which_way(feature: Any, options: Mapping[str, str]) -> GameError:
    """The refusal that names the ways to use ``feature`` in a fight."""
    if len(options) > 1:
        return GameError(f"Say which way to use it, as `option`: {_listed(options.values())}.")
    [(activity, name)] = options.items()
    others = _listed(a.name for a in feature.activities if a.id != activity)
    return GameError(
        f"Of {feature.name}, a fight plays {name}, with that as `option`. It doesn't play "
        f"{others}: get_srd_entry gives the text. Nothing was spent."
    )


def _turn_undead(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    """SRD 5.2 Turn Undead: "Each Undead of your choice within 30 feet of you". Those named
    in ``targets``, or every Undead foe that `spare` doesn't name. The engine takes the
    choice as who is left out."""
    if request.cell:
        raise GameError("Turn Undead surrounds the Cleric: leave `cell` out.")
    here = scene.view.actor_zone[scene.actor.entity_id]
    present = {c.entity_id: c for c in scene.view.initiative if c.is_alive}
    if living := [scene.names[i] for i in targets if present[i].creature_type != "undead"]:
        raise GameError(f"Turn Undead affects Undead alone, and not {_listed(living)}.")
    spared = _called(request.spare or (), scene)
    chosen = set(targets) or {
        i
        for i, c in present.items()
        if c.creature_type == "undead" and i not in scene.friends and i not in spared
    }
    away = {i: scene.ground.distance_ft(here, scene.view.actor_zone[i]) or 0 for i in chosen}
    if not away:
        raise GameError("No Undead stands against the party here. Nothing was spent.")
    if min(away.values()) > _TURNS_FT:
        nearest = min(away, key=away.__getitem__)
        raise GameError(
            f"Turn Undead reaches {_TURNS_FT} ft: {scene.names[nearest]} is {away[nearest]} ft "
            "away. Nothing was spent."
        )
    return {"excluded_target_ids": tuple(i for i in present if i not in chosen)}


def _imbued(slug: str, request: Request, scene: Scene) -> dict[str, str]:
    """SRD 5.2 Sacred Weapon is a choice of weapon."""
    if slug != "sacred-weapon":
        return {}
    return {"weapon_id": _carried_weapon(request.weapon, scene)}


def _check_usable(slug: str, request: Request, scene: Scene) -> None:
    """Refuse a feature the character has and nobody can use: one that counts by itself,
    one that is only a text, and an option of one that the engine doesn't play."""
    if slug not in scene.features:
        return  # the engine says that the character doesn't have it
    feature = srd.lookup("features", slug)
    if slug in _BY_ITSELF:
        raise GameError(f"{feature.name} is no action. {_BY_ITSELF[slug]}.")
    if not feature.activities:
        raise GameError(
            f"{feature.name} is no action. Where the story and the sheet don't show that it "
            f"counted, apply its text yourself: {srd.text_of('features', slug)}"
        )
    usable = {activity for name, activity in resolved_feature_activities() if name == slug}
    if not usable and len(feature.activities) > 1:
        # Asked to name a way, the player would hear only then that none is played.
        raise GameError(f"{NOT_PLAYED.format(feature.name)} Nothing was spent.")
    wanted = srd.key(request.option or "")
    unplayed = [a.name for a in feature.activities if usable and a.id not in usable]
    if wanted and wanted in map(srd.key, unplayed):
        raise GameError(
            f"{NOT_PLAYED.format(f'{request.option} of {feature.name}')} Nothing was spent."
        )


def _check_damage_type(slug: str, activity_id: str, request: Request) -> None:
    """SRD 5.2 Divine Spark: "Necrotic or Radiant damage (your choice)". A Dragonborn's
    ancestry has chosen for the Breath Weapon."""
    if request.damage_type is not None or slug == "breath-weapon":
        return
    activity = next(a for a in srd.lookup("features", slug).activities if a.id == activity_id)
    parts = activity.damage.parts if activity.kind in ("damage", "save") else []
    for part in parts:
        if len(part.types) > 1:
            _ask_damage_type(part.types, request)


def _ask_damage_type(offered: Sequence[str], request: Request) -> None:
    if offered and request.damage_type is None:
        raise GameError(
            f"The player chooses the damage: name it as `damage_type`, {_listed(offered)}."
        )


def _feature_named(name: str, scene: Scene) -> tuple[str, str | None]:
    """The feature, and the option of it when ``name`` is one: Flurry of Blows is a
    way to use a Monk's Focus."""
    wanted = srd.key(name)
    try:
        found = srd.find("features", name)
        # Two classes have a Channel Divinity.
        own = (s for s in scene.features if srd.key(srd.name_of("features", s)) == wanted)
        return found if found in scene.features else next(own, found), None
    except GameError:
        for slug in scene.features:
            for activity in srd.lookup("features", slug).activities:
                if wanted and wanted == srd.key(activity.name):
                    return slug, activity.name
        inside = srd.features_with(name)
        if own_parts := [slug for slug in inside if slug in scene.features]:
            return own_parts[0], None
        if inside:
            # Heightened Focus changes the Flurry of Blows that Monk's Focus gives.
            played = {feature for feature, _ in resolved_feature_activities()}
            part_of = min(inside, key=lambda slug: slug not in played)
            raise GameError(
                f"{scene.actor.name} doesn't have {name}: it is a part of "
                f"{srd.name_of('features', part_of)} ({part_of}), which they don't have. Nothing "
                "was spent."
            ) from None
        raise


def _aim(
    category: srd.Category,
    slug: str,
    request: Request,
    scene: Scene,
    targets: tuple[str, ...],
    activity_id: str | None = None,
    *,
    called: str = "",
) -> dict[str, Any]:
    """The cell it is used on. Refuses something that must be aimed and isn't, which
    the engine would spend on nobody, and a cell or a name it would ignore."""
    name = srd.name_of(category, slug)
    what = name if called in ("", name) else f"{name} ({called})"
    cell = _named_cell(request.cell, scene.grid) if request.cell else None
    teleport = _teleport_of(category, slug, activity_id)
    if teleport is not None:
        _check_teleport(what, teleport, cell, scene, targets)
        return {"target_zone_id": cell}
    lands = _lands_on_a_cell(category, slug, activity_id)
    if cell is not None and not lands:
        raise GameError(f"{what} isn't aimed at a cell. Leave `cell` out: `targets` says who.")
    if cell is not None and targets and not _works_out_its_cell(category, slug, activity_id):
        raise GameError(
            f"The rules engine doesn't work out whom the area of {what} catches. Name its `cell` "
            "without `targets`, and apply the text to those in it."
        )
    if cell is None and not targets and _needs_target(category, slug, activity_id):
        place = ", or the `cell` it is aimed at" if lands else ""
        raise GameError(f"Name in `targets` who {what} affects, or who it is aimed at{place}.")
    return {"target_zone_id": cell}


def _teleport_of(category: srd.Category, slug: str, activity_id: str | None) -> Teleport | None:
    if category == "features":
        return TELEPORT_FEATURES.get(slug)
    if category == "items" and (spell := spell_cast_by(slug, activity_id)) is not None:
        slug = spell
    return TELEPORT_SPELLS.get(slug)


def spell_cast_by(item: str, activity_id: str | None) -> str | None:
    """The spell a use of the item casts."""
    for activity in srd.lookup("items", item).activities:
        if activity.kind == "cast" and activity_id in (None, activity.id):
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            return spell.slug if spell is not None else None
    return None


def _check_teleport(
    what: str, teleport: Teleport, cell: str | None, scene: Scene, targets: tuple[str, ...]
) -> None:
    who = scene.actor.name
    if cell is None:
        seen = f" that {who} can see" if teleport.seen else ""
        raise GameError(
            f"Say where to: a free `cell`{seen} within {teleport.range_ft} ft, such as 7,5."
        )
    view, me = scene.view, scene.actor.entity_id
    others = [target for target in targets if target != me]
    if others and not teleport.takes_a_companion:
        raise GameError(f"{what} takes nobody along. Leave `targets` out.")
    here = view.actor_zone[me]
    if len(others) > 1 or any(
        other not in scene.friends
        or other in view.dead_ids
        or not scene.ground.within_range(here, view.actor_zone[other], 5)
        for other in others
    ):
        raise GameError(
            f"{' and '.join(scene.names[other] for other in others)} can't come along: {what} "
            f"takes one living friend within 5 ft of {who}. Name one such in `targets`, or nobody."
        )
    # In a chasm, open water or a street below the roofs the fight would have no end: nobody
    # comes there or away on foot.
    down = scene.ground.elevation_ft(here) - scene.ground.elevation_ft(cell)
    if down > 0 and not any(
        scene.ground.shortest_path(there, cell) for there in view.actor_zone.values()
    ):
        raise GameError(
            f"{cell} is {down} ft down, and no steps lead there: {who} could never walk out again. "
            "Name another `cell`."
        )


def _spell_or_own(
    category: srd.Category, slug: str, activity_id: str | None
) -> tuple[srd.Category, Any, list[Any]]:
    """The entry whose text says what a use does, which for an item can be the spell it
    casts, and its activities that the use can mean."""
    if category == "items" and (spell := spell_cast_by(slug, activity_id)) is not None:
        category, slug, activity_id = "spells", spell, None
    entry = srd.lookup(category, slug)
    return category, entry, [a for a in entry.activities if activity_id in (None, a.id)]


def _works_out_its_cell(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    """Whether the engine does something with the creatures at the cell it lands on. Of
    a Silence or a Stinking Cloud it knows only that there is one."""
    _, entry, activities = _spell_or_own(category, slug, activity_id)
    if entry.slug in CONSTRUCTS or entry.slug in SUMMONS:
        return True
    area = area_activity(activities)
    return area is not None and area_template(area) is not None


def _lands_on_a_cell(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    """Whether a cell can say where it appears or what it is aimed at: a conjured
    thing, or an area that doesn't simply surround its user. Not one the grid can't
    show, whose numbers the engine works out for the creature named (a wall), nor one
    that is a single creature's (Phantasmal Force)."""
    category, entry, activities = _spell_or_own(category, slug, activity_id)
    if entry.slug in CONSTRUCTS or entry.slug in SUMMONS:
        return True
    for activity in activities:
        if creature_count(activity) == 1:
            continue
        area = area_template(activity)
        reach = str((entry.range if category == "spells" else activity.range).units)
        if area is None:
            # Fog Cloud's size is a formula, and the table plays the fog.
            shape = activity.target.template.type if activity.kind == "utility" else ""
            placed = shape in _AT_A_POINT and reach == "ft"
        else:
            placed = area.shape != "emanation" and (area.directional or reach in ("ft", "mi"))
        if placed:
            return True
    return False


def _needs_target(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    entry = srd.lookup(category, slug)
    # The strikes of Monk's Focus come after, each an attack of its own. Spirit Guardians
    # stays around its caster and waits for whom it harms.
    if slug == "monks-focus" or (category == "spells" and lasting_emanation(entry)):
        return False
    if entry.activities and entry.activities[0].kind == "attack":
        return True
    on_the_user = category == "spells" and str(entry.range.units) == "self"
    # A harmful spell with range Self still needs its victims: Burning Hands.
    for activity in entry.activities:
        if activity_id not in (None, activity.id):
            continue
        if activity.kind == "cast":
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            if spell is not None and _needs_target("spells", spell.slug, None):
                return True
            continue
        affects = activity.target.affects.type
        if on_the_user and activity.kind not in ("damage", "save"):
            continue
        if activity.kind in _AIMED_KINDS and affects != "self":
            return True
        if activity.kind in ("check", "utility") and affects in _CREATURES:
            return True
    return False


def _belongings(scene: Scene) -> str:
    return _listed(map(srd.marked, scene.equipment))


def _listed(values: Any) -> str:
    return ", ".join(dict.fromkeys(values)) or "nothing"


def _shove(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    return {"shove_push": request.push}


# ── moving ───────────────────────────────────────────────────────────────────


def _move(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.cell:
        return {"target_zone_id": _named_cell(request.cell, scene.grid), "target_id": None}
    if not targets:
        raise GameError("Say where to move: a `cell` such as 7,5, or a creature as `targets`.")
    return {"target_zone_id": _cell_toward(targets[0], scene), "target_id": None}


def _named_cell(cell: str, grid: GridScene) -> str:
    column, _, row = cell.replace(" ", "").strip("()").partition(",")
    if not column.isdecimal() or not row.isdecimal():
        raise GameError(f"Can't read the cell {cell[:20]!r}. Write it as column,row, like 7,5.")
    if int(column) >= grid.width or int(row) >= grid.height:
        raise GameError(f"The map runs from 0,0 to {grid.width - 1},{grid.height - 1}.")
    named = cell_id(int(column), int(row))
    if named in grid.blocked_cells:
        raise GameError(f"{named} is a wall.")
    return named


def _cell_toward(target: str, scene: Scene) -> str:
    """How far this turn's movement goes on the cheapest way to a free cell next
    to the target."""
    view, me = scene.view, scene.actor.entity_id
    here, there = view.actor_zone[me], view.actor_zone[target]
    ground = scene.ground
    if ground.within_range(here, there, 5) and ground.has_line_of_sight(here, there):
        raise GameError(f"{scene.actor.name} is already next to {scene.names[target]}.")
    taken = {view.actor_zone[c.entity_id] for c in view.initiative if c.is_alive}
    enemies, slow = scene.in_the_way()
    column, row = parse_cell(there)
    around = [cell_id(column + x, row + y) for x in (-1, 0, 1) for y in (-1, 0, 1)]
    beside = [
        cell
        for cell in around
        if ground.is_adjacent(there, cell) and ground.has_line_of_sight(there, cell)
    ]
    free = [cell for cell in beside if cell not in taken]
    walks = [
        ground.shortest_path(here, cell, avoid=enemies, slow=slow, budget_at=scene.movement)
        for cell in free
    ]
    ways = (
        walks
        if any(walks)
        else [ground.shortest_path(here, cell, avoid=enemies, slow=slow) for cell in free]
    )
    found = list(filter(None, ways)) or [
        ground.shortest_path(here, there, avoid=enemies - {there}, slow=slow)
    ]
    route = min(found, key=lambda way: _cost(way, ground, slow))
    if not route:
        steps = _no_steps_to(there, scene) if ground.has_heights else ""
        raise GameError(f"No way leads to {scene.names[target]} now.{steps}")
    affordable = takewhile(
        lambda steps: _cost(route[:steps], ground, slow) <= scene.movement(route[steps - 2]),
        range(2, len(route) + 1),
    )
    reached = [route[steps - 1] for steps in affordable if route[steps - 1] not in taken]
    if not reached:
        left = scene.actor.movement_remaining
        raise GameError(f"{scene.actor.name} can't get closer: {left} ft of movement left.")
    return reached[-1]


def over_an_edge(cell: str, scene: Scene) -> str:
    """The edge between two heights that a walk to ``cell`` would lead over, and the way
    round by the steps, or "" when no edge is in the way."""
    ground, here = scene.ground, scene.view.actor_zone[scene.actor.entity_id]
    enemies, slow = scene.in_the_way()
    straight = scene.level_ground().shortest_path(here, cell, avoid=enemies, slow=slow)
    edges = [
        _edge_on(*two, scene) for two in pairwise(straight) if ground.edge_distance(*two) is None
    ]
    if not edges:
        return ""
    a, b, rise = next((edge for edge in edges if edge[:2] in pairwise(straight)), edges[0])
    way = ground.shortest_path(here, cell, avoid=enemies, slow=slow)
    if way and _cost(straight, scene.level_ground(), slow) > scene.actor.movement_remaining:
        # Too far without the edge too.
        return f"The way there takes {_cost(way, ground, slow)} ft{_steps_on(way, scene)}."
    said = f"There is an edge {abs(rise)} ft {'up' if rise > 0 else 'down'} between {a} and {b}."
    if not way:
        return said + _no_steps_to(cell, scene)
    return f"{said} The way there takes {_cost(way, ground, slow)} ft{_steps_on(way, scene)}."


def the_long_way(cell: str, scene: Scene) -> str:
    """What the walk to ``cell`` takes, where that is more than the distance."""
    ground, here = scene.ground, scene.view.actor_zone[scene.actor.entity_id]
    enemies, slow = scene.in_the_way()
    way = ground.shortest_path(here, cell, avoid=enemies, slow=slow)
    cost = _cost(way, ground, slow)
    if cost <= (ground.distance_ft(here, cell) or 0):
        return ""
    rough = cost > scene.grid.cell_size_ft * (len(way) - 1)
    why = ", as difficult ground on it counts double" if rough else ""
    return f"The way there takes {cost} ft{why}."


def _edge_on(a: str, b: str, scene: Scene) -> tuple[str, str, int]:
    """The two cells at the edge that keeps a step from ``a`` to ``b``, and how much higher
    the second lies. A diagonal step between two cells of one height can lead past the end of
    an edge beside it."""
    (ax, ay), (bx, by) = parse_cell(a), parse_cell(b)
    corners = cell_id(bx, ay), cell_id(ax, by)
    feet = scene.ground.elevation_ft
    stairs = {frozenset(pair) for pair in scene.grid.stairs}
    beside = [two for corner in corners for two in ((a, corner), (corner, b))]
    for low, high in ((a, b), *(two for two in beside if frozenset(two) not in stairs)):
        if feet(low) != feet(high):
            return low, high, feet(high) - feet(low)
    return a, b, 0


def _steps_on(way: list[str], scene: Scene) -> str:
    """The flights of steps on a way, each by the cell of its first step, or "" without."""
    pairs = {frozenset(pair) for pair in scene.grid.stairs}
    taken = [frozenset(two) in pairs for two in pairwise(way)]
    first = [
        min(two, key=scene.ground.elevation_ft)
        for before, now, two in zip([False, *taken], taken, pairwise(way), strict=False)
        if now and not before
    ]
    return f", by the steps at {', then '.join(first)}" if first else ""


def _no_steps_to(cell: str, scene: Scene) -> str:
    """Why nobody can walk to ``cell``: no steps lead there, or enemies bar them."""
    here = scene.view.actor_zone[scene.actor.entity_id]
    way = scene.ground.shortest_path(here, cell)
    if not way:
        return " No steps lead there."
    return f" Enemies bar the way{_steps_on(way, scene).removeprefix(',')}."


def _cost(way: list[str], ground: GridTopology, slow: set[str]) -> int:
    return sum(ground.edge_distance(a, b, slow=slow) or 0 for a, b in pairwise(way))


def called(way: WayOut) -> str:
    """How `option` names what an action frees somebody from."""
    if way.spell_id is None:
        return "grapple"
    return "flames" if way.spell_id == BURNING else srd.name_of("spells", way.spell_id)


def _escape(request: Request, scene: Scene, _targets: tuple[str, ...]) -> dict[str, Any]:
    held = scene.view.ways_out_by_entity.get(scene.actor.entity_id, [])
    return _which_hold(request, scene.actor.name, [way for way in held if way.by_itself])


def _help(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    held = scene.view.ways_out_by_entity.get(targets[0], [])
    return _which_hold(request, scene.names[targets[0]], [way for way in held if way.by_others])


def _which_hold(request: Request, who: str, ways: list[WayOut]) -> dict[str, Any]:
    """The one of ``ways`` that `option` names. Without it the engine takes the first."""
    if request.option is None:
        return {}
    for hold in ways:
        if key(request.option) == key(called(hold)):
            return {"spell_id": hold.spell_id}
    names = " or ".join(repr(name) for name in dict.fromkeys(map(called, ways)))
    if names:
        raise GameError(f"`option` names what to end: {names}. Nothing was spent.")
    raise GameError(
        f"Nothing holds {who} that `{request.action}` ends: leave `option` out. Nothing was spent."
    )


_FIELDS = {
    "attack": _attack,
    "cast_spell": _cast,
    "use_item": _use_item,
    "use_feature": _use_feature,
    "move": _move,
    "shove": _shove,
    "escape_grapple": _escape,
    "help": _help,
}


__all__ = [
    "NOT_PLAYED",
    "ONE_OF_ITS_AREA",
    "THROWN",
    "UNARMED",
    "Action",
    "Request",
    "Scene",
    "block_attacks",
    "build_intent",
    "called",
    "find_creature",
    "over_an_edge",
    "spell_cast_by",
    "stat_block_of",
    "the_long_way",
    "weapons_of",
    "why_not_in_a_fight",
]
