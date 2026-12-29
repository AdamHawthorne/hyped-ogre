"""Owner-only WoWSims release review. No repository credentials or deployment actions."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
import sqlite3

import discord

from cogs import sim_seed
from cogs import sim_updates as updates


LOG = logging.getLogger(__name__)
NONE = discord.AllowedMentions.none()


def record(channel, *, pin=None, message=None, state=None, decision=None):
    with closing(sqlite3.connect(sim_seed.board_path(), timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS sim_reviews (
            channel INTEGER, pin TEXT, message INTEGER, state TEXT, decision TEXT,
            PRIMARY KEY (channel,pin), UNIQUE(channel,message))""")
        if decision:
            changed = db.execute("""UPDATE sim_reviews SET decision=? WHERE channel=? AND pin=?
                AND message=? AND decision IS NULL AND (state='passed' OR ?='skip')""",
                (decision,channel,pin,message,decision))
            return changed.rowcount == 1
        if state:
            db.execute("""INSERT INTO sim_reviews VALUES (?,?,?,?,NULL)
                ON CONFLICT(channel,pin) DO UPDATE SET message=excluded.message,state=excluded.state
                WHERE sim_reviews.decision IS NULL""",(channel,pin,message,state))
        return db.execute("SELECT message,state,decision FROM sim_reviews WHERE channel=? AND pin=?",
                          (channel,pin)).fetchone()


def card(release, state, run, decision=None):
    notes = discord.utils.escape_markdown(discord.utils.escape_mentions(release.notes.strip()),ignore_links=False)
    if len(notes) > 1400:
        notes = notes[:1390] + "…"
    embed = discord.Embed(title=f"WoWSims Forever · {release.tag}", colour=0xE9B95C,
        url=f"https://github.com/{updates.UPSTREAM}/releases/tag/{release.tag}",
        description="**Release notes**\n" + notes)
    status = {"passed":"Passed", "failed":"Failed · update blocked", "pending":"Awaiting compatibility build"}[state]
    if run:
        status += f" · [Check results](https://github.com/{updates.REPO}/actions/runs/{run})"
    embed.add_field(name=f"Installed {updates.VERSION} · Candidate {release.sha[:10]}",
                    value=status, inline=False)
    embed.add_field(name="Patchwerk leaderboard",
        value=("Scores carry over." if release.scores == updates.SCORES else
               "On release, archive scores and re-sim eligible Raider mains one at a time. Other players resubmit."),
        inline=False)
    if decision == "approve":
        embed.add_field(name="Approved · awaiting production merge",
            value=f"Approved version for `cogs/wowsims.lock`\n`{release.pin}`",inline=False)
    elif decision == "skip":
        embed.add_field(name="Skipped",value="Ogre will keep the installed version.",inline=False)
    else:
        embed.set_footer(text="Owner review · Approval records this build for a separate production merge.")
    return embed


class ReviewButtons(discord.ui.View):
    def __init__(self, watcher, ready=True):
        super().__init__(timeout=None)
        self.watcher = watcher
        self.approve.disabled = not ready

    @discord.ui.button(label="Approve update",style=discord.ButtonStyle.secondary,custom_id="ogre:sim:approve")
    async def approve(self, interaction, button):
        await self.watcher.decide(interaction, "approve")

    @discord.ui.button(label="Skip release",style=discord.ButtonStyle.secondary,custom_id="ogre:sim:skip")
    async def skip(self, interaction, button):
        await self.watcher.decide(interaction, "skip")


class Watcher:
    def __init__(self, bot, guild, channel, owner_check):
        self.bot, self.guild, self.channel = bot, guild, channel
        self.owner_check = owner_check
        self.view = ReviewButtons(self)
        self.lock = asyncio.Lock()
        self.task = None

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.loop())

    async def close(self):
        self.view.stop()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def loop(self):
        while True:
            # Daily after the 06:15 UTC runner, plus startup and pending-build retries.
            try:
                pending = await self.refresh()
            except Exception:
                LOG.exception("WoWSims release check failed")
                pending = True
            now = datetime.now(timezone.utc)
            check = now.replace(hour=7, minute=15, second=0, microsecond=0)
            if check <= now:
                check += timedelta(days=1)
            delay = (check-now).total_seconds()
            await asyncio.sleep(min(delay,3600) if pending else delay)

    async def refresh(self):
        async with self.lock:
            release = await asyncio.to_thread(updates.latest)
            if not release:
                return False
            previous = await asyncio.to_thread(record, self.channel, pin=release.pin)
            if previous and previous[2]:
                return False
            try:
                state, run = await asyncio.to_thread(updates.checks, release)
            except (OSError, KeyError, TypeError, ValueError):
                LOG.warning("WoWSims checks unavailable")
                state, run = "pending", None
            if previous and previous[1] == state:
                return state == "pending"
            channel = self.bot.get_channel(self.channel) or await self.bot.fetch_channel(self.channel)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != self.guild or channel.id != self.channel:
                raise ValueError("Unexpected review channel")
            kwargs = dict(embed=card(release,state,run), view=ReviewButtons(self,state=="passed"),
                          allowed_mentions=NONE)
            message = None
            if previous:
                try:
                    message = await channel.fetch_message(previous[0])
                except discord.NotFound:
                    pass
            if message:
                if message.author.id != self.bot.user.id:
                    raise ValueError("Unexpected review author")
                await message.edit(**kwargs)
            else:
                message = await channel.send(**kwargs)
            await asyncio.to_thread(record,self.channel,pin=release.pin,message=message.id,state=state)
            return state == "pending"

    async def decide(self, interaction, action):
        if (not self.owner_check(interaction) or interaction.channel_id != self.channel
                or interaction.message.author.id != self.bot.user.id):
            await interaction.response.send_message("Only Ogre’s owner can review this release.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            try:
                release = await asyncio.to_thread(updates.latest)
                previous = release and await asyncio.to_thread(record,self.channel,pin=release.pin)
                if not previous or previous[0] != interaction.message.id or previous[2]:
                    await interaction.edit_original_response(content="This review is outdated or already decided.")
                    return
                state,run = previous[1],None
                if action == "approve":
                    state,run = await asyncio.to_thread(updates.checks,release)
                    if state != "passed" or previous[1] != "passed":
                        await interaction.edit_original_response(content="Approval requires a passing build for this version.")
                        return
                if not await asyncio.to_thread(record,self.channel,pin=release.pin,
                                                message=interaction.message.id,decision=action):
                    await interaction.edit_original_response(content="Already decided.")
                    return
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                await interaction.edit_original_response(content="Could not verify the release. Try again later.")
                return
            try:
                await interaction.message.edit(embed=card(release,state,run,action),view=None,allowed_mentions=NONE)
            except discord.HTTPException:
                LOG.warning("Release decision saved but review card could not be edited")
            await interaction.edit_original_response(content=(
                f"{release.tag} approved. A separate production merge is still required."
                if action == "approve" else f"{release.tag} skipped."))
