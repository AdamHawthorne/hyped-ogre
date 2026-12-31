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
card there. This command makes two new preview posts; it does not alter other
messages or publish weekly boards. Delete obsolete preview posts manually.

- The gold awards embed uses the supplied right-side thumbnail. Positive
  records form one complete list, each with up to three positive reported
  values and shared ranks on ties. The first post covers guild and raid records.
  The second starts with Swept Away when available and carries My Wrapped.
  Neither uses paging. Economy awards are distributed between the posts.
  Only the owner receives coverage details. Loot Goblin has been retired.
  Epic items looted remains in Full Statistics. Walking Honour Point
  prefers an explicit opposing-faction counter, otherwise uses labelled PvP
  deaths. Available guild emoji are resolved at render time. No separate
  All Awards or Leaderboards buttons; the original /wrapped command remains.
- My Wrapped lists only the requesting member's registered characters with
  reported stats. It highlights every curated first-place record with its
  own humorous line, plus other standout rankings up to six total if space
  remains. Ties share first place; other small-sample rankings are omitted.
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

New private previews rank Potion Master (offensive, mana, healing and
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
statistics and ambiguous IDs produce no award. The second post flags missing gold data.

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
