"""What happens as a turn starts and ends."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any, cast

from dnd5e_srd_data.schema.monster import MonsterTraitMechanic
from dnd5e_srd_data.schema.spell import SpellEnding

from dnd5e_engine.activities.actor_stats import ability_modifier_of
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.combat.aiming import _spellcasting_ability_for
from dnd5e_engine.combat.conjurations import _hook_area_saves, _hook_ground_at_turn_start
from dnd5e_engine.combat.effects import (
    _SECONDS_PER_ROUND,
    _SIZES,
    _drop_concentration,
    _emit_condition_applied,
    _emit_expiry,
    _end_rage,
    _expire_effect,
    _repeat_save,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.harm import _deal_plain_damage
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import (
    BURNING,
    _endings_of,
    _find_combatant,
    _flames_on,
    _has_persistent_rage,
    _origin_entity,
    _rage_effect,
    _size_of,
)
from dnd5e_engine.combat.targeting import _is_enemy
from dnd5e_engine.combat.turn_log import _current_turn_events, _effect_applied_during_current_turn
from dnd5e_engine.events import Ability, AttackRolled, CombatEvent, SaveRolled, TempHpApplied
from dnd5e_engine.rules.conditions import active_condition_names
from dnd5e_engine.types.effects import UNTIL_END_OF_TURN


def _hook_expire_reaction_effects(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook — SRD Shield / one-round reaction buffs.

    An effect this actor cast off-turn (via the reaction queue) with a
    round-scoped duration expires at the OWNER's own next turn start, rather
    than waiting for a ``TurnEnded`` that may be a full round later (see
    ``docs/dev/reaction-queue.md``, "Duration-fix semantics").
    """
    if actor_id is None:
        return
    pending_expiry = live.reaction_effects_pending_expiry.pop(actor_id, None)
    if not pending_expiry:
        return
    for identity in pending_expiry:
        if any(
            (eff.id, eff.origin) == identity[1:] for eff in live.active_effects.get(identity[0], [])
        ):
            _emit_expiry(live, identity, "duration")


def _hook_expire_at_turn_start(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 "until the start of your next turn", of the
    creature that ``flags["until_start_of_next_turn_of"]`` names (Ray of Frost's
    slower Speed, Sunbeam's Blinded)."""
    if actor_id is None:
        return
    ending = [
        effect
        for effects in live.active_effects.values()
        for effect in effects
        if effect.flags.get("until_start_of_next_turn_of") == actor_id
    ]
    for effect in ending:
        _expire_effect(live, effect, "duration")


def _hook_heroism(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 Heroism: "gains Temporary Hit Points equal to your
    spellcasting ability modifier at the start of each of its turns"."""
    for effect in live.active_effects.get(actor_id or "", []):
        if effect.source is None or effect.source.id != "heroism":
            continue
        caster = _find_combatant(live, _origin_entity(effect.origin) or "")
        ability = _spellcasting_ability_for(caster, "heroism") if caster is not None else None
        amount = ability_modifier_of(caster, cast(Ability, ability)) if caster and ability else 0
        if amount > 0:
            _emit(live, TempHpApplied(target_id=effect.target_id, amount=amount))
        return


def _hook_burning(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 Burning: "A burning creature or object takes 1d4 Fire
    damage at the start of each of its turns"."""
    creature = _find_combatant(live, actor_id or "")
    if creature is None or actor_id in live.dead_ids or not _flames_on(live, creature.entity_id):
        return
    _deal_plain_damage(live, creature, roll_expr("1d4", live.rng), "fire", source_id=BURNING)


def _for_the_actor(
    run: Callable[[_LiveCombat, str], None], live: _LiveCombat, actor_id: str | None
) -> None:
    """``run`` as a ``TurnHook``. A ``partial`` of this, and no closure, is what
    ``freeze_combat`` can pickle."""
    if actor_id is not None:
        run(live, actor_id)


def _hook_shared_space(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook: SRD 5.2 Moving around Other Creatures, "If you somehow end a turn in
    a space with another creature, you have the Prone condition unless you are Tiny or are of a
    larger size than the other creature." Not with a swarm: "The swarm can occupy another
    creature's space and vice versa"."""
    actor = _find_combatant(live, actor_id) if actor_id is not None else None
    if actor is None or not actor.is_alive or "prone" in active_condition_names(actor.conditions):
        return
    size = _SIZES.index(_size_of(live, actor))
    for other in live.initiative:
        if (
            other is not actor
            and other.is_alive
            and live.actor_zone.get(other.entity_id) == live.actor_zone.get(actor.entity_id)
            and 0 < size <= _SIZES.index(_size_of(live, other))
            and not any(MonsterTraitMechanic.SWARM in c.trait_mechanics for c in (actor, other))
        ):
            _emit_condition_applied(live, actor, "prone", in_the_space_of=other.entity_id)
            return


def _hook_concentration_expiry(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 §Concentration maximum duration.

    Decrements the caster-keyed rounds counter at the CASTER's own turn end
    and cascades the drop (reason="duration") at zero. The cast turn's own
    turn end counts as round 1 of the duration. No RNG."""
    if actor_id is None:
        return
    remaining = live.concentration_rounds_remaining.get(actor_id)
    if remaining is None:
        return
    if remaining > 1:
        live.concentration_rounds_remaining[actor_id] = remaining - 1
        return
    _drop_concentration(live, actor_id, reason="duration")


def _hook_expire_vex_grants(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 §Weapon Mastery / Vex:
    "before the end of your NEXT turn". Decrements every rounds-remaining
    counter under the ENDING actor's own ``live.vex_grants`` entry (this
    actor is the GRANTOR, never the grantee); a counter reaching 0 drops —
    the grant fired the moment its holder made ITS next attack roll against
    that target (``_pop_vex_grants``) before this can ever be reached in
    the common case, so this hook is chiefly the "never attacked again"
    lapse path. No RNG."""
    if actor_id is None:
        return
    for held in (live.vex_grants, live.study_grants):
        grants = held.get(actor_id, {})
        for target_id in list(grants):
            grants[target_id] -= 1
            if grants[target_id] <= 0:
                del grants[target_id]
        if not grants:
            held.pop(actor_id, None)


def _extends_rage(live: _LiveCombat, actor_id: str, event: CombatEvent) -> bool:
    """One of SRD 5.2 Rage's roll extensions: "Make an attack roll against an
    enemy. Force an enemy to make a saving throw." ``SaveRolled`` names no
    source, so an enemy's save rolled during the barbarian's own turn counts as
    one it forced. An enemy's ``ConcentrationCheck`` does not: the attack or
    save that dealt the damage already extends Rage."""
    if isinstance(event, AttackRolled):
        return event.attacker_id == actor_id and _is_enemy(live, actor_id, event.target_id)
    return isinstance(event, SaveRolled) and _is_enemy(live, actor_id, event.target_id)


def _hook_rage_extension(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 Rage: "The Rage lasts until the end of your
    next turn ... Each time the Rage is extended, it lasts until the end of
    your next turn." At the barbarian's own turn end its Rage survives when
    this turn entered it or extended it — the Bonus Action, or a roll
    ``_extends_rage`` accepts — and otherwise ends with
    ``reason="not_extended"``. A Rage seeded through ``start_combat`` wasn't
    entered this turn, so its first turn must extend it. A Persistent Rage
    (Barbarian 15) needs no extension (``_has_persistent_rage``). No RNG."""
    if actor_id is None:
        return
    extended_by_bonus_action = actor_id in live.rage_bonus_extensions
    live.rage_bonus_extensions.discard(actor_id)
    rage = _rage_effect(live, actor_id)
    if (
        rage is None
        or extended_by_bonus_action
        or _effect_applied_during_current_turn(live, actor_id, (actor_id, rage.id, rage.origin))
        or any(_extends_rage(live, actor_id, ev) for ev in _current_turn_events(live, actor_id))
        or _has_persistent_rage(live, actor_id)
    ):
        return
    _end_rage(live, actor_id, "not_extended")


def _register_default_turn_hooks(live: _LiveCombat) -> None:
    """Register the engine's built-in turn-boundary hooks on ``live``.

    Registration order IS execution order.

    ``turn_end``: ``engine:repeat-save`` is first, so the SRD repeat save (Hold
    Person, Slow, Confusion) rolls while its source effect is still live, before
    anything can expire it; as a hook it runs once per turn end, which a Bonus
    Action is not. ``engine:emanation`` follows: "whenever a creature ... ends
    its turn there" (SRD 5.2 Spirit Guardians, and of what stays on the ground
    Moonbeam), while the spell and the creature's other effects are still up.
    ``engine:duration-tick`` runs before ``engine:timed-effect-expiry``, so an
    effect with both a ``rounds`` counter and a ``seconds`` duration is resolved
    by the counter ("rounds wins", ``_expire_timed_effects_at_turn_end``).
    ``engine:concentration-expiry`` comes after them: the repeat save must roll
    before the concentration cap can cascade its drop.
    ``engine:rage-extension`` reads only the ending turn's own events and
    Bonus-Action mark, and runs after the ``rounds`` tick, so the corpus Rage's
    ``rounds: 10`` stays the outer cap. ``engine:shared-space`` comes after it:
    who falls Prone is Prone for the next creature's turn, and no hook asks
    before.

    ``turn_start``: ``engine:ground`` is last, so that whoever "starts its turn
    there" (Web) is caught once what ends at that moment has ended.

    Monster-side "start of turn" mechanics (recharge rolls, regeneration,
    legendary-action reset) do NOT append here — they run once per driven
    turn from ``_run_monster_turn_start``, called at the top of
    ``advance_monster_turn``, after the engine has opened the turn. Later
    ongoing-damage-style clusters that genuinely fire on the engine's own
    ``TurnStarted``/``TurnEnded`` boundary append here rather than editing the
    advance path.
    """
    live.lifecycle.register(
        "turn_end", partial(_for_the_actor, _run_end_of_turn_saves), key="engine:repeat-save"
    )
    live.lifecycle.register("turn_end", _hook_area_saves, key="engine:emanation")
    live.lifecycle.register(
        "turn_end", partial(_for_the_actor, _tick_durations_at_turn_end), key="engine:duration-tick"
    )
    live.lifecycle.register(
        "turn_end",
        partial(_for_the_actor, _expire_timed_effects_at_turn_end),
        key="engine:timed-effect-expiry",
    )
    live.lifecycle.register(
        "turn_end", _hook_concentration_expiry, key="engine:concentration-expiry"
    )
    live.lifecycle.register("turn_end", _hook_expire_vex_grants, key="engine:vex-expiry")
    live.lifecycle.register("turn_end", _hook_rage_extension, key="engine:rage-extension")
    live.lifecycle.register("turn_end", _hook_shared_space, key="engine:shared-space")
    live.lifecycle.register(
        "turn_start", _hook_expire_reaction_effects, key="engine:reaction-effect-expiry"
    )
    live.lifecycle.register(
        "turn_start", _hook_expire_at_turn_start, key="engine:turn-start-expiry"
    )
    live.lifecycle.register("turn_start", _hook_heroism, key="engine:heroism")
    live.lifecycle.register("turn_start", _hook_burning, key="engine:burning")
    live.lifecycle.register("turn_start", _hook_ground_at_turn_start, key="engine:ground")


def _tick_durations_at_turn_end(live: _LiveCombat, actor_id: str) -> None:
    """Decrement ``ActiveEffect.duration.rounds`` on the actor's owned
    maintained effects at turn-end and emit ``EffectExpired``
    (reason=duration) when a count reaches zero.

    SRD §Combat: spells with a "rounds" duration count down once per
    round, at the **caster's** turn-end. Bless cast on three allies
    should still last 10 rounds total — not 10/3 ≈ 3 — so the tick is
    keyed to the caster, not each affected target. Effects without an
    active rounds counter (``rounds is None`` — permanent / item-
    equipped / non-rounds duration) skip the tick.

    Caster identification: effect ``origin`` follows the convention
    ``"cast:<slug>:<caster_id>"`` for spells; ``"item:<item_id>:<id>"``
    for equipped items. Only the cast-origin effects tick here, only
    when their caster's turn ends.

    For non-cast-origin effects with rounds (e.g. environmental traps
    or a future seed pattern that doesn't carry a caster), fall back to
    the target-turn-end tick so they still expire eventually.

    Pure on ``live.active_effects``: ``_emit`` consumes the
    ``EffectExpired`` we emit and removes the effect from the
    registry. We snapshot identities first so in-loop emissions don't
    invalidate the iteration.
    """
    to_expire: list[tuple[str, str, str]] = []
    # Walk every (target_id, effect) pair. Tick when the caster (parsed
    # from origin) matches the actor whose turn ended; for orphan
    # origins (no "cast:" prefix), tick at the target's turn-end as the
    # fallback.
    for target_id, target_effects in list(live.active_effects.items()):
        for idx, eff in enumerate(list(target_effects)):
            if eff.duration.rounds is None:
                continue
            # Concentration-gated effects (Bless, Bane, Faerie Fire, Hold
            # Person, Hunter's Mark) live and die with the caster's
            # concentration, not a round counter — SRD §Concentration. The
            # Foundry packs carry a ``duration.rounds`` purely for the
            # turn-tracker display (and some packs ship a too-short value,
            # e.g. Bane's ``rounds: 1``), so ticking it would expire the
            # spell prematurely. The concentration cascade (_drop_concentration
            # on a failed CON save / caster death) and the per-turn repeat
            # save own these effects' lifetimes.
            if eff.flags.get("concentration"):
                continue
            # Caster-keyed, with a target-keyed fallback for item /
            # environment / non-spell origins so they still expire (see
            # ``_duration_tick_matches_actor``, which the seconds branch shares
            # so both key off the same owner).
            if not _duration_tick_matches_actor(
                origin=eff.origin or "", target_id=target_id, actor_id=actor_id
            ):
                continue
            new_rounds = eff.duration.rounds - 1
            if new_rounds > 0:
                # Immutable replacement: previously-emitted EffectApplied
                # events hold references to the same ActiveEffect instance,
                # so in-place mutation would silently mutate captured event
                # payloads. Replace the slot in active_effects with a fresh
                # copy via model_copy and leave the original intact.
                new_duration = eff.duration.model_copy(update={"rounds": new_rounds})
                new_eff = eff.model_copy(update={"duration": new_duration})
                target_effects[idx] = new_eff
                continue
            identity = (target_id, eff.id, eff.origin)
            # A one-round spell effect is there for the round after the cast, so
            # it must reach the target's turn. Most say themselves on whose turn
            # they end, and carry a flag in place of this counter.
            if eff.origin.startswith("cast:") and _effect_applied_during_current_turn(
                live, actor_id, identity
            ):
                continue
            to_expire.append(identity)

    for identity in to_expire:
        _emit_expiry(live, identity, "duration")


def _duration_tick_matches_actor(*, origin: str, target_id: str, actor_id: str) -> bool:
    """Whether a round-scoped duration ticks now, at ``actor_id``'s turn end.

    Effect ``origin`` follows ``"cast:<slug>:<caster_id>"`` for spells,
    ``"action:<slug>:<creature_id>"`` for stat-block actions and
    ``"item:<item_id>:<id>"`` for equipped items. Cast- and action-origin
    effects tick at the CASTER's turn end (SRD §Combat: Bless on three allies still lasts ten
    rounds, not ten thirds). Everything else — item, environment, or a seeded
    effect with no caster in its origin — falls back to the TARGET's turn end
    so it still expires eventually.
    """
    if origin.startswith(("cast:", "action:")):
        return _origin_entity(origin) == actor_id
    return target_id == actor_id


def _expire_timed_effects_at_turn_end(live: _LiveCombat, actor_id: str) -> None:
    """F3b — the three duration shapes ``_tick_durations_at_turn_end`` does not own.

    Registered as the ``engine:timed-effect-expiry`` ``turn_end`` hook, right
    after the ``rounds`` tick. Every branch emits
    ``EffectExpired(reason="duration")`` and, like the round tick, snapshots the
    identities first so in-loop ``_emit`` calls (which pop the effect out of
    ``live.active_effects``) cannot invalidate the iteration. No RNG.

    ``turns`` — SRD durations counted in the *subject's* turns ("until the end
    of its next turn", Foundry's ``duration.turns``). Decremented at the
    TARGET's own turn end, not the caster's, and independent of any ``rounds``
    counter: whichever counter reaches zero first expires the effect.

    ``seconds`` — SRD §Duration puts a round at 6 seconds, so a seconds-valued
    duration is ``ceil(seconds / 6)`` rounds ticked exactly like ``rounds``
    (caster-keyed, via ``_duration_tick_matches_actor``). The derived counter is
    materialised ONCE into ``duration.rounds`` — decremented in the same pass,
    so ``seconds=12`` is indistinguishable from ``rounds=2`` — after which the
    pre-existing round tick owns it and this branch stands down. ``seconds`` is
    never mutated; it stays readable as the effect's narrative-time duration.
    An effect that arrives with BOTH ``rounds`` and ``seconds`` (Bless ships
    ``rounds=10, seconds=60``) is governed by ``rounds``: the seconds branch
    only fires when ``rounds is None``.

    ``flags["until_end_of_next_turn_of"] = <actor_id>`` — "until the end of
    your next turn". Expires at that actor's next turn end, with a one-turn
    grace when the effect was applied during that same actor's turn
    (``_effect_applied_during_current_turn``).

    ``flags["until_end_of_turn"]`` — whoever's turn ends.

    Concentration-flagged effects are exempt from all three branches, exactly
    as they are from the round tick: the concentration cascade and the
    spell's own ways out own their lifetime, and the Foundry packs ship
    display-only counters on them (Hunter's Mark's ``seconds=600``).
    """
    to_expire: list[tuple[str, str, str]] = []
    for target_id, target_effects in list(live.active_effects.items()):
        for idx, eff in enumerate(list(target_effects)):
            if eff.flags.get("concentration"):
                continue
            duration = eff.duration
            expired = False

            # (1) turns — the TARGET's own turn end.
            if duration.turns is not None and target_id == actor_id:
                turns_left = duration.turns - 1
                if turns_left > 0:
                    duration = duration.model_copy(update={"turns": turns_left})
                else:
                    expired = True

            # (2) seconds -> ceil(seconds / 6) rounds, caster-keyed. Skipped
            # entirely once a rounds counter exists (rounds wins).
            if (
                not expired
                and duration.rounds is None
                and duration.seconds is not None
                and _duration_tick_matches_actor(
                    origin=eff.origin or "", target_id=target_id, actor_id=actor_id
                )
            ):
                whole_rounds = -(-duration.seconds // _SECONDS_PER_ROUND)
                rounds_left = whole_rounds - 1
                if rounds_left > 0:
                    duration = duration.model_copy(update={"rounds": rounds_left})
                else:
                    expired = True

            # (3) until the end of <actor>'s next turn.
            if (
                not expired
                and eff.flags.get("until_end_of_next_turn_of") == actor_id
                and not _effect_applied_during_current_turn(
                    live, actor_id, (target_id, eff.id, eff.origin)
                )
            ):
                expired = True

            if expired or eff.flags.get(UNTIL_END_OF_TURN):
                to_expire.append((target_id, eff.id, eff.origin))
            elif duration is not eff.duration:
                # Immutable replacement — previously emitted EffectApplied
                # events hold the same ActiveEffect instance (see the round
                # tick's note), so never mutate the duration in place.
                target_effects[idx] = eff.model_copy(update={"duration": duration})

    for identity in to_expire:
        _emit_expiry(live, identity, "duration")


def _run_end_of_turn_saves(live: _LiveCombat, actor_id: str) -> None:
    """The saves ``actor_id`` repeats as its turn ends, one for each spell or
    stat-block action that holds it. SRD 5.2 Hold Person: "At the end of each of
    its turns, the target repeats the save, ending the spell on itself on a
    success"."""
    for identity, spec in _endings_of(live, actor_id):
        if _repeats_now(live, identity, spec):
            _repeat_save(live, identity, spec)


def _repeats_now(live: _LiveCombat, identity: tuple[str, str, str], spec: dict[str, Any]) -> bool:
    """Whether the save of ``spec`` comes at the end of the turn that is ending."""
    ending: SpellEnding | None = spec.get("ending")
    if ending is None:
        when = ["next_turn_end" if spec.get("once") else "turn_end"]
    else:
        when = list(ending.save.when) if ending.save is not None else []
    if "next_turn_end" in when:
        return not _effect_applied_during_current_turn(live, identity[0], identity)
    if "turn_end_out_of_sight" in when:
        here, caster = (live.actor_zone.get(i) for i in (identity[0], spec["caster_id"]))
        if here is None or caster is None:
            return False
        return not live.topology.has_line_of_sight(here, caster)
    return "turn_end" in when
