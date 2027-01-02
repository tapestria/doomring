"""The class features the fight compares with by name, and what an intent invokes of one."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from dnd5e_engine.types.effects import EffectSource

_MONKS_FOCUS: Final = "monks-focus"
_HUNTERS_MARK: Final = "hunters-mark"

_CUNNING_ACTION: Final = "cunning-action"

# SRD 5.2 Monk's Focus, the two forms that cost a Focus Point, and the free
# Patient Defense (Foundry ids). The data has no activity for the free Dash of
# Step of the Wind: that is the ``dash`` intent with ``use_bonus_action``.
_PATIENT_DEFENSE_POINT: Final = (_MONKS_FOCUS, "7xj7b6e8tDznDSrE")
_STEP_OF_THE_WIND_POINT: Final = (_MONKS_FOCUS, "0MuRZ0Ur95xQTKFq")
_PATIENT_DEFENSE_FREE: Final = (_MONKS_FOCUS, "EFzidO6yAapw8d60")
_STEADY_AIM: Final = ("steady-aim", "VGVYnecMRcu0f5Sq")
_SACRED_WEAPON: Final = ("sacred-weapon", "Ew70lNTD8dR3vREt")
_STUNNING_STRIKE: Final = ("stunning-strike", "Xto99a8Zt46VLwaR")
_TURN_UNDEAD: Final = ("channel-divinity-cleric", "aOptL5pMaj3WtR8S")
_SEAR_UNDEAD: Final = "sear-undead"
_OPEN_HAND: Final = "open-hand-technique"
_ADDLE: Final = (_OPEN_HAND, "1jdSaWanuRrdkVs3")
_PUSH: Final = (_OPEN_HAND, "XoaS0RtDCGAqrQsf")
_TOPPLE: Final = (_OPEN_HAND, "5Qgc0K3TfuonkPIG")

# What Addle leaves: no Opportunity Attacks until the start of the creature's next turn.
_ADDLED_EFFECT_ID: Final = "effect:addled"
# The data's effect of the failed save. Its other one, a Speed, is what a
# successful save leaves and is carried out here (``_after_stunning_strike``).
_STUNNED_EFFECT_REF: Final = "vofnieSTB0l8rpRg"

_RAGE_FEATURE: Final = "rage"

_WILD_SHAPE_FEATURE: Final = "wild-shape"
# The effect a Wild Shape form rides (C21): not concentration; it ends through
# ``_end_wild_shape``.
_WILD_SHAPE_EFFECT_ID: Final = "effect:wild-shape"


@dataclass(frozen=True)
class _FeatureInvocation:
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
    # (``_resolve_intent_activities``) and spends no use (``use_cost`` 0).
    extends_rage: bool = False
    # SRD 5.2 Wild Shape — "You can also leave the form early as a Bonus
    # Action." A ``wild-shape`` invocation without ``form_id`` by a creature in
    # a Wild Shape form: it applies nothing (``_resolve_intent_activities``),
    # spends no use (``use_cost`` 0), and ``_leave_wild_shape`` ends the form.
    leaves_form: bool = False
    # SRD 5.2 §Limited-Use Features — the per-rest use cap resolved
    # from the feature's typed ``uses`` block (a literal or a ``@scale.*`` max
    # resolved against the caster's ScaleValue map), or ``None`` when the feature
    # is uncapped: no ``uses`` block, empty ``max``, or a symbolic ``max`` that
    # cannot be resolved. See ``_feature_use_cap``.
    use_cap: int | None = None
    # Uses this invocation spends — ``_feature_activity_cost``.
    use_cost: int = 1
    # The feature whose uses are spent, when it is another one's.
    pool: str | None = None
    # ``@scaling`` for this invocation: the pool points drawn, when the
    # activity scales by amount.
    scaling_value: int | None = None
    # The spellcasting ability of the class granting the feature
    # (``_feature_spellcasting_ability``): a ``spellcasting`` save DC reads it.
    spellcasting_ability: str | None = None


# The feature activities whose whole effect the orchestrator carries out
# (``_apply_feature_resources``), so none reaches the activity resolver.
_CARRIED_OUT_HERE: Final = frozenset(
    {_PATIENT_DEFENSE_POINT, _STEP_OF_THE_WIND_POINT, _STEADY_AIM, _SACRED_WEAPON}
)
# A consumption target naming another feature -> that feature, whose uses the
# activity spends.
_POOL_OF: Final = {
    "feat:channel-divinity-paladin": "channel-divinity-paladin",
    "Compendium.dnd5e.classes24.Item.phbscrFontOfMagi": "font-of-magic",
    "Compendium.dnd5e.classes24.Item.phbmnkMonksFocus": "monks-focus",
}

_UNARMED_STRIKE: Final = "unarmed-strike"
# Monk's Focus: the Flurry of Blows activity (Foundry id), and the Monk 10
# feature that adds a third strike to it.
_FLURRY_OF_BLOWS: Final = ("monks-focus", "2ghJTBhilLrFn9xT")
_HEIGHTENED_FOCUS: Final = "heightened-focus"

# A feature that goes with an attack or a cast rides it: the same intent names it
# in ``feature_id``, and is otherwise the attack or cast it would be without.
_RECKLESS_ATTACK: Final = "reckless-attack"
_QUICKENED_SPELL: Final = "quickened-spell"
_QUICKENED_COST: Final = 2  # Sorcery Points
_RIDERS: Final = frozenset({("attack", _RECKLESS_ATTACK), ("cast_spell", _QUICKENED_SPELL)})
