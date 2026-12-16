# Private Warcraft Logs export pilot

In the private Ogre control channel, Leadership can use:

- /logexport report:https://forever.warcraftlogs.com/reports/REPORTCODE
- /logexport report:URL fight_id:1
- /logexport (latest linked Hyped report)

Download the ephemeral ZIP and upload it for analysis. No report data is written to
the raid database or automatically posted. The export contains all completed boss
attempts (including wipes), compositions reported by WCL, master actor and ability
metadata, chronological raw event pages per fight, and a manifest with counts.
It intentionally excludes trash/downtime in this pilot. Consumables already active
before a pull may not be observable. Specs are WCL labels; actual tanking and utility
assignments must be derived from events, not assumed from the labels.

Uses the existing client credentials on the fixed main API host. Only public
reports are supported. Pagination follows nextPageTimestamp until null, and
limits fail explicitly rather than silently returning incomplete data. Single-fight
exports are the fallback for size/time limits. No new scheduled tasks, secrets,
public messages, deployment operations or persistent storage.

Acceptance: compare encounter IDs, player counts, kill/wipe counts and event spans
against WCL for the external benchmark report and a recent Hyped report. Confirm
denial in other channels and for non-Leadership. Verify before enabling raider feedback.
