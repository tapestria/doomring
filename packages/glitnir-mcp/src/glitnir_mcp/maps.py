"""The battle maps a fight can take place on.

A map is drawn in text, one character for each 5-ft cell, and read into the
engine's grid. A fight keeps the grid it started on, so any other source that
draws the same way can supply one.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from dnd5e_engine import GridScene, WallSegment, cell_id, parse_cell

FLOOR, WALL, LOW, ROUGH, LOW_IN_ROUGH = ".", "#", "=", "~", "%"
# Where the two sides start, on plain floor.
_PARTY, _FOES = "P", "F"
_LEGEND = {
    WALL: "wall or other solid thing",
    LOW: "low cover, which can be crossed",
    ROUGH: "rough ground, which costs double movement",
    LOW_IN_ROUGH: "low cover on rough ground, which can be crossed at double movement",
}
# A step stands on its lower cell and points to the higher one, 5 ft up.
_STEPS = {"^": (0, -1), "v": (0, 1), "<": (-1, 0), ">": (1, 0)}
# The marks of the second drawing, 5 ft apart. The middle one is the map's ground.
_HEIGHTS = "dcba.123456789"

MapName = Literal[
    "open-field",
    "forest-road",
    "river-crossing",
    "cave",
    "dungeon-rooms",
    "temple-hall",
    "tavern",
    "town-street",
    "camp",
    "crypt",
    "castle-courtyard",
    "ship-deck",
    "gorge-bridge",
    "mine",
    "swamp",
    "rooftops",
    "sewer",
    "arena",
    "throne-room",
    "tower-stairs",
    "hilltop-ruin",
    "buried-temple",
    "red-canyon",
    "deep-gate",
    "spider-temple",
    "oasis-camp",
    "bazaar-street",
    "mushroom-market",
    "graveyard",
    "farmstead",
    "harbour",
    "snow-pass",
    "dragon-lair",
    "library",
]
# How a place can look other than usual, on the page of a fight. No rule knows of it.
Look = Literal["snow"]
# What each place is and what matters in a fight there, for whoever chooses one.
_ABOUT: dict[MapName, str] = {
    "open-field": "Flat and empty, no cover. distance_ft sets how far apart.",
    "forest-road": "A road between trees and brush, foes waiting on both sides.",
    "river-crossing": "A slow river to wade, or a 10 ft bridge to hold.",
    "cave": "Two cave chambers, a narrow way between, a slow way round.",
    "dungeon-rooms": "Two stone rooms, a narrow corridor and two doorways to hold.",
    "temple-hall": "A wide hall with pillars, a low altar and some rubble.",
    "tavern": "Tables and a counter for cover, a kitchen with two doorways.",
    "town-street": "A street between houses, 10 ft alleys, a cart and a stall.",
    "camp": "A palisaded camp: a narrow gate, then tents that block sight.",
    "crypt": "A long nave with low tombs; foes come from narrow side cells.",
    "castle-courtyard": "A gate to force, two stairs up to a 10 ft wall.",
    "ship-deck": "At sea, the party holds a 10 ft deck with two ladders.",
    "gorge-bridge": "Uncrossable gorge, bridges 5 and 10 ft wide, clear lines of fire.",
    "mine": "Tight tunnels round a 10 ft pit with a ramp each end.",
    "swamp": "Mostly slow mud, dry islands, low cover, one winding path.",
    "rooftops": "Four roofs joined by planks, streets 15 ft below, one stair.",
    "sewer": "Two 5 ft wide ledges, a slow sunken channel, side tunnels.",
    "arena": "Large open sand ringed by foes, only pillars and low barriers.",
    "throne-room": "Pillared hall, throne 10 ft up for the first monster named.",
    "tower-stairs": "Stairs round a tower's walls, up to a gallery 20 ft high.",
    "hilltop-ruin": "The party holds broken walls 10 ft up, three ways in.",
    "buried-temple": "Under desert sand: an antechamber, then a hall of pillars and tombs.",
    "red-canyon": "One 10 ft bridge over a deep desert gorge, rocks for cover.",
    "deep-gate": "An underground city's gate: foes hold it behind one 10 ft bridge.",
    "spider-temple": "Webbed temple on a causeway, with slow black water on both sides.",
    "oasis-camp": "A desert camp behind a slow pool, palms and tents for hiding.",
    "bazaar-street": "Long market street full of stalls, two stairs to 10 ft roofs.",
    "mushroom-market": "An underground market: giant mushrooms block sight, stalls give cover.",
    "graveyard": "Night among gravestones, foes from the tombs, a broken chapel to hold.",
    "farmstead": "A farmyard between houses: haystacks, fences, a pond, several ways round.",
    "harbour": "Quay and jetties over slow deep water, crates and boats for cover.",
    "snow-pass": "A snowy pass under a 10 ft ledge with one path up.",
    "dragon-lair": "Lava nobody can cross, and a hoard on a 10 ft ledge.",
    "library": "Reading hall between two 5 ft galleries, bookshelves that block sight.",
}

# Beside a map with heights stands a second drawing: a digit counts steps of 5 ft up from
# the map's ground, and a letter steps down. The edge between two heights is crossed by
# the steps alone.
_DRAWN: dict[MapName, str] = {
    # A road between trees. The foes wait on both sides of it, and a fallen tree lies across it.
    "forest-road": """
        .....##....~~.##.##.......
        .##..##~###~~.##.##.###.##
        .##.=.=.###..FF.~~..###.##
        ....~##.###.FFF~~~..###...
        ..~~.##~~.~~FF##~F##...##.
        ..~~...~~.~~..##..##...##.
        ....................F.....
        .............=.###........
        PPP..........=.###........
        PPP..........=............
        ....~~..##...........~~...
        .##.~~..##.##...F....~~.##
        .##.###.~..##.~~..###F..##
        ....###=##.~F.~~..###=~...
        ##..###.##~##..##.###.~~~~
        ##.........##..##.....~~~~
    """,
    # A river to wade through, or a bridge two cells wide to hold.
    "river-crossing": """
        ...#....~~~~...#....
        .....P..~~~~.F..F...
        ....P=..~~~~.=F.....
        ...~.P..~~~~...F.#..
        ....P...~~~~..F.....
        .....=.......=F.F...
        .....P.......=F.....
        ....P...~~~~...F....
        ...~....~~~~.F..F...
        ..#.....~~~~.=F.....
        ....=...~~~~........
        .......~~~~...#.....
    """,
    # Two chambers, a narrow way between them and a long way round by the pool.
    "cave": """
        ####################
        ##....####......####
        #....P.##..FF....###
        #...PP.##.#.FF.F..##
        #...PP=....~.F.F...#
        ##...P.##..~.FF.F.##
        ###..######..FF.####
        ##...#######..######
        #..~~..####..#######
        #.~~~~......=..#####
        ##.~~..####...######
        ####################
    """,
    # Two rooms, a corridor and two doorways to hold.
    "dungeon-rooms": """
        ####################
        #......#####.......#
        #...PP.#####F.F.F..#
        #...PP=.....=F.F...#
        #...PP.#####F.F.F..#
        #......#####.F.F.F.#
        ###.####...#..F....#
        ###.####.#.####.####
        ###......#......####
        ####################
    """,
    # Rows of pillars, an altar, and rubble where the roof came down.
    "temple-hall": """
        ####################
        #..................#
        #...#P..#..F#...#..#
        #....P......F.F....#
        #..~~.P.....=.F....#
        #..~.P......=F.F...#
        #....P......=F.F...#
        #.....P..~..=.F....#
        #.......~~..F.F....#
        #...#...#..F#...#..#
        #..................#
        ####################
    """,
    # A common room with tables, a counter and a kitchen with a second door.
    "tavern": """
        ################
        #...PP..#......#
        #...PP..#.F..F.#
        #...PP....F..F.#
        #.......#..F...#
        #.==.==.####.###
        #.......=..F...#
        #.==.==.=..F.F.#
        #.......=..F.F.#
        #.==.==....F.F.#
        #..............#
        ################
    """,
    # Houses, alleys between them, a cart and a market stall.
    "town-street": """
        ######..#####..#####
        ######..#####F.#####
        ######.F#####F.#####
        .......F....F.F.....
        ...PP...==...F......
        ...PP.......~.F.....
        ...PP..~......==....
        ............F.F.....
        ####..######F.######
        ####..######.F######
        ####..######..######
    """,
    # Tents around a fire, a palisade with a gate.
    "camp": """
        ....#######.########
        ....#........##....#
        ....#.##F....##....#
        ...P#.##.F..F..F...#
        ..PP.......F.=..F..#
        ..PP.......F.=..F..#
        ...P#.##.F..F..F...#
        ....#.##F....##....#
        .~..#........##....#
        ..~.################
    """,
    # A nave between burial cells. What lies in them comes out on both sides, one at a time.
    "crypt": """
        ######################
        ####F.#.F##.F#.F######
        ####.F#F.##F.#F.######
        #####.##.##.##.#######
        #.PP.........=...#...#
        #.PP..=..=.....F...=F#
        #.PP..=..=.....F...=F#
        #.PP.........=...#...#
        #####.##.##.##.#######
        ####.F#F.##F.#F.######
        ####F.#.F##.F#.F######
        ######################
    """,
    # A gate to force, and archers on a wall 10 ft up that only two stairs lead to. Nobody
    # walks into the moat.
    "castle-courtyard": """
        ~########################~  b........................b
        ##..##################..##  ..22..................22..
        #.......=........=.......#  .222222222222222222222222.
        ~#.......F......F.......#~  b.2222222222222222222222.b
        ~##................==..##~  b..22................22..b
        ~##..<<..===FF.....==..##~  b..221...............22..b
        ~##........FFFF.==.....##~  b..22................22..b
        ~##.........FF.........##~  b..22................22..b
        ~##..==..F..##...F.>>..##~  b..22...............122..b
        ~##.........##.......=.##~  b..22................22..b
        ~##....=.......######..##~  b..22................22..b
        ~##............######..##~  b..22................22..b
        ~##......=.....######..##~  b..22................22..b
        ###...==.##....######..###  ...22................22...
        ###.....####..#######..###  ...22................22...
        ~###########..###########~  b........................b
        ~.##.~~~####PP####~~~.##.~  b....bbb..........bbb....b
        ...........PPPP...........  ..........................
    """,
    # A main deck between a quarterdeck 10 ft up, with two ladders to hold, and the bow.
    # Nobody walks into the sea around it.
    "ship-deck": """
        ~~~~~~~~~~~~~~~~~~~~~~~~~~  bbbbbbbbbbbbbbbbbbbbbbbbbb
        ~~~~#############~~~~~~~~~  bbbb.............bbbbbbbbb
        ~~###............###~~~~~~  bb...22.............bbbbbb
        ~#.....<<.==..==.=..##~~~~  b.222221..............bbbb
        ~#............==FF...##~~~  b.22222................bbb
        ~#..PP........FFFF.F.==#~~  b.22222.................bb
        ~#..=P.....#....FF#.===##~  b.22222..................b
        ~#..PP..........F......#~~  b.22222.................bb
        ~#...P........F....F.##~~~  b.22222................bbb
        ~#.....<<...=..==...##~~~~  b.222221..............bbbb
        ~~###............###~~~~~~  bb...22.............bbbbbb
        ~~~~#############~~~~~~~~~  bbbb.............bbbbbbbbb
        ~~~~~~~~~~~~~~~~~~~~~~~~~~  bbbbbbbbbbbbbbbbbbbbbbbbbb
    """,
    # A gorge nobody wades through: two bridges, one of them a single cell wide, and
    # archers who see across all of it.
    "gorge-bridge": """
        ..##.......~~~~~.=........  ...........ddddd..........
        ..##...=..~~~~~~.==.......  ..........dddddd..........
        ..........................  ..........................
        .........~~~~~~.....##....  .........dddddd...........
        ..........~~~~~.....##.##.  ..........ddddd...........
        ..........~~~~~...##...##.  ..........ddddd...........
        .......##.~~~~~...##.F....  ..........ddddd...........
        .......##.~~~~~~.=.FFFF...  ..........dddddd..........
        ......=............FFF....  ..........................
        ....PPP............FFF....  ..........................
        ....PPP....~~~~~.....##...  ...........ddddd..........
        ........=.~~~~~~..=.F##...  ..........dddddd..........
        ..........~~~~~~..===.....  ..........dddddd..........
        ....##....~~~~~~......=...  ..........dddddd..........
        ##..##...~~~~~~....##.....  .........dddddd...........
        ##.......~~~~~~....##.....  .........dddddd...........
    """,
    # A pit 10 ft deep with a ramp at each end, and two tunnels round it. The upper one looks
    # down into the pit.
    "mine": """
        ##################  ..................
        ####...........###  ..................
        #....##.#.###....#  ..................
        #.PP.##.....##.F.#  .......bbbbb......
        #.PP..<<.=F.>>FF.#  ......abbbbbba....
        #.PP.##F.=..##FF.#  .......bbbbb......
        #.PP.##..F.F##.F.#  .......bbbbb......
        #....###...##.F..#  ........bbb.......
        ##.##########FF.##  ..................
        ##...~~...=..F.###  ..................
        ##################  ..................
    """,
    # Mud that slows everyone, dry islands, and a winding firm path in plain view.
    "swamp": """
        ~~#~~~%~~~~#~~~~~%~~
        ~....~~~~%~~....~~~#
        ~.....~~#~~~.FF..~~~
        #~..PP.~~~....F=..~~
        ~~.PPP.....~~~.F..~~
        ~%.PP=.~~...~~~~..~%
        ~~..P.~~#~~....~~~~~
        ~#~~~~%~~~~~~.F.F~~#
        ~~~...~~~~%~..FF.F.~
        ~~.F...~~~~~~.=FF..~
        ~#~.F.~~#~~~~~~..~~~
        ~~~~~~~%~~~~~~%~~~#~
    """,
    # Four roofs joined by planks. Everyone sees across the streets 15 ft below, and one
    # stair leads down to them.
    "rooftops": """
        .......#..............  ........cc111111111111
        ...PP..........F..#...  ........cc111111111111
        ...PPP...>.=.F..=..F..  ..........111111111111
        ...PP.=....=...F...F..  ........cc111111111111
        #...P..#......F.......  ........cc111111111111
        ......................  ccc.cccccccccccc1ccccc
        ...........>>>..^.....  ccc.ccccccccba.c.ccccc
        ......=...#...F..=....  ........cc............
        .......=......F..=.F..  ........cc............
        ..#..........#........  ........cc............
        ....F........F...F....  ......................
        .....F=....=......#...  ........cc............
        ......................  ........cc............
    """,
    # Two ledges, each one cell wide, with a foul channel between them that slows whoever
    # steps down. Foes come out of the side tunnels.
    "sewer": """
        ##################  ..................
        ######F.##.F######  ..................
        ######.F##F.######  ..................
        #.PP..........F.F#  ..................
        #PP.~~~~^~~~~~..F#  ....aaaaaaaaaa....
        #PP.<~~~~~~~~>.F.#  ....aaaaaaaaaa....
        #PP.~~~~~v~~~~..F#  ....aaaaaaaaaa....
        #.PP..........F.F#  ..................
        ######.F##F.######  ..................
        ######F.##.F######  ..................
        ##################  ..................
    """,
    # Open sand with foes on every side and only pillars and low barriers to stand behind.
    "arena": """
        ####################
        #####....FF....#####
        ###..............###
        ##.....=....=.....##
        #.F..#........#..F.#
        #......=.PP.=......#
        #F......PPPP......F#
        #F......PPPP......F#
        #......=.PP.=......#
        #.F..#........#..F.#
        ##.....=....=.....##
        ###..............###
        #####....FF....#####
        ####################
    """,
    # A long hall with pillars for the guards and a throne 10 ft up. The foe named first has
    # the throne.
    "throne-room": """
        ###################  ...................
        #...#...=F=...#...#  .....222222222.....
        #.F.#.F.....F.#.F.#  .....222222222.....
        #.F....#^^^#....F.#  ........111........
        #.F.....^^^.....F.#  ...................
        #...#.F.....F.#...#  ...................
        #.F.............F.#  ...................
        #...#.........#...#  ...................
        #.................#  ...................
        #...#..=...=..#...#  ...................
        #.................#  ...................
        #......PPPPP......#  ...................
        #......PPPPP......#  ...................
        ########...########  ...................
    """,
    # A stair along the walls, two cells wide, from the floor of a tower to a landing 10 ft
    # up and a gallery 20 ft up.
    "tower-stairs": """
        #############  .............
        #.FF>>..F.F.#  .22223444444.
        #F.F>>.F.F..#  .22223444444.
        #.F.=.....F.#  .22.......44.
        #F.....#..F.#  .22.......44.
        #^^.........#  .11.......44.
        #^^..=......#  ..........44.
        #......=.=..#  ..........44.
        #...#.......#  .............
        #..PPP......#  .............
        #..PPP......#  .............
        #..PP.......#  .............
        #############  .............
    """,
    # A broken ring of walls on top of a hill, for the party to hold. Three ways lead up, and
    # the lower steps don't stand below the upper ones.
    "hilltop-ruin": """
        ..........................  ..........................
        .....................##...  ..........................
        .............=.......##...  ..........11111111........
        .~~........~=.......=.==..  .......111111111111.......
        .~~.........###...##.=....  .....111111122211111......
        .....=...###..##..##...##.  .....1111222222222111.....
        .....=...##.==..#......##.  ....11112222222222211.....
        FFF......#..P.P....<..<.F.  ....111222222222222111....
        FF.>..>....P.==P........F.  ....111222222222222211....
        FFF......#..P.P.~.......##  ....111222222222222111....
        ..........#...~.........##  ....111222222222222111....
        ..........##..##..........  .....1112222222221111.....
        ~~......~~.....~....~.~~..  .....111111222221111......
        ~~......~~...~^.....=.~~..  .......111111111111.......
        ...................~......  .........1111111..........
        .##.........^^............  ..........................
        .##.............~~..~~....  ..........................
        ............FF..~~..~~....  ..........................
    """,
    # An antechamber, and a hall of pillars where statues and two tombs guard a heap of gold.
    # Everybody goes through the same gap, 20 ft wide.
    "buried-temple": """
        ######################
        #.....####.........F.#
        #.PP..###.F.....##.=.#
        #.P...##..#..#..##..F#
        #.PP.........F.....F.#
        #.PP....==..F...==F~~#
        #.PP.......F....==.~~#
        #.PP.........F.....F.#
        #.P..~##..#..#..##...#
        #.PP~~###.F.....##.=.#
        #~~~~~####==....F....#
        ######################
    """,
    # A gorge with a single bridge, two cells wide. The foes wait among the rocks beyond it.
    "red-canyon": """
        ###....####..~~~~F.#####  .............dddd.......
        ##..=...##..~~~~..FFF###  ............dddd........
        #........#..~~~~......##  ............dddd........
        #..PP.......~~~~~.=.F..#  ............ddddd.......
        ...PP..=....~~~~~.=.....  ............ddddd.......
        ...PP.................F.  ........................
        ...PP.................F.  ........................
        ...PP..=...~~~~~..=.....  ...........ddddd........
        #..PP......~~~~~..=.F..#  ...........ddddd........
        #.........#.~~~~~..#..##  ............ddddd.......
        ##..=....##.~~~~..FFF###  ............dddd........
        ###....#####~~~~.F.#####  ............dddd........
    """,
    # A chasm, the one bridge over it, and a gate with barriers to shoot over behind it.
    "deep-gate": """
        #########~~~~~##########  .........ddddd..........
        #...=###~~~~~~###..=...#  ........dddddd..........
        #.....#.~~~~~~.##.....F#  ........dddddd..........
        #..PP...~~~~~~..=.=.F..#  ........dddddd..........
        #..PP...~~~~~~..=F.F...#  ........dddddd..........
        ...PP...............FF.#  ........................
        ...PP...............FF.#  ........................
        #..PP...~~~~~~..=F.F...#  ........dddddd..........
        #..PP...~~~~~~..=.=.F..#  ........dddddd..........
        #.....#.~~~~~~.##.....F#  ........dddddd..........
        #...=###~~~~~~###..=...#  ........dddddd..........
        #########~~~~~##########  .........ddddd..........
    """,
    # A floor of tiles between two halves of a lake. Whoever wades goes slowly round the pillars,
    # and webs hang beside the altar.
    "spider-temple": """
        ########################
        #######.F.F..F.F.#######
        ####....#~~..~~#....####
        ###.~~~.F~~..~~F.~~~.###
        ##.~~~~~#FF==FF#.~~~~.##
        #.~~~~~~~.F..F..~~~~~~.#
        #.~~~~~~........~~~~~~.#
        ##.~~~~~#.=..=.#~~~~~.##
        ###.~~~~.=....=.~~~~.###
        ####.=~~#=....=#~~=.####
        ######...PPPP....#######
        ########.PPPP.##########
        ########################
    """,
    # A pool that slows whoever wades, with dry ways round it on both sides, and the camp behind
    # it. The foes have the tents and the palms to step out from.
    "oasis-camp": """
        ##...~.....=............
        #...=...##..~....##.....
        ..~.....##.=..##.##F.F..
        .......##.....##..F.F##.
        .....####=~~~~...F...##.
        PP...##..~~~~~~=.==.....
        PP.......~~~~~~~....F...
        PP..=...~~~~~~~~...~....
        PP......=~~~~~~...F.==..
        .~##==....~~~~##....==F.
        ~~##..........##..==..F.
        ~~##~.=...=....##.F.##..
        .=~~..~.~......##.F.##..
        ...........=......~...F#
    """,
    # A street between two rows of flat roofs, with planks from roof to roof. The stair in the
    # north leads up at the party's end, the one in the south at the foes'.
    "bazaar-street": """
        ........=.==..=........F..  22222222222222222222222222
        ......^^..==F...~..==....=  222222112222222..222222222
        .==...^^.....==...===.==..  222222..2222222...........
        =.===...=======...===.....  ..........................
        ..===.......===........FFF  ..........................
        PPP.....##......##.....FFF  ..........................
        PPP.....##..##..##......FF  ..........................
        PPP.....##..##..##..##..FF  ..........................
        ...##...............##....  ..........................
        ...##...===.==........===.  ..........................
        ........======...===..===.  ..........................
        .........==....vv.==......  22222..22222222..222222222
        =....~.........vv...F.==..  22222..2222222211222222222
        .......=..............==..  22222222222222222222222222
    """,
    # A cavern with a mushroom three squares wide in its middle, which hides the two sides from
    # each other, and water in two corners.
    "mushroom-market": """
        ##########################
        #####......#####..##~~~###
        ###....##....###..##.~~.##
        ##.....##===............##
        ##.=.....====..===.......#
        #...##.........===..==FF.#
        #PP.##......###.FF....FF.#
        #PP.........###...==..FF.#
        #PP.....=...###...==F.FF.#
        #PP.............===.F....#
        ##....##.=====..===##..=.#
        ##.~~~##.===.......##...##
        ###.~~~~~..=##.........###
        #####.~~~~.#####.....#####
        ##########################
    """,
    # Graves on both sides of a path, and a chapel with a broken corner. The foes come from
    # the graves as well as out of the chapel.
    "graveyard": """
        ..........................
        .........############.....
        .#........##........#.....
        ...=.=.=..##..===.....##..
        ..........##....F.==~~##..
        .....~....##..===F........
        ...=.~.=..##..........###.
        .....FF...###..####...###.
        ....FFF..~.......~~=..###.
        .....FF.=~........=...F...
        ...F.....~~.....#.........
        ..........................
        .##.=.=.=........=.=.=.=..
        .##.......................
        ..........=..........F....
        ....=...=...PP...=.~.=.=..
        ............PP.....~....#.
        ............PP............
    """,
    # A yard between two houses, with fences, haystacks and a pond that all make a way longer.
    "farmstead": """
        ..........................
        ............#######.......
        ............#######.####..
        .....==.....#######.#####.
        ............#######~#####.
        ............#######~#####.
        ...............FF.~==.###.
        ..........==..FFF====.....
        .======..=.~F..FF...===...
        ...........~..=...F.......
        PPP.................F.F...
        PPP..........F..==========
        .##~......................
        .##~~~....................
        ..~~~~~...=====...........
        ..~~~~~.##=====##.........
        ........##.....##.........
        ....................~.....
    """,
    # A quay and two jetties. The water between them can be swum, slowly.
    "harbour": """
        ################..........
        ################...###....
        ####.###########..#####...
        ####.#####........######..
        ........==..F......#####..
        ..F....F.F....====...##...
        ...==.....###.==..=.......
        ....F.....###..F..==......
        ........=.########........
        .......F##~~~~~~~##.......
        ~~~~~.==~~~~~~~~~~~#..~~..
        ~~~~~F..~===~~~~~~~~#.~~..
        ~~~~~..F~~~~~~=...........
        ~===~.=.~~~~~~~...........
        ~~~~~.F..==..~~...........
        ~~~~~...F.F.=~~~~~~~~..PP.
        ~~~~~=.......~====~~~~.PP.
        ~~~~~~~~~~~~~~~~~~~~~~.PP.
    """,
    # A pass below a ledge 10 ft up, where archers stand and one steep path leads to.
    "snow-pass": """
        ##########################  ..........................
        ##########################  ..........................
        ############==############  ............22............
        ########...==.F....#######  ........22222222222.......
        ########...F~..##..#####..  ........22222222222.......
        ########..FFF####F........  ........22222222222.......
        ########..FFF##...##.=.F..  ........2222222222........
        #########.........##..F...  ...........2222...........
        ########..##^##...........  ............1.............
        ...###~~..##^##.#..##.~~..  ..........................
        ......~~...........##.~~.#  ..........................
        PP...=...##....~~~~.F..###  ..........................
        PP....##.##...~~~~~~~#####  ..........................
        PP....##.......~~~~~######  ..........................
        ...==...#.################  ..........................
        ##.####.##################  ..........................
        ##########################  ..........................
        ##########################  ..........................
    """,
    # Lava that nobody wades through, one way round it, and a hoard on a ledge 10 ft up.
    "dragon-lair": """
        #############~~###########  .............aa...........
        #############~~.....######  .............aa...........
        ##########....~......#####  ..............a..2222.....
        #########.=...~........###  ..............a..222222...
        ########...=..~...====..##  ..............a..2222222..
        ######...==..~~...======##  .............aa..2222222..
        ######..#==.#~....FF====##  .............a...2222222..
        ######.......~~...FF===..#  .............aa..2222222..
        ....##.....F..~~..FFF.==.#  ..............aa.2222222..
        PPP.......#....~..F..F==.#  ...............a..222222..
        PPP......=.......F.......#  ...................22222..
        #..###.#....#....#..^^...#  ....................11....
        ######...===F=......^^==##  ..........................
        #######..===..~~~~~~..==##  ..............aaaaaa......
        #########===..~~~~~~...###  ..............aaaaaa......
        ##########....~~~~....####  ..............aaaa........
        ##########################  ..........................
        ##########################  ..........................
    """,
    # A hall between two galleries 5 ft up. The shelves on them block sight.
    "library": """
        ########################  ........................
        ##==...####FF####...==##  ..1111............1111..
        #.........FFF..........#  .11111............11111.
        #.####=##.FFF..##...##.#  .11111............11111.
        #......##..=...##......#  .11111............11111.
        #...F=...........=.F...#  .11111............11111.
        #.##..<....==.......##.#  .11111............11111.
        #..........==....>.....#  .11111............11111.
        #...F.............=F...#  .11111............11111.
        #.##...===....===...##.#  .11111............11111.
        #......===....===......#  .11111............11111.
        #......................#  .11111............11111.
        ########......##########  ........................
        ########.##PP...########  ........................
        ########.##PP...########  ........................
        ########...PP...########  ........................
        ##########....##########  ........................
    """,
}


@dataclass(frozen=True)
class BattleMap:
    """A battlefield and the cells each side starts on, best first."""

    scene: GridScene
    party: tuple[str, ...]
    foes: tuple[str, ...]


def read_map(drawing: str) -> BattleMap:
    """The map a drawing shows, with the heights drawn beside it, if any."""
    rows, *beside = zip(*(line.split() for line in drawing.strip().splitlines()), strict=True)
    marked: dict[str, list[str]] = {
        mark: [] for mark in (WALL, LOW, ROUGH, LOW_IN_ROUGH, *_STEPS, _PARTY, _FOES)
    }
    for x, y, mark in _marks(rows):
        marked[mark].append(cell_id(x, y))
    return BattleMap(
        scene=GridScene(
            width=len(rows[0]),
            height=len(rows),
            blocked_cells=marked[WALL],
            cover_cells=dict.fromkeys(marked[LOW] + marked[LOW_IN_ROUGH], "half"),
            difficult_terrain_cells=marked[ROUGH] + marked[LOW_IN_ROUGH],
            elevation_ft={
                cell_id(x, y): 5 * (_HEIGHTS.index(mark) - _HEIGHTS.index(FLOOR))
                for heights in beside
                for x, y, mark in _marks(heights)
            },
            stairs=[
                (cell_id(x, y), cell_id(x + _STEPS[mark][0], y + _STEPS[mark][1]))
                for x, y, mark in _marks(rows)
                if mark in _STEPS
            ],
        ),
        party=_middle_first(marked[_PARTY]),
        foes=_middle_first(marked[_FOES]),
    )


def _marks(rows: Iterable[str]) -> Iterator[tuple[int, int, str]]:
    """Everything drawn on the plain floor, and where."""
    for y, row in enumerate(rows):
        for x, mark in enumerate(row):
            if mark != FLOOR:
                yield x, y, mark


def _middle_first(cells: list[str]) -> tuple[str, ...]:
    """A few creatures stand together, not strung out along the edge."""
    at = [parse_cell(cell) for cell in cells]
    x, y = (sum(axis) / len(at) for axis in zip(*at, strict=True))
    near = sorted(at, key=lambda c: (max(abs(c[0] - x), abs(c[1] - y)), c))
    return tuple(cell_id(*cell) for cell in near)


def battle_map(name: MapName, *, distance_ft: int) -> BattleMap:
    """A map of the library. Only the open field asks how far apart the sides are."""
    if name != "open-field":
        return read_map(_DRAWN[name])
    middle = (7, 8, 6, 9, 5, 10, 4, 11, 3, 12, 2, 13)
    return BattleMap(
        scene=GridScene(width=24, height=16),
        party=tuple(cell_id(5, row) for row in middle),
        foes=tuple(cell_id(5 + distance_ft // 5, row) for row in middle),
    )


def list_maps() -> str:
    """The maps to choose from, a line on each."""
    return "\n".join(f"- {name}: {about}" for name, about in _ABOUT.items())


def places(cells: tuple[str, ...], count: int) -> list[str]:
    """The best ``count`` start cells, from the top of the map down."""
    return sorted(cells[:count], key=lambda cell: parse_cell(cell)[::-1])


def span(of: str, numbers: Collection[int]) -> str:
    """ "columns 2 to 5"."""
    low, high = min(numbers), max(numbers)
    return f"{of} {low}" if low == high else f"{of}s {low} to {high}"


def draw(scene: GridScene, creatures: Mapping[str, str], *, whole: bool = True) -> list[str]:
    """The map as it stands, with a letter for each creature, by cell. Nothing
    for a field with nothing on it. When not ``whole``, a big map shows only the
    ground around the creatures.

    With thin walls each cell has a space after it, where a wall on its right side is
    drawn, and a row with walls below it has a line of its own for them. On ground of
    different heights a bare cell shows its height as a digit."""
    rough = set(scene.difficult_terrain_cells)
    things = {
        **dict.fromkeys(rough, ROUGH),
        **{cell: LOW_IN_ROUGH if cell in rough else LOW for cell in scene.cover_cells},
        **dict.fromkeys(scene.blocked_cells, WALL),
    }
    if not things and not scene.wall_segments and not scene.elevation_ft:
        return []
    steps = {low: _pointing(low, top) for low, top in scene.stairs}
    bare = _by_height(scene, things | steps)
    shown = bare | things | steps | dict(creatures)
    right, above = _thin(scene.wall_segments)
    gap = " " if scene.wall_segments else ""
    columns, rows = _part_shown(scene, () if whole else creatures)
    counted = [gap.join(str(x % 10) for x in columns)]
    if scene.width > _COUNTED_BY_ONES or len(columns) < scene.width:
        counted.insert(0, gap.join(str(x // 10 or " ") for x in columns).rstrip())
    lines = []
    for y in rows:
        if any((x, y) in above for x in columns):
            lines.append("   " + "".join("- " if (x, y) in above else "  " for x in columns))
        cells = (
            shown.get(cell_id(x, y), FLOOR) + ("|" if (x + 1, y) in right else gap) for x in columns
        )
        lines.append(f"{y:>2} {''.join(cells)}")
    marks = [f"{mark} {text}" for mark, text in _LEGEND.items() if mark in things.values()]
    if scene.wall_segments:
        marks.append("| and - thin walls between two cells")
    if steps:
        marks.append("^ v < > steps, pointing up")
    legend = [f"{'; '.join(marks)}."] if marks else []
    if bare:
        heights = {mark: scene.elevation_ft.get(cell, 0) for cell, mark in bare.items()}
        said = [f"{mark} is {level(ft)}" for mark, ft in sorted(heights.items())]
        legend.append(f"Heights: {', '.join([*said, *_unseen_heights(scene, things, bare)])}.")
    if len(columns) * len(rows) < scene.width * scene.height:
        legend.append(
            f"Shown is the part around everyone, of {scene.width} columns and {scene.height} rows. "
            "get_campaign shows the whole map."
        )
    return [*(f"   {line}" for line in counted), *(line.rstrip() for line in lines), *legend]


# Wider maps, and parts of one, number their columns by tens too.
_COUNTED_BY_ONES = 40
# A map of more cells is shown whole only when it is asked for: a reply has one whenever somebody
# moved. No built-in map has as many.
_BIG = 600
# Cells shown on each side of the creatures of a big map: as far as most walk in a turn.
_MARGIN = 6


def _part_shown(scene: GridScene, creatures: Iterable[str]) -> tuple[range, range]:
    """The columns and rows to draw: all, or for a big map those around the creatures."""
    at = [parse_cell(cell) for cell in creatures]
    sides = (scene.width, scene.height)
    if not at or scene.width * scene.height <= _BIG:
        return range(sides[0]), range(sides[1])
    columns, rows = (
        range(max(0, min(axis) - _MARGIN), min(side, max(axis) + _MARGIN + 1))
        for axis, side in zip(zip(*at, strict=True), sides, strict=True)
    )
    return columns, rows


def level(feet: int) -> str:
    """A height above or below the map's ground, in words."""
    return f"{abs(feet)} ft {'up' if feet > 0 else 'down'}" if feet else "0 ft"


def _pointing(low: str, top: str) -> str:
    """The arrow on a step, from its lower cell to the higher one."""
    (x, y), (to_x, to_y) = parse_cell(low), parse_cell(top)
    return next(mark for mark, way in _STEPS.items() if way == (to_x - x, to_y - y))


def _by_height(scene: GridScene, covered: Mapping[str, str]) -> dict[str, str]:
    """A digit for the height of each cell with nothing on it, in steps above the lowest
    of them, which stay plain floor. Nothing on level ground."""
    if not scene.elevation_ft:
        return {}
    feet = {cell: scene.elevation_ft.get(cell, 0) for cell in _cells(scene) if cell not in covered}
    lowest = min(feet.values(), default=0)
    return {
        cell: str((ft - lowest) // scene.cell_size_ft) if ft > lowest else FLOOR
        for cell, ft in feet.items()
    }


def _unseen_heights(
    scene: GridScene, things: Mapping[str, str], bare: Mapping[str, str]
) -> list[str]:
    """Where a patch of rough ground or low things lies whose height no bare cell beside
    it shows, such as the water of a canal."""
    said = []
    left = {cell for cell, mark in things.items() if mark != WALL}
    for start in _cells(scene):
        if start not in left:
            continue
        feet, patch, plain = scene.elevation_ft.get(start, 0), [start], False
        left.remove(start)
        for cell in patch:
            x, y = parse_cell(cell)
            for beside in (
                cell_id(x, y - 1),
                cell_id(x + 1, y),
                cell_id(x, y + 1),
                cell_id(x - 1, y),
            ):
                if scene.elevation_ft.get(beside, 0) != feet:
                    continue
                plain = plain or beside in bare
                if beside in left:
                    left.remove(beside)
                    patch.append(beside)
        if not plain:
            columns, rows = zip(*map(parse_cell, patch), strict=True)
            corners = [cell_id(min(columns), min(rows)), cell_id(max(columns), max(rows))]
            where = " to ".join(dict.fromkeys(corners))
            said.append(f"{things[start]} at {where} is {level(feet)}")
    return said


def _cells(scene: GridScene) -> Iterator[str]:
    return (cell_id(x, y) for y in range(scene.height) for x in range(scene.width))


def _thin(walls: list[WallSegment]) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """The cells with a thin wall on their left side, and those with one above them."""
    left, above = set(), set()
    for wall in walls:
        (x1, y1), (x2, y2) = sorted([(int(wall.x1), int(wall.y1)), (int(wall.x2), int(wall.y2))])
        left |= {(x1, y) for y in range(y1, y2)}
        above |= {(x, y1) for x in range(x1, x2)}
    return left, above


__all__ = [
    "BattleMap",
    "Look",
    "MapName",
    "battle_map",
    "draw",
    "level",
    "list_maps",
    "places",
    "read_map",
    "span",
]
