"""C13 — timed expiry of a concentration spell's maximum duration.

SRD 5.2 §Concentration: "If the effect has a maximum duration, the effect's
description specifies how long the creator can concentrate on it: up to
1 minute, 1 hour, or some other duration." Before C13 nothing ticked this
down — a Bless cast with no damage taken never expired (BACKLOG, "Audit
2026-08-26 — spellcasting & concentration"). The counter derives from the
SPELL-level typed duration (1 round per 6 seconds, SRD §Duration): the
per-effect Foundry ``duration.rounds`` is display-only and unreliable
(Bane ships ``rounds: 1``).
"""

from __future__ import annotations

import random

from dnd5e_engine import CombatHandle
from dnd5e_engine.combat.effects import max_concentration_rounds
from dnd5e_engine.events import ConcentrationDropped, EffectExpired
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.testing import (
    LiveCombat,
    apply_cast_effects,
    drop_concentration,
    end_turn,
    private_state,
)
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectDuration
from tests.c20_support import act, combatant, pc, start

CASTER, OTHER = "char:a", "mon:foe"


def _rounds_of(spell_id: str, target_id: str = CASTER) -> int | None:
    """The rounds that ``char:a``'s Concentration has left once it cast ``spell_id``, its
    turn still open."""
    spells = ["bless", "shield-of-faith", "hunters-mark"]
    handle, live = start(
        [pc(CASTER, class_slug="cleric", spells_known=spells, spell_slots={1: 1})], seed=1
    )
    combatant(live, CASTER).extra_actions_remaining = 1  # a second Action holds the turn
    act(handle, CASTER, intent_type="cast_spell", spell_id=spell_id, target_id=target_id)
    assert live.current_actor_id == CASTER
    return private_state(handle).concentration_rounds.get(CASTER)


def test_concentration_max_rounds_from_typed_spell_duration() -> None:
    assert _rounds_of("bless") == 10  # 1 minute
    assert _rounds_of("shield-of-faith") == 100  # 10 min
    assert _rounds_of("hunters-mark", OTHER) == 600  # 1 hour
    # Non-concentration and absent spells carry no engine cap.
    # Read off the cap itself: an act that puts on no Concentration effect starts no
    # counter, whatever the cap says.
    assert max_concentration_rounds(get_lib_loader().get_spell("cure-wounds")) is None
    assert max_concentration_rounds(None) is None


def _with_counter(rounds: int) -> tuple[CombatHandle, LiveCombat]:
    """``char:a``, whose turn it is, concentrates on Bless for ``rounds`` rounds more."""
    bless = ActiveEffect(
        id="effect:bless",
        name="Bless",
        origin="cast:bless:char:a",
        target_id=CASTER,
        duration=ActiveEffectDuration(seconds=60),
        flags={"concentration": True},
    )
    handle, live = start([pc(CASTER)], seed=1, active_effects=[bless])
    assert live.concentration_chain[CASTER] == [(CASTER, "effect:bless", "cast:bless:char:a")]
    live.concentration_rounds_remaining[CASTER] = rounds
    return handle, live


def _drops(live: LiveCombat) -> list[ConcentrationDropped]:
    return [e for e in live.event_log if isinstance(e, ConcentrationDropped)]


def test_expiry_hook_decrements_at_caster_turn_end_and_drops_at_zero() -> None:
    _, live = _with_counter(2)
    end_turn(live, CASTER)
    assert live.concentration_rounds_remaining[CASTER] == 1
    assert not _drops(live)
    end_turn(live, OTHER)
    end_turn(live, CASTER)
    dropped = _drops(live)
    expired = [e for e in live.event_log if isinstance(e, EffectExpired)]
    assert dropped
    assert next(iter(dropped)).target_id == CASTER
    # Natural expiry is reason="duration", not "concentration_drop".
    assert expired
    assert next(iter(expired)).reason == "duration"
    assert CASTER not in live.concentration_chain
    assert CASTER not in live.concentration_rounds_remaining


def test_expiry_hook_ignores_other_actors_turn_ends() -> None:
    _, live = _with_counter(2)
    end_turn(live, CASTER)
    assert live.current_actor_id == OTHER
    end_turn(live, OTHER)
    assert live.concentration_rounds_remaining[CASTER] == 1


def test_any_drop_clears_the_counter() -> None:
    _, live = _with_counter(5)
    drop_concentration(live, CASTER)
    assert CASTER not in live.concentration_rounds_remaining
    # And the caster's turn end after the drop is a no-op.
    end_turn(live, CASTER)
    assert len(_drops(live)) == 1


def test_capless_cast_clears_inherited_counter() -> None:
    """A capless (unknown-max-duration) concentration cast must not inherit
    a stale countdown left behind by the caster's PRIOR concentration
    spell — what records a cast's effects must be the counter's sole
    authority on every NEW concentration cast, not just capped ones.

    Preconditions model the caster's chain already having been cleared by
    some other path (e.g. a successful repeat save, or a damage-driven
    concentration break) while ``concentration_rounds_remaining`` was left
    stale — the drop of the prior spell only fires when the chain is
    non-empty, so it cannot be relied on to clear the counter here.
    """
    _, live = _with_counter(5)
    live.concentration_chain.pop(CASTER, None)
    shield_of_faith = ActiveEffect(
        id="effect:shield-of-faith",
        name="Shield of Faith",
        origin="cast:shield-of-faith:char:a",
        target_id=CASTER,
        duration=ActiveEffectDuration(seconds=600),
        flags={"concentration": True},
    )
    apply_cast_effects(live, combatant(live, CASTER), [shield_of_faith])
    assert CASTER not in live.concentration_rounds_remaining
    assert not _drops(live)
    # The turn end then no-ops: no counter left to decrement, no drop fires.
    end_turn(live, CASTER)
    assert CASTER not in live.concentration_rounds_remaining
    assert not _drops(live)


def test_repeat_save_success_clears_counter() -> None:
    """SRD §Hold Person: a successful end-of-turn repeat save ends the
    spell on the target and, when that was the caster's last chain entry,
    must also clear the timed-expiry counter — otherwise a later turn end
    fires a spurious drop against a caster who no longer concentrates on
    anything."""
    _, live = _with_counter(5)
    live.rng = random.Random(1)
    identity = (CASTER, "effect:bless", "cast:bless:char:a")
    live.repeat_save_on_turn_end[identity] = [
        {
            "ability": "wis",
            "dc": -1,  # guarantee success on any d20 draw
            "effect_name": "Bless",
            "condition": "paralyzed",
            "caster_id": CASTER,
        }
    ]
    end_turn(live, CASTER)
    assert CASTER not in live.concentration_chain
    assert CASTER not in live.concentration_rounds_remaining
