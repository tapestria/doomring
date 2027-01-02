"""Whom an activity may be used on, when its effects end and what it is to a cast, as the
entry's text says. Upstream has no field for any of it, or leaves the one it has blank.

Rows go by (category, slug, id): the id of an activity, or of an effect. Each quotes the
sentences of the entry's description, as ``spell_ending.plain_text`` gives it, that it says;
``tests/test_use_records.py`` checks that they are there.
"""

from __future__ import annotations

from typing import Any, Final, Literal, NamedTuple

from dnd5e_srd_data.schema.common import (
    Activity,
    ActivityRole,
    CreatureType,
    DamageActivity,
    EffectEnd,
    PassiveEffect,
    TargetAffectsBlock,
)
from dnd5e_srd_data.schema.feature import Feature
from dnd5e_srd_data.schema.item import Item
from dnd5e_srd_data.schema.spell import Spell
from tools.translators.records import Row

Key = tuple[str, str, str]


class Affects(NamedTuple):
    """What goes on an activity's ``target.affects``."""

    only_types: tuple[CreatureType, ...] = ()
    only_willing: bool = False
    has_any: tuple[str, ...] = ()
    at_zero_hp: bool = False
    any_number: bool = False
    """``count`` is ``"any"``."""


class HpGate(NamedTuple):
    """The Hit Points a target has for an effect to land on it."""

    hp_from: int | None = None
    hp_to: int | None = None


#: The pinch for an Elemental. "Composed mostly of water" is not in the field, nor does the
#: engine ask for it: any Elemental passes.
_DUST_ON_AN_ELEMENTAL: Final = (
    "you can sprinkle a pinch of the dust on an Elemental within 5 feet of yourself that is "
    "composed mostly of water (such as a Water Elemental).",
)

#: ``target.affects`` of the activity.
TARGETS: Final[dict[Key, Row[Affects]]] = {
    ("spells", "animal-friendship", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.BEAST,)),
        ("Target a Beast that you can see within range.",),
    ),
    # Neither the field nor the engine asks that the Beast is Tiny.
    ("spells", "animal-messenger", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.BEAST,)),
        (
            "A Tiny Beast of your choice that you can see within range must succeed on a "
            "Charisma saving throw",
        ),
    ),
    ("spells", "animal-shapes", "LvwieXlKiCmNPEZW"): Row(
        Affects(only_willing=True, any_number=True),
        ("Choose any number of willing creatures that you can see within range.",),
    ),
    ("spells", "beacon-of-hope", "dnd5eactivity000"): Row(
        Affects(any_number=True),
        ("Choose any number of creatures within range.",),
    ),
    ("spells", "calm-emotions", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.HUMANOID,)),
        ("Each Humanoid in a 20-foot-radius Sphere",),
    ),
    ("spells", "charm-person", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.HUMANOID,)),
        ("One Humanoid you can see within range makes a Wisdom saving throw.",),
    ),
    ("spells", "compulsion", "dnd5eactivity000"): Row(
        Affects(any_number=True),
        (
            "Each creature of your choice that you can see within range must succeed on a Wisdom "
            "saving throw",
        ),
    ),
    ("spells", "divine-word", "jImdta87M9XcUBkn"): Row(
        Affects(any_number=True),
        ("Each creature of your choice in range makes a Charisma saving throw.",),
    ),
    ("spells", "dominate-beast", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.BEAST,)),
        ("One Beast you can see within range must succeed on a Wisdom saving throw",),
    ),
    ("spells", "dominate-person", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.HUMANOID,)),
        ("One Humanoid you can see within range must succeed on a Wisdom saving throw",),
    ),
    ("spells", "enthrall", "dnd5eactivity000"): Row(
        Affects(any_number=True),
        (
            "causing creatures of your choice that you can see within range to make a Wisdom "
            "saving throw.",
        ),
    ),
    ("spells", "gaseous-form", "dnd5eactivity000"): Row(
        Affects(only_willing=True),
        ("A willing creature you touch shape-shifts",),
    ),
    ("spells", "hold-person", "dnd5eactivity000"): Row(
        Affects(only_types=(CreatureType.HUMANOID,)),
        ("Choose a Humanoid that you can see within range.",),
    ),
    ("spells", "mass-heal", "eCa5jzMXR0Pgp3ZV"): Row(
        Affects(any_number=True),
        ("divided as you choose among any number of creatures that you can see within range.",),
    ),
    ("spells", "pass-without-trace", "dnd5eactivity000"): Row(
        Affects(any_number=True),
        ("While in the aura, you and each creature you choose have a +10 bonus",),
    ),
    # The save alone has it: the utility activity that changes the appearance has no count.
    ("spells", "seeming", "1efMIDdQ8pGH6Es8"): Row(
        Affects(any_number=True),
        (
            "You give an illusory appearance to each creature of your choice that you can see "
            "within range.",
        ),
    ),
    ("spells", "sequester", "mDRkoRyY7Fj5Wwvu"): Row(
        Affects(only_willing=True),
        (
            "you magically sequester an object or a willing creature.",
            "it has the Unconscious condition",
        ),
    ),
    ("spells", "spare-the-dying", "8i1RYhFvUQJXnnNj"): Row(
        Affects(at_zero_hp=True),
        ("Choose a creature within range that has 0 Hit Points and isn't dead.",),
    ),
    ("items", "chain", "nkqvEiPdXCyiJ9ub"): Row(
        Affects(has_any=("grappled", "incapacitated", "restrained")),
        (
            "you can wrap a Chain around an unwilling creature within 5 feet of yourself that "
            "has the Grappled, Incapacitated, or Restrained condition",
        ),
    ),
    # The table restricts every use of the dust, and the sentence names the pinch sprinkled on an
    # Elemental alone: the die roll and the pinch on water have the restriction so that a use that
    # names a creature is answered as the table answers it.
    ("items", "dust-of-dryness", "69ftMGLi7i4hv93j"): Row(
        Affects(only_types=(CreatureType.ELEMENTAL,)),
        _DUST_ON_AN_ELEMENTAL,
    ),
    ("items", "dust-of-dryness", "yn0MmiDeHO2dYgFE"): Row(
        Affects(only_types=(CreatureType.ELEMENTAL,)),
        _DUST_ON_AN_ELEMENTAL,
    ),
    ("items", "dust-of-dryness", "keqZVIzoCF0jud8i"): Row(
        Affects(only_types=(CreatureType.ELEMENTAL,)),
        _DUST_ON_AN_ELEMENTAL,
    ),
    ("items", "healers-kit", "bsWqOT06BB3Vb2hg"): Row(
        Affects(at_zero_hp=True),
        ("stabilize an Unconscious creature that has 0 Hit Points",),
    ),
    ("items", "holy-water", "ArV3jMOIvfj5c5y9"): Row(
        Affects(only_types=(CreatureType.FIEND, CreatureType.UNDEAD)),
        ("take 2d8 Radiant damage if it is a Fiend or an Undead.",),
    ),
    # Neither the field nor the engine has the 25 Hit Points: the engine has every Fiend and
    # Undead that the mace hits make the save.
    ("items", "mace-of-disruption", "sUoIpd68kJWIxRaU"): Row(
        Affects(only_types=(CreatureType.FIEND, CreatureType.UNDEAD)),
        (
            "When you hit a Fiend or an Undead with this magic weapon, that creature takes an "
            "extra 2d6 Radiant damage.",
            "If the target has 25 Hit Points or fewer after taking this damage, it must succeed "
            "on a DC 15 Wisdom saving throw or be destroyed.",
        ),
    ),
    # The attack that takes the other's place against a Construct.
    ("items", "mace-of-smiting", "byRGdY0cmFp06L4n"): Row(
        Affects(only_types=(CreatureType.CONSTRUCT,)),
        ("The bonus increases to +3 when you use the weapon to attack a Construct.",),
    ),
    # Neither the field nor the engine asks that the creature is Small or Medium.
    ("items", "manacles", "LPW3NsIFCn3pYMjY"): Row(
        Affects(has_any=("grappled", "incapacitated", "restrained")),
        (
            "you can use Manacles to bind an unwilling Small or Medium creature within 5 feet of "
            "yourself that has the Grappled, Incapacitated, or Restrained condition",
        ),
    ),
    # The Beast is the spell's: "Target a Beast that you can see within range."
    ("items", "potion-of-animal-friendship", "0Ecazu341cv88FXR"): Row(
        Affects(only_types=(CreatureType.BEAST,)),
        ("you can cast the level 3 version of the Animal Friendship spell",),
    ),
    ("items", "ring-of-elemental-command", "Un5AmzSdpsELbHQT"): Row(
        Affects(only_types=(CreatureType.ELEMENTAL,)),
        (
            "you can take a Magic action to try to compel an Elemental you see within 60 feet of "
            "yourself.",
        ),
    ),
}

#: ``activation.replaces_attack`` of the activity.
REPLACES_ATTACK: Final[dict[Key, Row[bool]]] = {
    ("features", "breath-weapon", "dxCRYmNSSGp6L2yh"): Row(
        True,
        ("you can replace one of your attacks with an exhalation of magical energy",),
    ),
    ("features", "breath-weapon", "iyK44COq6gbdbkc2"): Row(
        True,
        ("you can replace one of your attacks with an exhalation of magical energy",),
    ),
    ("items", "acid", "PnWlLChqr5JsfCJC"): Row(
        True,
        ("you can replace one of your attacks with throwing a vial of Acid.",),
    ),
    ("items", "alchemists-fire", "NVclbplLi9uFhKQE"): Row(
        True,
        ("you can replace one of your attacks with throwing a flask of Alchemist's Fire.",),
    ),
    ("items", "holy-water", "ArV3jMOIvfj5c5y9"): Row(
        True,
        ("you can replace one of your attacks with throwing a flask of Holy Water.",),
    ),
    ("items", "net", "3u15g2fvhp6MyN5O"): Row(
        True,
        ("you can replace one of your attacks with throwing a Net.",),
    ),
    ("items", "oil", "FoeoumkYcnAsGCRo"): Row(
        True,
        ("you can replace one of your attacks with throwing an Oil flask.",),
    ),
}

#: ``dies_at_hp`` of the damage activity.
DIES_AT: Final[dict[Key, Row[int]]] = {
    ("spells", "power-word-kill", "rf6TC1mN2miOf1Pc"): Row(
        100,
        ("If the target has 100 Hit Points or fewer, it dies.",),
    ),
}

#: ``hp_from`` and ``hp_to`` of the applied-effect reference, by the effect's id.
HP_GATES: Final[dict[Key, Row[HpGate]]] = {
    ("spells", "divine-word", "poB090Yp3gKXXcMH"): Row(
        HpGate(hp_to=20),
        ("0\u201320\n\nThe target dies.",),
    ),
    ("spells", "divine-word", "grWj3oo8iH8egvi1"): Row(
        HpGate(21, 30),
        ("21\u201330\n\nThe target has the Blinded, Deafened, and Stunned conditions for 1 hour.",),
    ),
    ("spells", "divine-word", "8O8KymREuOZFi45g"): Row(
        HpGate(31, 40),
        ("31\u201340\n\nThe target has the Blinded and Deafened conditions for 10 minutes.",),
    ),
    ("spells", "divine-word", "qZvAfjU2H6Fg6y6M"): Row(
        HpGate(41, 50),
        ("41\u201350\n\nThe target has the Deafened condition for 1 minute.",),
    ),
    # The floor is the engine's: a target at 0 Hit Points gets neither effect, where the text
    # says "150 Hit Points or fewer".
    ("spells", "power-word-stun", "o7XJceFSBTiIIPFo"): Row(
        HpGate(1, 150),
        ("If the target has 150 Hit Points or fewer, it has the Stunned condition.",),
    ),
    ("spells", "power-word-stun", "B5dLPDfw1fDtfRW1"): Row(
        HpGate(hp_from=151),
        ("Otherwise, its Speed is 0 until the start of your next turn.",),
    ),
}

#: ``ends`` of the effect. These effects of one round or turn have no row, though their entry's
#: text names the turn, because the engine reads none from the data for them.
#:
#: It goes by their ``duration`` alone:
#:
#: - Acid Arrow: "at the end of its next turn"
#: - Guiding Bolt: "before the end of your next turn"
#: - Devious Strikes, Dazed: "on its next turn"
#: - Frost's Chill: "until the start of your next turn"
#: - Nature's Veil: "until the end of your next turn"
#:
#: Or the feature's own code times what it does:
#:
#: - Reckless Attack: "until the start of your next turn"
#: - Brutal Strike, Hamstrung: "until the start of your next turn"
#: - Improved Brutal Strike, Staggered: "until the start of your next turn"
#: - Improved Brutal Strike, Sundered: "Before the start of your next turn"
#:
#: Superior Hunter's Defense ("until the end of the current turn") and Defensive Tactics,
#: Multiattack Defense ("this turn") name the turn at hand, which ``EffectEnd`` can't.
ENDS: Final[dict[Key, Row[EffectEnd]]] = {
    ("spells", "blink", "La5ofK0TnPSTL3iq"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("You return to the other plane at the start of your next turn",),
    ),
    ("spells", "chill-touch", "zwks0mAqBHGZC1Pk"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("it can't regain Hit Points until the end of your next turn.",),
    ),
    ("spells", "color-spray", "DKl58EVNaSX976co"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("have the blinded condition until the end of your next turn.",),
    ),
    ("spells", "flesh-to-stone", "sFyjp6wt9bjyIl9W"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("its Speed is 0 until the start of your next turn.",),
    ),
    ("spells", "haste", "S5XcFawnnNHO8bUr"): Row(
        EffectEnd(edge="end", whose="target"),
        ("has a Speed of 0 until the end of its next turn",),
    ),
    ("spells", "heat-metal", "VVQbCUE5W44bF4QU"): Row(
        EffectEnd(edge="start", whose="caster"),
        (
            "it has Disadvantage on attack rolls and ability checks until the start of your next "
            "turn.",
        ),
    ),
    ("spells", "holy-aura", "wqBjgsd2xRnmSm8Z"): Row(
        EffectEnd(edge="end", whose="target"),
        ("have the Blinded condition until the end of its next turn.",),
    ),
    ("spells", "irresistible-dance", "UhFtBDEZEDpVgz9G"): Row(
        EffectEnd(edge="end", whose="target"),
        ("the target dances comically until the end of its next turn",),
    ),
    ("spells", "power-word-stun", "B5dLPDfw1fDtfRW1"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("its Speed is 0 until the start of your next turn.",),
    ),
    # The violet ray's text is in a table that the entry embeds: the effect holds it.
    ("spells", "prismatic-spray", "jFAGct9YCYvLJodW"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("makes a Wisdom saving throw at the start of your next turn.",),
    ),
    # The violet layer's text, likewise.
    ("spells", "prismatic-wall", "EIaFpuWAfQKSkFyp"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("makes a Wisdom saving throw at the start of your next turn.",),
    ),
    ("spells", "ray-of-enfeeblement", "yril8uhQgO1dR507"): Row(
        EffectEnd(edge="start", whose="caster"),
        (
            "the target has Disadvantage on the next attack roll it makes until the start of "
            "your next turn.",
        ),
    ),
    ("spells", "ray-of-frost", "7dnnwBMWLykrVJub"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("its Speed is reduced by 10 feet until the start of your next turn.",),
    ),
    ("spells", "ray-of-sickness", "rayPoisoned00000"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("has the poisoned condition until the end of your next turn.",),
    ),
    ("spells", "shield", "Bv3EoHGfYCprLdG1"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("Until the start of your next turn, you have a +5 bonus to AC",),
    ),
    ("spells", "shocking-grasp", "DQCAm67ck1GEKHtE"): Row(
        EffectEnd(edge="start", whose="target"),
        ("it can't make Opportunity Attacks until the start of its next turn.",),
    ),
    ("spells", "starry-wisp", "T9kBIL7LS3j0Upwz"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("until the end of your next turn, it emits Dim Light",),
    ),
    # The save rolled at the cast stands for the one at the start of the creature's next turn,
    # so the "current turn" of the text is that next one.
    ("spells", "stinking-cloud", "gFid0DG5HydORpr3"): Row(
        EffectEnd(edge="end", whose="target"),
        ("have the poisoned condition until the end of the current turn.",),
    ),
    ("spells", "sunbeam", "RZmnRyi6pyjIRN1i"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("has the Blinded condition until the start of your next turn.",),
    ),
    ("spells", "vicious-mockery", "suEeAQQXl0X2JqzF"): Row(
        EffectEnd(edge="end", whose="target"),
        ("before the end of its next turn.",),
    ),
    ("spells", "vitriolic-sphere", "WHhf4PFHQBDkCAyb"): Row(
        EffectEnd(edge="end", whose="target"),
        ("another 5d4 damage at the end of its next turn.",),
    ),
    ("items", "caltrops", "HsbtDDdiWhk4d7WB"): Row(
        EffectEnd(edge="start", whose="target"),
        ("have its Speed reduced to 0 until the start of its next turn.",),
    ),
    ("items", "cloak-of-displacement", "LeHRRFBeh8gH0Us8"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("the property ceases to function until the start of your next turn.",),
    ),
    ("items", "defender", "4l1ngEyNnOxpfTGs"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("The adjusted bonuses remain in effect until the start of your next turn",),
    ),
    ("items", "defender", "jiyXZKFtvIRlZfh2"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("The adjusted bonuses remain in effect until the start of your next turn",),
    ),
    ("items", "defender", "v3JBpJJorZfV3fXj"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("The adjusted bonuses remain in effect until the start of your next turn",),
    ),
    ("items", "hammer-of-thunderbolts", "4awBYMh85YMXFJDS"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("have the Stunned condition until the end of your next turn.",),
    ),
    ("items", "mace-of-disruption", "Z49QSPjltZ1NT28K"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("the creature has the Frightened condition until the end of your next turn.",),
    ),
    ("items", "ring-of-elemental-command", "cN85nWiTzfGzWR7D"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("the Elemental has the Charmed condition until the start your next turn",),
    ),
    ("items", "staff-of-thunder-and-lightning", "UTstWNbk0NXrKgS6"): Row(
        EffectEnd(edge="end", whose="caster"),
        ("have the Stunned condition until the end of your next turn.",),
    ),
    ("features", "devious-strikes", "Fb1n6Yk2MlOAckf0"): Row(
        EffectEnd(edge="end", whose="target"),
        ("it has the Blinded condition until the end of its next turn.",),
    ),
    ("features", "open-hand-technique", "uQ474o5Wsv3sEAJK"): Row(
        EffectEnd(edge="start", whose="target"),
        ("The target can't make Opportunity Attacks until the start of its next turn.",),
    ),
    ("features", "stunning-strike", "vofnieSTB0l8rpRg"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("the target has the Stunned condition until the start of your next turn.",),
    ),
    ("features", "stunning-strike", "cj9HhBNKtF6iOsH4"): Row(
        EffectEnd(edge="start", whose="caster"),
        ("the target's Speed is halved until the start of your next turn",),
    ),
}

#: ``ends_on_damage`` of the effect.
ENDS_ON_DAMAGE: Final[dict[Key, Row[bool]]] = {
    # The field has the damage alone, and not what ends it on the cleric's side.
    ("features", "channel-divinity-cleric", "iUeSbfduM7K8XrCF"): Row(
        True,
        (
            "This effect ends early on the creature if it takes any damage, if you have the "
            "Incapacitated condition, or if you die.",
        ),
    ),
}

#: ``critical_hit_on`` of a feature, by its slug.
CRITICAL_HIT_ON: Final[dict[str, Row[int]]] = {
    "improved-critical": Row(
        19,
        (
            "Your attack rolls with weapons and Unarmed Strikes can score a Critical Hit on a "
            "roll of 19 or 20 on the d20.",
        ),
    ),
    "superior-critical": Row(
        18,
        (
            "Your attack rolls with weapons and Unarmed Strikes can now score a Critical Hit on "
            "a roll of 18\u201320 on the d20.",
        ),
    ),
}


_ALTER_SELF: Final = ("Choose one of the following options.",)

_BLADE_BARRIER: Final = (
    "You make a straight wall up to 100 feet long, 20 feet high, and 5 feet thick, or a ringed "
    "wall up to 60 feet in diameter, 20 feet high, and 5 feet thick.",
)

_CURSE: Final = (
    "Until the curse ends, the target suffers one of the following effects of your choice:",
)

_LIGHTS: Final = (
    "For each creature you can see in the Cylinder, choose which of these lights shines on it:",
)

_WATER: Final = (
    "you control any water inside an area you choose that is a Cube up to 100 feet on a side, "
    "using one of the following effects.",
)

_SMITE: Final = (
    "The target takes an extra 2d8 Radiant damage from the attack.",
    "The damage increases by 1d8 if the target is a Fiend or an Undead.",
)

_GLOBE: Final = ("You can refrain from firing the globe after completing the spell's casting.",)

_PRISM: Final = (
    "Alternatively, you shape the wall into a globe up to 30 feet in diameter centered on a point "
    "within range.",
)

_FIRE: Final = (
    "You can make the wall up to 60 feet long, 20 feet high, and 1 foot thick, or a ringed wall up "
    "to 20 feet in diameter, 20 feet high, and 1 foot thick.",
)

_ICE: Final = (
    "You can form it into a hemispherical dome or a globe with a radius of up to 10 feet, or you "
    "can shape a flat surface made up of ten 10-foot-square panels.",
)

_THORNS: Final = (
    "You choose to make the wall up to 60 feet long, 10 feet high, and 5 feet thick or a circle "
    "that has a 20-foot diameter and is up to 20 feet high and 5 feet thick.",
)

_WIND: Final = (
    "You can shape the wall in any way you choose so long as it makes one continuous path along "
    "the ground.",
)

_BEAD: Final = (
    "When the spell ends, the bead explodes",
    "If a creature touches the glowing bead before the spell ends, that creature makes a Dexterity "
    "saving throw.",
)

#: ``role`` of the activity.
#:
#: Aura of Life has no row, a named difference: "If an ally with 0 Hit Points starts its turn in
#: the aura, that ally regains 1 Hit Point", but the engine gives that Hit Point with the cast.
ROLES: Final[dict[Key, Row[ActivityRole]]] = {
    ("spells", "hex", "dnd5eactivity000"): Row(
        "on_hit",
        (
            "you deal an extra 1d6 Necrotic damage to the target whenever you hit it with an "
            "attack roll.",
        ),
    ),
    ("spells", "hunters-mark", "dnd5eactivity000"): Row(
        "on_hit",
        ("to the target whenever you hit it with an attack roll.",),
    ),
    # Both saves are marked so that the cast goes on being refused for the damage that
    # counts turns, which nothing tracks: the text has no save when the spell is cast.
    ("spells", "delayed-blast-fireball", "iWd7zKpQIgWofJAp"): Row(
        "cast",
        _BEAD,
    ),
    ("spells", "delayed-blast-fireball", "M15GlfjeWy7Cdiqn"): Row(
        "cast",
        _BEAD,
    ),
    # Named difference: the engine resolves the first exhale with the cast.
    ("spells", "dragons-breath", "61nfYLT1M7MOTibf"): Row(
        "cast",
        ("Until the spell ends, the target can take a Magic action to exhale a 15-foot Cone.",),
    ),
    # Named difference: the engine makes the first attack with the cast.
    ("spells", "flame-blade", "dnd5eactivity000"): Row(
        "cast",
        ("As a Magic action, you can make a melee spell attack with the fiery blade.",),
    ),
    ("spells", "heat-metal", "dnd5eactivity000"): Row(
        "cast",
        (
            "If a creature is holding or wearing the object and takes the damage from it, the "
            "creature must succeed on a Constitution saving throw or drop the object if it can.",
        ),
    ),
    # Named difference: the engine rolls the first save with the cast.
    ("spells", "stinking-cloud", "dnd5eactivity000"): Row(
        "cast",
        (
            "Each creature that starts its turn in the Sphere must succeed on a Constitution "
            "saving throw or have the poisoned condition until the end of the current turn.",
        ),
    ),
    ("spells", "alter-self", "dnd5eactivity000"): Row(
        "default_alternative",
        _ALTER_SELF,
    ),
    ("spells", "alter-self", "wQGpfux8qzcvwsDo"): Row(
        "alternative",
        _ALTER_SELF,
    ),
    ("spells", "alter-self", "dQnMvyjoGqhgl9wP"): Row(
        "alternative",
        _ALTER_SELF,
    ),
    ("spells", "bestow-curse", "PYFPZ4aLWjKJ1tLZ"): Row(
        "default_alternative",
        _CURSE,
    ),
    ("spells", "bestow-curse", "azVyTkiGPeIqMzxu"): Row(
        "alternative",
        _CURSE,
    ),
    ("spells", "bestow-curse", "nWXSXy8ybiVolvEP"): Row(
        "alternative",
        _CURSE,
    ),
    ("spells", "bestow-curse", "fkQUKM8bxHgAUcg5"): Row(
        "alternative",
        _CURSE,
    ),
    ("spells", "blade-barrier", "Y0nT1EvDbg7IDovC"): Row(
        "default_alternative",
        _BLADE_BARRIER,
    ),
    ("spells", "blade-barrier", "SRwETzebAYXEJKux"): Row(
        "alternative",
        _BLADE_BARRIER,
    ),
    # Named difference, both lights: one cast of the engine has one light for everybody.
    ("spells", "conjure-celestial", "naMU3mLP7jLZu1IG"): Row(
        "default_alternative",
        _LIGHTS,
    ),
    ("spells", "conjure-celestial", "ke8eykrnAdAq5nfZ"): Row(
        "alternative",
        _LIGHTS,
    ),
    ("spells", "control-water", "dnd5eactivity000"): Row(
        "default_alternative",
        _WATER,
    ),
    ("spells", "control-water", "uvlPi5Em9KSfKICT"): Row(
        "alternative",
        _WATER,
    ),
    # Not the caster's choice: the target's creature type picks between the two amounts.
    ("spells", "divine-smite", "dnd5eactivity200"): Row(
        "default_alternative",
        _SMITE,
    ),
    ("spells", "divine-smite", "dnd5eactivity000"): Row(
        "alternative",
        _SMITE,
    ),
    ("spells", "freezing-sphere", "adCBWrctRmLQmb8M"): Row(
        "default_alternative",
        _GLOBE,
    ),
    ("spells", "freezing-sphere", "v9chdKbduV5WVr97"): Row(
        "alternative",
        _GLOBE,
    ),
    ("spells", "prismatic-wall", "5f0JerdDSOQQXiTe"): Row(
        "default_alternative",
        _PRISM,
    ),
    ("spells", "prismatic-wall", "fOYr1bgsB1VXROcm"): Row(
        "alternative",
        _PRISM,
    ),
    ("spells", "wall-of-fire", "dnd5eactivity000"): Row(
        "default_alternative",
        _FIRE,
    ),
    ("spells", "wall-of-fire", "aLgpPe1PPRQ0zIrL"): Row(
        "alternative",
        _FIRE,
    ),
    ("spells", "wall-of-ice", "c4ttlpiIpyf3dFdf"): Row(
        "default_alternative",
        _ICE,
    ),
    ("spells", "wall-of-ice", "zjpb29Tww0iuv1P3"): Row(
        "alternative",
        _ICE,
    ),
    ("spells", "wall-of-thorns", "Az2cq7SukeQquptz"): Row(
        "default_alternative",
        _THORNS,
    ),
    ("spells", "wall-of-thorns", "cgge2ISpX3u70Dof"): Row(
        "alternative",
        _THORNS,
    ),
    ("spells", "wind-wall", "dnd5eactivity000"): Row(
        "default_alternative",
        _WIND,
    ),
    ("spells", "wind-wall", "H2KvnEEAgoE3YeK5"): Row(
        "alternative",
        _WIND,
    ),
    # Named difference: a storm outdoors is there when the spell is cast, and the engine, which
    # knows of none, never adds the die.
    ("spells", "call-lightning", "dnd5eactivity200"): Row(
        "later",
        (
            "If you're outdoors in a storm when you cast this spell, the spell gives you control "
            "over that storm instead of creating a new one.",
            "Under such conditions, the spell's damage increases by 1d10.",
        ),
    ),
    ("spells", "detect-thoughts", "dnd5eactivity000"): Row(
        "later",
        (
            "As a Magic action on your next turn, you can try to probe deeper into the target's "
            "mind.",
        ),
    ),
    ("spells", "dimension-door", "dnd5eactivity000"): Row(
        "later",
        (
            "If you, the other creature, or both would arrive in a space occupied by a creature or "
            "completely filled by one or more objects",
        ),
    ),
    ("spells", "freezing-sphere", "PtdkXoDjkJMXpJ93"): Row(
        "later",
        ("If the globe strikes a body of water, it freezes the water",),
    ),
    ("spells", "haste", "rBQrZnq7cHkSUAK9"): Row(
        "later",
        ("When the spell ends, the target is Incapacitated",),
    ),
    ("spells", "heat-metal", "YPEmwJHX7g68307N"): Row(
        "later",
        (
            "Until the spell ends, you can take a Bonus Action on each of your later turns to deal "
            "this damage again",
        ),
    ),
    ("spells", "meld-into-stone", "dnd5eactivity000"): Row(
        "later",
        (
            "its partial destruction or a change in its shape (to the extent that you no longer "
            "fit within it) expels you and deals 6d6 damage to you.",
            "The stone's complete destruction (or transmutation into a different substance) expels "
            "you and deals 50 damage to you.",
        ),
    ),
    ("spells", "meld-into-stone", "dnd5eactivity200"): Row(
        "later",
        (
            "its partial destruction or a change in its shape (to the extent that you no longer "
            "fit within it) expels you and deals 6d6 damage to you.",
            "The stone's complete destruction (or transmutation into a different substance) expels "
            "you and deals 50 damage to you.",
        ),
    ),
    ("spells", "shillelagh", "ONVab5lmTqJwwMBC"): Row(
        "later",
        (
            "you can use your spellcasting ability instead of Strength for the attack and damage "
            "rolls of melee attacks using that weapon",
        ),
    ),
}

#: ``effects_choice`` of the activity, one with two effects or more.
EFFECTS_CHOICE: Final[dict[Key, Row[Literal["one"]]]] = {
    ("spells", "bestow-curse", "PYFPZ4aLWjKJ1tLZ"): Row(
        "one",
        ("Choose one ability.",),
    ),
    ("spells", "blindness-deafness", "dnd5eactivity000"): Row(
        "one",
        ("it has the Blinded or Deafened condition (your choice) for the duration.",),
    ),
    # Named difference: one cast of the engine has one of the two for every creature.
    ("spells", "calm-emotions", "dnd5eactivity000"): Row(
        "one",
        ("or be affected by one of the following effects (choose for each creature):",),
    ),
    ("spells", "contagion", "dnd5eactivity000"): Row(
        "one",
        ("Also, choose one ability when you cast the spell.",),
    ),
    # Named difference: one cast of the engine has one ability for every target.
    ("spells", "enhance-ability", "dnd5eactivity000"): Row(
        "one",
        (
            "You touch a creature and choose Strength, Dexterity, Intelligence, Wisdom, or "
            "Charisma.",
            "You can choose a different ability for each target.",
        ),
    ),
    ("spells", "enlarge-reduce", "dnd5eactivity000"): Row(
        "one",
        ("the spell enlarges or reduces a creature or an object you can see within range",),
    ),
    ("spells", "eyebite", "r5eaxtkEdeKOXeHb"): Row(
        "one",
        ("or be affected by one of the following effects of your choice for the duration.",),
    ),
    ("spells", "eyebite", "3PZbzzH8sBJl3heA"): Row(
        "one",
        ("or be affected by one of the following effects of your choice for the duration.",),
    ),
    ("spells", "fire-shield", "dnd5eactivity000"): Row(
        "one",
        ("The flames provide you with a warm shield or a chill shield, as you choose.",),
    ),
    ("spells", "guidance", "R6Fs3rsgXlgHPOFn"): Row(
        "one",
        ("You touch a willing creature and choose a skill.",),
    ),
    ("spells", "hex", "Btl8HmGdooXEh2gP"): Row(
        "one",
        ("Also, choose one ability when you cast the spell.",),
    ),
    # Named difference: the text has the ability chosen once, when the spell is cast, and the
    # engine lets each new creature get another.
    ("spells", "hex", "E3f3Y8ULb3t5mBQu"): Row(
        "one",
        ("Also, choose one ability when you cast the spell.",),
    ),
    ("spells", "protection-from-energy", "rIHvDrlENxFLbUQw"): Row(
        "one",
        ("Resistance to one damage type of your choice: Acid, Cold, Fire, Lightning, or Thunder.",),
    ),
    ("spells", "resistance", "MYf3X2bK9YdEJPBA"): Row(
        "one",
        ("You touch a willing creature and choose a damage type",),
    ),
}


def _affects(block: TargetAffectsBlock, record: Affects) -> TargetAffectsBlock:
    update: dict[str, Any] = record._asdict()
    if update.pop("any_number"):
        update["count"] = "any"
    return block.model_copy(update=update)


def _activity(activity: Activity, key: Key) -> Activity:
    update: dict[str, Any] = {}
    if role := ROLES.get(key):
        update["role"] = role.record
    if choice := EFFECTS_CHOICE.get(key):
        update["effects_choice"] = choice.record
    if targets := TARGETS.get(key):
        affects = _affects(activity.target.affects, targets.record)
        update["target"] = activity.target.model_copy(update={"affects": affects})
    if key in REPLACES_ATTACK:
        update["activation"] = activity.activation.model_copy(update={"replaces_attack": True})
    if dies := DIES_AT.get(key):
        if not isinstance(activity, DamageActivity):
            raise ValueError(f"{key}: only damage kills outright")
        update["dies_at_hp"] = dies.record
    refs = getattr(activity, "effects", [])
    gated = [
        ref.model_copy(update=gate.record._asdict())
        if (gate := HP_GATES.get((key[0], key[1], ref.id)))
        else ref
        for ref in refs
    ]
    if gated != refs:
        update["effects"] = gated
    return activity.model_copy(update=update) if update else activity


def _effect(effect: PassiveEffect, key: Key) -> PassiveEffect:
    update: dict[str, Any] = {}
    if end := ENDS.get(key):
        update["ends"] = end.record
    if key in ENDS_ON_DAMAGE:
        update["ends_on_damage"] = True
    return effect.model_copy(update=update) if update else effect


def with_use_records[E: Item | Spell | Feature](entry: E, category: str, slug: str) -> E:
    """``entry`` with what the rows of its ``category`` and ``slug`` say. Several upstream
    documents can share a slug, of which one has the id a row names, so a row that finds
    nothing here is left to ``tests/test_use_records.py``."""
    update: dict[str, Any] = {
        "activities": [_activity(a, (category, slug, a.id)) for a in entry.activities],
        "passive_effects": [_effect(e, (category, slug, e.id)) for e in entry.passive_effects],
    }
    if isinstance(entry, Feature) and (critical := CRITICAL_HIT_ON.get(slug)):
        update["critical_hit_on"] = critical.record
    return entry.model_copy(update=update)
