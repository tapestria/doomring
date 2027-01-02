"""The class features the fight compares with by name, and what an intent invokes of one."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from dnd5e_engine.types.effects import EffectSource

MONKS_FOCUS: Final = "monks-focus"
HUNTERS_MARK: Final = "hunters-mark"

CUNNING_ACTION: Final = "cunning-action"

# SRD 5.2 Monk's Focus, the two forms that cost a Focus Point, and the free
# Patient Defense (Foundry ids). The data has no activity for the free Dash of
# Step of the Wind: that is the ``dash`` intent with ``use_bonus_action``.
PATIENT_DEFENSE_POINT: Final = (MONKS_FOCUS, "7xj7b6e8tDznDSrE")
STEP_OF_THE_WIND_POINT: Final = (MONKS_FOCUS, "0MuRZ0Ur95xQTKFq")
PATIENT_DEFENSE_FREE: Final = (MONKS_FOCUS, "EFzidO6yAapw8d60")
STEADY_AIM: Final = ("steady-aim", "VGVYnecMRcu0f5Sq")
SACRED_WEAPON: Final = ("sacred-weapon", "Ew70lNTD8dR3vREt")
STUNNING_STRIKE: Final = ("stunning-strike", "Xto99a8Zt46VLwaR")
TURN_UNDEAD: Final = ("channel-divinity-cleric", "aOptL5pMaj3WtR8S")
SEAR_UNDEAD: Final = "sear-undead"
OPEN_HAND: Final = "open-hand-technique"
ADDLE: Final = (OPEN_HAND, "1jdSaWanuRrdkVs3")
PUSH: Final = (OPEN_HAND, "XoaS0RtDCGAqrQsf")
TOPPLE: Final = (OPEN_HAND, "5Qgc0K3TfuonkPIG")

# What Addle leaves: no Opportunity Attacks until the start of the creature's next turn.
ADDLED_EFFECT_ID: Final = "effect:addled"
# The data's effect of the failed save. Its other one, a Speed, is what a
# successful save leaves, which ``riders.after_stunning_strike`` carries out.
STUNNED_EFFECT_REF: Final = "vofnieSTB0l8rpRg"

RAGE_FEATURE: Final = "rage"

WILD_SHAPE_FEATURE: Final = "wild-shape"
# The effect a Wild Shape form rides (C21): not concentration; it ends through
# ``end_wild_shape``.
WILD_SHAPE_EFFECT_ID: Final = "effect:wild-shape"


@dataclass(frozen=True)
class FeatureInvocation:
    """A USE_FEATURE intent resolved to ONE concrete activity, after the
    repertoire gate + single-activity validation pass.

    ``is_bonus_action`` is read by the action-economy block to decide whether
    the invocation spends the Bonus Action (Rage, Second Wind) or the Action.
    Resolving this BEFORE consuming any budget is the fix for the economy
    ordering bug: a gate-rejected or multi-activity-no-op feature returns
    ``None`` from ``_resolve_feature_invocation`` and spends nothing.
    """

    activities: list[Any]
    passive_effects: list[Any]
    effect_source: EffectSource
    is_bonus_action: bool
    # SRD 5.2 — an activity used as part of something else
    # (``activation.type == "special"``) that resolves nothing by itself
    # (``_FREE_SPECIAL_ACTIVITY_KINDS``: Action Surge, Sacred Weapon) takes no
    # Action, Bonus Action or Reaction and keeps the turn.
    is_free_action: bool = False
    # SRD 5.2 Rage — a ``rage`` invocation by a creature already raging is the
    # Bonus-Action extension, not a new Rage: it applies nothing
    # (``resolve_intent_activities``) and spends no use (``use_cost`` 0).
    extends_rage: bool = False
    # SRD 5.2 Wild Shape — "You can also leave the form early as a Bonus
    # Action." A ``wild-shape`` invocation without ``form_id`` by a creature in
    # a Wild Shape form: it applies nothing (``resolve_intent_activities``),
    # spends no use (``use_cost`` 0), and ``leave_wild_shape`` ends the form.
    leaves_form: bool = False
    # SRD 5.2 §Limited-Use Features — the per-rest use cap resolved
    # from the feature's typed ``uses`` block (a literal or a ``@scale.*`` max
    # resolved against the caster's ScaleValue map), or ``None`` when the feature
    # is uncapped: no ``uses`` block, empty ``max``, or a symbolic ``max`` that
    # cannot be resolved. See ``feature_use_cap``.
    use_cap: int | None = None
    # Uses this invocation spends — ``feature_activity_cost``.
    use_cost: int = 1
    # The feature whose uses are spent, when it is another one's.
    pool: str | None = None
    # ``@scaling`` for this invocation: the pool points drawn, when the
    # activity scales by amount.
    scaling_value: int | None = None
    # The spellcasting ability of the class granting the feature
    # (``_feature_spellcasting_ability``): a ``spellcasting`` save DC reads it.
    spellcasting_ability: str | None = None


# The feature activities whose whole effect the fight carries out
# (``features.apply_feature_resources``), so none reaches the activity resolver.
CARRIED_OUT_BY_THE_FIGHT: Final = frozenset(
    {PATIENT_DEFENSE_POINT, STEP_OF_THE_WIND_POINT, STEADY_AIM, SACRED_WEAPON}
)
# A consumption target naming another feature -> that feature, whose uses the
# activity spends.
POOL_OF: Final = {
    "feat:channel-divinity-paladin": "channel-divinity-paladin",
    "Compendium.dnd5e.classes24.Item.phbscrFontOfMagi": "font-of-magic",
    "Compendium.dnd5e.classes24.Item.phbmnkMonksFocus": "monks-focus",
}

UNARMED_STRIKE: Final = "unarmed-strike"
# Monk's Focus: the Flurry of Blows activity (Foundry id), and the Monk 10
# feature that adds a third strike to it.
FLURRY_OF_BLOWS: Final = ("monks-focus", "2ghJTBhilLrFn9xT")
HEIGHTENED_FOCUS: Final = "heightened-focus"

# A feature that goes with an attack or a cast rides it: the same intent names it
# in ``feature_id``, and is otherwise the attack or cast it would be without.
RECKLESS_ATTACK: Final = "reckless-attack"
QUICKENED_SPELL: Final = "quickened-spell"
QUICKENED_COST: Final = 2  # Sorcery Points
RIDERS: Final = frozenset({("attack", RECKLESS_ATTACK), ("cast_spell", QUICKENED_SPELL)})
