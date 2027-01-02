"""What resolving an act's activities gives back to the fight."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

from dnd5e_engine.activities.conjuration import ConstructRequest, SummonRequest, TransformRequest
from dnd5e_engine.events import AttackRolled

#: What a hit leaves for the fight to fold: a weapon mastery, or Studied Attacks.
ProcKind = Literal["vex", "sap", "slow", "push", "cleave", "studied-attacks"]


class Proc(NamedTuple):
    kind: ProcKind
    target_id: str


#: What an allowlisted conjuration asks the fight to carry out.
type Request = ConstructRequest | TransformRequest | SummonRequest


@dataclass
class Carried:
    """What one part of an act leaves to the next, by entity id: the builder starts it
    from the fight, and the resolvers take from it."""

    sneak_attack_spent: dict[str, bool] = field(default_factory=dict)
    savage_attacker_spent: dict[str, bool] = field(default_factory=dict)
    # Legendary Resistance: the uses declared, and what is left of the day's pool.
    legendary_resistance_armed: dict[str, int] = field(default_factory=dict)
    legendary_resistances_remaining_by_entity: dict[str, int] = field(default_factory=dict)
    target_help_advantage: dict[str, bool] = field(default_factory=dict)
    # By target: the name of what gave the attacker Vex against it.
    attacker_vex_advantage: dict[str, str] = field(default_factory=dict)
    passive_ac_bonus: dict[str, int] = field(default_factory=dict)
    # Undead Fortitude's saves that held. In a fight this is the fight's own mapping: it pops
    # from it while it folds the very damage the save was for.
    undead_fortitude_holds: dict[str, bool] = field(default_factory=dict)
    # Mirror Image's duplicates that can still take a hit.
    duplicates: dict[str, int] = field(default_factory=dict)


@dataclass
class ActOutput:
    """The one thing resolvers fill and the fight reads."""

    procs: list[Proc] = field(default_factory=list)
    requests: list[Request] = field(default_factory=list)
    # Keys of what works once in a resolution and has been used; some name a creature.
    spent: set[str] = field(default_factory=set)
    # What each granted die rolled; a die that wasn't rolled stays banked.
    granted: list[int] = field(default_factory=list)
    # Every attack roll of the act that hit, not only the last.
    hits: list[AttackRolled] = field(default_factory=list)
    carried: Carried = field(default_factory=Carried)

    def trial(self) -> ActOutput:
        """For weighing an act before it is taken: rolling a weapon's dice marks
        Savage Attacker used."""
        spent = dict(self.carried.savage_attacker_spent)
        return replace(self, carried=replace(self.carried, savage_attacker_spent=spent))
