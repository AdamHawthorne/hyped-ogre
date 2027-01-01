# Hyped Wrapped

The Hyped guild command replies privately. It uses the same Blizzard EU app credentials and guild identity check as the professions census. There is no new configuration or database migration.

- `/wrapped` shows the five highest death totals and a selection of other records.
- `/wrapped stat:Deaths from falling` shows a top ten for one of 25 categories.
- `/wrapped character:Fu Ming` shows each available counter and the character's rank among those reporting it. A character and stat can be combined.
- `/wrapped export:True` attaches a CSV covering the whole roster. Only the configured Ogre owner can request the file. It always contains all 25 columns regardless of the display filters.

These are lifetime character statistics, including activity before joining Hyped. Each alt is separate. The denominator covers the current Blizzard roster returned by Ogre's guild parser, including unregistered characters. Profiles known to be below level 10 are skipped. An unavailable or missing counter stays blank. A reported zero counts. Ties share a rank, with alphabetical display order and a fixed number of places shown.

The first request triggers a scan with at most four simultaneous profile reads and a one-second pause between batches. Concurrent requests share the result for 15 minutes in memory. Rate limits and scan timeouts stop further batches and mark partial results. Blizzard may need a logout to refresh counters. The fetch timestamp is when Ogre obtained the snapshot.

For a year-end comparison, keep dated exports and compare only matching characters with both readings. The command itself does not keep a history or infer account ownership.


## Wrapped 2026 V2 private preview

Run `/wrappedtest` as the configured `OWNER_ID` in a Hyped text channel
where the default @everyone role cannot view the channel. Choose the channel
carefully: any member with access can see the awards and share their personal
card there. This command creates one preview embed; it does not alter other
messages or publish weekly boards. Delete obsolete preview posts manually.
To check the post before making it visible, allow only the owner and Ogre
initially. Give Ogre View Channel, Send Messages, Embed Links and Read Message
History. After review, grant View Channel and Read Message History to the
intended guild roles. Leave @everyone denied so the buttons continue working.
Use the same post. Running the command again creates another message.
The original /wrapped command only replies to its caller.

- New boards open on Hyped Log Awards. Next shows the guild awards and Previous returns to Hyped Log Awards.
- Page two has The Warlord, Dungeon Master, Commitment Issues (quests abandoned),
  Chemical Dependency (flasks plus elixirs, both required), Keyboard Warrior,
  Professional Camper, Swept Away, Master Angler, Duel Master, Spirit Healer's
  Favourite, Gravity Tester and Bottomless Pit (food eaten). Up to three names per
  award share ranks on ties. Removed guild categories remain personal stats.
- Next and Previous switch between guild and WCL in the same message. Both
  use the saved preview after restarts. Older previews keep legacy controls.
- Keyboard Warrior ranks 2026 UTC #in-game-chat messages by Discord author ID,
  including members without a registered character. Only member messages count.
  Exclude bots, webhooks and system messages. This can differ from /channelstats,
  which includes all available history and all authors. No message bodies or IDs
  are saved. Keep five display names plus anonymous counts for ties and ranks.
  Registered mains optionally receive a personal count. An unavailable roster
  database does not block the podium. Incomplete history is discarded.
- My Wrapped lists only the requesting member's registered characters with
  reported stats. It highlights every curated first-place record with its
  own humorous line, plus other standout rankings up to six total if space
  remains. Ties share first place; other small-sample rankings are omitted.
  Additional sections show 2026 logged boss pulls, encounter hours and kill rate,
  plus lifetime dungeon favourites, supplies, travel and adventures where reported.
  Each reading has its own bullet. Back returns from any Full statistics page
  to the same personal card and preserves the portrait and share state.
  On selection, Ogre requests the matching Forever EU character avatar from
  Blizzard's character-media API; the portrait is reused on explicit sharing.
  Missing media, older snapshots without a character ID, rate limits and
  timeouts leave the personal card usable without a portrait. The main awards
  thumbnail, weekly collection and legacy command are unchanged.
- Full statistics pages through all available numeric readings. Leaderboards
  pages through all discovered counter labels (including ID for unfamiliar
  statistics) and shows the top five. Ties share rank; missing data is not zero.
  Full statistics explains the lifetime scope.
- Share My Wrapped sends the displayed character card only after an explicit
  click and a fresh registration/channel check, to the same private channel.
- Persistent panel buttons are bound to the exact posted snapshot and work
  after restart. Individual ephemeral selection sessions expire after ten
  minutes. Preview snapshots and their bindings expire after 90 days.
- The original /wrapped command and 25-column CSV remain unchanged.

The same bounded Blizzard scan now discovers additional finite nonnegative
numeric statistics; fractional values are accepted for unfamiliar statistics.
Units are not guessed (in particular, a time or currency label is not converted
without API evidence). Additional counters require live API verification.
The year label describes the release, not a calendar-year measurement.

On startup and hourly thereafter (once the bot is ready), Ogre checks whether
a successful UTC-day snapshot exists. The same scan lock/cooldown is reused;
a warning-marked scan is retained but not accepted as a daily baseline. Store
the date, roster Blizzard IDs, levels, names, available counters and warning in
a separate SQLite database at `WRAPPED_DB_PATH` (by default `wrapped.db` beside
`DB_PATH`, /data/wrapped.db in production). No registration data is copied.
The database prunes records older than 90 days during the daily check. The
collection does not publish anything. Weekly delta calculation, profession
recipe-change tracking, exact reset baseline scheduling and new-member totals
are future work; first readings and missing counters must not be treated as
zero. Confirm applicable Blizzard retention terms before production rollout.





### Additional awards (private test)

Always Prepared and Swimming Lessons are no longer curated awards or personal
highlights; their original Blizzard counters remain available in Full Statistics.
The Wayfarer and Home Sweet Home use Blizzard's existing flight and hearth counters.

The owner preview optionally reads public 2026 Hyped Warcraft Logs guild reports
using the existing WCL credentials and guild ID. Logged raid kills remain in Full Statistics. Full statistics retains hours and attempts
(including wipes) from completed raid boss encounters for current roster names
matched exactly by character slug. They are participation counters, not actual
/played, active DPS time or all raid time. The per-character overlapping same-boss
pull deduplication prevents ordinary duplicate uploads; separate raid groups
remain independent. Only public guild reports are discoverable, so unlogged,
private or unrelated reports cannot count. Discovery is paginated and bounded;
a failed or incomplete retrieval omits raid awards and reports status
only to the invoking owner. The matched aggregates are stored per preview,
separate from the lifetime snapshots and weekly baseline. Existing previews
remain usable and preserve their original aggregate data. No new weekly or
public board is published. Live WCL schema/identity coverage must be verified
using an owner test command.

The owner can run `/channelstats` for a private top five in #in-game-chat.
It counts Discord authors across available history, including bots. It does
not parse character names from relayed text or produce a file.

### Combat consumables in Wrapped 2026

Personal highlights can include Potion Master (offensive, mana, healing and
defensive potions). Full Statistics also includes those potions plus recognised
runes, healthstones, mana gems, explosives, buffs and other combat items.
These are observed uses, not gold spent or a preparedness score. The spell
allowlist lives in combat_consumes.py. Only successful player casts inside
completed boss pulls count, including wipes. Pre-pots, trash, item creation,
persistent buffs from earlier casts and individual effect ticks do not count.
Use the larger count per character and metric for overlapping copies of
the same pull. Cast pages are filtered by ability ID and bounded. Incomplete
cast coverage omits both counters while retaining participation. The new
counters use existing preview storage and do not alter previous snapshots.

### Swept Away and economy awards

Swept Away uses the guild Booba emoji. New owner previews count Onyxia Tail Sweep (15847) connections per character,
including absorbed hits reported by WCL. No credits for pets, misses, immunities,
other bosses or casts without a hit. The same character and timestamp count once.
The higher count wins for overlapping uploads of the same pull. Other raids
skip this event query. Existing damage readings are never converted to hits.

Economy awards appear for uniquely matched, positive Blizzard lifetime
statistics. They include peak holdings, total and daily earnings, loot, quests,
vendors, auctions and spending. Money rankings show the category and placement
without guessing the unit. Auction purchases and listings show counts. Missing
statistics and ambiguous IDs produce no award. The private owner response flags missing economy awards.

The introduction release checks WCL coverage read-only using the latest daily
roster. Only aggregate report and hit counts are returned.


### Dungeon Master

Sum reported Blizzard lifetime final-boss kills for BRD, LBRS, UBRS, Dire Maul,
Stratholme, Scholomance, Blackmaw Hold and Shaper's Terrace. Count wing finales
separately where available. Use the largest count for duplicate boss labels.
The owner sees the covered bosses after posting. No dungeon entries, raid kills,
intermediate bosses or extrapolation from incomplete Warcraft Logs reports.
These are endgame dungeons, regardless of the character's level on the kill.
Raid Veteran and Auction House MVP are retired. Potion Master remains.


### Hyped Log Awards

Use public Hyped 2026 boss pulls, including wipes. Page one shows up to three
characters per award, shared ranks and a count of further ties at the cutoff.
Both boards use the guild thumbnail. Floor Inspector uses `pepelaughL`, The
Punching Bag uses `sumSmash`, The Pyromaniac uses `LetsFuckingSco` and Clean
Freak uses `Mhm`. Other headings and missing reactions use available guild
Pepe emojis. Winners keep their crowns.
The two event scans run in sequence with at
most two reports in flight. Cache per-pull aggregates for 30 minutes in memory.
Retain completed groups when a later group fails. Show no qualifying data
instead of guessing from an incomplete event group.

- Back from the Dead counts combat resurrection events received from other
  players during boss pulls, excluding self-resurrections and events at or after
  the end of combat. Floor Inspector
  adds time to recorded resurrection or pull end. Last Man Standing counts the
  sole survivor or uniquely last to die on a wipe. The Immortal minimises deaths
  per 100 pulls over at least ten attempts, including zero deaths. Miracle Worker
  ranks each player’s largest single effective heal on a raid player, excluding overheal.
- The Pyromaniac counts tracked explosive casts, Unpaid Intern interrupts,
  Clean Freak dispels and The Ambulance resurrections of other players.
- The Punching Bag ranks the largest single hit received from an enemy. Overcompensating uses the biggest
  single hit on a hostile target. Life Support totals effective healing to other
  raiders across boss pulls, excluding self-heals, pets and overhealing.
- Panic Button requires a healthstone cast with positive HP below 20 percent
  at cast or within the preceding second. Living on the Edge counts deathless
  pulls with a positive HP reading below 5 percent. Mana Bankruptcy sums only
  intervals between consecutive sub-5 percent samples up to ten seconds apart
  while alive. These depend on the resource readings in the reports.

### Hunter death review

Ogre ignores explicitly flagged hunter feigns. An open hunter death is also
retracted when that player uses a recognised active hunter ability at least
half a second later during that pull, before another death or resurrection.
Trap ticks, projectile hits and pet attacks cannot establish survival. An
ambiguous death without contrary evidence remains counted.

The one-time 2026 board review checks the original participant and pull
coverage before changing Floor Inspector, The Immortal, Last Man Standing
and Living on the Edge. It updates the bound snapshot and the original post
without sending another message. A verified edit is skipped on restart.
