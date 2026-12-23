# Direct guild member export

/guild-member-export privately returns hyped-members.txt for Hyped Guild Tools 0.5.4.
No companion app, public HTTP endpoint or new database is required.
Command is Hyped-only and restricted to guild owner, bot owner or Leadership.
Discord command permissions also require Manage Guild by default; an administrator
can grant the Leadership role access under Server Settings / Integrations.

It reads all registered full names, mains/alts, and checks current Discord member
presence and the configured HYPED_RANK_DISCORD_ROLE_ID or FOREVER_ROLE_ID role.
Missing configuration, API failure or duplicate normalized names rejects the export.
Anonymous G1/G2 groups associate characters from one Discord account without IDs.
Includes LFG registrations as well as roster registrations. No character records change.

Copy the complete attachment into /hyped import, Preview, Accept, /hyped members.
Choose the actual target rank, optionally include alts, Prepare rank sync.
Enable clicks in Rank Review, Apply rank and Confirm per player. Only adjacent
Social / Alt promotions are permitted. Higher/special ranks retained; no demotions.
The HGT v4 export includes positive Hyjal eligibility only for explicitly approved
Raiders with at least three credited nights in the last four. It sends unknown
for everyone else because v4 cannot express a separate review decision.
Export view lasts 24 hours; actions require export <=15 minutes and roster <=2 minutes.

The new extension is loaded by bot.setup_hook; existing on_ready guild command sync
registers it after deployment. No secrets or Fly configuration changes required if
FOREVER_ROLE_ID is already set. Test the private command and one game promotion.

Tests: python -m unittest discover -s tests -p 'test_guild_member_sync.py'.

## Raider review

Ogre maintains one private post in Ogre Updates once three Hyjals are archived.
The dates link to saved Warcraft Logs reports when available. Officers should
discuss performance before one officer records the group's decision.

- **Promotion review** lists members credited for each of the last three archived
  Hyjal raids. Choose a player and select **Promote to Raider** or **Not this time**.
- **Current Raiders** lists carried-over labels first. Use **Keep Raider** to
  confirm one or **Remove Raider** to clear it. Check attendance before approval.
- **Passed over** allows reconsideration of eligible players in the same window.
  A new completed Hyjal starts another review window. No automatic promotions
  or removals occur. The older three-of-four grace check remains advisory.

Mark selected no-shows Absent before completing a raid. Completion credits pending
selected members. On mixed nights an Ony-only assignment does not count.
Confirm a bench appearance in Forever Attendance by setting the Bench row to
Attended. Earlier completions could mark bench automatically, so check those
nights before using the combined bench confirmation and approval button.
Late counts. Pending, Excused, Absent and sign-ups alone cannot qualify.

The first schema upgrade copies existing labels once from the previous rule.
The next normal Sheets sync fills the selection field on existing attendance.
Decisions apply to a Discord account across characters and are recorded with
the officer, time and raid IDs. The public Characters board and Forever Roster
update on their usual refresh cycles. No Discord role or in-game rank changes.
