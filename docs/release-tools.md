# Character hub, raid activity and post-launch LFG

## Character editing and board

`/characters` opens the existing private character editor in any Hyped guild
channel. It reuses the same registered characters as raids and LFG.
Create a guild-visible `#characters` channel and run `/postcharacters` there
as Ogre's owner, server owner or Leadership. Discord's default command
visibility is Manage Server; allow Leadership to use the posting command in
Server Settings > Integrations rather than widening their server permissions.

The board is a persistent standard embed grouped into Tanks, Healers,
Melee and Ranged, listing only main characters. Each role has three inline
fields: character / Discord member, Lvl, and Attendance. Level uses the last
saved WoWSims export as a snapshot, not a live in-game level, and shows N/A
when no valid export level exists. Within each role, mains are ordered by
highest saved level, then highest attendance, then alphabetically, with
unknown values last. The guild mark is displayed as a compact icon
beside the **Characters** heading (embed author icon), without a right-hand
thumbnail or introductory embed description. Ogre writes the separate message
`Add yer name to mighty Hyped roster!` immediately above the embed.
The panel uses Ogre's muted gold accent and has no footer link, banner or footer text. The three-column role layout is preserved. The four buttons are **Add**,
**Manage**, **WoWSims** and **Remove / Absent**. All member actions open privately.
Repeating `/postcharacters` refreshes the saved message; a confirmed missing
message can be recreated. A normal guild roster fits in one embed. If Discord's
limits are reached, Ogre adds visible continuation messages rather than hiding
characters behind pagination. Transient API failures do not discard profiles.
Automatic updates run every minute and never ping displayed members.

Attendance is calculated per Discord member across the last four completed
guild raids. Bench completion is recorded as attended; Attended, Late and AFK
receive credit. The roster currently displays the snapshot character level instead
of item level. The item level is still calculated for other gear workflows
only when every equipped item's level can be resolved from saved WoWSims gear.
Missing or partial gear data shows `N/A`; no live armory data is inferred.

WCL is omitted until a Warcraft Logs connection and verified Forever
character/realm/zone identity are available.

**Remove / Absent** lets a member report a long-term absence, clear it when
they return, or select one of their characters for the existing two-step
removal flow. Long-term absence details stay private and do not alter raid
sign-ups or attendance. Character removal remains blocked while the character
has raid history or a public LFG plan. Successful absence/return/removal
changes queue a durable private Leadership alert; repeat forms do not duplicate
alerts.

## Leadership display controls on the public Characters board

The public V1 board keeps its four role sections and three columns. Member
profile links are shown only if **every** role's linked rows fit Discord's
1,024-character field limit. If any role exceeds that limit, all roles switch
to plain character names, with no @Discord mentions, preserving alignment.
Only exceptionally long plain-name groups require visible continuations.

Leadership can use the private slash command group `/roster`:

- `/roster name character:<select> display_name:<text>`: change the name
  **on the public Characters board only**, up to 40 characters.
- `/roster reset-name character:<select>`: restore the registered name.
- `/roster hide character:<select>`: omit a main from the public board.
- `/roster show character:<select>`: restore a hidden main.
- `/roster overrides`: privately list every renamed/hidden main and its ID.

Autocomplete includes hidden mains so they can be restored. These commands
require guild ownership or the existing Leadership role (Discord's initial
slash command permission defaults to Manage Server; permit Leadership under
Integrations if necessary). All acknowledgements are ephemeral and edits
refresh tracked public boards without role pings. In case of Discord failure,
the saved override retries on the usual one-minute board refresh.

The overrides live in the additive `character_board_overrides` table in
`raid_signup.db`. They **never** rename or remove canonical characters,
alter sign-ups, change Sheets, update attendance, modify LFG visibility,
or affect class/off-spec classroom access. The private V2 pilot uses
canonical data and is not filtered by V1 board hiding.

## Off-spec and classroom access

Characters > select character > **Off-spec** stores a secondary spec and role
on that character. It does not change which character is Main or Alt and does
not change the primary role used for raid sign-ups. Feral can choose Tank or
DPS. Clearing the off-spec removes only access no other registered character
or spec still qualifies for.

For example, a Retribution/DPS Paladin with Protection/Tank off-spec gets
Paladins, DPS and Tanks. Holy plus Protection gets Healers and Tanks. Class
changes clear the old off-spec; foreign-character and stale-class updates
are rejected. Existing characters default to no off-spec and keep their IDs,
exports and sign-ups. Raid Sheets retain their primary-role layout.

## Leadership alerts

New/changed signup notes, cleared notes, and newly submitted/changed absences
queue an event in the same transaction as the saved update. Repeating an
unchanged form does not queue another alert, including concurrent submissions.
Returning to Attend after an absence sends a correction, so Leadership does
not see only an older absence notification.
No old notes/absences are backfilled on migration.

Ogre posts silent raid sign-up summaries in the private Leadership updates
channel `1583907712880869407`. Roster alerts use the same channel and ping
only Leadership `1225004372396867685`. Active summaries are recreated there
on the next refresh. Existing messages in the old channel stay in place.

The bot checks that the target is in Hyped and is not visible to general-member
roles. Ogre needs View Channel, Send Messages, Read Message History, Embed
Links and the ability to mention Leadership. Allow Attach Files for oversized
summaries.

An immediate event hook attempts delivery after successful player actions;
a 30-second worker retries pending changes. A saved activity marker and the
recent 100 bot messages recover an uncertain send without routinely repinging
on restart. This is a retryable outbox, not a distributed exactly-once delivery
guarantee. Deleted raids' undelivered updates are retired without a stale ping.

## Attendance and archive

The permanent Google attendance sheet remains editable. Valid known
raid/member/character rows are mirrored into the existing SQLite attendance
table on sync and after bot-written attendance updates. Late arrivals count
as attended; Sheet Absent maps to local No-show; Excused gets no attendance
credit. Unknown/foreign IDs and invalid statuses are ignored. Officer notes
and manual exceptions are retained.

Completion marks pending selected players Attended and preserves existing outcomes.
Bench stays Pending until an officer marks Attended in Forever Attendance.
See [Raider review](member-review.md#raider-review) for promotion and removal. Completed raid tabs are hidden, never deleted,
after permanent attendance synchronization. Permanent tabs remain visible;
the final visible worksheet is never hidden. Archived public raid cards keep
their history and close attendance actions. Hidden archived management tabs
are not recreated on every background pass.

## Everyday LFG mode

The existing board starts in **launch** mode. After launch, leadership can
run `/lfg-mode live` in the board channel. The live Add / Update flow uses a
registered character and free-text activity/zone, availability in UK time,
who is needed, and notes. It supports levelling, dungeon and PvP group plans
without obsolete launch-day/time prompts. The dungeon wishlist picker remains.

`/lfg-mode launch` returns to the preserved launch plans. Live plans have a
separate table and removing one never deletes the original launch record,
dungeon request or another member's plan. No channel is renamed or mode
switched automatically by deployment. `/postlfglfm` restores/refreshes the
anchor; the existing scrollable continuation layout remains in use.

## Additive persistence

- `characters.off_spec` and `characters.off_role`: empty defaults, separate
  from the unchanged primary spec/role fields.
- `raid_activity_events`: durable delivered/pending notification journal.
- `character_panels`: guild/channel/message/page for persistent boards.
- `lfg_settings` and `lfg_live_plans`: mode and current group plans in the
  existing LFG database. Original launch/dungeon records remain intact.

The existing Fly backup/volume guard applies before deployment. Code rollback
does not remove these additive fields/tables or undo saved profile changes.

## Verification

Offline tests use temporary SQLite databases and fake Discord/Sheets
transports. They cover same-character off-spec roles, class changes, legacy
migration, ephemeral commands, persistent board lifecycle, partial item levels,
durable private notification delivery, concurrency/deduplication, archive
properties, attendance exceptions/bench credit, LFG mode preservation and the
real announcement/reaction handlers.

Live checks still require Discord and the connected Google workbook:

1. Open `/characters` outside the signup channel and verify privacy. Add a
   real off-spec and check the resulting role channels.
2. Use a private test raid with consenting selected members to check the
   selected-player ping and custom check reaction. Acknowledgement removes the
   name from that message and does not remove the signup or ping again.
3. Add/change a note and submit absence. Verify the silent summary
   in the private updates channel and that an identical repeat causes no repost.
4. Use an isolated workbook/database or a genuine completed raid to verify
   the real completion/archive round-trip. Do not insert fake completed raids
   into live guild attendance/rank eligibility history.

The actual announcement and four raid-night cards are drafts for Adam to post;
this release does not publish them or automatically ping the server.
