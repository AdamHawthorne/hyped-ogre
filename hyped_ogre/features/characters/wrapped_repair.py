"""One in-place repair of the published 2026 board. Never send a new message."""
import asyncio
import json
import logging
from dataclasses import replace

import discord

from . import wrapped_events as events, wrapped_raids as raids, wrapped_v2 as v2
from ..classrooms.config import GUILD_ID

TARGET = 1588321618403270839
# Only consider messages that already existed when the repair was requested.
CUTOFF = (1798762920000 - 1420070400000) << 22  # 1 Jan 2027, 00:22 UTC
AFFECTED = (events.FLOOR, events.IMMORTAL, events.LAST, events.EDGE)
VERIFIED = ("verified-floor", "verified-changed", "verified-same")


def binding(store):
    with store.connection() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS wrapped_floor_review (
            target INTEGER PRIMARY KEY, message_id INTEGER, state TEXT NOT NULL)""")
        saved = con.execute("SELECT message_id,state FROM wrapped_floor_review WHERE target=?",
                            (TARGET,)).fetchone()
        if saved and saved[1] in VERIFIED:
            return None
        if saved and saved[0] is not None:
            row = con.execute("SELECT message_id,channel_id FROM previews WHERE message_id=?",
                              (saved[0],)).fetchone()
        else:
            row = con.execute("""SELECT message_id,channel_id FROM previews
                WHERE (channel_id=? OR message_id=?) AND message_id<?
                ORDER BY message_id DESC LIMIT 1""", (TARGET, TARGET, CUTOFF)).fetchone()
        if not row:
            con.execute("INSERT OR REPLACE INTO wrapped_floor_review VALUES(?,NULL,'missing')", (TARGET,))
            return None
        if not saved or saved[0] is None:
            con.execute("INSERT OR REPLACE INTO wrapped_floor_review VALUES(?,?,'checking')", (TARGET, row[0]))
        return (*row, saved[1] if saved else "checking")


def save(store, mid, state, snapshot=None):
    with store.connection() as con:
        if con.execute("UPDATE wrapped_floor_review SET state=? WHERE target=? AND message_id=?",
                       (state, TARGET, mid)).rowcount != 1:
            raise ValueError("Missing review binding")
        if snapshot is not None:
            rows = dict(snapshot.raid_rows)
            if snapshot.chat_leaders:
                rows["_chat_leaders"] = snapshot.chat_leaders
            if con.execute("""UPDATE preview_raid_stats SET payload=? WHERE message_id=?
                    AND EXISTS(SELECT 1 FROM previews WHERE message_id=? AND stamp=?)""",
                    (json.dumps(rows, allow_nan=False), mid, mid, snapshot.stamp)).rowcount != 1:
                raise ValueError("Missing board snapshot")


def corrected(snapshot, fresh, status):
    """Require the same complete pull coverage before replacing any counters."""
    if not status.endswith(" Raid events checked.") or not fresh:
        return None
    previous = snapshot.raid_rows
    coverage = {name for name, row in previous.items() if raids.PULLS in row}
    if coverage != set(fresh):
        return None
    rows = {name: dict(row) for name, row in previous.items()}
    for name in coverage:
        before, after = previous[name], fresh[name]
        if any(before.get(k) != after.get(k) for k in (raids.PULLS, raids.KILLS, raids.HOURS)):
            return None
        if after[raids.PULLS] >= 10 and events.IMMORTAL not in after:
            return None
        for key in AFFECTED:
            rows[name].pop(key, None)
            if key in after:
                rows[name][key] = after[key]
    if not any(events.FLOOR in row for row in rows.values()):
        return None
    return replace(snapshot, raid_rows=rows)


def matches(message, bot_id, mid, cid):
    return (message.id == mid and message.channel.id == cid and TARGET in (mid, cid)
            and message.guild.id == GUILD_ID and message.author.id == bot_id
            and len(message.embeds) == 1
            and message.embeds[0].title in (v2.WCL_TITLE, v2.LEGACY_WCL_TITLE, "Hyped Awards")
            and any(getattr(button, "custom_id", None) == "hyped_wrapped_v2:mine"
                    for row in message.components for button in row.children))


async def repair(cog):
    store, bot = cog.store, cog.bot
    bound = await asyncio.to_thread(binding, store)
    if not bound:
        return True
    mid, cid, state = bound
    staged = state in ("pending-floor", "pending-changed", "pending-same")
    channel = bot.get_channel(cid) or await bot.fetch_channel(cid)
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
        await asyncio.to_thread(save, store, mid, "wrong-board")
        return True
    message = await channel.fetch_message(mid)
    if not matches(message, bot.user.id, mid, cid):
        await asyncio.to_thread(save, store, mid, "wrong-board")
        return True
    snapshot = await asyncio.to_thread(store.preview, mid, cid)
    if not snapshot or not snapshot.raid_rows:
        await asyncio.to_thread(save, store, mid, "no-snapshot")
        return True
    if not staged:
        await asyncio.to_thread(save, store, mid, "checking")
        async with cog.preview_lock:
            fresh, status = await raids.collect(snapshot.rows, death_review=True)
        updated = corrected(snapshot, fresh, status)
        if updated is None:
            reason = "coverage-mismatch" if status.endswith(" Raid events checked.") else "incomplete"
            await asyncio.to_thread(save, store, mid, reason)
            return reason == "coverage-mismatch"
        state = "pending-changed" if updated.raid_rows != snapshot.raid_rows else "pending-same"
        if updated.ranking(events.FLOOR)[:3] != snapshot.ranking(events.FLOOR)[:3]:
            state = "pending-floor"
        snapshot = updated

    board = v2.wcl_board(snapshot, guild=channel.guild)
    async with v2.BOARD_EDIT:
        message = await channel.fetch_message(mid)
        if not matches(message, bot.user.id, mid, cid):
            await asyncio.to_thread(save, store, mid, "wrong-board")
            return True
        # Commit a complete snapshot together with its pending state. A restart
        # resumes the same edit without re-scoring or creating another post.
        if not staged:
            await asyncio.to_thread(save, store, mid, state, snapshot)
        if not same_page(message.embeds[0], board):
            await message.edit(embed=board, view=v2.Panel(cog, page=0, count=2),
                               allowed_mentions=discord.AllowedMentions.none())
        verified = await channel.fetch_message(mid)
        if not matches(verified, bot.user.id, mid, cid) or not same_page(verified.embeds[0], board):
            return False
        await asyncio.to_thread(save, store, mid, state.replace("pending-", "verified-"))
    return True


def same_page(a, b):
    def content(embed):
        return embed.title, embed.description, [(f.name, f.value) for f in embed.fields]
    return content(a) == content(b)


async def run(cog):
    for delay in (0, 30, 90):
        await asyncio.sleep(delay)
        try:
            if await repair(cog):
                return
        except Exception as exc:
            if isinstance(exc, discord.NotFound):
                reason = "not-found"
            elif isinstance(exc, discord.Forbidden):
                reason = "forbidden"
            else:
                reason = "failed"
            await asyncio.to_thread(record_error, cog.store, reason)
            logging.getLogger(__name__).warning("Wrapped correction delayed (%s)", type(exc).__name__)


def record_error(store, reason):
    with store.connection() as con:
        con.execute("""UPDATE wrapped_floor_review SET state=? WHERE target=?
                     AND state IN ('checking','failed','not-found','forbidden','incomplete')""",
                    (reason, TARGET))
