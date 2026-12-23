"""Private Leadership pings for committed raid and roster changes."""

import asyncio
import io
import logging
import os
import sqlite3

import discord
from discord.ext import commands, tasks

from . import activity, raider_review
from hyped_ogre.features.characters import availability
from hyped_ogre.features.classrooms.config import BOT_ROLE_ID, GUILD_ID, LEADERSHIP_ROLE_ID

LOG = logging.getLogger(__name__)
CHANNEL_ID = 1583907712880869407


def changes(previous, rows):
    updates = []
    current = {str(row["discord_id"]): row for row in rows}
    for uid, row in current.items():
        old = previous.get(uid)
        if old == row:
            continue
        actions = []
        if not old or old["status"] != row["status"]:
            actions.append("signed up" if row["status"] == "Available" else "marked unavailable")
        if old:
            if old["character_name"] != row["character_name"]:
                actions.append("changed character")
            for key, label in (("signup_note", "sign-up note"), ("absence_note", "absence note")):
                if old[key] != row[key]:
                    actions.append(("updated " if row[key] else "cleared ") + label)
            if old["visible"] != row["visible"]:
                actions.append("changed poster visibility")
        name = discord.utils.escape_markdown(row["character_name"] or "Unregistered")
        updates.append(f"- <@{uid}> · **{name}** {', '.join(actions) or 'updated class, spec or role'}")
    updates.extend(f"- <@{uid}> withdrew" for uid in previous if uid not in current)
    return updates


def summary_view(event, updates=(), overflow=None):
    marker = f"Raid #{event['raid_id']} · Sign-up summary"
    rows = event["rows"]
    available = [r for r in rows if r["status"] == "Available"]
    absent = [r for r in rows if r["status"] != "Available"]
    def esc(value):
        return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))
    header = f"## {marker}\n**{esc(event['title'])}** · {esc(event['raid_at'])}"
    if event.get("panel_channel_id") and event.get("panel_message_id"):
        header += (f"\n[Open raid](https://discord.com/channels/{GUILD_ID}/"
                   f"{event['panel_channel_id']}/{event['panel_message_id']})")
    def render(group, label, note_limit):
        lines = [f"### {label} ({len(group)})"]
        for row in group:
            character = esc(row["character_name"] or "No registered character")
            line = f"- <@{row['discord_id']}> · **{character}**"
            notes = []
            for key, prefix in (("signup_note", "Sign-up"), ("absence_note", "Absence")):
                if row[key]:
                    value = esc(" ".join(row[key].split()))
                    notes.append(f"{prefix}: {value[:note_limit]}" +
                                 ("…" if len(value) > note_limit else ""))
            if notes:
                line += "\n  " + " · ".join(notes)
            lines.append(line)
        return "\n".join(lines)
    from .schedule import signup_role_group
    counts = dict.fromkeys(("Tanks", "Healers", "Melee", "Ranged"), 0)
    for row in available:
        counts[signup_role_group(row["class_name"], row["spec"], row["role"])] += 1
    attendance = (f"### Attending ({len(available)})\n"
                  + " · ".join(f"{label}: {count}" for label, count in counts.items()))
    noted = [row for row in available if row["signup_note"] or row["absence_note"]]
    for limit in (500, 250, 120, 60, 20, 0):
        blocks = [header, attendance, render(absent, "Absent / unavailable", limit)]
        hidden = [r for r in available if not r["visible"]]
        if hidden:
            names = [f"- <@{r['discord_id']}> · **{esc(r['character_name'] or 'Unregistered')}**"
                     for r in hidden]
            blocks.insert(2, "### Hidden on raid poster\n" + "\n".join(names))
        if updates:
            blocks.insert(1, "### Updates\n" + "\n".join(updates[-5:]))
        if noted:
            blocks.append(render(noted, "Sign-up notes", limit))
        if limit == 500:
            full_blocks = blocks.copy()
        if sum(map(len, blocks)) <= 3900:
            break
    else:
        if overflow is None:
            raise ValueError("Raid summary exceeds Discord message limit")
        overflow.append("\n\n".join(full_blocks))
        blocks = [header, attendance, "Full summary attached."]
        if updates:
            blocks.insert(1, "### Updates\n" + "\n".join(updates[-5:]))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(
        *(discord.ui.TextDisplay(block) for block in blocks),
        accent_color=0xB84A3A))
    return view


def summary_marker(message):
    for container in getattr(message, "components", ()):
        for item in getattr(container, "children", ()):
            content = getattr(item, "content", "") or ""
            first = content.split("\n", 1)[0]
            if first.startswith("## Raid #") and first.endswith(" · Sign-up summary"):
                return first[3:]
    return None


class RaidNotifications(commands.Cog):
    def __init__(self, bot):
        self.bot, self.lock = bot, asyncio.Lock()
        self.review_key = None
        self.review_check_at = 0
        self.review_panel = raider_review.Panel(CHANNEL_ID)

    async def cog_load(self):
        if int(os.getenv("HYPED_GUILD_ID") or 0) == GUILD_ID:
            self.bot.add_view(self.review_panel)
            self.maintenance.start()

    async def cog_unload(self):
        self.review_panel.stop()
        task = self.maintenance.get_task()
        self.maintenance.cancel()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def read_pending():
        from cogs import raid_signup as raid
        with raid.database(raid.RAID_DB) as con:
            return [dict(e, scope="raid") for e in activity.pending(con)] + availability.pending(con)

    @staticmethod
    def record(event_id, message_id, scope="raid"):
        from cogs import raid_signup as raid
        with raid.database(raid.RAID_DB) as con:
            (availability if scope == "character" else activity).delivered(con, event_id, message_id)

    async def flush(self):
        from cogs import raid_signup as raid
        async with self.lock:
            events = await asyncio.to_thread(self.read_pending)
            channel = self.bot.get_channel(CHANNEL_ID) or await self.bot.fetch_channel(CHANNEL_ID)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
                raise ValueError("Leadership notification channel is not in Hyped.")
            guild = channel.guild
            leader = guild.get_role(LEADERSHIP_ROLE_ID)
            if (leader is None or channel.permissions_for(guild.default_role).view_channel
                    or not channel.permissions_for(leader).view_channel):
                raise ValueError("Leadership notifications require the private Leadership channel.")
            if guild.me is None:
                raise ValueError("Ogre's guild member is unavailable.")
            trusted = {LEADERSHIP_ROLE_ID, BOT_ROLE_ID}
            if any(isinstance(role, discord.Role) and ow.view_channel is True
                   and role.id not in trusted and not role.permissions.administrator
                   for role, ow in channel.overwrites.items()):
                raise ValueError("Leadership channel has a general-member View Channel allow.")
            permissions = channel.permissions_for(guild.me)
            if not all(getattr(permissions, p) for p in (
                    "view_channel", "send_messages", "read_message_history", "embed_links")):
                raise ValueError("Leadership alerts need View, Send, History and Embed Links.")
            await self.refresh_summaries(channel, raid, events)
            try:
                await raider_review.refresh(self, channel, raid, CHANNEL_ID)
            except (ValueError, sqlite3.Error, discord.HTTPException):
                LOG.exception("Raider review refresh delayed")
            events = [e for e in events if e.get("scope") == "character"]
            if not events:
                return 0
            if not leader.mentionable and not permissions.mention_everyone:
                raise ValueError("Ogre cannot ping the Leadership role in this channel.")
            recent = {}
            async for message in channel.history(limit=100):
                if message.author.id == self.bot.user.id:
                    for embed in message.embeds:
                        if embed.footer.text:
                            recent[embed.footer.text] = message.id
            count = 0
            for event in events:
                scope = event.get("scope", "raid")
                marker = f"{'Character' if scope == 'character' else 'Raid'} activity #{event['event_id']}"
                if marker in recent:
                    await asyncio.to_thread(self.record, event["event_id"], recent[marker], scope)
                    continue
                note = discord.utils.escape_mentions(discord.utils.escape_markdown(event["note"]))
                if scope == "character":
                    name = {"long_absence": "reported a long-term absence",
                            "returned": "cleared their long-term absence",
                            "character_removed": "removed a character"}[event["kind"]]
                    text = f"<@{event['discord_id']}> {name}.\n**Details:** {note or 'No note'}"
                    if event["kind"] in ("long_absence", "returned"):
                        text += "\nExisting raid sign-ups and attendance have not been changed."
                    title = "<Hyped> Roster update"
                else:
                    raid_event = await asyncio.to_thread(raid.read_raid, raid.RAID_DB, event["raid_id"])
                    if raid_event is None:
                        # A deleted raid should not emit a stale leadership ping.
                        await asyncio.to_thread(self.record, event["event_id"], 0, scope)
                        continue
                    name = {"absent": "marked absent", "available": "returned to attending"}.get(
                        event["kind"], "updated their sign-up note")
                    text = f"<@{event['discord_id']}> {name}.\n**Note:** {note or 'No note'}"
                    if raid_event.get("panel_channel_id") and raid_event.get("panel_message_id"):
                        text += (f"\n[Open raid](https://discord.com/channels/{GUILD_ID}/"
                                 f"{raid_event['panel_channel_id']}/{raid_event['panel_message_id']})")
                    title = f"Raid #{event['raid_id']} · Attendance update"
                embed = discord.Embed(title=title, description=text, colour=0xB84A3A)
                embed.set_footer(text=marker)
                update_type = "roster" if scope == "character" else "raid"
                message = await channel.send(
                    content=f"<@&{LEADERSHIP_ROLE_ID}> Ogre has a {update_type} update.",
                    embed=embed,
                    nonce=f"{scope}activity{event['event_id']}",
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, users=False, roles=[leader], replied_user=False))
                await asyncio.to_thread(self.record, event["event_id"], message.id, scope)
                recent[marker] = message.id
                count += 1
            return count

    async def refresh_summaries(self, channel, raid, events):
        def snapshot():
            with raid.database(raid.RAID_DB) as con:
                return activity.summaries(con), activity.summary_ids(con), activity.summary_states(con)
        def save(raid_id, message_id, state):
            with raid.database(raid.RAID_DB) as con:
                activity.save_summary(con, raid_id, message_id)
                activity.save_state(con, raid_id, state)
        def forget(raid_id):
            with raid.database(raid.RAID_DB) as con:
                activity.forget_summary(con, raid_id)
                con.execute("DELETE FROM raid_summary_state WHERE raid_id=?", (raid_id,))
        active, saved, states = await asyncio.to_thread(snapshot)
        active_ids = {r["raid_id"] for r in active}
        recent = {}
        async for message in channel.history(limit=100):
            if message.author.id == self.bot.user.id:
                marker = summary_marker(message)
                if marker:
                    recent[marker] = message
        for event in active:
            ident = event["raid_id"]
            marker = f"Raid #{ident} · Sign-up summary"
            prior = None
            if ident in saved:
                try:
                    prior = await channel.fetch_message(saved[ident])
                except discord.NotFound:
                    pass
                if prior and (prior.author.id != self.bot.user.id
                              or summary_marker(prior) != marker):
                    raise ValueError("Saved raid summary is not Ogre's message")
            prior = prior or recent.get(marker)
            rows = {str(r["discord_id"]): r for r in event["rows"]}
            previous = states.get(ident)
            delta = changes(previous["rows"], event["rows"]) if previous else []
            updates = (delta or (previous or {}).get("updates", []))[-5:]
            state = {"rows": rows, "updates": updates}
            overflow = []
            view = summary_view(event, updates, overflow)
            options = dict(view=view, allowed_mentions=discord.AllowedMentions.none())
            old = [getattr(x, "content", None) for c in prior.components
                   for x in getattr(c, "children", ())] if prior else []
            new = [x.content for c in view.children for x in c.children]
            if not prior or delta or old != new:
                if overflow:
                    options["file"] = discord.File(io.BytesIO(overflow[0].encode()),
                                                   filename="raid-summary.txt")
                replacement = await channel.send(**options, silent=True)
                await asyncio.to_thread(save, ident, replacement.id, state)
                if prior:
                    try:
                        await prior.delete()
                    except discord.NotFound:
                        pass
                prior = replacement
            elif saved.get(ident) != prior.id or previous != state:
                await asyncio.to_thread(save, ident, prior.id, state)
            for item in events:
                if item.get("scope") == "raid" and item["raid_id"] == ident:
                    await asyncio.to_thread(self.record, item["event_id"], prior.id)
        for ident, message_id in saved.items():
            if ident in active_ids:
                continue
            try:
                message = await channel.fetch_message(message_id)
                if (message.author.id == self.bot.user.id and
                    summary_marker(message) == f"Raid #{ident} · Sign-up summary"):
                    await message.delete()
            except discord.NotFound:
                pass
            await asyncio.to_thread(forget, ident)
        for item in events:
            if item.get("scope") == "raid" and item["raid_id"] not in active_ids:
                await asyncio.to_thread(self.record, item["event_id"], 0)

    @commands.Cog.listener()
    async def on_raid_activity_changed(self, guild_id):
        if guild_id == GUILD_ID:
            try:
                await self.flush()
            except (ValueError, sqlite3.Error, discord.HTTPException):
                LOG.warning("Leadership update delayed; saved event will retry.")

    @commands.Cog.listener()
    async def on_classroom_character_changed(self, guild_id, member_id):
        """A successful removal already emits this event after its commit."""
        if guild_id == GUILD_ID:
            try:
                await self.flush()
            except (ValueError, sqlite3.Error, discord.HTTPException):
                LOG.warning("Leadership roster update delayed; saved event will retry.")

    @tasks.loop(seconds=30)
    async def maintenance(self):
        try:
            await self.flush()
        except (ValueError, sqlite3.Error, discord.HTTPException):
            LOG.warning("Leadership notifications delayed; saved events will retry.")

    @maintenance.before_loop
    async def before_maintenance(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(RaidNotifications(bot))
