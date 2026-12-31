"""Rank Discord authors independently from optional roster attribution."""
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
        return {}, [], "In-game chat unavailable."
    can = channel.permissions_for(guild.me)
    if not can.read_message_history or not can.view_channel:
        return {}, [], "Missing in-game chat history access."
    counts = Counter()
    labels = {}
    try:
        # Allow for pagination/rate limits on the full year. Runs alongside WCL.
        async with asyncio.timeout(420):
            async for msg in channel.history(limit=None, oldest_first=False,
                    after=datetime(2025, 12, 31, 23, 59, 59, tzinfo=timezone.utc),
                    before=datetime(2027, 1, 1, tzinfo=timezone.utc)):
                if msg.created_at.year != 2026 or msg.is_system() or msg.author.bot or msg.webhook_id:
                    continue
                uid = msg.author.id
                counts[uid] += 1
                labels.setdefault(uid, " ".join(msg.author.display_name.split()) or "Member")
    except (discord.HTTPException, OSError, asyncio.TimeoutError):
        return {}, [], "In-game chat history incomplete. No partial winner shown."

    # Keep only podium/leaderboard names and anonymous totals for ties and ranks.
    leaders = [(labels[uid] if i < 5 else "", total)
               for i, (uid, total) in enumerate(counts.most_common())]
    status = f"Chat: {sum(counts.values()):,} member messages from {len(counts):,} Discord authors."
    try:
        owners = await asyncio.to_thread(mains)
    except (sqlite3.Error, OSError):
        return {}, leaders, status + " Personal chat links unavailable."
    roster_names = {armory.slug(name): name for name in roster if armory.slug(name)}
    unique = Counter(owners.values())
    personal = {roster_names[slug]: total for uid, total in counts.items()
                if (slug := owners.get(str(uid))) in roster_names and unique[slug] == 1}
    return personal, leaders, status
