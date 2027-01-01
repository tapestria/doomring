# glitnir-mcp

The server of [Glitnir: RPG Tools](https://glitnir.tapestria.quest/), a rules
referee for AI chat apps over the [Model Context Protocol](https://modelcontextprotocol.io).
It is built on [Doomring](https://doomring.tapestria.quest/), the 5e rules engine for Python.
The assistant tells the story. This server rolls the dice, does the arithmetic, runs the
fights and remembers the characters between chats.

Today it holds rules lookup, dice, characters, campaigns, items, monsters, NPCs, battle maps,
fights, and the [story](#the-story) of a campaign. More tools are planned.

Glitnir is a hosted service, so there is nothing to install. The
[Play page](https://glitnir.tapestria.quest/play/) shows how to connect Claude and start a game.
The address is `https://mcp.tapestria.quest/mcp`. For now only Claude's own apps can sign in.
Rules questions and dice need no account.

[What changed](https://github.com/tapestria/doomring/blob/main/packages/glitnir-mcp/CHANGELOG.md).
Notes on working on the code are under [Development](#development).

## The tools

| Tool | What it does |
|------|--------------|
| `start_campaign` | Begins a campaign and returns its code. With the title of a [ready adventure](#ready-adventures) as the name, the adventure is in it |
| `plan_story` | Keeps a campaign's premise, acts and scenes, and gives each scene its notes when it begins: see [The story](#the-story) |
| `get_story` | Shows the game master's whole plan of the story |
| `list_campaigns` | Lists the campaigns of the player's account, the last played first |
| `get_campaign` | Shows the characters, the [NPCs](#npcs) and any fight in progress |
| `delete_campaign` | Deletes a campaign for good, after its exact name is given as a check |
| `add_character` | Builds a character in one call or question by question, and corrects or finishes one: see [Making a character](#making-a-character) |
| `level_up` | Gives a character its next level: see [Gaining a level](#gaining-a-level) |
| `search_srd` | Finds SRD entries by name or by what they are, rules such as cover, falling or grappling among them, and monsters by type and Challenge Rating |
| `get_srd_entry` | Reads an SRD entry in full |
| `roll_dice` | Rolls any dice, also several rolls in one call |
| `make_check` | Rolls a skill check, an ability check or a saving throw for heroes, NPCs and monsters, against a DC or another creature: see [Checks](#checks) |
| `change_hp` | Damages or heals a character or an NPC outside a fight |
| `cast_or_use` | Spends a spell slot, a charge, a potion, a use of Second Wind or points of Lay on Hands (`item` "Lay on Hands 10") outside a fight, and gives the rules text to apply. [Spells that last](#spells-that-last) go on the sheet, and `spell` "end Mage Armor" ends one |
| `change_inventory` | Adds and removes items and gold of characters and NPCs, puts on armor, attunes to magic items |
| `find_items` | Finds the SRD's items and [homebrew](#homebrew) by name or by what they do, and lists them by kind, rarity and price |
| `create_item` | Makes a new item |
| `find_monsters` | Finds the SRD's monsters and homebrew by name or by what they are, and lists them by type and Challenge Rating |
| `create_monster` | Makes a new monster from an SRD stat block |
| `save_npc` | Keeps or changes an [NPC](#npcs): a stat block with a name, an attitude and secrets |
| `remove_creation` | Removes a homebrew item, a homebrew monster or an NPC |
| `take_rest` | Gives a Short Rest or a Long Rest. NPCs take Long Rests only |
| `start_fight` | Starts a fight against SRD monsters, homebrew and NPCs, with allies at the party's side if there are any, on a [map](#maps) from the library or from `make_map` |
| `fight_action` | Takes one action for the character whose turn it is, on a creature or a place on the map: see [Places in a fight](#places-in-a-fight) |
| `end_fight` | Closes a fight that the foes flee or give up |
| `make_ruling` | Changes a creature by the assistant's own decision. A last resort: see [Rulings](#rulings) |

One more, `show_table`, is for [the card in the chat](#the-card-in-the-chat) alone.

Six more are for battle maps. The hosted service doesn't offer them yet:

| Tool | What it does |
|------|--------------|
| `make_map` | Draws a battle map from a setting or from your description, with a picture, a code and a link |
| `change_map` | Changes a map and gives it a new code. The old map stays |
| `get_map` | Shows a map again |
| `save_map` | Keeps a map in your library under a name |
| `find_maps` | Lists the maps in your library |
| `delete_map` | Deletes a map for good, with its link |

Anyone with a map's link can look at it.

The server plays the monsters, their Legendary Actions and death saves. It asks for an
action only when a player has something to choose.

## The story

A campaign can keep what it is about, so that each new scene is drawn from the same ground, also in a
later chat. The server writes none of it: the assistant does, and the server keeps it, checks its
length and hands it back when it is needed.

| Part | What it holds | Who may read it |
|---|---|---|
| Premise | The place, the trouble, the mood, what stays out | players |
| Truth | What is really going on, who wants what, and what they do next if nobody stops them | game master |
| Palette | The kinds of foes, people, places and rewards that belong here | game master |
| Ties | What ties each hero to it | game master |
| Acts | From the present one on: the question each answers, and how it can end | game master |
| Scenes | The ones planned ahead, by name, six at most, with notes of up to 1,200 characters each | game master |
| What happened | What came of each scene, and what an ended act changed for good | players |

`plan_story` writes. It changes what is given and leaves the rest. With `now` it begins a scene and
replies with all that the scene draws on: its notes, the secrets of the people named in it, the
premise, the act, the truth, the palette, the ties and the last things that happened. A scene that
nobody planned gets the same. A scene that was left or played keeps its notes, and `now` with its name
brings it back. `act_ends` closes an act and hands over what the next one is drawn from. The players
read what it says. `acts` with one empty text takes all acts out.

`get_story` only reads: the whole plan, for a chat that goes on with the game. `get_campaign` shows
the players' part alone.

A reply that holds secrets says first that it is for the game master alone. Nothing is locked:
whoever unfolds a tool call in their chat app can read what was sent and what came back.

### Ready adventures

A ready adventure is a premise that comes filled in, with its act, its scenes, people with secrets,
fights on the built-in maps sized to the party, and four finished heroes, for one evening. There are
three:

| Title | Level | Mood | About |
|---|---|---|---|
| No Rings at Pennyford | 1 | light | The rings are gone an hour before a wedding |
| The Quiet Guests of Eelwick | 2 | eerie | The drowned walk home at dusk and sit down to supper |
| No Light on Tarrow Pass | 3 | bold | Two hundred travellers on a snowy pass, and the guiding fire is out |

`start_campaign` with the title as `name` begins it, and so does `plan_story` with the title as
`premise` in a campaign that exists, once no other story has a scene, an act or scenes ahead there.
It is copied into the campaign, and from then on every part of it can change. Its people join the
campaign when a scene of theirs begins, or sooner when `save_npc`, `start_fight` or a scene of the
table's own names them. `get_story` shows those still to come, with their secrets. Should somebody
who would fight be dead or gone, another of their kind stands in their place, and a helper stays away.
While the story lasts and its palette says that nobody dies for good, a fight that ends with a hero
or one of its people dead says how to bring them back.

In such a campaign, `add_character` with only the name or first name of a ready hero brings the
finished sheet: Hild Stonehand (fighter), Pim Larkfoot (rogue), Oda Quill (cleric) or Ilven Farrow
(wizard). After its last scene the adventure goes on as an ordinary story.

### An example of a premise

Part of "No Rings at Pennyford", as `plan_story` would take it. It gives the whole secret away.

> `premise`: A wedding at the inn of Pennyford, between two families who can't stand each other.
> The priest is due before dark, and the ring box is empty.
>
> `truth`: Hobart Vane, the groom's uncle, pawned the two family rings in spring to pay his debts,
> and had copies made of brass. A goldsmith is among the guests and would know them. So he paid
> Corvin Pell to make the copies vanish, and Corvin sent kobolds up through the drains. Their
> chief, Button, has seen that the rings are brass and feels cheated. Corvin has bought the real
> ones from the pawnbroker and means to sell them to Hobart a second time. The groom is Wilm Vane,
> and he knows nothing. Hobart isn't the only one who has bought brass from Corvin.
>
> `palette`: Small people with small sins, wet boots, goose, brass that passes for gold. Foes give
> up when half of them are down. Nobody dies for good. Every scene can be won by talking, by a
> trick or by a fight. Rewards: favors, a good meal, 25 GP. Rings, slip and goose need no tool:
> tell them.
>
> `acts`: Do two families become one today? It ends with a wedding, with whatever rings there are.
>
> `scenes, "The drains"`: Two ledges, foul water, and Button on a barrel with the brass rings on
> his claws. He bites one and shows the dent. He is more insulted than dangerous, and he has
> noticed the smell of goose. In a fight, the heroes can use knock_out to take Button alive. Talked
> round, or knocked out and woken, he tells that Corvin Pell sent him and waits on the roofs. If he
> is dead, a note in his waistcoat says: the tannery roof, bring them all, C. If the heroes lose,
> the kobolds take 10 GP and leave them tied up badly, the brass rings in the water and wet claw
> prints up to the roofs.

The stories are TOML files in `src/glitnir_mcp/stories/`. After a release, a story's file, title,
people and heroes keep their names. A corrected sentence reaches only stories begun later.
`scripts/play_adventures.py` plays an adventure's fights many times over and counts how often it is
finished and how often a hero dies.

## Reactions

A character who has one of these ready is asked at the moment it matters, in the middle of
a monster's turn if need be. The fight stops there, and the reply says what happens, what the
Reaction would do and what it costs. The player decides, and `fight_action` with `react` or
`no_reaction` goes on from exactly that point. Where everyone stands is in the reply before, or in this
one when the fight begins with it, and `get_campaign` shows it at any time.

| Reaction | When the fight asks |
|----------|---------------------|
| Shield | An attack roll has hit, and 5 more Armor Class would make it a miss. Not for a natural 20, or a roll that hits anyway. Also when Magic Missile is cast at the character |
| Counterspell | A foe within 60 feet that the character can see casts a spell, on its turn or as a Legendary Action. The question names the spell |
| Deflect Attacks (Monk 3) | An attack has hit, and part of its damage is Bludgeoning, Piercing or Slashing. From level 13 (Deflect Energy) of any type. When nothing is left of the damage, the fight asks again whether to throw it back for a Focus Point: `react` alone means the attacker, and `targets` can name another creature the question lists |
| Uncanny Dodge (Rogue 5) | An attack of somebody the character can see has hit. `react` halves its damage, rounded down |
| Superior Hunter's Defense (Hunter 15) | Damage is about to land that the character has no Resistance to. `react` gives the Resistance until the turn ends, for one type: the one that deals the most |
| Stone's Endurance (Goliath) | Damage of any kind is about to land, and a use is left. Not for damage dealt with [`make_ruling`](#rulings) |

Nobody is asked who has no slot, free cast or use left, has used the Reaction or is Incapacitated,
nor about a spell in another shape or while raging. Nor does anyone counter a cast that takes "no
spell components", such as a Vampire's Charm. While a question is open the fight takes no other
action and no [rulings](#rulings), but `end_fight` can close it. The question is part of the saved
fight, so it can wait for days.

Opportunity Attacks are made for you when a foe leaves a character's reach, and use up the Reaction. To
keep it for one of the above, say `no_reaction` while no question is open: that character makes no
Opportunity Attacks until `react` allows them again. Both cost nothing, at any time and on anybody's
turn, with the character's name in `character`. The start of a fight says so for a character who has
one of these Reactions, and so does the reply in which an Opportunity Attack took it.

Hellish Rebuke is cast on the caster's own next turn instead of at once.

## Held by a grapple or a spell

`fight_action` with `escape_grapple` takes the action against a grapple, and against a spell whose
text gives one: Web, Entangle, Black Tentacles, Ensnaring Strike, Maze and a few more. The reply names
what holds the character, the check and its DC. `help` next to a companion wakes them from Sleep,
Eyebite or Hypnotic Pattern. Who is on fire puts the flames out with `escape_grapple` too, and ends up
Prone, or somebody beside them does it with `help`. Where there are several to choose from, `option` says
which to end: "grapple", "flames" or the spell. On somebody dying `help` stabilizes, and with "flames" it
puts the fire out, as the flames cost them a failed death save on each of their turns.

A spell's saves come by themselves when its text asks for them: at the
end of each turn for Hold Person, after damage for Dominate Person.

## Class features in a fight

A class feature is used with `use_feature`, or counts by itself, such as Sneak Attack. A few have
their own way:

| Feature | How |
|---|---|
| Patient Defense, Step of the Wind | `use_feature`. Free, or with `option` "Focus Point" for the stronger form |
| Steady Aim | `use_feature`, before moving. Advantage on the next attack roll, and no movement this turn |
| Reckless Attack | `attack` with it as `feature`, for the first attack of the turn |
| Brutal Strike | `attack` with it as `feature` and its effect as `option`: with the first attack, which is then a Reckless Attack too, or a later one of that turn. From level 17 `option` can name two effects. `cell` is where to follow a Forceful Blow, on the straight line to whom it pushed |
| Frenzy | By itself, after a Reckless Attack while raging |
| Sacred Weapon | `use_feature` with the `weapon`, before the attack. Then `damage_type` "radiant" with an attack deals that |
| Quickened Spell | `cast_spell` with it as `feature`. The spell takes the Bonus Action and 2 Sorcery Points |
| Stunning Strike | `use_feature` on the creature just hit |
| Open Hand Technique | `use_feature` with `option` Addle, Push or Topple, on the creature that a strike of Flurry of Blows just hit |
| Divine Strike, Primal Strike | By itself, once a turn. `damage_type` with the attack chooses what it deals |
| Relentless Endurance, Relentless Rage | By itself, when a fall to 0 Hit Points comes and a use is left |
| Turn Undead | `use_feature`. Every Undead foe within 30 ft, or those in `targets`, or all but those in `spare`. Sear Undead's damage comes with it |

The replies say what each gave and what it left to spend, and after a hit that Stunning Strike or Open
Hand Technique is open. Any later damage ends Turn Undead, so allies that the server plays leave the
turned alone, and nobody on the Cleric's side takes an Opportunity Attack on one. The damage of Spirit
Guardians ends it too: name the turned in `spare` when it is cast, together with the friends it should
spare, or keep away from them. What isn't played of these features is under [What isn't
covered](#what-isnt-covered).

## Spells that last

A spell of an hour or longer can be cast before a fight, or in one, and counts in every fight after it
until it ends:

| Spell | What counts |
| --- | --- |
| Aid | the higher Hit Point maximum, and as many Hit Points at once |
| Barkskin | an Armor Class of 17 at least |
| Death Ward | the first drop to 0 Hit Points leaves 1, and the spell ends, in a fight and with `change_hp` |
| Longstrider | 10 feet more Speed |
| Mage Armor | Armor Class 13 plus Dexterity, and on top of it a Shield, for those trained with one, and magic such as a Cloak of Protection |
| Protection from Energy | Resistance to the damage type that was chosen |
| Protection from Poison | Resistance to Poison damage. The Advantage on saves against being Poisoned is the table's to count |
| Stoneskin | Resistance to Bludgeoning, Piercing and Slashing damage |

- `cast_or_use` takes whom it is on with the name: `spell` "Aid on Brom, Mira and Mother Hild", or
  "Protection from Energy (fire) on Brom". Without a name it is on everybody when it is enough for
  all, and else the server asks and spends nothing. NPCs can have these spells too.
- The sheet shows the numbers, `get_campaign` lists what is on whom, and the start of a fight says
  what came in.
- The server keeps no clock. A Short Rest of the heroes takes one hour off every such spell, and a
  Long Rest ends them all. `spell` "end Aid", or "end Aid on Brom", ends one before, for any reason in
  the story. Putting on armor ends Mage Armor. Cast again, also in a fight, a spell has its hours anew.
- The same spell twice on somebody counts once. The better one stays, and of two alike the newer. The
  other is gone and doesn't come back when the first ends.
- In a fight a caster lets go of a spell they concentrate on, with `drop_concentration`. Nothing ends
  the others there: for a Dispel Magic call `end_fight`, then "end Aid on Brom", and `start_fight`
  with those who are left.
- Stoneskin and Protection from Energy need Concentration. Another such spell of the same caster ends
  them, and so does falling to 0 Hit Points. A fight rolls the saves after damage, also when the
  creature that has the spell isn't there. After damage outside one, `change_hp` says which save to
  roll, and "end concentration" records that it failed.
- Hex and Hunter's Mark move to a new creature when theirs falls to 0 Hit Points: `cast_spell` on the next
  one takes the Bonus Action and no slot. Hunter's Mark moves at once, Hex from the caster's next turn on.
  The line of the turn says so.
- Every other spell ends with the fight it was cast in, or is the table's to remember. Hex and Hunter's
  Mark need a creature of the fight, [`make_ruling`](#rulings) can make somebody Invisible, and of
  Foresight and Warding Bond the rules engine plays only a part.

## What a hit does besides damage

When the text of a monster's attack or save gives a condition, the fight applies it with the
limits the text sets: a Wolf's Bite knocks a Medium or smaller target Prone, a Crocodile's holds it
with an escape DC of 12, a Wyvern's Sting poisons until the wyvern's next turn, and a Basilisk's gaze
turns to stone whoever fails a second saving throw. Immunities count, except those from a Periapt of
Proof against Poison, a Berserker's Mindless Rage or a Paladin's Aura of Courage, which are the
assistant's to apply. What lasts for a time ends by itself. The Dwarf, Elf and Halfling traits against
Poisoned, Charmed and Frightened give Advantage on the saving throws. A homebrew monster keeps what the
attacks of its base do.

The rules choose what a monster does, by the numbers of its stat block: its Multiattack, or an ability
that is worth more just then. It breathes when that catches enough, shoots at who is far and hits who
is near, and uses an action for its condition while the target lacks it. Few actions are never used;
what only heals, protects or moves is one kind of them.

Of the heroes it can harm this turn, a monster goes for the one with the fewest Hit Points, and only
when it can harm nobody does it walk towards one farther off. So whoever stands in the only door or
in a corridor is fought. A monster that can throw or shoot may still aim past them at somebody weaker,
with Disadvantage. A monster that can harm nobody because a grapple or a spell holds it tries to escape.

No monster changes its form in a fight. A lycanthrope such as the Werewolf fights as its hybrid, which
can use all its actions, at the size and the Speed of its stat block; the faster Speed of its beast form
is for the assistant to tell. Others, such as the Imp or the Vampire, keep their true form.

Conditions aren't kept outside a fight. When one ends, the reply names those a character or an NPC
still has, and what becomes of someone Petrified is the story's.

The rest of such a text stays the assistant's, and the reply quotes it when the hit lands: a charge
("if the boar moved 20+ feet straight toward it"), a push, being swallowed, a web, a curse. The
[capability matrix](https://doomring.tapestria.quest/capabilities/#monsters) has the numbers.

## Checks

`make_check` rolls for anyone with a sheet or a stat block: a hero, an SRD monster or a homebrew
one. Several names roll one check each, and one who can't, being dead or out, doesn't stop
the others. The numbers include proficiency, magic items, features such as Reliable Talent or Danger
Sense, and armor. The reply names the bonuses it counted. A skill can go with another ability, such as
Strength with Intimidation.

The DC is a number the assistant chooses, or comes from another creature with `against`:

| `against_with` | The DC | For |
|---|---|---|
| `passive perception` | 10 plus the Perception modifier, and 5 more or less for Advantage or Disadvantage | Stealth. Hiding also takes a total of 15 or more. A watcher whose score is equal to the total or higher finds the one who hides. A Cloak of Elvenkind counts for both sides |
| `influence` | 15, or the monster's Intelligence score if that is higher | Deception, Intimidation, Performance, Persuasion and Animal Handling. A Friendly monster gives Advantage, a Hostile one Disadvantage: the assistant says so, and for an [NPC](#npcs) it is counted |
| `grapple` | 8 plus the Strength modifier and Proficiency Bonus. For a check to escape a monster whose attack grapples, the escape DC of that attack | A saving throw against a grapple or shove, or a check to escape |
| `spell` | The spell save DC | A saving throw against a spell |
| A skill or an ability | What the other side rolls | A contest, or a search for someone who hides now. Someone who hid before has a DC already: the total of their Stealth check, given as `dc` |

- SRD 5.2 has no opposed checks. In a contest the other side's total counts as the DC, so a tie is a
  success for the one the check is for. The reply says that this is the game master's call.
- When several roll against a creature, the reply counts who succeeds, and the game master decides what
  that means for the group.
- In a fight, a name means the creature in the fight with that name, then the SRD's own, and only then a
  creature with the word in its name: `wolf` is not the Dire Wolf.
- In a fight, conditions, Exhaustion, spells such as Bless or Guidance and a Wild Shape count too.
  `fight_action` hides, grapples, shoves and casts, because it also applies what follows, so
  `make_check` sends those there. A monster can hide with `make_check`, as `fight_action` is for the
  players' side. The Influence, Search and Study actions are only named in the reply: the check doesn't
  take them off the turn.
- Outside a fight, the server keeps Hit Points but no conditions and no Exhaustion. The assistant gives
  those as `disadvantage`, or counts them itself. Dice that a spell adds, such as Guidance, go in
  `bonus`: "1d4".
- What hangs on the scene is not counted, and the reply quotes it: a trait such as Sunlight Sensitivity,
  an item such as Eyes of the Eagle, and outside a fight a paladin's Aura of Protection for allies. In a
  fight, the aura counts for the allies within its reach.
- A sheet has no tool proficiencies. For a tool, `roll_dice` rolls the d20 with its bonus.

## Search by meaning

`search_srd`, `find_items` and `find_monsters` go by the words of an entry, and put misspelled names
right. They also go by what a search means, so that "fix a broken vase" finds Mending and "a blade
that burns" finds the Flame Tongue. A small language model does this on the server, so no search
leaves it.

The SRD and the model are in English, so a search in another language finds little. The tools say
that searches match English words. Homebrew is found by the name it was given.

Both ways count together, and an exact name always comes first. An entry that has none of the words
is marked. When no entry has any word of the search as it was written, the reply says that its list is
a guess. It also says so when no entry has all of the words: the SRD
may not have what was asked for.

`find_items` and `find_monsters` show the names that fit first. When there are none, they say so and list what
comes nearest. When even that looks like a guess, the reply says that nothing fits before it suggests
making a new item or monster.

## Maps

`start_fight` takes the map closest to the scene. Called without `map`, it starts nothing and
rolls nothing: it answers with the maps and a line on each, for the assistant to choose from and call
again. A name that no map has is refused with the same lines.

| Map | The place |
|---|---|
| `open-field` | Flat and empty, no cover. `distance_ft` sets how far apart. |
| `forest-road` | A road between trees and brush, foes waiting on both sides. |
| `river-crossing` | A slow river to wade, or a 10 ft bridge to hold. |
| `cave` | Two cave chambers, a narrow way between, a slow way round. |
| `dungeon-rooms` | Two stone rooms, a narrow corridor and two doorways to hold. |
| `temple-hall` | A wide hall with pillars, a low altar and some rubble. |
| `tavern` | Tables and a counter for cover, a kitchen with two doorways. |
| `town-street` | A street between houses, 10 ft alleys, a cart and a stall. |
| `camp` | A palisaded camp: a narrow gate, then tents that block sight. |
| `crypt` | A long nave with low tombs; foes come from narrow side cells. |
| `castle-courtyard` | A gate to force, two stairs up to a 10 ft wall. |
| `ship-deck` | At sea, the party holds a 10 ft deck with two ladders. |
| `gorge-bridge` | Uncrossable gorge, bridges 5 and 10 ft wide, clear lines of fire. |
| `mine` | Tight tunnels round a 10 ft pit with a ramp each end. |
| `swamp` | Mostly slow mud, dry islands, low cover, one winding path. |
| `rooftops` | Four roofs joined by planks, streets 15 ft below, one stair. |
| `sewer` | Two 5 ft wide ledges, a slow sunken channel, side tunnels. |
| `arena` | Large open sand ringed by foes, only pillars and low barriers. |
| `throne-room` | Pillared hall, throne 10 ft up for the first monster named. |
| `tower-stairs` | Stairs round a tower's walls, up to a gallery 20 ft high. |
| `hilltop-ruin` | The party holds broken walls 10 ft up, three ways in. |
| `buried-temple` | Under desert sand: an antechamber, then a hall of pillars and tombs. |
| `red-canyon` | One 10 ft bridge over a deep desert gorge, rocks for cover. |
| `deep-gate` | An underground city's gate: foes hold it behind one 10 ft bridge. |
| `spider-temple` | Webbed temple on a causeway, with slow black water on both sides. |
| `oasis-camp` | A desert camp behind a slow pool, palms and tents for hiding. |
| `bazaar-street` | Long market street full of stalls, two stairs to 10 ft roofs. |
| `mushroom-market` | An underground market: giant mushrooms block sight, stalls give cover. |
| `graveyard` | Night among gravestones, foes from the tombs, a broken chapel to hold. |
| `farmstead` | A farmyard between houses: haystacks, fences, a pond, several ways round. |
| `harbour` | Quay and jetties over slow deep water, crates and boats for cover. |
| `snow-pass` | A snowy pass under a 10 ft ledge with one path up. |
| `dragon-lair` | Lava nobody can cross, and a hoard on a 10 ft ledge. |
| `library` | Reading hall between two 5 ft galleries, bookshelves that block sight. |

Walls block movement and sight. Low things such as tables give half cover, and rough ground costs
double movement. Monsters find their way round. A reply in a fight draws the map when somebody moved or
joined and as a round begins, with a capital letter for each hero and ally and a small one for each
foe. The list below it says in every reply where everyone stands, and who is on rough ground, because
the letter hides it. `get_campaign` always draws the whole map.

`start_fight` also takes the code or link of a map from `make_map`. Then:

- Walls and solid things such as pillars and trees block movement and sight. So do the thin walls
  between two rooms, which the reply draws as `|` and `-`.
- Doors, gates and arches stand open.
- Low furniture such as tables and beds gives half cover and can be crossed. Where it stands in water
  the reply draws it as `%`.
- Water, rubble, bushes, webs, lava and campfires cost double movement. Their harm isn't played.
- Light and traps aren't played either. `make_ruling` covers those.

Some built-in maps have ground at different heights, and one from `make_map` can have it too, such as
a tower, a gallery or a canal:

- The drawing counts steps of 5 ft up from the lowest bare ground, which is `.`, then `1`, `2` and so on.
  `^`, `v`, `<` and `>` are steps and point up. A line below it gives the heights in feet, and the
  lines of the creatures say who stands how high.
- Everyone goes up and down by the steps only. When an edge is in the way, the reply names the steps
  and how far it is by them. A push stops at the edge, and the reply says so.
- Height counts as distance: someone 10 ft up right beside you is 10 ft away. Higher ground hides
  what lies behind it, and gives no bonus, as in the SRD.
- Climbing, jumping down, falling and flying aren't played. `make_ruling` can deal the damage of a
  fall.

A map can have 2,500 squares, and 60 on a side. One of more than 600 is drawn whole when the fight
starts and in `get_campaign`, and otherwise only 30 feet around the creatures.

Everyone starts where the map's picture shows their letter. A fight keeps its map even when the map is
deleted later.

### The page of a fight

On the hosted server, `start_fight` and `get_campaign` end with a link for the players. The page
behind it draws the map in color and follows the fight by itself, on a phone too:

- It shows the campaign's name, the round, whose turn it is, and everyone with the letter the chat
  uses, their place, health and conditions. Heroes and allies have their Hit Points as a number, foes
  only words such as "hurt" and "Bloodied". The ground that a spell such as Web, Entangle or
  Moonbeam has changed is marked for as long as it lasts, the ground around a caster of Spirit
  Guardians too, and a Spiritual Weapon on its square.
- A foe that no hero can see isn't there at all: one behind a wall, one that is Invisible, or any while
  the heroes are Blinded or down. What only an ally sees doesn't count. The engine decides that, as it
  does for spells.
  The assistant's replies still name every foe, so whoever plays and wants a surprise looks at the
  page and not at the list in the chat.
- Squares that no hero can see now lie under a light shade with fine dots, and the ground still shows
  through. It follows the heroes with each action, and the legend says what it is. It comes from the
  heroes and the ground alone, so it tells nothing of who stands there. The ground itself is no
  secret: the chat has the whole map. A bright square isn't always a safe one, as an Invisible foe can
  stand on it. The page doesn't know of a Fog Cloud or a Darkness, which the table plays, so those
  squares stay bright.
- Of a bigger map than 26 squares on a side, and of the open field, it shows the part around the
  creatures and spells it shows.
- Where the server has a picture for it, a ready adventure can show its maps in another look: the
  bridge and the ruin of "No Light on Tarrow Pass" lie under snow. It is only for the eye: no snow,
  light or weather on a picture changes a rule, and the page says so.
- A campaign keeps its link. After a fight the page says that it is over, and shows the next one when
  that starts.
- In a narrow window the map keeps its squares large enough to see and scrolls sideways in its own
  box. It starts at whoever has the turn and goes along with the turns. After you scroll it, it
  stays where you put it until the first turn that begins some seconds after you stop. The numbers
  of the rows stay in view.

**Each creature is a token**, on the map and in the list beside it: round and blue for the heroes'
side, square and red for the foes, with its picture and, in the corner, the letter the chat uses. A
large creature is drawn larger, upward, though it takes one square. A bar shows who is hurt, for
foes in two steps only. Whoever is down lies and has an empty bar with a red edge, and the dead are
gray and struck through. The corners of the square of whoever acts are yellow, and a "?" marks
whoever is asked about a Reaction. No picture hides a letter, a bar or these marks.

**Creatures have small pictures**, put together by the server from small tiles that come with it:
public-domain game tiles, and the project's own pictures where those have nothing that fits. The
project's own were painted before release with an image model and reduced to tiles by code. The
running server calls no image model, and sends nothing to any other service to make a picture. A
creature that has no honest picture keeps its letter.

- Every monster of the SRD has a picture, always the same one. Some are only close: an Ankheg is
  drawn as a beetle.
- A homebrew monster gets one when it is made, from its name, its type and the SRD monster it starts
  from, and keeps it: a Lava Toad is a toad, washed red.
- A hero is drawn from the sheet: species, class, the armor worn, a Shield and the first weapon.
  A Druid in bear form is a bear, and a summoned creature looks like its stat block.
- An NPC who isn't a humanoid has a picture only when the name or the description that the party knows
  says what the creature is. "Old Tom" with the stat block of a vampire stays a letter, so a bare
  letter tells that he is no ordinary person. A humanoid NPC is drawn by the stat block, so a spy
  or a cultist looks like one.
- A homebrew monster that isn't a humanoid is likewise drawn as the SRD monster it starts from only
  when its name or description names that monster. Else its name, type and size decide, or it keeps
  its letter.

**A fight leaves traces on the map.** A creature that is Bloodied by a hit, or falls, leaves some
blood where it stands. Whoever doesn't bleed leaves something else, by its type: bone chips, dust,
rubble, embers, a puddle, slime or leaves. An area of Fire damage, such as a Fireball or a dragon's
breath, leaves the squares it filled scorched, as one patch. Cold leaves frost, Acid pits, Lightning
one jagged burn along its line and Necrotic thin ash. All of it is drawn by the server's own code, lies on the ground below the grid
and the tokens, and changes no rule.

- It is only for the eye. It lies on a picture of a map too, and the legend says what it is and
  names the kinds that are on the map.
- An area's mark fades as the rounds pass.
- Only the newest stays: 6 areas, and 24 squares with what creatures left, where the fallen stay
  before the hurt. A newer area covers an older one.
- Nothing shows that no hero could see when it happened: nothing from an unseen creature, none of
  its areas, and no square of an area that was out of sight. Such a trace never turns up later.
  Where the type of an area's damage is chosen as it is used, only what it did to those on the page
  tells the type, and a Dragonborn's breath takes it from the ancestry.
- What a creature leaves tells no more than its picture does: an NPC or a homebrew monster whose
  picture doesn't say what it is bleeds like anybody.
- Nothing of it is saved. It comes from the record of the fight, so every viewer sees the same,
  also after a restart.

**The page is private at first.** It opens only for the player whose campaign it is, after signing in
there with the account they chose when they connected Glitnir to the chat. The browser stays signed in
for 30 days, or until "Sign out" at the foot of the page. Everyone else is told that the map is private,
and nothing of the campaign, not even its name.

To let the others at the table watch, the player presses **Let anyone with the link watch** on the
page. Then everyone who has the link sees it, without an account, and a page that a friend has open
already shows the map a few seconds later. **Make it private again** takes it back as quickly. It
counts for all fights of the campaign.

Whoever watches sees what the page shows and nothing else: no Armor Class, no Hit Points of foes, no
stat blocks, secrets, rulings, campaign code or account. The link can't be used to play. It ends when
the campaign or the account is deleted.

### The card in the chat

An app that shows [MCP Apps](https://modelcontextprotocol.io/extensions/apps) has the fight in the chat
itself: a card with the map, and a tab with the sheet of each hero. Other apps show the text and the link
alone.

- It opens when a fight starts, when a turn has ended and with `get_campaign`. After any other
  `fight_action` it is one line, which opens when it is pressed. In a chat that is opened again, only the
  newest opens by itself.
- It tells what the page tells: no foe that the heroes can't see, and nothing of the game master's.
- It is to look at. What a hero does is said in the chat.
- It is one HTML file, the resource `ui://glitnir/table.html`. It gets what it shows from the tool
  `show_table`, which is marked for the card alone, and loads nothing but the maps' pictures from this
  server's own address.

## Places in a fight

`fight_action` takes a `cell`, column and row, for what goes to a place:

- **Moving.** The character walks there.
- **An area.** A Fireball or a Web lands on the cell, which must be in range with a clear path to it. A
  cone, a line or a cube that starts at the caster is aimed so that it covers the cell, in one of eight
  directions. An area can also be aimed at a creature in `targets`. When it would miss a creature that
  `targets` names, or the cell, nothing is cast, and the reply says what is out of its reach. A cloud
  that the engine works out nothing for, such as Silence or Fog Cloud, takes a cell and no `targets`;
  the reply gives its text to apply.
- **An area that stays.** Web, Entangle, Grease, Ice Storm, Sleet Storm, Spike Growth, Moonbeam, Insect
  Plague, Black Tentacles and Cloudkill keep their ground while they last. Where the text says so it
  is Difficult Terrain, and whoever comes in, walks there, or starts or ends a turn there saves or is
  hurt, without a call for it. Each reply says which squares it covers and who is in it. Where two of
  one spell overlap, the stronger or newer one counts. Whom an Evoker spares stays spared until the
  spell ends. Webs don't hold a Giant Spider or slow it, nor does ice slow a White Dragon. A flying
  creature is caught like any other, as nobody is above the ground here: [`make_ruling`](#rulings)
  can free or heal one that shouldn't have been.
- **An area around the caster.** Spirit Guardians needs neither a cell nor `targets`: it moves with its
  caster while they concentrate, and catches who comes near. `spare` names the creatures it leaves
  alone, and without it the caster's own side is spared. The same goes for an item that casts it.
- **A teleport.** Misty Step, Dimension Door, the Goliath's Cloud's Jaunt and a Cape of the Mountebank
  move the character to the cell, if it is free, in range and, for all but Dimension Door, in sight.
  Nobody gets an Opportunity Attack. Dimension Door takes along a friend within 5 feet, named in
  `targets`. A cell further down that no steps lead to, such as one in a chasm, is refused: nobody
  could walk out of it again.

`preview` says whom an area would catch, friends and the caster included, and spends nothing. It is
refused when the cast itself would be. The reply to the real cast names everyone too.

`spare` leaves friends out of an area that lets its caster choose, such as an Evoker's Fireball with
Sculpt Spells. `willing` names friends who choose to fail the saving throw, for a Polymorph they want.

A cast names no more creatures than the spell affects, and only of the type it is for: Hold Person at a
Wolf is refused, and nothing is spent. When someone fails a saving throw and the engine has nothing to do
with that, as with Command or Grease, the reply says so and gives the text.

These rules leave some things to the assistant. The walls, such as Wall of Fire, and Confusion are
aimed at one creature and work out what happens to that one. Any other teleport is a text to apply, such
as Teleport, the Boon of Dimensional Travel or an item's own. Monsters don't teleport. Dimension Door
into an occupied space is refused, where the SRD has the spell fail and deal damage.

A hero makes an Opportunity Attack with whatever they carry that does the most to that foe on average,
or an Unarmed Strike. The reply names the weapon. The server makes it at once, and it takes the hero's
Reaction: until their next turn there is none for Shield or Deflect Attacks.

Nobody with a Shield on attacks with a weapon that takes both hands, other than with an Animated
Shield. The sheet names the ones they carry. `use_item` with the Shield takes it off or puts it on, for an
action. The turn goes on.

## Making a character

`add_character` takes everything in one call, or what the player has decided so far. Until the class,
the species, the ability scores and their method, and a name are known, the reply is the next
question with its options, and nothing is saved. The questions start with the class, the background,
the species and the scores. Then the character is saved and can play, and each reply asks one more
question: the subclass, starting equipment or gold, skills, spells, feats, Weapon Mastery. A
finished character's reply is the whole sheet. `get_campaign` shows the sheet at any time, with
everything that is still to choose. `level_up` can fill most of those gaps too.

Where the server has a suggestion, the reply names it: "The SRD recommends" for the SRD's own, and
"Suggested" for the server's, such as which scores go where and which skills. None is applied unless
the player wants it. For "you pick the rest", the reply has one call with every suggestion, and says
what has none. Above level 1 the equipment question adds what the SRD's table lets a game master give.

To correct or finish a character, `replaces` names them and only what changes is given:

- What isn't named stays: earlier choices and spells, belongings, money, the house rule. Wounds and
  spent slots and uses stay too, unless the class levels change. An item's spent charges and its
  attunement stay with the item. The dead stay dead: only `make_ruling` with `revive` brings
  somebody back (see [Rulings](#rulings)).
- `new_name` renames them, after a typo for example, and everything else stays.
- New choices and spells are added. `drop` takes some off. A Wizard's prepared spell stays in the
  book, and `spellbook:<name>` takes it out of there too.
- A pick that no longer fits, after another class or background, is taken off and named. So is one
  that a new pick replaces, when it was the only one that could make room. When several could, the
  server asks which one goes. A spell, skill or feat that the character now has without choosing it
  uses no place, and the reply says so.
- The reply names the ability scores that fell, and the skills and feats that went with a background.

To put a new hero in the place of another, give `replaces` with another `name`. That is another
person: every choice is made anew, with full Hit Points and spell slots, and attunements end. The
belongings and the money of the one before stay with them unless `equipment` or `gold` is given.
Armor they aren't trained with goes in the pack.

Starting equipment can be written as the SRD prints it: `8 javelins`, `great sword`, `20 arrows`. When
several names are wrong, the refusal lists them all.

An option can go by a short name when only one of those open to the character fits: `protector` for a
Cleric's Divine Order. When several fit or none does, the refusal gives the names that work.

What is checked:

- The six ability scores are whole numbers from 3 to 20 before increases, and come with the way they
  were made: standard array, point buy, rolled, or a house rule. The first two are proved, and a
  rolled score is 18 at most. The server doesn't roll them itself.
- Nobody has more skills, feats, styles, cantrips or prepared spells than the build gives, and class
  skills are on the class's list. Spells are of a level the class can prepare, and on its spell list.
  Those that come by themselves, from a subclass or a species for example, take no place and are always ready to cast.
- With more than one class, each one's primary ability is 13 or more.

A feature that takes spells from other lists is held to those: a Bard's Magical Secrets and Magical
Discoveries, Magic Initiate, Blessed Warrior, Druidic Warrior and a High Elf's cantrip. The Book of
Shadows takes from any. `get_srd_entry` on a class lists its spells, and on a spell names its
classes. A character from before this check keeps the spells it has. With two classes, a level
trades only spells of its own class. Arcane Vigor isn't in the SRD, and an older version offered it
by mistake: a character who had it plays on without it, and the sheet asks for another spell. An item
made to cast it stays with its owner and casts nothing until it is made anew.

Spells that come from a class, a subclass, a species or a feat are on the sheet and ready in a
fight, with the ability they are cast with. The casts that cost no slot are counted on the sheet, or
marked as at will: a Ranger's Hunter's Mark, a Paladin's Divine Smite, a Warlock's Armor of Shadows. A
Druid of the Circle of the Land picks the land, as `land:arid`, and a species with spells the ability
for them, as `lineage-ability:wisdom`.

A table can want what the rules refuse. The assistant then says the table's rule in `house_rule`. The
sheet shows it, and it stays on the campaign among the [rulings](#rulings), with what it allowed. It
stays through corrections as long as the class levels, subclass, species and background do. It
opens what the server counts, not what the rules engine can't play, such as a score raised above 20.

Hit Points above level 1 are the fixed values, or dice that the server rolls. The sheet lists the
results, and a correction keeps them.

## Gaining a level

`level_up` raises one character by one level. Belongings, money, wounds, and spent spell slots and
uses stay as they are. When the level brings choices, the first call changes nothing and lists each
one with its options, so that the assistant can ask the player: a subclass, a feat or higher ability
scores, cantrips and prepared spells, the Wizard's spellbook, Expertise, Weapon Mastery, Metamagic,
Eldritch Invocations, Wild Shape forms. It also says what the class lets the player swap at a new
level, such as a Sorcerer's cantrip or a Fighter's Fighting Style.

Hit Points go up by the fixed value, or by a die that the server rolls if the player prefers.
`house_rule` works here as it does for a new character, and a pick that a house rule once allowed
takes no place at a later level.

In a fight, Wild Shape takes only the forms picked for the character. Someone added without any can
take every form the rules allow. Weapon Mastery works the same way: with the kinds of weapons picked,
or with every kind the class could pick while none is. A homebrew weapon counts as the ordinary one
it is based on.

A character can take levels in another class when both classes' primary abilities are 13 or more.
The rules engine keeps one subclass and one spellcasting ability for each character. So the server
refuses a level that would bring a second subclass, and a new class that casts with another ability
than the first.

A few choices aren't kept, and the reply names them: languages, tools and a Hunter's options. The
server keeps each option once, so a Warlock can't take Agonizing Blast, Eldritch Spear, Repelling
Blast or Lessons of the First Ones a second time, as the SRD allows.

## Items

A character's things and money are part of the saved sheet. Armor that isn't worn waits in the
pack. What a worn or attuned magic item changes shows on the sheet and counts in checks and
fights: Armor Class, ability scores, saving throws, spell attacks, Resistances, senses.

The assistant can make items of its own with `create_item`. They work like the SRD's, because
they are built from the same parts:

- A weapon or armor takes an ordinary one as its base, and can add a bonus of up to +3. A weapon
  can also add damage dice, such as 1d6 fire.
- Any item can raise Armor Class, saving throws, spell attacks or an ability score, or give
  Resistance, for as long as it is carried.
- An item can heal, or cast an SRD spell, once or a number of times each day.

An item with several powers asks which one: `option` names it, in a fight and in `cast_or_use`. The server
counts the uses of each.

Anything else in an item's description is story, and the assistant applies it. Which campaigns can
use an item, and how to change or remove one: see [Homebrew](#homebrew).

Some SRD items leave open which weapon or armor they are, such as a Flame Tongue or a +1 Weapon. They
do nothing in a fight as they are: `create_item` makes them on the weapon the player wants.

An item can hold any spell, but these fights don't cast a Reaction, a spell that takes longer than a
turn, or a few others from an item. The server says so when the item is made.

About 20 SRD items have a lasting effect that isn't applied, or only in part, such as a Ring of
Resistance, whose damage type is the storyteller's to choose. The server says so when a character
gets one.

## Monsters

`create_monster` makes a monster for the campaign. It starts from an SRD stat block and changes
what the assistant names. Everything else stays as it was, size and Proficiency Bonus included.
Then `start_fight` takes it like any other foe, beside SRD ones.

What can change, and works in fights:

- Name, creature type, Hit Points, Armor Class, walking and flying speed.
- Ability scores, with the attacks, saving throws and most save DCs that follow from them.
- Saving throw proficiencies, damage Resistances, Immunities and Vulnerabilities, and conditions
  it is immune to.
- Added traits: Legendary Resistance, Magic Resistance, Pack Tactics, Undead Fortitude and
  Regeneration.
- Its attacks, melee or ranged, with up to six in a turn. A monster with both kinds makes any mix
  of the ones that reach.
- Saving throw effects that deal damage, such as a breath weapon or a burst. Each has a
  Recharge. They replace the SRD monster's own, Legendary Actions with a saving throw included.
  It uses one when that is worth more than its attacks.
- Traits and actions of the SRD monster that it goes without, along with any that use them.

The sheet says which SRD monster it is based on, and marks each trait and action that the rules
don't play as the storyteller's. The description is the storyteller's too. The base's own attacks
keep the conditions they give; attacks and saving throw effects that the assistant makes up deal
damage and nothing else. The SRD data doesn't say how to rate a monster, so a changed one shows no
Challenge Rating, only the one its base had. The limits are about where the strongest SRD monsters
are.

A character can't take the form of one with Wild Shape or Polymorph, because the rules
choose forms by Challenge Rating.

## NPCs

`save_npc` keeps somebody the players don't play: a guard, a merchant, a companion, a villain. An
NPC has a name, a stat block from the SRD or homebrew, an attitude, a description, secrets, Hit
Points, belongings and money. A campaign keeps 30, the dead included.

- A fight has two sides, and an NPC stands on either. The server plays them, also as an ally. Six
  fight on the party's side at most, heroes and allies together. SRD monsters and homebrew can be
  allies too, and nothing of those is kept.
- Allies choose their actions as foes do, but never place a harmful breath or spell where it affects a
  hero. They can catch another ally when that is worth it.
- An ally helps a hero or an NPC of its side who is dying, when it can walk there: with a healing
  spell of its Bonus Action (Priest, Deva, Unicorn), and it still attacks after that, or else, if it is a
  Humanoid, with first aid instead of its attack. When it can't help anybody dying, it casts that
  spell on itself once it has a quarter of its Hit Points or less, else on the worst hurt friend in
  range who has no more than that, and fights on.
- An NPC casts what the stat block has outside a fight too: `cast_or_use` with the NPC as `character`,
  such as Mother Hild and "Healing Word". The reply gives the dice for `change_hp`. A Priest's three
  uses of Divine Aid are three for the whole day, in fights and between them, until a Long Rest of
  that NPC. `get_campaign` with `npc` shows what is left. There are no spell slots to choose, and an
  NPC's potion goes through `change_inventory` and `change_hp`.
- Nobody changes sides during a fight. Close it with `end_fight` and start it again: wounds stay.
- The party loses when nobody on its side stands. Allies use no Legendary Actions and no Legendary
  Resistance.
- No NPC you have saved dies in a fight by accident. SRD 5.2 lets a game master treat a monster "like
  a character" at 0 Hit Points, and here that holds for every NPC, on both sides: they fall
  Unconscious and make Death Saving Throws, and healing or first aid helps. Three failed saves are
  death. No single blow kills one outright, except a hero's own against a foe. One who is still down
  at the end is kept with 1 Hit Point.
- Where nobody chose the blow, it spares an NPC on the other side: a melee attack of an ally, or a
  hero's Opportunity Attack, knocks them out. A hero's own attack or spell kills, unless
  `fight_action` says `knock_out`. That is for the blow that brings a creature to 0 Hit Points, so it
  is refused against one that lies at 0 already.
- A Troll that is an NPC makes Death Saving Throws at 0 Hit Points like the others: its Regeneration
  doesn't bring it back up. One whose stat block is immune to Unconscious, such as an Air Elemental,
  falls Unconscious at 0 Hit Points all the same.
- A foe that is down is out of the fight, dead or not. Monsters and allies that are no saved NPC die
  at 0 Hit Points.
- Wounds stay after the fight. Outside one, `change_hp` to 0 Hit Points kills an NPC. `make_ruling`
  with `revive` brings one back with 1 Hit Point.
- The attitude counts in checks to influence them: Advantage with a Friendly one, Disadvantage with
  a Hostile one.
- What they carry doesn't change their stat block. A potion on their list is not drunk in a fight.
- Spells of a stat block are cast in fights only. Outside one, the assistant tells the story and
  calls `change_hp`.
- When an NPC joins the party, `add_character` with `replaces` makes them a hero with a class. Their
  wounds, belongings and money come along.

The secrets are for the assistant as game master. `get_campaign` leaves them out unless it is asked
for that NPC. They are not locked: whoever opens the tool calls in the chat app can read them.

## Homebrew

Items and monsters that the assistant makes are homebrew. Lists, sheets and fights mark them, and
whatever has no mark is from the SRD. `find_items` and `find_monsters` show both, or only one of them
with `source`. A name that the SRD uses can't be taken. `search_srd` and `get_srd_entry` know only the
SRD.

Making one again under the same name corrects it. An item can't change during a fight, and a monster
not while it is in one. `remove_creation` takes one away, but not an item that a character or an NPC
has, nor a monster that an NPC uses or that is in the running fight.

Homebrew is kept on the account of the player who made it:

- All campaigns of the account can find it and use it, and nobody else sees it. It comes last in the
  lists and has the mark "another campaign", so that the assistant doesn't mix two stories unasked. A
  search by description ends with up to three of them, and they take no SRD entry's place.
- A campaign gets a copy of its own as soon as a character or an NPC has the item, an NPC uses the
  stat block or a fight begins with the monster, and the reply says so. So a change or a removal in
  one campaign never touches a character, an NPC or a fight in another one that has it already.
- Two campaigns can come to have different versions under one name. The account keeps one of them, and
  a change or a removal in the campaign with the other one leaves it alone. The reply says so.
- An assistant that makes something new under a name from another campaign is refused, and can use what
  is there, choose another name, or remove the old one first.
- An account can have 100 items and 100 monsters, and so can a campaign. While the account is full,
  what only a campaign has can still be changed there.
- Homebrew stays on the account when its campaign is deleted.

## Rulings

Sometimes the rules engine can't decide: a chandelier falls on the ogre, or a spell does something
the engine doesn't resolve. `make_ruling` then lets the assistant deal damage, heal, or start or end
a condition. It is a last resort, and it always shows:

- The server rolls the dice. The assistant can name a plain number of Hit Points only with the rule
  that gives it, such as half of the damage that was told.
- Rulings need a reason, which the players read. The reply marks each one "not from the rules
  engine", the end of the fight lists it, and it stays on the campaign.
- A fight takes 5. Ending a condition doesn't count, nor do rulings that name a creature, spell,
  item or feature of the fight as their rule, or a spell that such an item casts: the server leaves such
  texts to the assistant.
- The creature's Resistances and Immunities still apply.
- Outside a fight, rulings can only bring back a dead character or NPC, with 1 Hit Point.

The [house rules](#making-a-character) of characters are listed with them.

Rulings about an SRD rule name that rule, because a rule that needs one is a gap to fix. The makers
of Glitnir can list the rulings by rule, without campaign codes, with the reasons the assistants wrote.

## Campaigns and accounts

A player signs in with a free account, and the campaigns are there in every chat. A campaign opens
only for the account that began it. `list_campaigns` shows them, each with its code. `search_srd`,
`get_srd_entry` and `roll_dice` need no account. The server keeps nothing about a player but the
account's id, until when a browser is signed in to the page of a fight, and a hash, the name and the
days of each of the player's [keys](#keys-for-apps).

Without a plan, an account can have three campaigns at a time, with four living characters each. With the
Glitnir plan it can have 50 campaigns, with 6 living characters each. Only a new campaign or a new
character above that is refused: what is there stays and can be played on. NPCs don't count until they
join the party. Each campaign has a name of its own and holds 20 characters in all. `delete_campaign`
removes a campaign for good. The [privacy policy](https://glitnir.tapestria.quest/privacy/) says what
is kept and how to have it deleted.

A fight that is open while Glitnir is updated may be closed by the next action, because the same
dice could then give another result. The characters keep what they had after the last one.

An update can also check a choice that wasn't checked before, and then refuse a character it
once accepted. `get_campaign` names the character, says why and shows what is saved, so that the
assistant can repair it with `add_character`. The other characters can play on. The same goes for a
homebrew item or monster whose base the SRD no longer has: `get_campaign` names it, and it works again
once it is made anew.

### Keys for apps

Some apps, such as SillyTavern, can't sign in. A server that [offers keys](#keys) has a page for them,
`/f/keys` on its host. There a player signs in with the same account as in the other chats, gives the
new key the name of the app and copies it. The page shows a key only once. The app then sends it with
every call, as the value of the header `X-Glitnir-Key`.

- A new key needs a sign-in from the last 10 minutes. After that the page asks for another one: that a
  browser is still signed in to watch a map isn't enough. It is enough to list the keys and to revoke
  them.
- A key opens everything a sign-in opens: whoever has it can play, change and delete the campaigns of
  that account. Give it only to an app you trust.
- An account can have 5 keys. Calls by key and by sign-in count together against the same limits.
- The page lists the keys with the day each was made and last used, and revokes any of them at once. A
  key has no end of its own: it works until it is revoked or the account's data is deleted.
- With a wrong or revoked key the rules and the dice still work. Every other tool tells the app that
  the key isn't valid, and where to make a new one.

## What isn't covered

- Parts of the class features a fight does play: Step of the Wind takes no other creature along and
  doubles no jump; Stunning Strike doesn't follow an Opportunity Attack; Open Hand Technique's Push
  goes the whole 15 feet, or as far as there is room; a Sacred Weapon sheds no light, can't be ended
  early, and deals its normal damage type on an Opportunity Attack; after it is taken up, another
  action can be chosen in place of the Attack action, which the SRD doesn't allow.
- The choice of Strength or Dexterity, which is made for the player: the better one, and Strength for
  a Finesse weapon or a Monk's strike once they attack recklessly. No tool spends Channel Divinity on
  Divine Sense: the table keeps count.
- Moving or using a Bonus Action after the action, when that is a cast, a Dodge, a Help or a character's
  only attack: it ends the turn. The SRD sets no such order. The turn goes on after an Attack action
  with several attacks, and after a hit that a spell such as Divine Smite can follow.
- Alert's swap of Initiative with an ally, and Tactical Shift's move without Opportunity Attacks.
- How big a creature is that someone grapples or shoves, and the free hand that a Grapple needs. The SRD's
  limit is one size larger than the attacker.
- How far Etherealness and Pass without Trace reach, and at what level Etherealness takes others along.
  Holy Aura is played for one creature.
- The Boon of Irresistible Offense, whose damage ignores Resistance.
- How many arrows or thrown weapons are left. A javelin on the sheet can be thrown again and again.
- Care for oneself among allies that the server plays: one with a tenth of its Hit Points or more still
  attacks, and one with less runs away. Who can heal does so first, but only with a Bonus Action's
  spell. An ally whose Spirit Guardians was up before a creature was turned doesn't keep away from it.
- All rays of a spell are aimed at once: those left over when their target falls are lost.
- Ready actions, and Reactions other than [those that a fight asks about](#reactions): Feather Fall,
  Retaliation, the Reactions of monsters. The start of a fight names those of the heroes. A cast that
  would only waste its slot is refused.
- Agonizing Blast and Repelling Blast with another cantrip than Eldritch Blast. The start of a fight says
  that it counts with that one, and how to push nobody.
- What a monster does besides damage where its text isn't a plain condition. The reply [quotes
  it](#what-a-hit-does-besides-damage). The start of a fight quotes the traits that act by themselves,
  such as the Ghast's Stench.
- What some spells do on later turns, such as Call Lightning's next bolts, a Moonbeam that its caster
  moves, a Stinking Cloud or a wall's damage to who enters it, and the explosion of an Ice Knife. The
  reply says so when the spell is cast. A Spiritual Weapon does attack again, and [some
  areas](#places-in-a-fight) stay. That they are Obscured counts for nothing.
- True Strike, Sorcerous Burst and Delayed Blast Fireball. A fight refuses them before a slot is
  spent.
- What `make_ruling` would have to change in turns that the same reply has already played, such as the
  Disadvantage that Vicious Mockery gives.
- What a spell does outside a fight. `cast_or_use` spends the slot and gives the text, and
  the assistant applies it, but for the [spells that last](#spells-that-last).
- A Monk's Self-Restoration, which ends Charmed, Frightened or Poisoned at the end of the monk's turn.
  The assistant ends it with [`make_ruling`](#rulings).
- Features that let a class cast more, such as Arcane Recovery, Magical Cunning and Natural Recovery.
- Damage in a fight that no creature deals, such as a falling tree, other than by
  [rulings](#rulings).
- Temporary Hit Points and conditions don't carry from one fight to the next, and of the lasting
  effects only the [spells that last](#spells-that-last) do.
- Changing prepared spells, weapon masteries or Wild Shape forms after a Long Rest, other than with
  `add_character`, `replaces` and `drop`.
- Experience points, and homebrew spells and classes.
- Light, doors that open or close, climbing, falling and flying aren't part of fights, on any map.
- About 65 spell effects, such as Vicious Mockery's Disadvantage, some of what others change, such
  as Haste's additional action, and the spells and items the engine doesn't resolve. They are
  accepted, and the reply gives their text for the assistant to apply. The
  [capability matrix](https://doomring.tapestria.quest/capabilities/) lists what resolves.

## Development

Notes for working on the code. In a checkout of the repository:

```bash
uv sync --extra dev
make check                                        # in packages/glitnir-mcp
uv run --package glitnir-mcp glitnir-mcp          # over stdio, without accounts
uv run --package glitnir-mcp glitnir-mcp --http   # at http://127.0.0.1:8030/mcp
uv run --package glitnir-mcp glitnir-mcp --help   # all options
```

The pictures of the creatures are `tokens.png` and `tokens.json`. The recipe of each monster is
kept by hand in `tokens.json`; in one, `painted/NAME` is the project's own `art/painted/NAME.png`.
After changing a recipe, a painted picture or a tile that `likeness.py` uses,
`uv run --with pillow python scripts/build_tokens.py PATH_OF_THE_TILES` makes both files again,
from a clone of [crawl/tiles](https://github.com/crawl/tiles) at the commit the script names.

`tests/test_every_monster.py` fights every SRD monster and takes about two minutes. Leave
it out with `--ignore tests/test_every_monster.py` while you work.

`entry_vectors.npz` holds what a larger model made of each SRD entry, for the search by meaning.
When an entry's text changes, a test fails and names it. Then run `make vectors`, which encodes the
changed entries again. The first time it downloads that model, 436 MB.

`server.json` is Glitnir's entry in the public [MCP Registry](https://registry.modelcontextprotocol.io/).
The workflow "MCP Registry", started by hand, publishes it. A published version can't be changed, so set
its `version` to the one the hosted server runs, and start the workflow after that server is updated.

### Test server

For the maintainers: push a branch to `test`, and it runs on a test server a few minutes later, to try
in a chat app before players get it. It has campaigns of its own.

```bash
git push -f origin my-branch:test
```

### Search model

```bash
uv run --package glitnir-mcp --extra meaning glitnir-mcp --fetch-model   # once
uv run --package glitnir-mcp --extra meaning glitnir-mcp
```

- The tests of what the model finds are skipped until it is in its usual folder. CI fetches it.
- The `meaning` extra adds about 150 MB of libraries. The model is a 24 MB download, and takes
  about 100 MB of memory and a second at the start.
- `--fetch-model` downloads one fixed revision from Hugging Face and checks each file against its
  known SHA-256. Run again, it fetches only what is missing or damaged. The server itself never
  downloads anything.
- The first lines of the log say how the search goes. Without the model, or with a broken one, the
  server starts all the same, goes by words and says why.
- Homebrew is read at the first search that goes by meaning, and again after a restart: about a
  tenth of a second for a monster. Other calls go on meanwhile.

### Saved data

- Without accounts, whoever has a campaign's code can play it. The database keeps a hash of the
  code, never the code, so a lost code can't be recovered. Homebrew belongs to one campaign.
- A fight is saved as its starting point, a dice seed and the actions taken. The server also keeps
  the fights played last in memory, up to 16 MB, and goes on from there. `end_fight` and
  `delete_campaign` take a fight out at once. One that nobody has played or looked at for six hours, or
  whose campaign was deleted with `--delete` or `--delete-account`, stays until the next call about any
  fight after that time, or a restart. A fight that isn't there is played from its start, which can take
  a few seconds after hundreds of actions. So it survives a restart, but not an update of the server,
  the engine or the dataset.
- Over HTTP, a save keeps the call that made it beside the campaign until the reply has been sent. If
  the server is killed in between, the assistant would make that call again. So the next call for the
  campaign, and any other within a second of its reply, does nothing and says which one counted. Of
  several lost at the same moment it names the last. It can't tell when a reply was sent and got lost
  further on. Two servers on one file would take each other's calls for lost.
- A campaign's [story](#the-story) is saved with it, as `story`, with the text of a ready adventure
  copied into it.
- An older version opens campaigns that a newer one saved, but its first save of a campaign drops
  what it doesn't know, such as its story, or NPCs. A fight that is open is closed by the other version,
  as after an update. Back on the newer version, a ready adventure whose story was dropped can be begun
  again, and its people would join a second time: remove the first ones with `remove_creation` before
  that. One from before homebrew was kept on accounts
  shows each campaign only its own, and its `--export-account` and `--delete-account` leave out what
  is on the account: run them again with the newer version. Homebrew that a player removes while the
  older version runs is still on the account when the newer one is back. So copy the data folder
  before switching versions.
- The page of a campaign's fights has a random code of its own, which the database keeps as it is,
  with whether the page is shared. `--export-account` prints both. A campaign gets the code with its
  first fight on a server with `--pages-client-id`. Without its campaign there is no page.
- A browser that signed in on a page has a random value in a cookie. The database keeps the hash of it,
  the account's id and when it ends, 30 days later. An account has 20 of these at most, and a new one
  ends the oldest. Those that have ended are removed at the next sign-in of anybody.
  `--export-account` lists them, and `--delete-account` removes them. A version from before the pages
  knows nothing of them: run its `--delete-account` again with the newer one.
- Of a [key](#keys) the database keeps a hash, its name, the account's id, and the days it was made and
  last used, in UTC. The key itself is kept nowhere. Whoever revokes a key deletes all of that.
  `--export-account` lists the keys, and `--delete-account` removes them, so they stop working at once.
  A version from before the keys leaves them where they are, also with its `--delete-account`: run that
  again with the newer one.
- `--rulings` lists all rulings by SRD rule.
- `--export CODE` prints everything kept about a campaign as JSON, and `--delete CODE` removes it
  for good, also while the server is running. Both refuse a campaign that has an owner. Copies of
  the database still have it.
- `--export-account ID` and `--delete-account ID` do the same for everything an account has. An app
  that is signed in can begin a new campaign until its token runs out, so run `--delete-account`
  once more after that.

### HTTP

- The server listens without HTTPS. `--public-host` names the host it is reached by, and a request
  for any other name is refused.
- The limits on calls and new campaigns are counted in memory by one process. `--calls-per-minute`
  doesn't count `search_srd`, `get_srd_entry` and `roll_dice`.
- The calls about fights run one after the other for all players, while dice and checks outside
  fights go on. So an account has 5 such calls under way at most, and further ones are refused
  until a reply has come.
- The log has one line for each call, with the tool, the outcome, the time and part of the
  campaign's hash. A refused call also has why, as the part of the server that refused it, such as
  `why=dice:parse`, or as `why=argument:missing` for arguments that the tool doesn't take. The log
  never has the code or what was said.
- `--openai-challenge CODE` answers `/.well-known/openai-apps-challenge` with the code and nothing
  else, without a sign-in. OpenAI gives the code and reads it there before an app can be in ChatGPT's
  directory. Without the option there is no such address.

`--pages-client-id` turns on the pages of fights. They are below `/f/` on the host of
`--public-url`, so anything in front of the server must pass that path on. Without the option there
are no pages and no links, and what is below `/f/` doesn't exist. It needs [sign-in](#accounts),
because a page opens at first only for the account that keeps the campaign. Whoever hosts the server
registers a client for it at their sign-in service:

- a public client, without a secret, for the authorization code flow with PKCE (`S256`)
- the scope `openid`
- the redirect address `<public host>/f/signed-in`, such as `https://rules.example.com/f/signed-in`

The id of that client is the option's value. The service must say where its addresses are at
`/.well-known/openid-configuration` and sign its ID tokens with RS256.

- The browser is sent to the service and comes back with a code, which the server trades for an ID token.
  It takes the account's id from that and drops all tokens. It asks without a `resource`, so the
  access token that comes along opens nothing at `/mcp`. The service isn't told which page it is for.
- Whether a browser may see a page is decided anew for every request. A private page answers 403 with
  the same text for every campaign.
- The two cookies, one for ten minutes from the start of a sign-in and one for the 30 days after it, are
  `HttpOnly` and `SameSite=Lax`, and on an https address `Secure` with the prefix `__Host-`. The
  buttons work only from the page itself.
- Whoever is signed in to an account that doesn't have the campaign can sign in with another one: the
  server then sends `prompt=login` along, so that the service asks again who it is.
- Signing in has limits of its own: 30 codes a minute are traded for one page and 300 for all together.
  Whoever is signed in or watches notices nothing of them. Somebody with the link who sends made-up
  codes can use them up, and nobody can sign in for that page until they stop. The server waits 5
  seconds at most for each answer of the service. Only others who sign in may wait meanwhile, not
  whoever plays or watches.
- Looking changes nothing. A page takes the fight as it was saved last, from the copy in memory or
  else from its start, in a thread beside the tools' calls, and never changes the campaign or that
  copy.
- One drawing is made for each saved change, however many people watch, and the drawings used last
  stay in memory, with the pictures of their creatures, up to 8 MB. An open page asks every 3 seconds
  whether there is anything new, down to every 10 when nothing happens for a while, and not at all in
  a tab that nobody looks at. While there is nothing new, the answer is an empty 304 that reads only
  the campaign's version and who may look.
- What a hero sees from a square is remembered, for the 1,000 squares used last, which takes 3 MB at
  most. So on a large map with many walls or heights, where six heroes take half a second to a
  second, only one who moved costs anything.
- Each page answers 6,000 requests a minute, which is 300 viewers, and all together 20,000, apart from
  the limits on calls. The requests of a page's owner are counted by themselves, so that no crowd keeps
  the owner from making it private. So are those for pages that don't exist, up to 2,000: whoever tries
  out codes closes no page.
- Pages load their script, their style and their pictures from the same host and nothing from
  anywhere else. Search engines are told to leave them out, the address isn't sent on to other sites,
  and nothing on the way may store a page.
- A creature's picture is served below `/f/token/`, only while a page in memory has it, and may be
  kept for good. Its address is keyed by the server, so that nobody can work it out from the public
  tiles and ask whether some campaign here shows that creature.

### Pictures of the maps

`--pictures DIR` goes with `--pages-client-id`. The page of a fight then shows a picture as the
ground of a built-in map that has one, in place of the drawn ground. `DIR` has a `NAME.webp` or
`NAME.png` for each such map, such as `tavern.webp`, `NAME` as in `start_fight`. Not every map
needs one.

- A picture shows the map from straight above, its squares and nothing else: no margin, grid, names
  or creatures. It is a whole number of pixels for each square, the same across and down, such as
  1024 x 768 for a map of 16 by 12 squares at 64 pixels each.
- It has 4 MB and 4,096 pixels on a side at most.
- The folder is read once, at start, so restart the server after a change. A file that is cut
  short, animated, too big or wrongly shaped, or a `.png` or `.webp` whose name is no built-in
  map's, stops the start and is named. Files of other kinds are left alone.
- An older version doesn't know the maps that came after it, and a picture of one stops its start. So
  add such pictures together with the new version, and take them out before you go back to an old one.
- The server does not decode the pictures: of a PNG it checks that every part is whole, of a WebP
  only the header. Look at a page with a new picture once. One that the browser can't show leaves a
  plain floor with all the marks.
- Over a picture the page draws the grid, and marks what a picture alone may not tell, quietly: a
  thin line where floor meets wall, a faint ring round a single tree or rock, a small wedge in the
  corner of low cover (also over whoever stands there), a soft line and a few waves on ground that
  slows, or a small tag on each of one or two such squares alone, an arrow on steps and short strokes
  down a drop. **Show rules marks** under the map brings strong ones: walls, trees and rocks
  hatched and lined round, a broken line round low cover, a wave in each slow square. The legend says
  which is which.
- Pictures are for anybody who asks: they hold nothing of a campaign. Each has an address below
  `/f/map/` that changes with its content, so browsers and servers on the way may keep it for good.
- A map from `--maps-url` never gets one, also when its name is that of a built-in map.
- `DIR/moods` can hold a map in another look, as `NAME.MOOD.webp` or `NAME.MOOD.png`. The only mood is
  `snow`, and the ready adventures use `gorge-bridge.snow` and `hilltop-ruin.snow`. Both are
  optional: without one, the page shows the map's usual picture. The rules for the files are the same,
  and a wrong name in `moods` stops the start too. A server from before the moods leaves the folder
  alone.

### Accounts

`--sign-in-issuer` names the OAuth service that keeps the accounts, written exactly as the `iss` of
its tokens, and `--public-url` the full address that players connect to. Only the two together work.
The server only checks tokens and holds no secret of that service. For the pages of fights it is
also [a client of it](#http).

- A call without an account to any tool but `search_srd`, `get_srd_entry` and `roll_dice` gets a 401
  that says where to sign in, as the
  [MCP authorization specification](https://modelcontextprotocol.io/specification/latest/basic/authorization)
  describes. The app finds the details at `/.well-known/oauth-protected-resource/mcp`, so anything
  in front of the server must pass that address on too.
- ChatGPT opens its sign-in for one tool only when the refusal is a tool result, so its call without
  a token gets HTTP 200 with an error result instead, with the challenge in
  `_meta["mcp/www_authenticate"]`, as
  [OpenAI describes](https://developers.openai.com/plugins/build/auth). The server takes a call for
  ChatGPT's when its `params._meta` has `openai/session` or `openai/subject`, and the request has no
  `Authorization` header. Anybody can send the same, and gets only that other form of refusal: the
  server answers without running a tool. A bad or expired token gets the 401 from every app. The
  sign-in service has to let ChatGPT in too, which the hosted one doesn't do yet.
- The list of tools says which of them need sign-in, in `_meta["securitySchemes"]` of each one.
- Access tokens have the form of [RFC 9068](https://www.rfc-editor.org/rfc/rfc9068), signed with
  RS256 and of the type `at+jwt`. The service publishes its keys at `/.well-known/jwks.json` under
  its address. The audience (`aud`) must be the `--public-url`. The server asks for one permission,
  `openid`, and keeps the account's id (`sub`). It also keeps each campaign's code, because
  `list_campaigns` shows it. The code opens nothing by itself.
- Campaigns that began without accounts stay in the database, but open only on a server without
  sign-in, and one that has an owner never opens there.
- The first start of a version that keeps homebrew on accounts puts the homebrew of each campaign on
  its owner's account. Where two campaigns use one name for different things, the account gets the
  one played last. Of more than 100 items or monsters it gets the newest 100. Each campaign keeps its
  own.

#### Keys

`--player-keys` lets players make [keys for apps](#keys-for-apps) that can't sign in. It goes with
`--pages-client-id`, because a player signs in on the page for them the same way as on the page of a
fight. Without it there is no such page, and the header means nothing. Keys that were made before
stay in the database and open nothing until the option is back.

- A key is `glt_` and 32 random letters and digits, which is 158 bits. It is the server's own, so the
  server needs no secret of the sign-in service.
- It counts only in the header `X-Glitnir-Key`, sent once: never in an address, a cookie or
  `Authorization`. Beside an `Authorization` header it is passed over, whatever that one holds. So
  nothing changes for apps that sign in.
- A bad key gets the same 401 as a call without an account. Its `error_description` names the header
  and the page for a new key, and never repeats what was sent.
- A call with a key costs one look into the database. Only the first one on a day writes, for the day
  of the last use. When the database can't take that right now, the call goes on without it.
- The server never logs a key. If something in front of it logs the headers of requests, leave
  `X-Glitnir-Key` out there: many hide only `Authorization` and cookies by themselves.
- A key goes on working when the account is closed at the sign-in service. Run `--delete-account` then.
- Requests from a web page on another site stay closed: the server answers no CORS preflight. An app
  that runs in a browser has to call from a server part of its own.
- Everybody signs in for the one page, so it takes 300 sign-ins a minute, counted apart from those for
  maps. Anybody can use them up with made-up codes, and then nobody can sign in there for as long as
  that goes on. A browser that is signed in still revokes keys. For a player without one, only
  `--delete-account` stops a single key then. A start without `--player-keys` stops all of them.

#### Limits for an account

The options that lower an account's limits are off by default:

- `--campaigns-per-account` and `--living-per-campaign` stop only a new campaign and a new character.
  Nothing that is there is deleted or locked: an account with more than its limit plays on in all of
  it, and a character can still be corrected or replaced (`replaces`) and a dead one brought back, up
  to 6 living. Dead characters don't count.
- `--unlimited-accounts` is a UTF-8 text file with one account id (`sub`) a line. Blank lines and
  lines that begin with `#` don't count. The file is read anew each time, so a change counts from the
  next call: write a new file and rename it into place. If it can't be read, nobody is limited and a
  warning is logged.
- A refusal names the `--limits-page`, for what each plan includes, and tells the assistant not to
  recommend a purchase. Give it a page that only informs: an app in ChatGPT
  [may not link](https://developers.openai.com/apps-sdk/app-submission-guidelines) to one that
  starts an upgrade, a subscription or a purchase.

## License

The code is MIT. The rules text comes from [`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/),
which is licensed CC-BY-4.0 from the System Reference Document 5.2 and 5.2.1 by Wizards of the
Coast LLC, and so are the entry vectors made from it. Most pictures of creatures come from the
Dungeon Crawl Stone Soup tiles and are CC0. The others are the project's own, painted before release
with an image model and reduced by code: they aren't part of those tiles and are MIT like the code.
See the NOTICE. The search model, MongoDB's
[mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir), is under Apache-2.0 and isn't part
of this package: see [LICENSES.md](https://github.com/tapestria/doomring/blob/main/LICENSES.md). Not
affiliated with or endorsed by Wizards of the Coast.

---

Doomring is open source. Glitnir is free for three campaigns at a time with four living characters each. Both
come from [Tapestria](https://tapestria.quest), a persistent AI RPG by a solo developer.
