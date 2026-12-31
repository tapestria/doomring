# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A card in the chat, in apps that show [MCP Apps](https://modelcontextprotocol.io/extensions/apps): the
  fight's map and each hero's sheet, to look at. It opens on each hero's turn. See
  [The card in the chat](README.md#the-card-in-the-chat).
- `--openai-challenge CODE` answers `/.well-known/openai-apps-challenge`, where OpenAI checks who owns
  the address before an app can be in ChatGPT's directory.
- Keys for apps that can't sign in, such as SillyTavern. With `--player-keys` a player makes one on the
  page `/f/keys`, and the app sends it in the header `X-Glitnir-Key`. It opens what a sign-in to that
  account opens, under the same limits, until it is revoked there. It is off by default: see
  [Keys](README.md#keys). `--export-account` lists the keys and `--delete-account` removes them.

- Six built-in maps, which makes 34: `graveyard`, `farmstead`, `harbour`, `snow-pass`, `dragon-lair` and
  `library`.
- `roll_dice` takes several rolls in one call: `times`, such as the six ability scores, or different dice
  with commas between.
- The log says why a call was refused, as `why=` and the part of the server that refused it. Calls with
  arguments that the tool doesn't take are logged too.

### Changed

- `level_up` answers with the choices of a level, where it used to refuse until all were made.
- A skill that a character has anyway, such as one of the background's, no longer stops `add_character`
  when it is chosen too: it takes no place, and the reply names it.
- `forest-road`, `castle-courtyard`, `ship-deck`, `gorge-bridge` and `hilltop-ruin` are laid out anew, with
  walls and paths that curve, and larger. A fight that is open keeps the ground it began on. Pictures of
  these made for an older version don't fit any more and stop the start: put in the new ones with it.
- An update no longer closes every open fight. A fight goes on by the new rules if it still plays back to
  where it stood, and closes on its next action only if the update changes something that already happened
  in it. Fights that began before this version still close once.
- The database gets a table for the keys. An older version still opens the file, but its
  `--delete-account` leaves the keys: run it again with this one.
- A refusal for `--campaigns-per-account` or `--living-per-campaign` tells the assistant not to recommend
  a purchase, and no longer gives the end of the account's id. With a `--limits-page` it says instead that
  the chat may be signed in to another account.

### Fixed

- A character with a Shield on can't attack with a weapon that takes both hands. The sheet names the
  ones they carry. In a fight, `use_item` takes the Shield off or puts one on, for an action.
- A shove that moves nobody, because the way behind is blocked or an edge, says so.
- Monsters of one kind share one Initiative roll and act one after another, as SRD 5.2 has it. An open
  fight closes on its next action, and the characters keep their state.
- Over HTTP, a call that was saved before the server was killed, but whose reply never went out, no
  longer counts twice when the assistant makes it again: an attack, a payment, a used potion. The next
  call for the campaign does nothing and says which one counted.

## [0.18.0]

Seven more maps, and fights that keep to the rules in about sixty places where they didn't: critical hits
of a Champion, Evasion, Halfling Luck, a Paladin's aura, Divine Strike, how far an item reaches, and what
ends Invisibility. What the rules engine leaves out of a spell, an item or a creature's traits is said.
More features play by themselves, such as Uncanny Dodge and Brutal Strike. The replies in a fight come
faster and are shorter: by about a tenth on most maps, and by up to half on large ones with walls.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.15.0, whose changelogs have the rest.

### Added

- Seven built-in maps, which makes 28: `buried-temple`, `red-canyon`, `deep-gate`, `spider-temple`,
  `oasis-camp`, `bazaar-street` and `mushroom-market`. `start_fight` without a map names them with the
  others.
- The bridge and the ruin of "No Light on Tarrow Pass" lie under snow on the page of a fight, where
  the server has pictures of them in `DIR/moods` beside those of `--pictures DIR`: see
  [Pictures of the maps](README.md#pictures-of-the-maps). A fight keeps the look it began with, and
  the line under a picture says that light and weather are only decoration too.
- A fight stops and asks about Uncanny Dodge and Superior Hunter's Defense, as it does about Shield.
- Eldritch Blast pushes whom it hits when the Warlock has Repelling Blast. `spare` on `fight_action` names
  whom the player doesn't want to push.
- Brutal Strike and Improved Brutal Strike: `attack` with "brutal strike" as `feature` and Forceful Blow,
  Hamstring Blow, Staggering Blow or Sundering Blow as `option`. A fight with a Barbarian of level 9 begins
  by saying so.

### Changed

- Put pictures of the seven new maps in the folder of `--pictures` together with this version: an older
  one doesn't know the names and doesn't start. Take them out before you go back to one.
- `make_ruling` takes a plain number of Hit Points when `rule` names what gives it. Rulings that name a
  creature, a spell, an item or a feature of the fight as their `rule`, or a spell that such an item casts,
  aren't among the five that a fight takes, as the server itself asks for those.
- A fight starts with the Reactions of the heroes that it won't ask about. It no longer says to
  record Advantage with `make_ruling`, which can't give it.
- An Opportunity Attack ends a Potion of Invisibility. The replies say so and how to hold the attacks back,
  when the hero becomes Invisible and when it has happened.
- Hex and Hunter's Mark move on from a creature at 0 Hit Points without a spell slot: cast it on the next one,
  Hex from the caster's next turn on. The turn says when, and a `slot_level` that is named anyway isn't spent.
- Refusals show the way on: how many charges or points `amount` can be, how many feet the way takes over
  difficult ground or round a wall, which part of Fast Hands a fight plays, which ancestries a Dragonborn can
  have, and why somebody can't fight and what helps.
- An item is found in the plural: "potions of healing", "torches".
- False Life outside a fight says that a fight starts without its Temporary Hit Points, and a Long Rest that
  ends Aid tells one Hit Point total.
- Hide spends the action of the turn, so a hero who hides attacks on a later turn. A Rogue's Cunning
  Action hides with the Bonus Action, as before.
- A reply in a fight draws the map when somebody moved or joined, and once a round in any case. Otherwise
  it says that nobody's place changed in the action. The lines below still say where everyone stands, in
  every reply.
- On a map of more than 600 squares, a reply draws the 30 feet around everyone. It was 50 feet, on maps of
  more than 1,600 squares. The start of a fight and `get_campaign` draw all of it, and every built-in map
  is always drawn whole.
- Dead foes are named when somebody falls and by `get_campaign`, not in every reply. As long as a dead hero
  or ally lies there, every reply names the dead.
- An action in a fight with many creatures takes the server about half the time it took, and a third less
  after hundreds of actions.
- A fight that nobody played on for six hours leaves the server's memory with the next call about any
  fight. It goes on from its record, as after a restart. `delete_campaign` takes its fight out at once.
- When a fight begins with a question about a Reaction, the reply shows the map and where everyone
  stands. So does `get_campaign` while any question is open.
- A second summoned creature of the same name gets a number, such as "Draconic Spirit 2", and every
  creature keeps its letter on the map when another one leaves.

### Fixed

- Misty Step and the other teleports no longer lead into a chasm, the open sea or a street below the
  rooftops, from where nobody could walk out and the fight had no end. The refusal says why and spends
  nothing.
- On the page of a fight on a map from `make_map`, low things on a ledge and at its foot are no longer
  drawn as one box, which hid the edge between them.
- A Legendary Action comes right after the turn it follows. The next creature's turn had begun before it,
  with all that its start brings.
- Every way to use an item in a fight does something, says what is left to tell, or is refused in plain
  words with nothing spent. Refused now: swinging a weapon with `use_item` (`attack` does that), a Reaction
  or something of a minute or longer on one's own turn, a poison that belongs on a blade, a Net on anyone
  Huge, Manacles on somebody nothing holds, and armor or a ring that works by being worn.
- An item with several powers asks which one, as `option`, in a fight and in `cast_or_use`, and spends
  what that one costs. The uses of a single power, such as the one of a Cape of the Mountebank, are counted
  and come back when its text says.
- The player names the damage type of a Chromatic Orb, a Dragon's Breath and a Potion of Resistance: the
  server asks for it instead of choosing one, or all ten.
- A weapon whose power goes with a hit, such as the Dagger of Venom, says after the hit that the power is
  there and how to play it.
- Whoever drinks a potion or lifts themself with their own boots no longer rolls a saving throw against the
  spell in it. A potion that is a poison still asks for the save.
- Attunement asks for the class that an item names (a Wand of Web wants a Spellcaster), and an item that
  needs attunement does nothing for somebody who has none, also outside a fight.
- Nobody casts spells in armor worn without training, in a fight or outside one.
- Magic armor whose entry leaves open which armor it is, such as Adamantine Armor, is no longer worn as if
  it had Armor Class 10. The refusal says how to make one with `create_item`, as it does for weapons.
- A homebrew item that casts a spell takes what the spell takes: a Bonus Action for Misty Step, a Reaction
  for Shield.
- A spell that a monster or an ally casts is followed by what the rules engine leaves out of it and by its
  text, as a hero's always was: a Wall of Fire that burns on, a Command, a Slow.
- More spells and items say what is left to the table once they take hold: Dominate Person, Charm Person,
  Fear, Dissonant Whispers, Slow, Banishment, Harm, Irresistible Dance, Warding Bond, Fire Shield, a Net,
  Iron Bands, Caltrops and others. A Chromatic Orb says when it leaps.
- A fight starts with the traits of its creatures that the rules engine doesn't play, with their text: a
  Rakshasa that shrugs off spells, a golem that feeds on lightning, a Dust Mephit that bursts.
- Agonizing Blast, Potent Spellcasting, Empowered Evocation, Elemental Affinity, Divine Strike and Primal
  Strike add their damage by themselves. `damage_type` on an attack chooses what a strike deals.
- Relentless Endurance and Relentless Rage answer a fall to 0 Hit Points by themselves, and the sheet counts
  their uses.
- Asking for a part of a class feature the hero doesn't have, such as Flurry of Blows, says whose it is, not
  that the SRD has none.
- An invisible creature under Faerie Fire, Shining Smite or Starry Wisp is seen: the reply says so beside its
  condition, and the page of the fight shows it.
- Magic whose effect the rules have only as words, such as a Cloak of Displacement, a Mantle of Spell
  Resistance or a Ring of Warmth, says so when a hero gets it, and a fight starts with its text.
- Monsters choose better: a Mummy beside a hero strikes instead of glaring at somebody far away, and a Giant
  Spider or an Ettercap spins no web at a hero who is Restrained.
- The dead have no turn in the story, and no Legendary Action follows it.
- The story says why a number is what it is: Evasion, Halfling Luck, Half Cover in a Dexterity save, the second
  attack of Cleave, and the damage of Potent Cantrip after a miss.
- Beacon of Hope's Advantage counts in death saves.
- Drinking any potion takes the Bonus Action. Nine of them took the action, and `bonus_action` was refused.
- A Potion of Resistance drunk outside a fight asks against which damage, as `option`, before it is used up,
  and in a fight `option` names it too. Its table, 1d10 for the damage types, is in its text, and in those of
  the Ring and the Armor of Resistance. What a potion gives outside a fight doesn't count in the next one, and
  the reply says so.
- The Potion of Giant Strength that doesn't say whose strength it gives names the six kinds in a fight, and is
  not used up.
- Throwing a Net, Alchemist's Fire, Acid, Holy Water or Oil takes the place of one attack, before or after the
  others. Attacking with one as `weapon` says to use use_item.
- Who is set on fire by an Alchemist's Fire burns: 1d4 Fire damage as each of its turns starts, shown on its
  line, until escape_grapple puts the flames out, or `help` from somebody beside them. Who is held by
  something else as well says which to end, as `option`: 'grapple', 'flames' or the spell. `help` with `option`
  'flames' saves somebody at 0 Hit Points from a failed death save on each turn.
- A Potion of Mind Reading is used up.
- A push goes straight away from whoever pushes, also from far off and at a slant. The reply says when
  Repelling Blast hits somebody whom it can't push.
- Shield ends being hidden, as every spell with a Verbal component does.
- A Frightened monster doesn't come nearer to whom it fears.
- Great Weapon Fighting lifts the dice of Divine Smite, Searing Smite and Shining Smite too.
- Whoever is stopped in the space of another, by webs for example, and ends the turn there falls Prone,
  and the reply says why.
- A Dragon Orb has 7 charges, which its spells spend, and gets 1d4 + 3 of them back at dawn.

## [0.17.0]

What is cast before a fight counts in it, from Mage Armor to Death Ward, and what a spell leaves on the
ground stays there: webs, spikes, a Moonbeam. Clerics turn Undead, Monks use Open Hand Technique and
deflect attacks, and allies help the dying. The page of a fight shades what no hero can see.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.14.0, whose changelogs have the rest.

### Added

- Turn Undead in a fight, with Sear Undead's damage from Cleric level 5. The turned run for a minute
  or until something hurts them, allies leave them alone, and the reply says when `end_fight` fits.
- Open Hand Technique: Addle, Push or Topple after a strike of Flurry of Blows that hit. The reply
  to the hit says that it is open.
- `cast_or_use` draws on Lay on Hands outside a fight, with the points in the name: `item` "Lay on
  Hands 10".
- A spell of an hour or longer that is cast before a fight counts in the next ones: Mage Armor, Aid,
  Longstrider, Death Ward, Barkskin, Stoneskin, Protection from Energy and Protection from Poison.
  One cast in a fight goes on after it, too. `cast_or_use` takes the target with the name (`spell`
  "Aid on Brom and Finn"), the sheet, the start of a fight and `get_campaign` show what is on, and
  "end Mage Armor" ends it. A Short Rest counts as one hour, and a Long Rest ends them all. See
  [Spells that last](README.md#spells-that-last).
- An NPC casts the spells of the stat block outside a fight, with `cast_or_use`: a Priest's Healing
  Word, a Druid's Longstrider. The reply gives the dice of a heal for `change_hp`. The uses for each
  day are the same in a fight and outside one, come back with a Long Rest, and `get_campaign` with
  `npc` shows them. Before, an NPC began every fight with all of them.
- Death Ward and Aid's higher Hit Point maximum work in fights.
- Allies help the dying before they attack: a Priest casts Healing Word and still acts, and any other
  Humanoid next to the fallen, or near enough to walk there, tries first aid. With nobody dying, the
  Priest heals itself, or the friend who is worst off, at a quarter of the Hit Points or less, and
  fights on instead of running away.
- Fights play Spirit Guardians for as long as it lasts, for heroes and for the monsters and NPCs the
  server plays: it moves with its caster, halves the Speed of whoever is inside, and forces its save
  on who enters it, whom it reaches and who ends a turn there. It needs no `targets`, and `spare`
  names the creatures it leaves alone (without it, the caster's side). Its damage ends Turn Undead
  on a creature, and an ally that casts it spares who is turned then. Each reply says who is in it,
  and the page of the fight marks its ground. An item that casts it does the same.
- Fights play the areas that spells leave on the ground: Web, Entangle, Grease, Ice Storm, Sleet Storm,
  Spike Growth, Moonbeam, Insect Plague, Black Tentacles and Cloudkill. Their Difficult Terrain costs
  heroes and monsters double, whoever comes in or stays there saves or is hurt when the text says so,
  and each reply says which squares they cover, what they do and who is in them. The page of the fight marks
  their ground. Nobody saves against Web at the cast any more, but as their turn starts in it.
- Conjure Woodland Beings goes along with its caster, as Spirit Guardians does.
- A Monk's Deflect Attacks (Deflect Energy from level 13) and a Goliath's Stone's Endurance. The
  fight stops before the damage lands and asks the player, as it does for Shield. When nothing is
  left of a deflected attack it asks once more, whether to throw it back for a Focus Point: `react`
  throws it at the attacker, or at another creature named in `targets`. The uses are counted on the
  sheet.
- The next attack on whoever Guiding Bolt hit has Advantage, and the reply marks them until then.
- A player can hold back their Opportunity Attacks and keep the Reaction for Shield, Counterspell,
  Deflect Attacks or Stone's Endurance: `no_reaction` while no question is open, for the character
  named or the one whose turn it is, until `react` allows them again. It is free at any time. The
  start of a fight says so for whoever has such a Reaction, and so does the reply in which an
  Opportunity Attack took it.
- The page of a fight shades the squares that no hero can see now, with fine dots, so that an empty
  corner and an unseen one look different. The ground shows through, the legend has a line for it,
  and the shade tells nothing of unseen foes.

### Changed

- `cast_or_use` says in its description that Mage Armor, Aid and the like count in the next fights, and
  that `spell` can name whom.
- A turn has room for one spell slot, as the rules say. A second spell that needs one is refused and
  costs nothing, a Shield in one's own turn too. A cantrip can follow.
- `bonus_action` is refused for what takes the action, such as Dodge or a Healer's Kit. Before, it took
  the action and the turn with it.
- Allies have numbers of their own, from 1. They went on from the foes' and told the players how many
  foes there are.
- Replies say more: what a hero concentrates on, that a hero's Opportunity Attack leaves no Reaction
  for Deflect Attacks or Shield, which condition fails a saving throw without a roll, the DC of a
  check, whom Help is for, damage from Graze, and that Undead Fortitude leaves 1 Hit Point. A
  creature that the server lets do nothing passes its turn in words.
- The start of a fight names Open Hand Technique, and what of Alert isn't played. The reply to Second
  Wind says that Tactical Shift isn't.
- The preview of Spirit Guardians says that the cast ends the turn, so that a walk comes first.
- A Short Rest names the wounded friends who had none, as a Long Rest does.
- A ready adventure says when its fight is easy for heroes of a higher level.
- "The Quiet Guests of Eelwick" uses Turn Undead by its rule. Before, it asked for no roll.

### Fixed

- Divine Favor works: each hit with a weapon deals its 1d4 Radiant damage, and an Unarmed Strike doesn't.
  Before, a hit under it ended in an error of the server, and so did the same attack tried again.
- In a fight the same spell twice on somebody counts once, as outside one: two clerics' Bless adds one d4,
  and Divine Favor cast again only lasts longer.
- Great Weapon Fighting treats a 1 or 2 as a 3 on extra damage dice too, such as Hunter's Mark's. Divine
  Smite's dice are the exception.
- A Paladin of level 11 or higher deals the 1d8 Radiant damage of Radiant Strikes with each hit of a
  Melee weapon or an Unarmed Strike. Nothing dealt it before.
- Eldritch Blast deals 1d10 for each beam. From level 5 each beam dealt two dice or more, on top of the
  beams it gained.
- Magic Missile throws all its darts when it names fewer creatures than it has darts.
- Help, Sap and Vex count for one attack of a monster's Multiattack, not for all of them.
- "step-of-the-wind" and "patient-defense", written with hyphens, are the free ways. They spent a
  Focus Point unasked.
- What a story tells of the dead: no conditions that end on them, no turn of theirs, and nobody dead
  stands in Spirit Guardians.
- The shade over squares that nobody sees covers low cover too on a drawn map.
- Spare the Dying shows its range, 15 feet.
- Refusals that misled: help for somebody too far away names the distance, a Short Rest with an NPC's
  Hit Point Dice says that nobody counts them, a deflected attack can be thrown only so far, and
  Uncanny Metabolism's Focus Points come back by no tool.
- Phantasmal Killer and Ensnaring Strike end when their target succeeds on the first save. The caster
  went on concentrating on nothing.
- A feature aimed at a dead creature is refused with the reason, such as Stunning Strike. The refusal
  said only that the target was invalid.

## [0.16.0]

A campaign now keeps its story: what it is about, its acts and scenes, and what came of them, for
this chat and later ones. Whoever would rather play at once takes one of three ready adventures. And
Monks, Barbarians, Rogues, Paladins and Sorcerers use eight more of their class features in fights.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.13.0, whose changelogs have the rest.

### Added

- A campaign keeps its [story](README.md#the-story): a premise, the truth behind it, acts and
  scenes, and what came of them. Two new tools: `plan_story` writes it, and with `now` begins a scene
  and hands over what that scene draws on; `get_story` shows the whole plan. `get_campaign` shows the
  players' part.
- Three ready adventures, each for one evening: "No Rings at Pennyford" (level 1, the rings are gone
  on the day of a wedding), "The Quiet Guests of Eelwick" (level 2, the drowned walk home at dusk)
  and "No Light on Tarrow Pass" (level 3, the fire that guides travellers over a pass is out). Each
  is a premise that comes filled in, with scenes, people with secrets, fights on built-in maps sized
  to the party, and four finished heroes. `start_campaign` with the title begins one, and so does
  `plan_story` with the title as `premise`.
- A new campaign's first reply now asks for a story, and offers the ready adventures. The reply of a
  fight that is over and of a Long Rest says when to note a scene, in a campaign with a story.
- Fights play Patient Defense, Step of the Wind, Steady Aim, Reckless Attack, Frenzy, Sacred Weapon,
  Quickened Spell and Stunning Strike: see [Class features in a
  fight](README.md#class-features-in-a-fight). Patient Defense and Step of the Wind cost a Focus Point
  only when `option` says so.
- `fight_action` plays the `feature` named beside `attack` (Reckless Attack) or `cast_spell`
  (Quickened Spell). One that counts by itself (Sneak Attack, Frenzy, Extra Attack) may still be named
  there and changes nothing; another is refused with what to do instead.
- A spell cast from an item counts as a level 1+ spell for Quickened Spell.
- `get_campaign` and the list of a fight show who rages, dodges, concentrates on a spell or attacks
  recklessly, who Stunning Strike left slowed or open, and which weapon is a Sacred Weapon.
- A hero's sheet names their Reactions that no fight asks about, such as Deflect Attacks. The start of
  a fight says how to call Reckless Attack, Quickened Spell and a Monk's Focus Point. A question about
  a species' option marks what the table plays and counts.
- On a server with sign-in, each tool in the list says whether it needs an account, in
  `_meta["securitySchemes"]`.
- A call of ChatGPT's that needs an account and has no token gets a tool result that asks it to sign
  in (`_meta["mcp/www_authenticate"]`), which is how ChatGPT comes to offer the sign-in. Other apps,
  and a bad or expired token from any app, get the same 401 as before.
- `cast_or_use` with `item` Second Wind (or Wholeness of Body) spends a use between fights. For
  another class feature it says what to do instead.

### Changed

- The list of tools: no tool that was there has another name, title, description or parameter. The
  eight that only read (`get_campaign`, `list_campaigns`, `search_srd`, `get_srd_entry`, `roll_dice`,
  `make_check`, `find_items` and `find_monsters`) now also state `destructiveHint` false. A map
  server's tool that says nothing on it gets false when it only reads, and true when it doesn't.
- The server instructions have one more point, on the story and its two tools.
- A saved NPC no longer dies by accident in a fight. At 0 Hit Points they are Unconscious and make
  Death Saving Throws, and the allies that the server plays knock an NPC foe out with a melee attack. A
  hero's own blow still kills. See [NPCs](README.md#npcs). In a fight, `get_campaign` lists one who lies
  at 0 Hit Points as "down at 0 HP".
- `knock_out` is refused against a creature that lies at 0 Hit Points already: that blow could only kill.
- The line of the damage says "now Bloodied" when a blow makes a creature so. A `dash` with `targets`
  says that it only added movement. The end of a fight names the weapons that were thrown and are
  still on the sheet, and no longer counts a round that nobody played.
- Refusals say more of what to do: a class feature that no fight plays, a potion that is used up, an
  `option` beside `attack`, a Reaction that nobody asked about, a check against a spell's DC in a
  fight. A move that fell short because the way round is longer says so, and so does an attack that
  named Frenzy and didn't get it.
- `make_check` names Powerful Build only for Athletics and Acrobatics.
- Spirit Guardians deals Radiant damage, or Necrotic when an evil creature casts it.
- Campaigns saved before open unchanged. An older server opens a newer campaign and drops the story
  on its first save; heroes and people stay, and an open fight is closed there as by an update.

## [0.15.0]

The page of a fight shows creatures as small pictures, and the ground as a finished picture where the
server has one. A fight leaves its traces on the map. `start_fight` asks for the map when none is
named.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

### Added

- Creatures on the page of a fight have small pictures, from public-domain tiles (CC0) and from
  the project's own, painted before release with an image model and reduced by code (MIT, see the
  NOTICE): all of the SRD's monsters, homebrew ones, heroes with the gear they wear, and NPCs. An
  NPC or a homebrew monster that isn't a humanoid is shown as what its stat block is, or what it
  was made from, only when its name or description says so. The server runs no image model, and
  there is no new dependency. A homebrew monster keeps the picture it was given when it was made.
- On the page each creature is a token, on the map and in the list: the side's shape and color, the
  picture and the letter, a bar for the hurt, large creatures drawn larger, the fallen lying down,
  a mark for whoever acts and for whoever is asked about a Reaction.
  A picture's address changes with it, and the server serves only those of the pages it has drawn.
- A fight leaves traces on the map of its page: blood where a creature was badly hurt or fell, or
  what stands for it for those that don't bleed, and scorch, frost, acid, a lightning burn or ash on
  the squares that an area of damage filled, fading as the rounds pass. They change no rule, the
  newest and strongest stay, and nothing shows that no hero could see when it happened. Fights
  saved before open unchanged: nothing new is stored.
- On a telephone the map keeps its squares large and scrolls in its own box, starting at whoever
  has the turn.
- `--pictures DIR` shows pictures of the built-in maps on the page of a fight, as its ground. What
  blocks, gives cover or slows, the steps and the drops are marked over the picture: quietly, or
  strongly with **Show rules marks** under the map. The legend tells the marks. A map without a
  picture, and every other map, is drawn as before. The README says what a picture has to be like.
- Each built-in map has a line on what the place is and what matters in a fight there.

### Changed

- `start_fight` without a `map` no longer takes the open field. It starts nothing, rolls nothing and
  answers with the maps and their lines, to choose the closest to the scene and call again. An app
  that keeps an old list of tools gets the same, unless it fills in the old default itself.
  `open-field` is named like any other map, and its fight no longer lists the other maps.
- The refusal of a map that isn't there has the line on each built-in one.

## [0.14.0]

A fight now has a page of its own: the map in color, who stands where and how they are doing, live.
It is private until the player lets everyone at the table watch. And there are twelve more maps to
fight on, nine of them with ground at different heights.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

### Added

- A page that shows a campaign's fights and follows them by itself, on a phone too. `start_fight` and
  `get_campaign` end with its link, on a server with `--pages-client-id`. It draws the map with walls,
  steps, heights, rough ground and the ground under Web, Entangle and Black Tentacles, and lists
  everyone with their health and conditions. A foe that no hero can see isn't shown. The page ends
  when the campaign or the account is deleted.
- The page is private at first: it opens only for the player whose campaign it is, who signs in there
  with the account they chose when they connected Glitnir to the chat. A button on it lets everyone
  with the link watch, without an account, and another makes it private again. Pages that are open
  follow a few seconds later.
- `--pages-client-id` turns the pages on. It names a public client at the sign-in service, and the
  README says how to register one. Without it there are no pages and no links.
- Twelve maps: `crypt`, `castle-courtyard`, `ship-deck`, `gorge-bridge`, `mine`, `swamp`, `rooftops`,
  `sewer`, `arena`, `throne-room`, `tower-stairs` and `hilltop-ruin`. Nine of them have ground at
  different heights, such as a wall for archers or a stair to hold.
- A fight on the open field names the other maps, for a scene that has a place.

### Changed

- The drawing of a map with heights counts them from the lowest bare ground, which is `.`, and no
  longer from the ground of the map.

### Fixed

- The Invisible Stalker, and homebrew made from it, has the Invisible condition from the start of a
  fight: attacks on it have Disadvantage and its own have Advantage. `make_ruling` can end the
  condition.

## [0.13.0]

Two things stand out. A long fight answers nearly as quickly as a short one. And whoever a spell holds
gets free as the spell's text says: with an action against Web or Entangle, with a companion's help
from Sleep, with a saving throw where the spell asks for one.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.12.0, whose changelogs have the rest.

### Added

- A character held by a spell can get free: `escape_grapple` in `fight_action` makes the check against
  Web, Entangle, Black Tentacles and the others with one. The turn says what holds the character, the
  check and the DC, and a refused move says what to do first.
- `help` wakes a companion from Sleep, Eyebite or Hypnotic Pattern, and the turn says when somebody
  needs it.
- Monsters and allies held by a spell try to get free when they can harm nobody.

### Changed

- A long fight answers nearly as quickly as a short one. The server keeps the fights played last in
  memory, up to 16 MB, and goes on from there instead of playing the whole fight again at every call.
  After a restart the first call plays the fight from its start once, as before.

### Fixed

- Spells ask for another saving throw when their text says so: Web and Entangle no longer let go by
  themselves at the end of a turn, Blindness/Deafness can now be shaken off, and Dominate Person's
  target saves when it takes damage.
- Damage from the caster's side ends Suggestion, Charm Person and the like on its target, and Stinking
  Cloud poisons for one turn. The reply says what the cloud does on later turns.
- After a Reaction spell on the character's own turn, such as Hellish Rebuke, the turn goes on.
- Hypnotic Pattern and Resilient Sphere take Concentration.
- Sneak Attack counts whenever the attack roll has Advantage, such as against a Restrained or Prone
  target, and no longer counts with Disadvantage. With Vex it counts once a turn. Trying to use it as
  an action tells the whole rule.
- A creature with both Resistance and Vulnerability to a type of damage takes the right amount: halved
  first, then doubled.
- The check to break or escape a rope, manacles and the like tells why it had Disadvantage.
- The memory of the server no longer grows with every call about a fight: the engine kept the last 64
  fights it had played.

## [0.12.0]

Four things stand out. A campaign keeps the people the players don't play, and they fight on either
side. The assistant can draw a battle map for a scene, with towers and canals too, and start a fight
on it. A character can be made one question at a time, and corrected by saying only what changes. And
monsters no longer stand idle: they fight whoever bars the way, so holding a door or a corridor is
harder now.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.11.0, whose changelogs have the rest.

### Added

**NPCs**

- `save_npc` keeps somebody outside the party: a guard, a merchant, a companion, a villain. An NPC has
  a stat block, an attitude, a description, secrets for the game master, wounds, belongings and money.
  `get_campaign` lists them, and shows one in full with `npc`.
- `start_fight` takes NPCs as foes, and `allies` that the server plays at the party's side. An ally
  never places a harmful breath or spell where it affects a hero. The party loses only when nobody on
  its side stands.
- `make_check`, `change_hp`, `change_inventory`, `take_rest` and `make_ruling`'s `revive` work for NPCs. A
  Friendly or Hostile NPC gives Advantage or Disadvantage on checks to influence them.
- `add_character` with `replaces` lets an NPC join the party, with their wounds, belongings and money.

**Battle maps**

- `make_map` draws a map from a setting or a description, with a picture, a code and a link.
  `change_map` changes it, `get_map` shows it again, and `save_map`, `find_maps` and `delete_map` keep
  a library. They need an account. No map is saved under the name of a built-in one.
  They need a map server, which the hosted service doesn't have yet.
- `start_fight` takes the code or link of such a map. Everyone starts where the picture shows their
  letter, and the fight keeps the map even when it is deleted.
- Fights draw thin walls between two cells, and low cover that stands on rough ground.
- Such a map can have ground at different heights, joined by steps. The drawing shows both, distances
  count the height, higher ground hides what lies behind it, and foes and allies come round by the
  steps. A move that an edge stops is told where the steps are. Climbing, falling and flying aren't
  played. The built-in maps are level, as before.
- Such a map can have up to 2,500 squares, and 60 on a side. A big one is drawn whole at the start and in
  `get_campaign`, and otherwise around the creatures only.

**Characters question by question**

- `add_character` can be called with what is known so far. Until the character can be saved, the
  reply is the next question with its options. After that, an unfinished character's reply asks one
  question, with a suggestion where there is one and one call that takes every suggestion. Each of
  these replies names what is still open after the question.
- `drop` in `add_character` takes choices and spells off a character, and `new_name` renames one.

**For developers**

- `--maps-url` names a map server, whose tools are offered beside this server's. It is off by default
  and needs `--sign-in-issuer`. The tools of this server never wait for it. A list of tools or an
  answer of its that an app couldn't take is left out, and an account has 5 calls to it at once.

### Changed

**In fights**

- Monsters fight whoever they can get at. One used to do nothing beside a fighter in the only door
  while a weaker hero stood behind it, and a legendary action was lost when the weakest hero was out
  of its reach. Whoever holds a door or a corridor now takes the blows of all who come through it. A
  grappled monster that can harm nobody tries to escape.
- Divine Smite, Searing Smite, Shining Smite and Ensnaring Strike are cast right after a hit, on the
  creature hit, and are refused otherwise. They used to deal their damage without one. A Critical Hit
  doubles their dice.
- Grapple and Shove take one attack of the Attack action, and no longer end the turn at once.
- A ranged attack with a spell has Disadvantage next to a foe, as one with a bow has. So have the ranged
  attacks of foes and allies, and one that throws or shoots next to a hero stays there.
- The dying can be stabilized: with Spare the Dying, a Healer's Kit, or `help` and a Medicine check.
- Moonbeam, Cloudkill, Flaming Sphere, Guardian of Faith, Vampiric Touch and other lasting spells say
  what they go on doing and the rules engine doesn't play.
- The reply says which foes are fleeing, and when `end_fight` fits. It says how many Unarmed Strikes of
  Flurry of Blows are open, and tells a lost concentration once.
- A move may lead over a creature that can't act, such as a sleeping foe, as over rough ground.
- A fight tells why a number is what it is: "misses (Disadvantage: Dodge)", "takes 4 fire damage
  (Resistance)". It does so for heroes and foes, and says when Advantage and Disadvantage cancel out.
- A long fight holds up nobody else's dice. Each action plays the fight again from its start, which now
  happens beside the other calls. An account has 5 such calls under way at most.
- A fight that had to be closed names the foes it began against.
- A new creature in a fight skips the number that would give it the name of a character or an NPC.
- When more than 12,000 characters happen in a fight before a player can act, as when allies fight on
  after the last hero falls, the reply leaves out the middle and says so.

**Correcting a character**

- `replaces` keeps what isn't given. New choices and spells are added to the old ones, and picks that
  no longer fit are taken off and named. Before, everything had to be given again.
- A correction with `replaces` no longer heals: wounds and spent slots and uses stay unless the class
  levels change. Spent charges of items and rolled Hit Points stay in any case. A house rule stays
  as long as what it was made for does.
- A dead character who is corrected with `replaces` stays dead, and the reply says so. Before, they
  came back to life. Only `make_ruling` with `revive` does that.
- `replaces` with another `name` puts another person in a character's place. They begin with choices of
  their own and at full strength, and have the belongings and the money of the one before, unless
  `equipment` or `gold` is given. Attunements end. A part of the name, such as the first name, still
  means the same character.
- A correction names what else the character has less of: ability scores that fell, and the skills and
  feats that went with a background. A pick that the new background gives by itself is named as such.
- The reply of `add_character` is the whole sheet only for a finished character. On a server without
  accounts, it ends with the campaign's code, as that is the player's only way back.

**Tools**

- The toolkit is now called "Glitnir: RPG Tools". Its rules are still those of the fifth edition. The
  package, its commands and its tools keep their names.
- `remove_item` and `remove_monster` are one tool, `remove_creation`, which removes NPCs too. An app
  that still calls the old ones is told, and so is one that gives the wrong kind.
- The list of tools no longer says "or null" of each argument that can be left out, so it is shorter.
  A null is still accepted.

### Fixed

- Resistance to Bludgeoning, Piercing or Slashing damage holds against magic weapons and spells. A magic
  mace used to get past a Treant's.
- A spell on several creatures reaches everyone named: Aid, Mass Healing Word, Fly, Water Breathing and
  others affected only the first. Mass Heal, Beacon of Hope, Seeming and Jump with a higher slot no
  longer refuse them. Chain Lightning leaps to three more.
- Confusion, Wall of Fire, Wall of Thorns, Wind Wall and Blade Barrier are played for one creature, and
  say so when several are named. They left the others out without a word.
- Spirit Guardians reaches 15 feet and Vampiric Touch 5, for heroes, allies and foes. Both reached
  across the map. Vampiric Touch heals its caster.
- Whoever sees somebody past a wall's corner is seen by them too.
- A spell on oneself, such as Mirror Image, takes nobody else's name.
- A refusal says "no clear line to it" when a wall is the reason, not "out of range", and how far away
  the target is when the distance is.
- A class feature that fights don't play, such as Steady Aim or Reckless Attack, is refused in plain
  words, and no longer sent to `make_ruling`. A Paladin's Channel Divinity no longer offers a Cleric's
  options.
- `change_hp` takes its amount as a number too: 7 as well as "7".
- `roll_dice` refuses "4d6kh3 4d6kh3" as several rolls. It quoted another number of dice.
- When an NPC with secrets joins the party, the reply says that the secrets are deleted.
- A fight writes names as the rules do: "Shield of Faith" and "Hunter's Mark", not "Shield Of Faith"
  and "Hunters Mark". A list that is cut short says "1 more matches".
- One rule for finding a creature by its name, in every tool: the full name first, then the start of
  one, such as "Brenna" for Brenna Ironvow, then any of its words. A tool refuses only when that fits
  two, and names them. `make_check`, `fight_action`'s `character`, `start_fight`'s NPCs and
  `get_campaign` took the full name alone. In a fight whoever still stands comes before the fallen, and
  a stat block's name before a part of an NPC's.
- What can't be undone takes an NPC's full name: `save_npc`, `remove_creation` and `add_character`'s
  `replaces`.
- When `spare` is refused, the reply says what is missing: an Evoker gets Sculpt Spells at level 6, and
  it helps with Evocation spells alone.
- A magic weapon whose entry leaves open which weapon it is, such as a Vorpal Sword, says in a list
  which base weapons there are to choose from. It said "Simple melee; damage none".
- `find_items` lists the campaign's own homebrew that has every word asked for, and knows a homebrew
  weapon by its base: "magic sword" finds a magic longsword of your own among the SRD's. The entry of
  an SRD item or monster names such homebrew too, and a list says how much of it was left out.
- What lasts "until the start of your next turn", such as Ray of Frost's slower Speed, ends as that turn
  starts. It ended with that turn. What a Hammer of Thunderbolts, a Mace of Disruption and a Staff of
  Thunder and Lightning do until the end of your next turn no longer ends too early.

## [0.11.0]

Three things stand out. Monsters use their whole stat blocks, so fights are harder. A player with
Shield or Counterspell ready is asked at the moment it matters. And homebrew items and monsters
follow a player's account into every campaign.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.10.0, whose changelogs have the rest.

### Added

**In fights**

- When Shield or Counterspell can answer an attack or a spell, the fight stops, says what happens and
  waits: `fight_action` with `react` or `no_reaction` goes on.
- A monster's hits do what its text says: a Wolf's Bite knocks Prone, a Crocodile's holds, a Ghoul's
  Claw paralyzes. The reply quotes what stays with the game master, such as a charge or being swallowed.
- `fight_action` takes a `cell`, for a teleport such as Misty Step or the point where a Fireball lands.
  `preview` says whom an area would catch and spends nothing.
- `spare` leaves friends out of an area, as an Evoker's Sculpt Spells does, and `willing` names friends
  who choose to fail a saving throw, for a Polymorph they want.
- A fight opens with the Initiative order and says who was surprised. A character at 0 Hit Points is
  shown as dying, with the Death Saving Throws so far, or as stable.
- A Life Domain Cleric's Disciple of Life and Blessed Healer count, in a fight and outside it.

**Outside fights**

- `make_check` rolls for monsters too, for several creatures at once, and against another creature: its
  Passive Perception, spell save DC, a grapple, an attempt to influence it or a roll of its own. `bonus`
  adds dice such as Guidance's 1d4.
- `search_srd` and `get_srd_entry` find the rules themselves: cover, falling, grappling, travel pace.
- With accounts, homebrew items and monsters are kept on the account and work in all its campaigns.
  `remove_item` is new.
- A class lists its spells, and a spell names its classes.
- The Werewolf, the Giant Centipede, the Giant Wasp and the Monk's Self-Restoration. The entry of a
  creature that can change its form says which one a fight plays.

**For developers**

- `--campaigns-per-account` and `--living-per-campaign` limit what an account keeps,
  `--unlimited-accounts` lets some accounts off, and `--limits-page` names a page about it. All are off
  by default.

### Changed

- Fights are harder. A monster takes the act worth most by the numbers of its stat block: its whole
  Multiattack, a breath, a spell, a bow from afar. In our test fights parties lost 63% of their Hit
  Points where it was 58%, with most of the difference above Challenge Rating 5.
- The toolkit is called "Glitnir: 5e Game Master Tools", and the rules engine it is built on is Doomring.
  The package, its commands and its tools keep their names.
- An argument a tool doesn't have is refused by name, with the ones it has. It was ignored, and the
  call did something else than was asked.
- When a monster's target falls, the rest of its Multiattack goes to another standing enemy within
  reach, or isn't made. The SRD leaves that choice to the game master.
- Monsters roll Initiative with the bonus their stat block prints.
- `make_ruling` refuses to bring a dead character back while six others in the campaign are alive.
- `create_item` refuses the names of starting equipment, such as "Javelins", as it does the SRD's
  other names.
- The tools' descriptions say what each tool does and when it applies, in fewer words, and give the
  assistant no orders. `make_ruling` has a new title. The tools that change nothing when the same call
  comes again say so in their annotations.
- Replies use no dashes: "Hedda attacks Bandit 1: rolls 18, hits."
- A character's spells must be on the spell list of the class that prepares them, unless the table has a
  house rule for it. One made before this check keeps the spells it has.
- A cast at a creature of the wrong type, or at more creatures than the spell affects, is refused before
  the slot is spent.
- An item that casts a Reaction or a spell with a long casting time is refused in a fight and keeps its
  charge.
- Checks count class features, magic items and auras, such as Danger Sense, a Cloak of Elvenkind or a
  Paladin's Aura of Protection.

### Removed

- Arcane Vigor, which isn't in the SRD 5.2. A character who had it plays on without it, and the sheet
  asks for another spell. An item made to cast it casts nothing until it is made anew.

### Fixed

- Striking a creature that is dead already is refused, and costs nothing. It took the turn.
- Entries have the SRD's own words. Hints for another app are gone, attacks show their reach and
  range and stat blocks their Initiative, and about 100 stat blocks have
  the numbers, damage types and immunities that the SRD prints. Ice Knife is there; its explosion is
  left to the game master.
- Refusals are in plain words and say what to do next. When several names on a character are wrong, one
  reply lists them all.
- Names work as the SRD prints them: "8 javelins", "great sword", "high elf". A short name will do for
  an option when only one fits: "protector".
- A hit with a penalty never heals its target.
- A spell that does more than the rules here work out, such as Guiding Bolt's Advantage, says which
  part is done and which is left to tell.
- An attack that misses by cover says so.
- An old homebrew monster that shares its name with a stat block new to the SRD's list stays the
  campaign's own.
- A first name is enough for a character when only one has it.
- Healing says how many Hit Points really came back.
- A failed save with an effect that the rules here don't work out, as with Command or Grease, is told,
  with the text to apply.
- An Opportunity Attack uses the best weapon at hand and names it.
- "Move to" a creature finds every square the attack works from, takes the quickest way past rough
  ground, and isn't fooled by a thin wall. The list below the map says who stands on rough ground.
