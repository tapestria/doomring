"""SRD 5.2 Brutal Strike (Barbarian 9): "If you use Reckless Attack, you can forgo any
Advantage on one Strength-based attack roll of your choice on your turn. The chosen attack roll
mustn't have Disadvantage. If the chosen attack roll hits, the target takes an extra 1d10 damage
of the same type dealt by the weapon or Unarmed Strike, and you can cause one Brutal Strike
effect of your choice."

The roll and its extra damage belong to the attack (``activities/attack.py``), and the push and
the walk of Forceful Blow to the orchestrator. Here is who may ask for a Brutal Strike, and what
the other blows leave on the creature.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Final, Literal

from dnd5e_engine.combat.roster import _features_in_force, _scale_values_of
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, EffectSource

if TYPE_CHECKING:
    from dnd5e_engine.combat.intents import BrutalStrikeEffect, PlayerIntent
    from dnd5e_engine.combat.live_state import _LiveCombat
    from dnd5e_engine.types.combat import Combatant

FORCEFUL_BLOW: Final = "forceful-blow"
_BRUTAL_STRIKE: Final = "brutal-strike"
_IMPROVED: Final = "improved-brutal-strike"
_TWO_EFFECTS: Final = "improved-brutal-strike-2"
# Which feature gives each effect.
_GIVEN_BY: Final[Mapping[BrutalStrikeEffect, str]] = {
    FORCEFUL_BLOW: _BRUTAL_STRIKE,
    "hamstring-blow": _BRUTAL_STRIKE,
    "staggering-blow": _IMPROVED,
    "sundering-blow": _IMPROVED,
}

HAMSTRUNG: Final = "effect:hamstrung"
STAGGERED: Final = "effect:staggered"
OFF_BALANCE: Final = "effect:off-balance"
SUNDERED: Final = "effect:sundered"

# What each blow leaves: the id, the name and the changes of each effect. SRD 5.2 Hamstring Blow:
# "The target's Speed is reduced by 15 feet"; Staggering Blow: "Disadvantage on the next saving
# throw it makes, and it can't make Opportunity Attacks", of which the save ends only the first.
_LEAVES: Final[Mapping[str, tuple[tuple[str, str, tuple[tuple[str, int], ...]], ...]]] = {
    "hamstring-blow": ((HAMSTRUNG, "Hamstrung", (("speed.walk.bonus", -15),)),),
    "staggering-blow": (
        (
            STAGGERED,
            "Staggered",
            tuple(
                (f"system.abilities.{ability}.save.roll.mode", -1)
                for ability in ("str", "dex", "con", "int", "wis", "cha")
            ),
        ),
        (OFF_BALANCE, "Off Balance", ()),
    ),
    "sundering-blow": ((SUNDERED, "Sundered", ()),),
}

BrutalStrikeRefusal = Literal[
    "feature_not_granted", "not_reckless", "one_effect", "used_this_turn", "no_strength_attack"
]


def brutal_strike_choice(features: Collection[str]) -> tuple[tuple[BrutalStrikeEffect, ...], int]:
    """The effects that a character with ``features`` can cause with a Brutal Strike, and how
    many of them at once."""
    can = tuple(effect for effect, feature in _GIVEN_BY.items() if feature in features)
    return can, 2 if _TWO_EFFECTS in features else 1


def brutal_strike_refusal(
    live: _LiveCombat, attacker: Combatant, intent: PlayerIntent, *, reckless: bool
) -> BrutalStrikeRefusal | None:
    """Why ``attacker`` can't make the attack of ``intent`` a Brutal Strike. ``reckless``: its
    Reckless Attack is in force, or starts with this attack."""
    if not intent.brutal_strike:
        return None
    can, most = brutal_strike_choice(_features_in_force(live, attacker))
    if not {*intent.brutal_strike} <= {*can}:
        return "feature_not_granted"
    if len(intent.brutal_strike) > most:
        return "one_effect"
    if not reckless:
        return "not_reckless"
    if attacker.brutal_strike_used_this_turn:
        return "used_this_turn"
    return None


def brutal_strike_dice(attacker: Combatant, intent: PlayerIntent) -> str | None:
    if not intent.brutal_strike:
        return None
    return str(_scale_values_of(attacker)["barbarian.brutal-strike"])


def left_by(blow: BrutalStrikeEffect, attacker_id: str, target_id: str) -> list[ActiveEffect]:
    """What ``blow`` leaves on its target "until the start of your next turn"."""
    feature = _GIVEN_BY[blow]
    return [
        ActiveEffect(
            id=effect_id,
            name=name,
            origin=f"cast:{effect_id.removeprefix('effect:')}:{attacker_id}",
            target_id=target_id,
            changes=[
                ActiveEffectChange(key=key, mode="add", value=value) for key, value in changes
            ],
            flags={"until_start_of_next_turn_of": attacker_id},
            source=EffectSource(
                kind="feature",
                id=feature,
                name="Brutal Strike" if feature == _BRUTAL_STRIKE else "Improved Brutal Strike",
            ),
        )
        for effect_id, name, changes in _LEAVES.get(blow, ())
    ]


__all__ = [
    "FORCEFUL_BLOW",
    "HAMSTRUNG",
    "OFF_BALANCE",
    "STAGGERED",
    "SUNDERED",
    "BrutalStrikeRefusal",
    "brutal_strike_choice",
    "brutal_strike_dice",
    "brutal_strike_refusal",
    "left_by",
]
