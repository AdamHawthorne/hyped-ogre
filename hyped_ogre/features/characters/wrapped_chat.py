"""Attribute only identifiable channel authors. Never read message content."""
import asyncio
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

import discord

from ..channelstats import IN_GAME_CHAT_ID
from . import armory

CHAT = "In-game chat messages (2026)"


def mains(path=None):
    base = "/data/raid_signup.db" if Path("/data").is_dir() else "raid_signup.db"
    db = Path(path or os.getenv("RAID_DB_PATH", base)).resolve()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as con:
        return {str(uid): armory.slug(name) for uid, name in con.execute(
            "SELECT discord_id, MIN(name) FROM characters WHERE is_main=1 GROUP BY discord_id HAVING COUNT(*)=1")}


async def count(guild, roster):
    channel = guild.get_channel(IN_GAME_CHAT_ID) if guild else None
    if not channel or not guild.me:
        return {}, "In-game chat unavailable."
    can = channel.permissions_for(guild.me)
    if not can.read_message_history or not can.view_channel:
        return {}, "Missing in-game chat history access."
    names = {armory.slug(name): name for name in roster if armory.slug(name)}
    counts = Counter()
    skipped = 0
    try:
        owners = await asyncio.to_thread(mains)
        async with asyncio.timeout(100):
            async for msg in channel.history(limit=None, oldest_first=False,
                    after=datetime(2025, 12, 31, 23, 59, 59, tzinfo=timezone.utc),
                    before=datetime(2027, 1, 1, tzinfo=timezone.utc)):
                if msg.created_at.year != 2026 or msg.is_system():
                    continue
                if msg.webhook_id:
                    slug = armory.slug(msg.author.name)
                elif not msg.author.bot:
                    slug = owners.get(str(msg.author.id))
                else:
                    slug = None
                if slug in names:
                    counts[names[slug]] += 1
                else:
                    skipped += 1
    except (discord.HTTPException, sqlite3.Error, OSError, asyncio.TimeoutError):
        return {}, "In-game chat incomplete and omitted."
    return counts, f"Chat: {sum(counts.values())} matched, {skipped} unattributed."
