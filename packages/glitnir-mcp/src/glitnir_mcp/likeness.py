"""What a creature looks like on the map: the recipe of its picture, which ``tokens`` draws.

A monster of the rules has its recipe in the table. A homebrew monster gets one from its name,
type, size, actions and the monster it is based on, and a hero from the sheet and the gear worn.
Nothing is rolled: the same words always give the same picture. A creature without an honest
picture has none, and keeps its letter on the map."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256
from typing import Any

from pydantic import BaseModel

from glitnir_mcp import srd, tokens


class Likeness(BaseModel, frozen=True):
    """A chosen picture."""

    # What it is a picture of: the slug of an SRD monster, a word for a creature the rules
    # don't have, "person", or nothing where the creature keeps its letter.
    drawn: str | None = None
    recipe: dict[str, Any] | None = None

    @property
    def token(self) -> str | None:
        return as_token(self.recipe)


def as_token(recipe: dict[str, Any] | None) -> str | None:
    """A recipe as one string, which ``tokens.picture`` draws."""
    return None if recipe is None else json.dumps(recipe, sort_keys=True, separators=(",", ":"))


def of_monster(slug: str) -> str | None:
    """The token of an SRD monster, or ``None`` for one without a picture."""
    row = tokens.table()["monsters"].get(slug)
    return None if row is None else as_token(row["recipe"])


def plain(text: str) -> str:
    """Small letters and single spaces only, without accents."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z]+", " ", text.replace("'s", " ")).split())


# ── people ───────────────────────────────────────────────────────────────────

SPECIES = (
    "dragonborn",
    "dwarf",
    "elf",
    "gnome",
    "goliath",
    "halfling",
    "human",
    "orc",
    "tiefling",
)
CLASSES = (
    "barbarian",
    "bard",
    "cleric",
    "druid",
    "fighter",
    "monk",
    "paladin",
    "ranger",
    "rogue",
    "sorcerer",
    "warlock",
    "wizard",
)

# armor -> (body, legs or None for trousers, gloves or None, turn of the body's colors or None)
ARMORS: dict[str, tuple[str, str | None, str | None, dict[str, float] | None]] = {
    "padded": ("shirt_white3", None, None, {"hue": 0, "sat": 1, "light": 0.78}),
    "leather": ("leather2", None, None, None),
    "studded leather": ("leather_stud", None, None, None),
    "hide": ("leather_heavy", None, None, {"hue": 8, "sat": 0.45, "light": 0.8}),
    "chain shirt": ("green_chain", None, None, {"hue": 0, "sat": 0.0, "light": 1.1}),
    "scale mail": ("mail_coat", None, None, {"hue": 0, "sat": 1, "light": 0.8}),
    "breastplate": ("half_plate", None, None, None),
    "half plate": ("half_plate2", "leg_armour02", None, None),
    "ring mail": ("jacket_stud", None, None, None),
    "chain mail": ("mail_coat", "leg_armour01", None, None),
    "splint": ("leather_metal", "leg_armour02", "glove_gray", None),
    "plate": ("half_plate3", "leg_armour01", "glove_gray", None),
}

_GRAY = {"hue": 0, "sat": 0.0, "light": 1.25}
# weapon -> (tile, turn of its colors or None). No entry: the tiles have nothing truthful.
WEAPONS: dict[str, tuple[str, dict[str, float] | None]] = {
    "club": ("club_slant", None),
    "dagger": ("dagger_slant", None),
    "greatclub": ("giant_club_plain", None),
    "handaxe": ("hand_axe", None),
    "javelin": ("spear_four", None),
    "light hammer": ("rod_hammer", _GRAY),
    "mace": ("mace", None),
    "quarterstaff": ("quarterstaff", None),
    "sickle": ("sickle", None),
    "spear": ("spear", None),
    "dart": ("dart", None),
    "light crossbow": ("arbalest", None),
    "shortbow": ("bow_two", None),
    "sling": ("sling", None),
    "battleaxe": ("war_axe", None),
    "flail": ("flail_ball", None),
    "glaive": ("glaive", None),
    "greataxe": ("battleaxe", None),
    "greatsword": ("great_sword_slant", None),
    "halberd": ("halberd", None),
    "lance": ("lance", None),
    "longsword": ("long_sword_slant", None),
    "maul": ("great_mace", None),
    "morningstar": ("morningstar", None),
    "pike": ("spear_two", None),
    "rapier": ("rapier", None),
    "scimitar": ("scimitar", None),
    "shortsword": ("short_sword_slant", None),
    "trident": ("trident", None),
    "warhammer": ("rod_hammer", _GRAY),
    "war pick": ("pick_axe", None),
    "whip": ("whip", None),
    "blowgun": ("blowgun", {"hue": 75, "sat": 0.6, "light": 0.9}),
    "hand crossbow": ("hand_crossbow", None),
    "heavy crossbow": ("arbalest", None),
    "longbow": ("great_bow", None),
    "staff": ("staff_plain", None),
    "wand": ("rod_brown", None),
}

# The tile called pants_brown is wine red, so it is turned.
_TROUSERS: tuple[tuple[str, dict[str, float] | None], ...] = (
    ("pants_black", None),
    ("pants_darkgreen", {"hue": 0, "sat": 0.8, "light": 1.5}),
    ("pants_brown", {"hue": 45, "sat": 0.7, "light": 1.05}),
)
_DYES = (
    [178, 34, 30],
    [46, 110, 50],
    [120, 80, 45],
    [205, 195, 170],
    [110, 60, 140],
    [200, 140, 40],
)


@dataclass(frozen=True)
class _Look:
    body: str
    legs: str | None = None
    cloak: str | None = None
    hat: str | None = None
    dye: list[int] | None = None


def _looks(
    bodies: Sequence[str],
    legs: str | None = None,
    cloaks: Sequence[str] = (),
    hats: Sequence[str] = (),
) -> list[_Look]:
    return [
        _Look(body, legs, cloaks[i] if cloaks else None, hats[i] if hats else None)
        for i, body in enumerate(bodies)
    ]


# class -> looks without armor. A name chooses one, and ``party`` the next when two in a party
# would look alike. None of them has the blue of the players' rim.
_LOOKS: dict[str | None, list[_Look]] = {
    "barbarian": [_Look("belt1", "loincloth_red", dye=dye) for dye in _DYES],
    "bard": [
        _Look("shirt_vest", "pants_red", hat="feather_red"),
        _Look("shirt_check", hat="feather_green"),
        _Look("vest_red", hat="feather_yellow"),
        _Look("shirt_hawaii", hat="feather_white"),
    ],
    "cleric": _looks(("robe_white", "robe_white_red", "robe_white_green", "robe_yellow")),
    "druid": [
        _Look("robe_green", hat="hood_green"),
        _Look("robe_brown3", hat="hood_ybrown"),
        _Look("robe_green_gold"),
        _Look("robe_brown", hat="hood_green2"),
    ],
    "fighter": _looks(("shirt_white1", "leather_red", "jacket2", "shirt_black3")),
    "monk": _looks(
        ("karate",) * 4,
        "pants_short_brown",
        hats=("band_red", "band_yellow", "band_white", "band_magenta"),
    ),
    "paladin": _looks(
        ("shirt_white_yellow",) * 4, "pants_l_white", cloaks=("white", "yellow", "red", "gray")
    ),
    "ranger": _looks(("green_tunic",) * 4, cloaks=("brown", "dragonskin", "gray", "red")),
    "rogue": _looks(("shirt_black",) * 4, "pants_black", cloaks=("black", "gray", "red", "brown")),
    "sorcerer": _looks(("robe_red_gold", "robe_cyan", "robe_yellow", "robe_clouds")),
    "warlock": _looks(
        ("robe_black_red", "robe_black_gold", "robe_of_night", "robe_purple"),
        cloaks=("magenta", "red", "magenta", "black"),
    ),
    "wizard": _looks(
        ("robe_purple", "robe_green", "robe_red", "robe_brown2", "robe_white"),
        hats=(
            "wizard_purple",
            "wizard_darkgreen",
            "wizard_red",
            "wizard_brown",
            "wizard_white",
        ),
    ),
    # A guard, a commoner.
    None: _looks(("shirt_vest", "shirt_white2", "jacket2", "leather_jacket", "susp_black")),
}

# ancestry -> (color of the body, color of the head, turn of both or None)
_ANCESTRIES: dict[str, tuple[str, str, dict[str, float] | None]] = {
    "black": ("black", "black", None),
    "blue": ("green", "green", {"hue": 95, "sat": 1, "light": 1.25}),
    "brass": ("gold", "yellow", {"hue": -6, "sat": 0.8, "light": 0.95}),
    "bronze": ("", "brown", {"hue": 8, "sat": 0.75, "light": 0.85}),
    "copper": ("", "brown", {"hue": -10, "sat": 0.9, "light": 1.1}),
    "gold": ("gold", "yellow", None),
    "green": ("green", "green", None),
    "red": ("red", "red", None),
    "silver": ("gray", "grey", {"hue": 0, "sat": 1, "light": 1.15}),
    "white": ("white", "white", None),
}
ANCESTRIES = tuple(sorted(_ANCESTRIES))


@dataclass(frozen=True)
class Sheet:
    """What shows of somebody. Armor and weapons by the name of what they are an example of:
    "Flame Tongue" alone says no shape."""

    name: str
    species: str = "human"
    class_: str | None = None
    ancestry: str | None = None
    armor: str | None = None
    shield: bool = False
    # The one in hand first.
    weapons: tuple[str, ...] = ()
    sex: str | None = None
    # Which look of the class, on top of the one the name chooses.
    variant: int = 0


def _known(name: str, names: Iterable[str]) -> str | None:
    """The longest known name inside what the sheet says ("+1 Studded Leather Armor")."""
    words = f" {plain(name)} "
    squeezed = words.replace(" ", "")
    for key in sorted(names, key=len, reverse=True):
        if f" {key} " in words or (len(key) > 5 and key.replace(" ", "") in squeezed):
            return key
    return None


def armor_of(name: str, armor_class: int | None) -> str | None:
    """The kind of armor to draw. Some magic armor is named after no kind: its Armor Class
    then says how heavy it looks."""
    if found := _known(name, ARMORS):
        return found
    worth = armor_class or 0
    return next((kind for least, kind in _BY_CLASS if worth >= least), None)


_BY_CLASS = ((16, "chain mail"), (13, "scale mail"), (11, "leather"))


class _Figure:
    """A person put together, layer by layer."""

    def __init__(self, sheet: Sheet, species: str) -> None:
        self.sheet = sheet
        self.species = species
        self.seed = sha256(sheet.name.encode()).digest()
        self.sex = sheet.sex if sheet.sex in ("m", "f") else "mf"[self.seed[0] % 2]
        self.shifts: dict[str, dict[str, float]] = {}

    def pick[T](self, i: int, options: Sequence[T]) -> T:
        return options[(self.seed[i] + self.sheet.variant) % len(options)]

    def add(self, folder: str, name: str, turn: dict[str, float] | None = None) -> str:
        tile = f"player/{folder}/{name}"
        if turn:
            self.shifts[tile] = turn
        return tile

    def body(self) -> tuple[str, str | None, str | None]:
        """The bare body, the hair and what grows on the head."""
        if self.species == "dragonborn":
            return self._dragonborn()
        if self.species == "tiefling":
            turns = (
                {"hue": 0, "sat": 1, "light": 3.4},
                {"hue": -30, "sat": 0.8, "light": 3.2},
                {"hue": -90, "sat": 0.6, "light": 3.0},
            )
            base = self.add("base", f"demonspawn_red_{self.sex}", turns[self.seed[3] % 3])
            hair = self.pick(2, ("short_brown", "auburn", "curly_brown"))
            return base, self.add("hair", hair), self.add("head", "horns2")
        style, turn = self._hair()
        base = self._skin()
        return base, None if style is None else self.add("hair", style, turn), None

    def _dragonborn(self) -> tuple[str, None, str]:
        color = (
            _known(self.sheet.ancestry or "", _ANCESTRIES)
            or ANCESTRIES[self.seed[3] % len(ANCESTRIES)]
        )
        base, head, turn = _ANCESTRIES[color]
        name = f"draconian_{base}_{self.sex}" if base else f"draconian_{self.sex}"
        return self.add("base", name, turn), None, self.add("drchead", f"drchead_{head}", turn)

    def _skin(self) -> str:
        if self.species == "orc":
            return self.add("base", f"human_{self.sex}", {"hue": 72, "sat": 0.5, "light": 0.68})
        if self.species == "goliath":
            return self.add("base", f"human_{self.sex}", {"hue": 195, "sat": 0.22, "light": 0.82})
        skin = (
            None,
            None,
            {"hue": 0, "sat": 0.9, "light": 0.84},
            {"hue": -3, "sat": 0.75, "light": 0.62},
        )[self.seed[1] % 4]
        return self.add("base", f"{self.species}_{self.sex}", skin)

    def _hair(self) -> tuple[str | None, dict[str, float] | None]:
        loose = () if self.sheet.armor else ("long_black",)
        if self.species == "orc":
            hair = self.pick(2, ("short_brown", "knot_red", None))
            return hair, {"hue": 0, "sat": 0.4, "light": 0.5}
        if self.species == "goliath":
            return None, None
        choices: dict[str, tuple[str, ...]] = {
            "elf": ("long_yellow", "auburn", "short_brown", *loose),
            "dwarf": ("brown1", "short_brown", "long_yellow"),
            "halfling": ("curly_gold", "curly_tan", "brown2"),
            "gnome": ("fem_white", "pigtail_red", "djinn1"),
        }
        if self.species == "human" and self.sex == "f":
            choices["human"] = ("fem_red", "fem_yellow", "red_brown", "auburn", *loose)
        usual = ("brown1", "short_brown", "long_yellow", "auburn", "red_brown")
        return self.pick(2, choices.get(self.species, usual)), None

    def clothes(self, klass: str | None) -> tuple[list[str], dict[str, Any] | None, _Look]:
        """Boots, legs, body and gloves; the wash of the legs; and the class's look."""
        look = self.pick(5, _LOOKS[klass])
        armor = _known(self.sheet.armor, ARMORS) if self.sheet.armor else None
        trousers, trousers_turn = _TROUSERS[self.seed[6] % 3]
        legs, gloves, turn = look.legs, None, None
        body, dye = look.body, look.dye
        if armor:
            body, legs, gloves, turn = ARMORS[armor]
            dye = None
            if look.hat and look.hat.startswith("wizard"):
                look = replace(look, hat=None)
        bare_feet = not armor and body in ("karate", "belt1")
        chest = self.add("body", body, turn)
        legs = self.add("legs", legs) if legs else self.add("legs", trousers, trousers_turn)
        layers = [] if bare_feet else [self.add("boots", "middle_brown3")]
        layers += [legs, chest]
        if gloves:
            layers.append(self.add("gloves", gloves))
        return layers, {"to": dye, "k": 0.95, "only": [legs]} if dye else None, look

    def held(self) -> list[str]:
        layers = []
        for weapon in self.sheet.weapons:  # the first one there is a picture of
            if key := _known(weapon, WEAPONS):
                name, turn = WEAPONS[key]
                layers.append(self.add("hand1", name, turn))
                break
        if self.sheet.shield:
            layers.append(self.add("hand2", "shield_knight_gray"))
        return layers

    def beard(self) -> list[str]:
        if self.species != "dwarf" or self.sex != "m":
            return []
        turns = (  # red, brown or white, never the gray of the mail
            {"hue": 0, "sat": 1.2, "light": 1.0},
            {"hue": 8, "sat": 0.8, "light": 0.8},
            {"hue": 0, "sat": 0.05, "light": 2.0},
        )
        return [self.add("beard", "red", turns[self.seed[4] % 3])]


# Height, and width and height of the shape.
_STATURE: dict[str, tuple[float, tuple[float, float]]] = {
    "goliath": (1.07, (1, 1)),
    "halfling": (0.76, (1, 1)),
    "gnome": (0.72, (1, 1)),
    "dwarf": (0.93, (1.14, 0.82)),
}


def person(sheet: Sheet) -> dict[str, Any] | None:
    """The recipe of somebody, or ``None`` for a species the tiles can't show."""
    species = next((x for x in SPECIES if x in sheet.species.lower()), None)
    if species is None:
        return None
    klass = next((x for x in CLASSES if x in (sheet.class_ or "").lower()), None)
    figure = _Figure(sheet, species)
    base, hair, head = figure.body()
    clothes, wash, look = figure.clothes(klass)
    layers = [figure.add("cloak", look.cloak)] if look.cloak else []
    layers += [base, *clothes, *figure.held()]
    layers += [*([hair] if hair else []), *figure.beard()]
    if look.hat and species not in ("dragonborn", "tiefling"):  # keep head and horns
        layers.append(figure.add("head", look.hat))
    layers += [head] if head else []
    scale, squash = _STATURE.get(species, (0.93, (1, 1)))
    recipe = {"layers": layers, "layer_shift": figure.shifts, "scale": scale, "squash": squash}
    return recipe | ({"wash": wash} if wash else {})


# How different two of a party have to be, as the root of the mean square of their colors, at the
# size of a square on a telephone.
_APART, _SMALL = 16.0, 28
_PARCHMENT = (214, 203, 176)


def _seen_small(recipe: dict[str, Any]) -> list[int]:
    """The colors of a creature on a light base, at the size of a telephone's square."""
    body = tokens.fitted(tokens.draw(recipe), _SMALL * 0.86)
    canvas = [[_PARCHMENT] * _SMALL for _ in range(_SMALL)]
    top, left = _SMALL - len(body) - 1, (_SMALL - len(body[0])) // 2
    for y, row in enumerate(body, max(0, top)):
        for x, (r, g, b, a) in enumerate(row, max(0, left)):
            if y < _SMALL and x < _SMALL:
                under = canvas[y][x]
                canvas[y][x] = tuple(  # type: ignore[assignment]
                    (new * a + old * (255 - a)) // 255
                    for new, old in zip((r, g, b), under, strict=True)
                )
    return [value for row in canvas for pixel in row for value in pixel]


def _distance(a: list[int], b: list[int]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) / len(a))


@lru_cache(maxsize=256)
def party(sheets: tuple[Sheet, ...]) -> tuple[str | None, ...]:
    """The tokens of one party, no two alike: whoever joined later takes the next look."""
    found: list[str | None] = []
    seen: list[list[int]] = []
    for sheet in sheets:
        best: tuple[float, dict[str, Any], list[int]] | None = None
        for variant in range(6):
            recipe = person(replace(sheet, variant=variant))
            if recipe is None:
                break
            small = _seen_small(recipe)
            gap = min((_distance(small, other) for other in seen), default=_APART)
            if best is None or gap > best[0]:
                best = gap, recipe, small
            if gap >= _APART:
                break
        found.append(None if best is None else as_token(best[1]))
        if best is not None:
            seen.append(best[2])
    return tuple(found)


# ── homebrew monsters ────────────────────────────────────────────────────────

# Creatures that the rules don't have but the tiles do: words -> (type, tile).
_MORE: dict[str, tuple[str, str]] = {
    "moth butterfly": ("beast", "mon/animals/ghost_moth"),
    "beetle cockroach roach": ("beast", "mon/animals/giant_cockroach"),
    "ant": ("beast", "mon/animals/soldier_ant"),
    "bee hornet": ("beast", "mon/animals/killer_bee"),
    "mosquito gnat": ("beast", "mon/animals/vampire_mosquito"),
    "leech lamprey": ("beast", "mon/animals/giant_leech"),
    "worm grub maggot larva": ("beast", "mon/animals/worm"),
    "slug snail": ("beast", "mon/animals/elephant_slug"),
    "sheep ram lamb": ("beast", "mon/animals/sheep"),
    "ox yak cow cattle": ("beast", "mon/animals/yak"),
    "pig hog sow swine": ("beast", "mon/animals/hog"),
    "turtle tortoise": ("beast", "mon/animals/snapping_turtle"),
    "newt salamander": ("beast", "mon/animals/giant_newt"),
    "eel": ("beast", "mon/aquatic/electric_eel"),
    "eye eyeball": ("aberration", "mon/eyes/great_orb_of_eyes"),
    "mushroom fungus toadstool mycelium": ("plant", "mon/fungi_plants/wandering_mushroom"),
    "vine bramble thorn briar": ("plant", "mon/fungi_plants/briar_patch"),
    "crystal": ("construct", "mon/nonliving/crystal_guardian"),
    "orc": ("humanoid", "mon/orc_warrior"),
    "cyclops": ("giant", "mon/cyclops"),
    "clown jester harlequin": ("humanoid", "mon/jester_red"),
    "crowman birdman birdfolk": ("humanoid", "mon/tengu"),
    "faun": ("fey", "mon/faun"),
    "nymph": ("fey", "mon/water_nymph"),
    "necromancer": ("humanoid", "mon/necromancer"),
}
_BONE_DRAGON = "mon/undead/bone_dragon"
# Another word for a monster of the rules, or a word for a family of them.
_WORDS = {
    "hound": "mastiff",
    "dog": "mastiff",
    "horse": "riding-horse",
    "steed": "riding-horse",
    "stallion": "riding-horse",
    "mare": "riding-horse",
    "colt": "pony",
    "foal": "pony",
    "donkey": "mule",
    "dromedary": "camel",
    "mouse": "rat",
    "mice": "rat",
    "ferret": "weasel",
    "stoat": "weasel",
    "ermine": "weasel",
    "mink": "weasel",
    "polecat": "weasel",
    "lioness": "lion",
    "hippo": "hippopotamus",
    "owlet": "owl",
    "eaglet": "eagle",
    "buzzard": "vulture",
    "dinosaur": "allosaurus",
    "velociraptor": "allosaurus",
    "tyrannosaurus": "tyrannosaurus-rex",
    "trex": "tyrannosaurus-rex",
    "pterodactyl": "pteranodon",
    "pterosaur": "pteranodon",
    "rug": "animated-rug-of-smothering",
    "carpet": "animated-rug-of-smothering",
    "snake": "giant-venomous-snake",
    "serpent": "giant-venomous-snake",
    "viper": "giant-venomous-snake",
    "bear": "brown-bear",
    "spider": "giant-spider",
    "toad": "giant-toad",
    "frog": "giant-frog",
    "bat": "giant-bat",
    "crow": "raven",
    "shark": "reef-shark",
    "crab": "giant-crab",
    "centipede": "giant-centipede",
    "scorpion": "giant-scorpion",
    "wasp": "giant-wasp",
    "fly": "giant-fly",
    "stag": "elk",
    "lizard": "giant-lizard",
    "gorilla": "ape",
    "monkey": "baboon",
    "rhino": "rhinoceros",
    "crocodile": "crocodile",
    "alligator": "crocodile",
    "boar": "boar",
    "cat": "cat",
    "goblin": "goblin-warrior",
    "hobgoblin": "hobgoblin-warrior",
    "bugbear": "bugbear-warrior",
    "kobold": "kobold-warrior",
    "gnoll": "gnoll-warrior",
    "sahuagin": "sahuagin-warrior",
    "merfolk": "merfolk-skirmisher",
    "mermaid": "merfolk-skirmisher",
    "centaur": "centaur-trooper",
    "minotaur": "minotaur-of-baphomet",
    "azer": "azer-sentinel",
    "wizard": "mage",
    "witch": "mage",
    "sorcerer": "mage",
    "warlock": "mage",
    "soldier": "warrior-infantry",
    "thief": "spy",
    "gargoyle": "gargoyle",
    "spectre": "specter",
    "phantom": "ghost",
    "revenant": "wight",
    "hag": "green-hag",
    "crone": "green-hag",
    "angel": "deva",
    "slime": "gray-ooze",
    "ooze": "gray-ooze",
    "jelly": "ochre-jelly",
    "pudding": "black-pudding",
    "tree": "awakened-tree",
    "shrub": "awakened-shrub",
    "bush": "awakened-shrub",
    "armor": "animated-armor",
    "armour": "animated-armor",
    "sword": "animated-flying-sword",
    "drake": "pseudodragon",
    "wisp": "will-o-wisp",
    "naga": "spirit-naga",
    "wyrm": "dragon",
    "dragon": "dragon",
    "wyrmling": "dragon",
    "golem": "golem",
    "elemental": "elemental",
    "giant": "giant",
    "demon": "vrock",
    "devil": "horned-devil",
    "sphinx": "sphinx-of-valor",
    "kraken": "kraken",
}
_FAMILIES = {"dragon": "dragon", "golem": "construct", "elemental": "elemental", "giant": "giant"}
# Shapes of fiends differ too much: the monster it is based on says more.
_DEVILS = {"demon", "devil"}
# Words of rank and trade at the end of a name: a Goblin King is a goblin, a Wolf Alpha a wolf.
_RANKS = frozenset(
    re.findall(
        r"[a-z]+",
        "king queen lord lady prince princess chief chieftain boss captain leader champion elder "
        "alpha matriarch patriarch mother father tyrant overlord warlord warrior guard shaman "
        "raider hunter stalker brute minion spawn servant slave spirit beast monster creature "
        "archer sentinel guardian young adult ancient giant large huge small tiny dire",
    )
)
# Names in two words that are one creature, not the second of the two.
_SPELLED = {"t rex": "trex", "sea horse": "seahorse", "owl bear": "owlbear"}
# Words of a monster's name that say nothing of its kind: a flying carpet is no flying sword.
_NO_KIND = frozenset(("animated", "flying", "of"))
_CUT = re.compile(r" (?:of|from|in|with|who|that|under|among|at) ")
_FOLK = {
    "goblin",
    "hobgoblin",
    "bugbear",
    "kobold",
    "gnoll",
    "orc",
    "sahuagin",
    "merfolk",
    "centaur",
}

# Words of a name -> the color it is pulled toward.
_COLORS = {
    "frost frozen ice icy snow snowy winter glacial rime": (150, 205, 240),
    "fire fiery flame flaming ember lava magma burning infernal cinder": (240, 95, 30),
    "ash ashen dust sand desert dune": (200, 175, 130),
    "swamp bog moss mossy marsh fen poison venom plague rot rotting mold blight": (105, 145, 60),
    "shadow night dark void black midnight gloom umbral": (70, 65, 90),
    "blood bloody crimson red scarlet": (190, 35, 35),
    "bone ivory white pale ghostly spectral": (225, 218, 200),
    "clockwork brass bronze golden gold gilded sun": (205, 155, 60),
    "rust rusty copper": (180, 90, 45),
    "iron steel silver stone crystal granite": (150, 155, 165),
    "sea ocean tide deep storm thunder lightning blue": (60, 120, 200),
    "violet purple amethyst arcane dream": (140, 80, 190),
    "forest jungle emerald green thorn": (60, 140, 60),
}
# A dragon's color from words of the name, then from the damage it deals.
_DRAGONS = {
    "white": "white frost frozen ice icy snow winter glacial cold",
    "red": "red fire flame ember lava magma crimson",
    "green": "green poison forest swamp venom jungle plague",
    "blue": "blue lightning storm thunder",
    "black": "black acid shadow night dark",
    "gold": "gold golden sun",
    "silver": "silver iron steel",
    "bronze": "bronze sea",
    "copper": "copper rust rusty",
    "brass": "brass sand desert dune clockwork",
}
_AGES = {
    "tiny": "{}-dragon-wyrmling",
    "small": "{}-dragon-wyrmling",
    "medium": "{}-dragon-wyrmling",
    "large": "young-{}-dragon",
    "huge": "adult-{}-dragon",
    "gargantuan": "ancient-{}-dragon",
}
_GOLEMS = {
    "iron-golem": "iron steel rust rusty brass bronze copper clockwork",
    "flesh-golem": "flesh corpse meat",
    "stone-golem": "stone granite ice bone crystal",
}
_ELEMENTALS = {
    "fire-elemental": "fire flame lava magma ember",
    "water-elemental": "water ice frost sea tide frozen snow",
    "air-elemental": "air storm wind smoke dust sand",
    "earth-elemental": "earth stone mud crystal iron bone",
}

_PERSON = {"humanoid"}
_MATTER = {"undead", "elemental", "construct", "ooze", "plant"}
_SPIRITS = {"fey", "fiend", "celestial", "elemental", "aberration", "undead", "monstrosity"}
# The type of the creature in the picture -> the other types a homebrew one may have and still
# look like it. A beast can come back as an undead one, but no person looks like a dog.
_SHAPES = {
    "beast": _SPIRITS | {"construct", "plant", "dragon"},
    "monstrosity": _SPIRITS | {"beast", "construct", "dragon"},
    "humanoid": _SPIRITS - {"elemental"} | {"giant"},
    "fey": _SPIRITS | _PERSON,
    "fiend": _SPIRITS,
    "celestial": _SPIRITS,
    "aberration": _SPIRITS,
    "elemental": _SPIRITS | _MATTER,
    "undead": _SPIRITS | _MATTER,
    "construct": _MATTER,
    "giant": _SPIRITS | _PERSON | {"construct"},
    "dragon": _SPIRITS | {"construct", "beast"},
    "ooze": _MATTER | _SPIRITS,
    "plant": _MATTER | {"fey", "monstrosity"},
}


def _rows() -> dict[str, Any]:
    rows: dict[str, Any] = tokens.table()["monsters"]
    return rows


def _more(word: str) -> str | None:
    return next((k for k in _MORE if word in k.split()), None)


def _single(word: str) -> str:
    for end, to in (("wolves", "wolf"), ("ies", "y"), ("ches", "ch"), ("xes", "x"), ("s", "")):
        if word.endswith(end) and len(word) > len(end) + 2 and not word.endswith("ss"):
            return word[: -len(end)] + to
    return word


def _looked_up(word: str) -> str | None:
    """What a noun stands for: a slug of the rules, a family, or words of ``_MORE``."""
    for w in (word, _single(word)):
        if w in _WORDS:
            return _WORDS[w]
        if w in _rows():
            return w
        if key := _more(w):
            return key
    return None


def _noun(word: str) -> str | None:
    if found := _looked_up(word):
        return found
    # Frostwolf, Bonehound. Short words hide in too many others.
    known = [*_WORDS, *_rows(), *" ".join(_MORE).split()]
    ends = [w for w in known if len(w) >= 4 and len(word) >= len(w) + 3 and word.endswith(w)]
    return _looked_up(max(ends, key=len)) if ends else None


def _type_of(key: str) -> str:
    """The creature type of an SRD monster, a family or a word of ``_MORE``."""
    # "salamander" is a monster of the rules and a word of ``_MORE`` too: the monster counts.
    if key not in _rows() and (more := key if key in _MORE else _more(key)):
        return _MORE[more][0]
    return _FAMILIES.get(key) or str(srd.library().get_monster(key).creature_type)  # type: ignore[union-attr]


def is_person(drawn: str | None) -> bool:
    """Whether a picture is one of a humanoid."""
    return drawn == "person" or (drawn is not None and _type_of(drawn) == "humanoid")


def _fits(shown: str, type_: str | None) -> bool:
    return type_ is None or shown == type_ or type_ in _SHAPES.get(shown, ())


@dataclass(frozen=True)
class _Asked:
    words: list[str]
    type_: str
    size: str
    actions: list[str]
    based_on: str | None

    @property
    def base_type(self) -> str | None:
        return _type_of(self.based_on) if self.based_on else None


def _first_said(words: Iterable[str], groups: dict[str, str]) -> str | None:
    said = set(words)
    return next((key for key, group in groups.items() if said & set(group.split())), None)


def _dragon(asked: _Asked) -> str | None:
    said = _first_said(asked.words, _DRAGONS)
    if not said and "bone" in asked.words:
        return "bone-dragon"
    if not said and asked.base_type == "dragon" and asked.based_on:
        said = next((c for c in _DRAGONS if c in asked.based_on.split("-")), None)
    said = said or _first_said(asked.actions, _DRAGONS)
    return _AGES[asked.size].format(said) if said else None


def _of_family(key: str, asked: _Asked) -> str | None:
    """Dragons, golems, elementals and giants: which one, from the name, its damage and size."""
    if key == "dragon":
        return _dragon(asked)
    if key == "golem":
        return _first_said(asked.words, _GOLEMS) or "clay-golem"
    if key == "elemental":
        base = asked.based_on if asked.base_type == "elemental" else None
        return _first_said(asked.words, _ELEMENTALS) or base
    if asked.base_type == "giant":
        return asked.based_on
    return "ogre" if asked.size == "large" else "hill-giant"


class _Name:
    """The nouns of a creature's name that say what it is."""

    def __init__(self, name: str) -> None:
        text = plain(name)
        for words, one in _SPELLED.items():
            text = re.sub(rf"\b{words}(?=s?\b)", one, text)
        swarm = re.match(r"(?:swarm|flock|pack|cloud) of (.+)", text)
        self.swarm = swarm is not None
        phrase = swarm.group(1) if swarm else _CUT.split(text)[0]
        if " the " in f" {phrase} "[1:]:  # Ulla the Ogre
            phrase = phrase.split(" the ")[-1]
        self.nouns = [w for w in phrase.split() if w not in ("the", "a", "an")]
        self.core = list(self.nouns)
        rows = _rows()
        while (
            len(self.core) > 1 and self.core[-1] in _RANKS and "-".join(self.core[-2:]) not in rows
        ):
            self.core.pop()

    def whole(self) -> str | None:
        """A swarm, or a whole name of the rules at the end of this one."""
        rows = _rows()
        if self.swarm and self.core:
            last = _single(self.core[-1])
            swarms = (s for s in rows if s.startswith("swarm-of-"))
            if found := next((s for s in swarms if _single(s.split("-")[-1]) == last), None):
                return found
        for run in range(min(4, len(self.nouns)), 1, -1):
            for tail in (self.nouns, self.core):
                if "-".join(tail[-run:]) in rows:
                    return "-".join(tail[-run:])
        return None

    def last(self, asked: _Asked) -> str | None:
        """The last noun, or a people named before it: a Goblin Shaman."""
        if not self.core:
            return None
        folk = next((w for w in map(_single, self.core) if w in _FOLK), None)
        last = _noun(self.core[-1])
        if (
            folk
            and asked.type_ in ("humanoid", "fey", "fiend", "dragon")
            and (last is None or _type_of(last) in ("humanoid", "undead"))
        ):
            return _noun(folk)
        if _single(self.core[-1]) in _DEVILS and asked.base_type == "fiend":
            return None
        return last

    def shares_a_word(self, key: str, based_on: str) -> bool:
        words = {*map(_single, self.core), *key.split("-")} - _RANKS - _NO_KIND
        parts = [b for b in based_on.split("-") if b not in _RANKS | _NO_KIND]
        return any(part.endswith(w) for part in parts for w in words)


def _named(name: _Name, asked: _Asked) -> str | None:
    """What the name says it is, if a creature of this type can look like that."""
    key = name.whole()
    if not key or not _fits(_type_of(key), asked.type_):
        key = name.last(asked)  # a Giant Owl that is a beast is still an owl
    if key and not _fits(_type_of(key), asked.type_):
        key = None  # a Sea Dog who is a pirate is no dog
    based_on = asked.based_on
    if (
        key in _rows()
        and based_on
        and based_on != key
        and name.shares_a_word(str(key), based_on)
        and _fits(str(asked.base_type), asked.type_)
    ):
        return based_on  # a Swamp Wolf based on a dire wolf is one
    # A noun before the last one, if it is of this very type: a Mushroom Knight that is a plant.
    other = next(
        (n for w in reversed(name.core[:-1]) if (n := _noun(w)) and _type_of(n) == asked.type_),
        None,
    )
    if other and (key is None or _type_of(key) != asked.type_):
        return other
    return key


def _otherwise(asked: _Asked) -> str | None:
    """Without a word of the name: the monster it is based on, then type and size."""
    rows = _rows()
    if (
        asked.based_on
        and rows[asked.based_on]["recipe"]
        and _fits(str(asked.base_type), asked.type_)
    ):
        return asked.based_on
    if asked.type_ == "ooze":
        return "gray-ooze"
    if asked.type_ in ("giant", "dragon"):
        return _of_family(asked.type_, replace(asked, based_on=None))
    return "person" if asked.type_ == "humanoid" else None


def _color(words: Sequence[str], drawn: str) -> tuple[int, int, int] | None:
    """The color of the first word that has one and isn't already in the picture's own name."""
    if drawn.endswith(("dragon", "wyrmling")):  # a dragon is chosen by its color
        return None
    own = set(re.split(r"[- ]", drawn))
    for word in words:
        for group, rgb in _COLORS.items():
            said = group.split()
            if word in own or own & set(said):
                continue
            joined = (g for g in said if len(g) > 3 and word != g and word.startswith(g))
            if word in said or any(_noun(word[len(g) :]) for g in joined):
                return rgb
    return None


def _colored(recipe: dict[str, Any], rgb: tuple[int, int, int]) -> dict[str, Any]:
    """A creature is washed as a whole, a person only in the clothes."""
    layers = [tokens.layer_tile(x) for x in recipe["layers"]]
    if not any("player/base/" in x for x in layers):
        return recipe | {"wash": {"to": list(rgb), "k": 0.72}}
    cloth = re.compile(
        r"player/(body/(?!half_plate|mail_coat|leather_metal)|cloak/|head/(?!chain|fhelm))"
    )
    only = [x for x in layers if cloth.match(x)]
    return recipe | {"wash": {"to": list(rgb), "k": 0.9, "only": only}} if only else recipe


def _recipe_of(key: str, name: _Name, asked: _Asked, called: str) -> dict[str, Any] | None:
    if key == "person":
        said = f" {' '.join(asked.actions)} "
        weapons = [w for w in sorted(WEAPONS, key=len, reverse=True) if f" {w} " in said]
        return person(Sheet(called, weapons=tuple(weapons)))
    if key == "bone-dragon":
        return {"layers": [_BONE_DRAGON]}
    if key in _MORE:
        recipe: dict[str, Any] = {"layers": [_MORE[key][1]]}
        if name.swarm:
            recipe["copies"] = _rows()["swarm-of-bats"]["recipe"]["copies"]
        return recipe
    found: dict[str, Any] | None = _rows()[key]["recipe"]
    return found


def tiles_besides_the_monsters() -> list[str]:
    """What a homebrew monster can be drawn with and no monster of the rules is."""
    return [*(tile for _, tile in _MORE.values()), _BONE_DRAGON]


def choose(
    name: str,
    type_: str,
    size: str,
    actions: Iterable[str] = (),
    based_on: str | None = None,
) -> Likeness:
    """The picture of a homebrew monster.

    ``type_`` and ``size``: of its stat block. ``actions``: the names, with damage types, of what
    it does. ``based_on``: the slug of the SRD monster it was made from.

    1. the last noun of the name, if a creature of this type can look like that
    2. another noun of the name, if it is of this very type
    3. the monster it is based on, if the type still fits
    4. type and size, only where a type has one shape: oozes, dragons, giants, people
    5. otherwise nothing: the letter

    A noun that is an SRD monster without a picture ends the search: the letter."""
    asked = _Asked(
        words=plain(name).split(),
        type_=type_.lower(),
        size=size.lower(),
        actions=plain(" ".join(actions)).split(),
        based_on=based_on if based_on in _rows() else None,
    )
    nouns = _Name(name)
    key = _named(nouns, asked)
    if key in _FAMILIES:
        key = _of_family(str(key), asked)
    key = key or _otherwise(asked)
    recipe = None if key is None else _recipe_of(key, nouns, asked, name)
    if key is None or recipe is None:
        return Likeness()
    rgb = _color(asked.words, key)
    drawn = key.split()[0]  # of a row of ``_MORE``, its first word
    return Likeness(drawn=drawn, recipe=_colored(recipe, rgb) if rgb else recipe)


__all__ = [
    "ANCESTRIES",
    "ARMORS",
    "CLASSES",
    "SPECIES",
    "WEAPONS",
    "Likeness",
    "Sheet",
    "armor_of",
    "as_token",
    "choose",
    "is_person",
    "of_monster",
    "party",
    "person",
    "plain",
    "tiles_besides_the_monsters",
]
