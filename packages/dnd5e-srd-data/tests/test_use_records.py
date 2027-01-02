"""The records of ``translators/use_records.py``: every activity and effect that has one, and
that its entry's text says so."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, Final

import pytest

from dnd5e_srd_data import BundledAssetLoader
from tools.translators import use_records
from tools.translators.records import Row
from tools.translators.spell_ending import plain_text
from tools.translators.use_records import Key

SRD = BundledAssetLoader()
_GETTERS = {
    "spells": SRD.get_spell,
    "items": SRD.get_item,
    "features": SRD.get_feature,
    "feats": SRD.get_feat,
    "monsters": SRD.get_monster,
}
_MONSTER_LISTS = (
    "actions",
    "legendary_actions",
    "lair_actions",
    "special_abilities",
)
#: The violet ray and layer are rows of tables that the two entries embed by reference, so
#: their words are in the effect's own description alone.
_SAID_BY_THE_EFFECT = {("spells", "prismatic-spray"), ("spells", "prismatic-wall")}

#: Every activity, effect and feature that has each field, with its value. Written out, and not
#: taken from the rows that made the data, so that a wrong row fails here.
EXPECTED: Final[dict[str, dict[Key, object]]] = {
    "role": {
        ("spells", "hex", "dnd5eactivity000"): "on_hit",
        ("spells", "hunters-mark", "dnd5eactivity000"): "on_hit",
        ("spells", "delayed-blast-fireball", "iWd7zKpQIgWofJAp"): "cast",
        ("spells", "delayed-blast-fireball", "M15GlfjeWy7Cdiqn"): "cast",
        ("spells", "dragons-breath", "61nfYLT1M7MOTibf"): "cast",
        ("spells", "flame-blade", "dnd5eactivity000"): "cast",
        ("spells", "heat-metal", "dnd5eactivity000"): "cast",
        ("spells", "stinking-cloud", "dnd5eactivity000"): "cast",
        ("spells", "alter-self", "dnd5eactivity000"): "default_alternative",
        ("spells", "bestow-curse", "PYFPZ4aLWjKJ1tLZ"): "default_alternative",
        ("spells", "blade-barrier", "Y0nT1EvDbg7IDovC"): "default_alternative",
        ("spells", "conjure-celestial", "naMU3mLP7jLZu1IG"): "default_alternative",
        ("spells", "control-water", "dnd5eactivity000"): "default_alternative",
        ("spells", "divine-smite", "dnd5eactivity200"): "default_alternative",
        ("spells", "freezing-sphere", "adCBWrctRmLQmb8M"): "default_alternative",
        ("spells", "prismatic-wall", "5f0JerdDSOQQXiTe"): "default_alternative",
        ("spells", "wall-of-fire", "dnd5eactivity000"): "default_alternative",
        ("spells", "wall-of-ice", "c4ttlpiIpyf3dFdf"): "default_alternative",
        ("spells", "wall-of-thorns", "Az2cq7SukeQquptz"): "default_alternative",
        ("spells", "wind-wall", "dnd5eactivity000"): "default_alternative",
        ("spells", "alter-self", "wQGpfux8qzcvwsDo"): "alternative",
        ("spells", "alter-self", "dQnMvyjoGqhgl9wP"): "alternative",
        ("spells", "bestow-curse", "azVyTkiGPeIqMzxu"): "alternative",
        ("spells", "bestow-curse", "nWXSXy8ybiVolvEP"): "alternative",
        ("spells", "bestow-curse", "fkQUKM8bxHgAUcg5"): "alternative",
        ("spells", "blade-barrier", "SRwETzebAYXEJKux"): "alternative",
        ("spells", "conjure-celestial", "ke8eykrnAdAq5nfZ"): "alternative",
        ("spells", "control-water", "uvlPi5Em9KSfKICT"): "alternative",
        ("spells", "divine-smite", "dnd5eactivity000"): "alternative",
        ("spells", "freezing-sphere", "v9chdKbduV5WVr97"): "alternative",
        ("spells", "prismatic-wall", "fOYr1bgsB1VXROcm"): "alternative",
        ("spells", "wall-of-fire", "aLgpPe1PPRQ0zIrL"): "alternative",
        ("spells", "wall-of-ice", "zjpb29Tww0iuv1P3"): "alternative",
        ("spells", "wall-of-thorns", "cgge2ISpX3u70Dof"): "alternative",
        ("spells", "wind-wall", "H2KvnEEAgoE3YeK5"): "alternative",
        ("spells", "call-lightning", "dnd5eactivity200"): "later",
        ("spells", "detect-thoughts", "dnd5eactivity000"): "later",
        ("spells", "dimension-door", "dnd5eactivity000"): "later",
        ("spells", "freezing-sphere", "PtdkXoDjkJMXpJ93"): "later",
        ("spells", "haste", "rBQrZnq7cHkSUAK9"): "later",
        ("spells", "heat-metal", "YPEmwJHX7g68307N"): "later",
        ("spells", "meld-into-stone", "dnd5eactivity000"): "later",
        ("spells", "meld-into-stone", "dnd5eactivity200"): "later",
        ("spells", "shillelagh", "ONVab5lmTqJwwMBC"): "later",
    },
    "effects_choice": {
        ("spells", "bestow-curse", "PYFPZ4aLWjKJ1tLZ"): "one",
        ("spells", "blindness-deafness", "dnd5eactivity000"): "one",
        ("spells", "calm-emotions", "dnd5eactivity000"): "one",
        ("spells", "contagion", "dnd5eactivity000"): "one",
        ("spells", "enhance-ability", "dnd5eactivity000"): "one",
        ("spells", "enlarge-reduce", "dnd5eactivity000"): "one",
        ("spells", "eyebite", "r5eaxtkEdeKOXeHb"): "one",
        ("spells", "eyebite", "3PZbzzH8sBJl3heA"): "one",
        ("spells", "fire-shield", "dnd5eactivity000"): "one",
        ("spells", "guidance", "R6Fs3rsgXlgHPOFn"): "one",
        ("spells", "hex", "Btl8HmGdooXEh2gP"): "one",
        ("spells", "hex", "E3f3Y8ULb3t5mBQu"): "one",
        ("spells", "protection-from-energy", "rIHvDrlENxFLbUQw"): "one",
        ("spells", "resistance", "MYf3X2bK9YdEJPBA"): "one",
    },
    "only_types": {
        ("spells", "animal-friendship", "dnd5eactivity000"): ("beast",),
        ("spells", "animal-messenger", "dnd5eactivity000"): ("beast",),
        ("spells", "calm-emotions", "dnd5eactivity000"): ("humanoid",),
        ("spells", "charm-person", "dnd5eactivity000"): ("humanoid",),
        ("spells", "dominate-beast", "dnd5eactivity000"): ("beast",),
        ("spells", "dominate-person", "dnd5eactivity000"): ("humanoid",),
        ("spells", "hold-person", "dnd5eactivity000"): ("humanoid",),
        ("items", "dust-of-dryness", "69ftMGLi7i4hv93j"): ("elemental",),
        ("items", "dust-of-dryness", "yn0MmiDeHO2dYgFE"): ("elemental",),
        ("items", "dust-of-dryness", "keqZVIzoCF0jud8i"): ("elemental",),
        ("items", "holy-water", "ArV3jMOIvfj5c5y9"): ("fiend", "undead"),
        ("items", "mace-of-disruption", "sUoIpd68kJWIxRaU"): ("fiend", "undead"),
        ("items", "mace-of-smiting", "byRGdY0cmFp06L4n"): ("construct",),
        ("items", "potion-of-animal-friendship", "0Ecazu341cv88FXR"): ("beast",),
        ("items", "ring-of-elemental-command", "Un5AmzSdpsELbHQT"): ("elemental",),
    },
    "only_willing": {
        ("spells", "animal-shapes", "LvwieXlKiCmNPEZW"): True,
        ("spells", "gaseous-form", "dnd5eactivity000"): True,
        ("spells", "sequester", "mDRkoRyY7Fj5Wwvu"): True,
    },
    "has_any": {
        ("items", "chain", "nkqvEiPdXCyiJ9ub"): ("grappled", "incapacitated", "restrained"),
        ("items", "manacles", "LPW3NsIFCn3pYMjY"): ("grappled", "incapacitated", "restrained"),
    },
    "at_zero_hp": {
        ("spells", "spare-the-dying", "8i1RYhFvUQJXnnNj"): True,
        ("items", "healers-kit", "bsWqOT06BB3Vb2hg"): True,
    },
    "any_number": {
        ("spells", "animal-shapes", "LvwieXlKiCmNPEZW"): True,
        ("spells", "beacon-of-hope", "dnd5eactivity000"): True,
        ("spells", "compulsion", "dnd5eactivity000"): True,
        ("spells", "divine-word", "jImdta87M9XcUBkn"): True,
        ("spells", "enthrall", "dnd5eactivity000"): True,
        ("spells", "mass-heal", "eCa5jzMXR0Pgp3ZV"): True,
        ("spells", "pass-without-trace", "dnd5eactivity000"): True,
        ("spells", "seeming", "1efMIDdQ8pGH6Es8"): True,
    },
    "replaces_attack": {
        ("items", "acid", "PnWlLChqr5JsfCJC"): True,
        ("items", "alchemists-fire", "NVclbplLi9uFhKQE"): True,
        ("items", "holy-water", "ArV3jMOIvfj5c5y9"): True,
        ("items", "net", "3u15g2fvhp6MyN5O"): True,
        ("items", "oil", "FoeoumkYcnAsGCRo"): True,
        ("features", "breath-weapon", "dxCRYmNSSGp6L2yh"): True,
        ("features", "breath-weapon", "iyK44COq6gbdbkc2"): True,
    },
    "dies_at_hp": {
        ("spells", "power-word-kill", "rf6TC1mN2miOf1Pc"): 100,
    },
    "hp": {
        ("spells", "divine-word", "poB090Yp3gKXXcMH"): (None, 20),
        ("spells", "divine-word", "grWj3oo8iH8egvi1"): (21, 30),
        ("spells", "divine-word", "8O8KymREuOZFi45g"): (31, 40),
        ("spells", "divine-word", "qZvAfjU2H6Fg6y6M"): (41, 50),
        ("spells", "power-word-stun", "o7XJceFSBTiIIPFo"): (1, 150),
        ("spells", "power-word-stun", "B5dLPDfw1fDtfRW1"): (151, None),
    },
    "ends": {
        ("spells", "blink", "La5ofK0TnPSTL3iq"): ("start", "caster"),
        ("spells", "chill-touch", "zwks0mAqBHGZC1Pk"): ("end", "caster"),
        ("spells", "color-spray", "DKl58EVNaSX976co"): ("end", "caster"),
        ("spells", "flesh-to-stone", "sFyjp6wt9bjyIl9W"): ("start", "caster"),
        ("spells", "haste", "S5XcFawnnNHO8bUr"): ("end", "target"),
        ("spells", "heat-metal", "VVQbCUE5W44bF4QU"): ("start", "caster"),
        ("spells", "holy-aura", "wqBjgsd2xRnmSm8Z"): ("end", "target"),
        ("spells", "irresistible-dance", "UhFtBDEZEDpVgz9G"): ("end", "target"),
        ("spells", "power-word-stun", "B5dLPDfw1fDtfRW1"): ("start", "caster"),
        ("spells", "prismatic-spray", "jFAGct9YCYvLJodW"): ("start", "caster"),
        ("spells", "prismatic-wall", "EIaFpuWAfQKSkFyp"): ("start", "caster"),
        ("spells", "ray-of-enfeeblement", "yril8uhQgO1dR507"): ("start", "caster"),
        ("spells", "ray-of-frost", "7dnnwBMWLykrVJub"): ("start", "caster"),
        ("spells", "ray-of-sickness", "rayPoisoned00000"): ("end", "caster"),
        ("spells", "shield", "Bv3EoHGfYCprLdG1"): ("start", "caster"),
        ("spells", "shocking-grasp", "DQCAm67ck1GEKHtE"): ("start", "target"),
        ("spells", "starry-wisp", "T9kBIL7LS3j0Upwz"): ("end", "caster"),
        ("spells", "stinking-cloud", "gFid0DG5HydORpr3"): ("end", "target"),
        ("spells", "sunbeam", "RZmnRyi6pyjIRN1i"): ("start", "caster"),
        ("spells", "vicious-mockery", "suEeAQQXl0X2JqzF"): ("end", "target"),
        ("spells", "vitriolic-sphere", "WHhf4PFHQBDkCAyb"): ("end", "target"),
        ("items", "caltrops", "HsbtDDdiWhk4d7WB"): ("start", "target"),
        ("items", "cloak-of-displacement", "LeHRRFBeh8gH0Us8"): ("start", "caster"),
        ("items", "defender", "4l1ngEyNnOxpfTGs"): ("start", "caster"),
        ("items", "defender", "jiyXZKFtvIRlZfh2"): ("start", "caster"),
        ("items", "defender", "v3JBpJJorZfV3fXj"): ("start", "caster"),
        ("items", "hammer-of-thunderbolts", "4awBYMh85YMXFJDS"): ("end", "caster"),
        ("items", "mace-of-disruption", "Z49QSPjltZ1NT28K"): ("end", "caster"),
        ("items", "ring-of-elemental-command", "cN85nWiTzfGzWR7D"): ("start", "caster"),
        ("items", "staff-of-thunder-and-lightning", "UTstWNbk0NXrKgS6"): ("end", "caster"),
        ("features", "devious-strikes", "Fb1n6Yk2MlOAckf0"): ("end", "target"),
        ("features", "open-hand-technique", "uQ474o5Wsv3sEAJK"): ("start", "target"),
        ("features", "stunning-strike", "vofnieSTB0l8rpRg"): ("start", "caster"),
        ("features", "stunning-strike", "cj9HhBNKtF6iOsH4"): ("start", "caster"),
    },
    "ends_on_damage": {
        ("features", "channel-divinity-cleric", "iUeSbfduM7K8XrCF"): True,
    },
    "critical_hit_on": {
        ("features", "improved-critical", ""): 19,
        ("features", "superior-critical", ""): 18,
    },
}


def _activities(entry: Any) -> Iterator[Any]:
    yield from getattr(entry, "activities", ())
    for name in _MONSTER_LISTS:
        for action in getattr(entry, name, ()) if hasattr(entry, "actions") else ():
            yield from action.activities


def _entries() -> Iterator[tuple[str, str, Any]]:
    for category, get in _GETTERS.items():
        for slug in SRD.list_slugs(category):
            yield category, slug, get(slug)


def _records() -> Iterator[tuple[str, Key, object]]:
    """Each field the data has, with its activity's or effect's key and its value."""
    for category, slug, entry in _entries():
        for activity in _activities(entry):
            key = (category, slug, activity.id)
            affects = activity.target.affects
            yield "role", key, activity.role
            yield "effects_choice", key, getattr(activity, "effects_choice", None)
            yield "only_types", key, affects.only_types
            yield "only_willing", key, affects.only_willing
            yield "has_any", key, affects.has_any
            yield "at_zero_hp", key, affects.at_zero_hp
            yield "any_number", key, affects.count == "any"
            yield "replaces_attack", key, activity.activation.replaces_attack
            yield "dies_at_hp", key, getattr(activity, "dies_at_hp", None)
            for ref in getattr(activity, "effects", ()):
                gate = (ref.hp_from, ref.hp_to)
                yield "hp", (category, slug, ref.id), any(gate) and gate
        for effect in getattr(entry, "passive_effects", ()):
            key = (category, slug, effect.id)
            yield "ends", key, effect.ends and (effect.ends.edge, effect.ends.whose)
            yield "ends_on_damage", key, effect.ends_on_damage
        yield "critical_hit_on", (category, slug, ""), getattr(entry, "critical_hit_on", None)


def _rows() -> Iterator[tuple[str, Key, object]]:
    """The same of the translator's rows."""
    for key, role in use_records.ROLES.items():
        yield "role", key, role.record
    for key, choice in use_records.EFFECTS_CHOICE.items():
        yield "effects_choice", key, choice.record
    for key, targets in use_records.TARGETS.items():
        yield from ((name, key, value) for name, value in targets.record._asdict().items())
    for key, replaces in use_records.REPLACES_ATTACK.items():
        yield "replaces_attack", key, replaces.record
    for key, dies in use_records.DIES_AT.items():
        yield "dies_at_hp", key, dies.record
    for key, gate in use_records.HP_GATES.items():
        yield "hp", key, tuple(gate.record)
    for key, end in use_records.ENDS.items():
        yield "ends", key, (end.record.edge, end.record.whose)
    for key, on_damage in use_records.ENDS_ON_DAMAGE.items():
        yield "ends_on_damage", key, on_damage.record
    for slug, critical in use_records.CRITICAL_HIT_ON.items():
        yield "critical_hit_on", ("features", slug, ""), critical.record


def _by_field(records: Iterator[tuple[str, Key, object]]) -> dict[str, dict[Key, object]]:
    found: dict[str, dict[Key, object]] = {}
    for name, key, value in records:
        if value:
            keys = found.setdefault(name, {})
            assert key not in keys, (name, key)
            keys[key] = value
    return found


def test_the_activities_and_effects_that_have_each_record() -> None:
    assert _by_field(_records()) == EXPECTED


def test_the_translators_rows_all_reach_the_data() -> None:
    assert _by_field(_rows()) == EXPECTED


def _by_id(category: str, slug: str, attribute: str, identifier: str) -> Any:
    [found] = [x for x in getattr(_GETTERS[category](slug), attribute) if x.id == identifier]
    return found


@pytest.mark.parametrize(
    "rows",
    [
        use_records.ROLES,
        use_records.EFFECTS_CHOICE,
        use_records.TARGETS,
        use_records.REPLACES_ATTACK,
        use_records.DIES_AT,
        use_records.HP_GATES,
        use_records.ENDS,
        use_records.ENDS_ON_DAMAGE,
        {("features", slug, ""): row for slug, row in use_records.CRITICAL_HIT_ON.items()},
    ],
)
def test_each_sentence_is_in_the_entrys_own_text(
    rows: Mapping[Key, Row[Any]],
) -> None:
    for (category, slug, identifier), row in rows.items():
        entry = _GETTERS[category](slug)
        assert entry is not None and row.said, slug
        text = plain_text(entry.description)
        # A row about such an effect quotes it; a row about an activity quotes the entry.
        if (category, slug) in _SAID_BY_THE_EFFECT and any(
            effect.id == identifier for effect in entry.passive_effects
        ):
            effect = _by_id(category, slug, "passive_effects", identifier)
            text = plain_text(effect.description)
        assert [said for said in row.said if said not in text] == [], slug
