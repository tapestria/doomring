"""Where the area of a spell, a feature or an item goes, and whom it may leave out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from dnd5e_srd_data.schema.common import CastActivity
from dnd5e_srd_data.schema.spell import Spell, SpellRangeUnits

from dnd5e_engine.areas import (
    AreaTemplate,
    aim_through,
    area_activity,
    area_cells,
    area_template,
    creature_count,
    is_choice,
    is_harmful,
    select_affected,
)
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.roster import feature_slugs_of
from dnd5e_engine.combat.targeting import allied_ids, are_enemies, combatant_can_see, range_block_ft
from dnd5e_engine.events import AreaShape, IntentType
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import cell_id, parse_cell
from dnd5e_engine.spellcasting import lasting_emanation, lasting_ground
from dnd5e_engine.types.combat import Combatant


def spell_harms_later(spell: Spell) -> bool:
    """Whether the area of ``spell`` does nothing yet to who stands there at the cast. SRD
    5.2 Web: "The first time a creature enters the webs on a turn or starts its turn there"."""
    ground = lasting_ground(spell)
    return ground is not None and "cast" not in ground.caught


# SRD 5.2 §Areas of Effect — an activity that resolves against creatures and
# carries a measured template (Foundry ``target.template``: Fireball's
# sphere/20, Burning Hands' cone/15) affects the creatures in its area, whatever
# the intent: a spell, a feature (a Breath Weapon) or an item (the Pipes of
# Haunting). ``dnd5e_engine.areas`` holds the pure geometry and selection; this
# module places the area, and the orchestrator applies and reports it
# (``AreaTargeted``).

# The intents that resolve activities: the ones whose area, or whose
# excluded_target_ids, the gate checks. An attack never places an area (area_plan).
AREA_INTENTS: Final[frozenset[IntentType]] = frozenset(
    {"attack", "cast_spell", "use_item", "use_feature"}
)


@dataclass(frozen=True)
class AreaPreview:
    """What an intent's area of effect would cover and whom it would affect,
    before anyone submits it (``preview_area``).

    ``shape``, ``size_ft``, ``origin`` (a cell id) and ``direction`` (the aim of
    a Cone, Cube or Line, else ``None``) are the ``AreaTargeted`` event's.
    ``cells`` are the cells the area covers, by column then row: a cell its
    point of origin has no line of effect to is left out, and so is the origin
    where the shape excludes it. ``affected_ids`` are the creatures it affects
    and ``spared_ids`` those standing in it that it spares (the event's
    ``excluded_ids``), both in initiative order."""

    shape: AreaShape
    size_ft: int
    origin: str
    direction: tuple[int, int] | None
    cells: tuple[str, ...]
    affected_ids: tuple[str, ...]
    spared_ids: tuple[str, ...]


@dataclass(frozen=True)
class AreaPlan:
    """How an intent's area activity resolves (``area_plan``)."""

    activity: Any
    #: ``None`` for a template the engine can't place (a ``wall``, a formula size).
    template: AreaTemplate | None
    #: How far from the actor its point of origin can be; ``None`` for an area
    #: that starts at the actor or has no range in feet.
    range_ft: int | None
    #: "up to N creatures" (``areas.creature_count``).
    count: int | None
    #: The creatures a counted area names: ``target_ids``, else a lone
    #: ``target_id`` for a count of one ("a creature you can see").
    named_ids: tuple[str, ...]
    #: Whether its text leaves the actor out wherever the area lies.
    spares_actor: bool
    #: Whether it does nothing yet to who stands there now (``spell_harms_later``).
    harms_later: bool

    @property
    def places_template(self) -> bool:
        """The engine enumerates the template's cells: a template it can place,
        unless the intent names the creatures a counted area affects."""
        return self.template is not None and not (self.count is not None and self.named_ids)

    @property
    def placed_at_a_point(self) -> bool:
        """The area appears at a point within a range, and so needs no path to the
        creatures in it. One for a single creature is that creature's (Phantasmal
        Force: "in the mind of a creature that you can see within range")."""
        return self.template is not None and self.template.anchor == "target" and self.count != 1


#: The one SRD 5.2 area at a point that spares its caster, which the data has no field
#: for. Entangle: "Each creature (other than you) in the area when you cast the spell".
_AREAS_SPARING_THE_CASTER: Final = frozenset({"entangle"})


def area_plan(intent: PlayerIntent, activities: Sequence[Any]) -> AreaPlan | None:
    """The intent's area activity and how it resolves, or ``None`` when its
    activities resolve against a named target.

    SRD 5.2 §Making an Attack: an attack roll always targets one creature or
    object, so no intent whose resolved activities include an attack roll
    ever area-expands — an ``attack`` intent itself, or a multi-function item
    or feature (the Rod of Lordly Might's buttons, Javelin of Lightning's
    thrown attack alongside its Lightning Bolt) that bundles one with a
    templated save, damage or heal. A ``use_item`` that resolves more than
    one activity because no ``activity_id`` picked one and none is charged
    is itself ambiguous and never area-expands either (Horn of Blasting's
    Blow Horn alongside its other functions); an item whose area activity is
    chosen via ``activity_id`` or is the charged one still gets its area. A
    feature with several activities never gets here without ``activity_id``
    (``_resolve_feature_invocation``).

    An item whose one resolved activity casts a spell (a Wand of Fireballs, a
    Necklace of Fireballs bead) places that spell's area, as the spell would
    (``delegated_cast``), or the area the item states for it
    (``_with_item_template``).
    """
    if intent.intent_type == "attack":
        return None
    if intent.intent_type == "use_item" and not intent.activity_id and len(activities) > 1:
        return None
    wrapper: CastActivity | None = None
    delegated = delegated_cast(intent, activities)
    if delegated is not None:
        lasting = lasting_emanation(delegated[0])
        [wrapper], activities = activities, [lasting] if lasting else delegated[0].activities
    if any(a.kind == "attack" for a in activities):
        return None
    activity = area_activity(activities)
    if activity is None:
        return None
    if wrapper is not None:
        activity = _with_item_template(activity, wrapper)
    spell = delegated[0] if delegated is not None else None
    if intent.intent_type == "cast_spell":
        spell = get_lib_loader().get_spell(intent.spell_id or "")
    if wrapper is not None and wrapper.range.override:
        range_ft = range_block_ft(wrapper.range)
    elif spell is not None:
        range_ft = range_block_ft(spell.range)
    else:
        range_ft = range_block_ft(activity.range)
    # A direction alone asks for a Cube from the actor's own space.
    at_a_point = range_ft is not None and (
        intent.direction is None or intent.target_zone_id is not None
    )
    count = creature_count(activity)
    named: tuple[str, ...] = ()
    if count is not None:
        if intent.target_ids:
            named = tuple(intent.target_ids)
        elif count == 1 and intent.target_id:
            named = (intent.target_id,)
    return AreaPlan(
        activity=activity,
        template=area_template(activity, at_a_point=at_a_point),
        range_ft=range_ft,
        count=count,
        named_ids=named,
        spares_actor=spell is not None and spell.slug in _AREAS_SPARING_THE_CASTER,
        harms_later=spell is not None and spell_harms_later(spell),
    )


def _with_item_template(activity: Any, wrapper: CastActivity) -> Any:
    """``activity``, the area of the spell an item casts, with the template (and
    the range, where it states one) of the item's own ``cast`` activity in place
    of the spell's. ``activity`` itself when the item overrides no template.

    SRD 5.2 Cloak of Arachnida: "You can cast Web (save DC 13). The web created
    by the spell fills twice its normal area." Whom the area affects stays the
    spell's to say: the override's ``affects`` is not read."""
    if not (wrapper.target.override and wrapper.target.template.type):
        return activity
    update: dict[str, Any] = {
        "target": activity.target.model_copy(update={"template": wrapper.target.template})
    }
    if wrapper.range.override:
        update["range"] = wrapper.range
    return activity.model_copy(update=update)


def _aimed_cell(live: LiveCombat, intent: PlayerIntent) -> str | None:
    """The cell an area is aimed at: the one the intent names, else its target's."""
    if intent.target_zone_id is not None:
        return intent.target_zone_id
    return live.actor_zone.get(intent.target_id) if intent.target_id else None


def _aoe_direction(
    live: LiveCombat, caster_id: str, intent: PlayerIntent, template: AreaTemplate
) -> tuple[int, int] | None:
    """Aim vector for a directional template: the intent's ``direction``, else
    the one that covers the cell it is aimed at (``aim_through``); ``None`` when
    neither exists."""
    if intent.direction is not None:
        return intent.direction
    caster_cell = live.actor_zone.get(caster_id)
    cell = _aimed_cell(live, intent)
    if caster_cell is None or cell is None:
        return None
    return aim_through(live.topology, template, caster_cell, cell)


def area_origin(
    live: LiveCombat, actor_id: str, intent: PlayerIntent, template: AreaTemplate
) -> str:
    """The area's SRD 5.2 point of origin: the cell a Sphere, a Cylinder or a Cube
    within range is aimed at (Fireball, Web), else the actor's cell (Burning Hands,
    Thunderwave, an Emanation)."""
    actor_cell = live.actor_zone[actor_id]
    if template.anchor == "target":
        return _aimed_cell(live, intent) or actor_cell
    return actor_cell


def area_cover_origin(
    live: LiveCombat, actor_id: str, intent: PlayerIntent, activities: Sequence[Any]
) -> str | None:
    """SRD 5.2 §Cover — "if a target is behind an area of effect's point of
    origin, measure cover from that point": the placed area's origin, or
    ``None`` (the actor's cell) when the intent places no template."""
    plan = area_plan(intent, activities)
    if plan is None or plan.template is None or not plan.places_template:
        return None
    return area_origin(live, actor_id, intent, plan.template)


def sculpts_around(
    live: LiveCombat, caster: Combatant, intent: PlayerIntent, plan: AreaPlan
) -> bool:
    """SRD 5.2 Sculpt Spells: "When you cast an Evocation spell that affects other
    creatures that you can see, you can choose a number of them equal to 1 plus the
    spell's level. The chosen creatures automatically succeed on their saving throws
    against the spell, and they take no damage if they would normally take half
    damage on a successful save." Nothing is left of such an area for a creature
    that succeeds and takes no damage, so the chosen ones count as excluded."""
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    chosen = intent.excluded_target_ids or ()
    if (
        intent.intent_type != "cast_spell"
        or spell is None
        or spell.school != "evo"
        or plan.activity.kind != "save"
        or _SCULPT_SPELLS not in feature_slugs_of(caster)
    ):
        return False
    return (
        len(chosen) <= 1 + (intent.slot_level or spell.level)
        and caster.entity_id not in chosen
        and all(
            combatant_can_see(live, caster, c) for c in live.initiative if c.entity_id in chosen
        )
    )


def names_outside(
    live: LiveCombat, intent: PlayerIntent, plan: AreaPlan, template: AreaTemplate
) -> bool:
    """Whether a counted area at a named cell names a creature that isn't in it."""
    if intent.target_zone_id is None or not plan.named_ids:
        return False
    cells = area_cells(live.topology, template, intent.target_zone_id, None)
    return any(live.actor_zone.get(named) not in cells for named in plan.named_ids)


def area_unaimed(
    live: LiveCombat, actor_id: str, intent: PlayerIntent, template: AreaTemplate
) -> bool:
    """Whether an area that needs an aim has none, or one off the map."""
    if intent.target_zone_id is not None and not is_map_cell(live, intent.target_zone_id):
        return True
    if template.directional:
        return _aoe_direction(live, actor_id, intent, template) is None
    return (
        template.shape == "cube"
        and template.anchor == "target"
        and _aimed_cell(live, intent) is None
    )


def activities_bear_effects(activities: Sequence[Any]) -> bool:
    """True iff any activity carries effect riders (``effects[]``).

    A self-buff (Shield, Mirror Image, Disguise Self) hangs its mechanical
    payload as effect riders on a ``UtilityActivity``; with no riders there is
    nothing to apply to the caster and the self-target default is a no-op we
    should skip.
    """
    return any(getattr(a, "effects", None) for a in activities)


def activities_target_self(activities: Sequence[Any]) -> bool:
    """True iff every activity's ``target.affects.type`` is ``"self"``, or it
    is a check, which its user makes (Fast Hands: "Make a Dexterity (Sleight
    of Hand) check").

    A class-feature invocation (Rage's self-buff, Second Wind's self-heal) names
    no foe, so the named-target filter yields ``[]`` and the rider/heal would
    apply to nobody. The typed ``target.affects.type == "self"`` is the
    authoritative self-target signal (mirrors the spell self-target default).
    """
    return all(
        getattr(a, "kind", None) == "check"
        or getattr(getattr(a.target, "affects", None), "type", None) == "self"
        for a in activities
    )


def activities_affect_self(activities: Sequence[Any]) -> bool:
    """True iff there is an activity and each one's ``target.affects.type`` is
    ``"self"``."""
    return bool(activities) and all(a.target.affects.type == "self" for a in activities)


def spell_is_self_or_targetless(cast_spell: Spell | None, named_target_id: str | None) -> bool:
    """True iff a cast resolves onto the caster rather than a named foe.

    Two shapes qualify: a spell whose typed ``range.units`` is ``self``/``touch``
    (Shield, Mirror Image, Disguise Self), OR any cast that named no target and
    is not an AoE (the AoE branch sets its own target list from the template), nor
    a spell with an area at a point within its range that the resolved activities
    don't carry or place (Stinking Cloud, Silence).
    """
    if cast_spell is not None and cast_spell.range.units in (
        SpellRangeUnits.SELF,
        SpellRangeUnits.TOUCH,
    ):
        return True
    return named_target_id is None and not (
        cast_spell is not None
        and range_block_ft(cast_spell.range) is not None
        and any(activity.target.template.type for activity in cast_spell.activities)
    )


#: ``target.affects.special`` where it names the one creature type an area affects (Turn
#: Undead, the Helm of Brilliance's Diamond Light).
_AREA_CREATURE_TYPES: Final[Mapping[str, str]] = {"Undead": "undead"}


def placed_area(
    live: LiveCombat,
    actor: Combatant,
    intent: PlayerIntent,
    plan: AreaPlan,
    template: AreaTemplate,
) -> AreaPreview:
    """Where an intent's template lies and whom it affects: the one selection
    behind both the resolution (``_area_targets``) and ``preview_area``. Emits
    nothing, draws no dice and changes nothing.

    The template is placed at its point of origin, aimed and trimmed to the
    cells with line of effect, and holds only creatures of the type its text names
    (``_AREA_CREATURE_TYPES``); ``areas.select_affected`` then applies the
    activity's ``affects`` (an "each enemy" type, "of your choice", "up to N"),
    the caster included only where the geometry and the choice say so —
    Fireball still hits the caster in its own radius.
    """
    origin = area_origin(live, actor.entity_id, intent, template)
    # The ``area_target_failure`` gate already refused an unaimed Cone, Cube
    # or Line before anything was spent.
    direction = (
        _aoe_direction(live, actor.entity_id, intent, template) if template.directional else None
    )
    cells = area_cells(live.topology, template, origin, direction)
    only = _AREA_CREATURE_TYPES.get(plan.activity.target.affects.special)
    in_area = [
        c.entity_id
        for c in live.initiative
        if c.is_alive
        and (only is None or c.creature_type == only)
        and live.actor_zone.get(c.entity_id) in cells
        and not (plan.spares_actor and c.entity_id == actor.entity_id)
    ]
    allies = allied_ids(live, actor.entity_id)
    selection = select_affected(
        in_area,
        affects_type=plan.activity.target.affects.type,
        choice=is_choice(plan.activity),
        count=plan.count,
        harmful=is_harmful([plan.activity]),
        excluded_ids=intent.excluded_target_ids,
        is_enemy=lambda other: are_enemies(live, actor.entity_id, other),
        is_ally=allies.__contains__,
    )
    return AreaPreview(
        shape=template.shape,
        size_ft=template.size_ft,
        origin=origin,
        direction=direction,
        cells=tuple(sorted(cells, key=parse_cell)),
        affected_ids=selection.affected_ids,
        spared_ids=selection.spared_ids,
    )


def area_source_id(intent: PlayerIntent) -> str:
    """The slug of what makes the area: the spell, item or feature the intent
    names."""
    source = {
        "cast_spell": intent.spell_id,
        "use_item": intent.item_id,
        "use_feature": intent.feature_id,
    }
    return source.get(intent.intent_type) or ""


_SCULPT_SPELLS: Final = "sculpt-spells"


def is_map_cell(live: LiveCombat, cell: str) -> bool:
    """One of the grid's own cell ids (``col,row``) that nothing blocks.
    ``is_valid_cell`` parses with ``int()``, which also reads "1, 1": a creature
    placed there would match no other position check."""
    try:
        return live.topology.is_valid_cell(cell) and cell == cell_id(*parse_cell(cell))
    except ValueError:
        return False


def delegated_cast(
    intent: PlayerIntent, activities: Sequence[Any]
) -> tuple[Spell, int | None] | None:
    """The spell a ``use_item`` casts, and the item's own printed cast level
    (``None``: the spell's own), when its resolved activities are exactly one
    ``cast`` whose spell the lib resolves; ``None`` otherwise.

    SRD 5.2 Wand of Fireballs: "you can expend ... charges to cast Fireball";
    the item's one cast targets as the spell it casts (its area, its darts).
    The lookup is the one the ``cast`` handler's spell book uses
    (``build_cast_spell_book``)."""
    if intent.intent_type != "use_item" or len(activities) != 1:
        return None
    [activity] = activities
    if activity.kind != "cast":
        return None
    spell = get_lib_loader().get_spell_by_uuid(activity.spell.uuid)
    if spell is None:
        return None
    return spell, activity.spell.level
