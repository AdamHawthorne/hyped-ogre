# Hyped Wrapped

The Hyped guild command replies privately. It uses the same Blizzard EU app credentials and guild identity check as the professions census. There is no new configuration or database migration.

- `/wrapped` shows the five highest death totals and a selection of other records.
- `/wrapped stat:Deaths from falling` shows a top ten for one of 25 categories.
- `/wrapped character:Fu Ming` shows each available counter and the character's rank among those reporting it. A character and stat can be combined.
- `/wrapped export:True` attaches a CSV covering the whole roster. Only the configured Ogre owner can request the file. It always contains all 25 columns regardless of the display filters.

These are lifetime character statistics, including activity before joining Hyped. Each alt is separate. The denominator covers the current Blizzard roster returned by Ogre's guild parser, including unregistered characters. Profiles known to be below level 10 are skipped. An unavailable or missing counter stays blank. A reported zero counts. Ties share a rank, with alphabetical display order and a fixed number of places shown.

The first request triggers a scan with at most four simultaneous profile reads and a one-second pause between batches. Concurrent requests share the result for 15 minutes in memory. Rate limits and scan timeouts stop further batches and mark partial results. Blizzard may need a logout to refresh counters. The fetch timestamp is when Ogre obtained the snapshot.

For a year-end comparison, keep dated exports and compare only matching characters with both readings. The command itself does not keep a history or infer account ownership.
