"""What a creature adds to its ability checks and saving throws, whatever it is made from.

A sheet, a ``Combatant`` and a stat block state the same things under different
names; ``CreatureNumbers`` is the one form of them. Its modifiers are those of
``activities/actor_stats``, and the tests hold the two equal. Conditions and
effects are the creature's state, not its numbers, and Initiative is not here:
Alert and a stat block's printed bonus change it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self, cast

from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine.activities.actor_stats import (
    ABILITY_CODES,
    D20Modifier,
    ability_scores_of,
    proficiency_bonus_of,
    skill_ability,
)
from dnd5e_engine.build_spec import DerivedSheet
from dnd5e_engine.events import Ability
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.types.combat import Combatant


@dataclass(frozen=True)
class CreatureNumbers:
    ability_scores: Mapping[Ability, int]
    proficiency_bonus: int
    save_proficiencies: frozenset[Ability]
    # Plain strings: a host's combatant may name a tool among them, and
    # ``check_modifier`` adds the proficiency for it. SRD 5.2 Proficiency: "If you
    # have proficiency with a tool, you can add your Proficiency Bonus to any ability
    # check you make that uses the tool." A check activity in a fight differs: its
    # modifiers come from ``combat/effect_projection``, which leaves out every name
    # that is not an SRD skill, so a check with a tool gets the ability modifier alone.
    skill_proficiencies: frozenset[str]
    skill_expertise: frozenset[str]
    # Facts for whoever rolls; no modifier below includes them.
    jack_of_all_trades: bool
    reliable_talent: bool

    @classmethod
    def from_sheet(cls, sheet: DerivedSheet) -> Self:
        scores = sheet.ability_scores
        return cls(
            ability_scores={
                code: getattr(scores, name) for code, name in ABILITY_NAME_BY_CODE.items()
            },
            proficiency_bonus=sheet.proficiency_bonus,
            save_proficiencies=sheet.save_proficiencies,
            skill_proficiencies=frozenset(sheet.skill_proficiencies),
            skill_expertise=frozenset(sheet.skill_expertise),
            jack_of_all_trades=sheet.jack_of_all_trades,
            reliable_talent=sheet.reliable_talent,
        )

    @classmethod
    def from_combatant(cls, combatant: Combatant) -> Self:
        """A ``Combatant`` records neither Jack of All Trades nor Reliable Talent, so a
        check made in a fight has neither."""
        scores = ability_scores_of(combatant)
        return cls(
            ability_scores={code: scores[code] for code in ABILITY_CODES},
            proficiency_bonus=proficiency_bonus_of(combatant),
            save_proficiencies=frozenset(cast(list[Ability], combatant.save_proficiencies)),
            skill_proficiencies=frozenset(combatant.skill_proficiencies),
            skill_expertise=frozenset(combatant.skill_expertise),
            jack_of_all_trades=False,
            reliable_talent=False,
        )

    @classmethod
    def from_stat_block(cls, monster: Monster) -> Self:
        """SRD 5.2 Proficiency: "a monster's skill proficiencies appear in its stat
        block", and "Some monsters also have saving throw proficiencies, as noted in
        their stat blocks." The block prints totals, so a total tells the training:
        one that holds the Proficiency Bonus twice is Expertise ("your Proficiency
        Bonus is doubled"), any other one is plain proficiency. A total that is
        neither is not kept: the creature rolls its modifier plus the bonus, as in a
        fight (Giant Frog: Stealth +4 printed, +3 rolled).
        """
        scores: dict[Ability, int] = {
            code: getattr(monster.ability_scores, code) for code in ABILITY_CODES
        }
        printed = {k: v for k, v in monster.skills.model_dump().items() if v is not None}
        expertise = set()
        for skill, total in printed.items():
            ability = skill_ability(skill)
            if ability is None:
                continue
            if total >= ability_modifier(scores[ability]) + 2 * monster.proficiency_bonus:
                expertise.add(skill)
        return cls(
            ability_scores=scores,
            proficiency_bonus=monster.proficiency_bonus,
            save_proficiencies=frozenset(
                code for code in ABILITY_CODES if getattr(monster.saving_throws, code) is not None
            ),
            skill_proficiencies=frozenset(printed),
            skill_expertise=frozenset(expertise),
            jack_of_all_trades=False,
            reliable_talent=False,
        )

    def ability_modifier(self, ability: Ability) -> int:
        return ability_modifier(self.ability_scores[ability])

    def save_modifier(self, ability: Ability) -> D20Modifier:
        mod = self.ability_modifier(ability)
        prof = self.proficiency_bonus if ability in self.save_proficiencies else 0
        return D20Modifier(ability, mod, prof, False, mod + prof)

    def check_modifier(self, ability: Ability, skill: str | None = None) -> D20Modifier:
        """``skill`` may go with any ability. Without proficiency it adds nothing,
        Jack of All Trades or not."""
        mod = self.ability_modifier(ability)
        prof = 0
        expertise = False
        if skill is not None and skill in self.skill_proficiencies:
            expertise = skill in self.skill_expertise
            prof = self.proficiency_bonus * (2 if expertise else 1)
        return D20Modifier(ability, mod, prof, expertise, mod + prof)


__all__ = ["CreatureNumbers"]
