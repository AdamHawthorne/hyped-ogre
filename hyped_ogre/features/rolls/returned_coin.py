"""One-off return of a departed member's single coin to the roll channel."""
import logging
from datetime import datetime

import discord

from .coins import UK, coin_standings, coin_total
from .ogre_events import is_unclaimed_drop

LOG = logging.getLogger(__name__)


async def find_holder(con, guild):
    """Require exactly one confirmed Unknown Member. Other API errors propagate."""
    departed = []
    for row in coin_standings(con, guild.id):
        uid = row["user_id"]
        if uid <= 0 or row["coins"] != 1 or guild.get_member(uid) is not None:
            continue
        try:
            await guild.fetch_member(uid)
        except discord.NotFound as exc:
            if exc.code != 10007:
                raise
            departed.append(uid)
    if len(departed) == 1:
        return departed[0]
    LOG.warning("Single coin return skipped: %s eligible holders", len(departed))
    return None


def bind_drop(con, guild_id, uid, message_id):
    """Commit the debit and normal first-reaction claim row together."""
    con.execute("SAVEPOINT returned_drop")
    try:
        con.execute(
            "INSERT INTO roll_coin_drops(guild_id,roll_date,message_id) VALUES(?,?,?)",
            (guild_id, datetime.now(UK).date().isoformat(), message_id),
        )
        if coin_total(con, guild_id, uid) != 1 or not con.execute(
            "UPDATE roll_coin_returns SET message_id=? WHERE guild_id=? "
            "AND user_id=? AND message_id IS NULL", (message_id, guild_id, uid),
        ).rowcount:
            con.execute("ROLLBACK TO returned_drop")
            return False
        return True
    except Exception:
        con.execute("ROLLBACK TO returned_drop")
        raise
    finally:
        con.execute("RELEASE returned_drop")


async def return_coin(con, guild, channel, emoji):
    """Resume an interrupted post without funding a second drop."""
    if channel.guild.id != guild.id:
        raise ValueError("Roll channel is outside the configured guild")
    row = con.execute(
        "SELECT user_id,message_id FROM roll_coin_returns WHERE guild_id=?", (guild.id,)
    ).fetchone()
    if row is None:
        uid = await find_holder(con, guild)
        if not con.execute(
            "INSERT OR IGNORE INTO roll_coin_returns(guild_id,user_id) VALUES(?,?)",
            (guild.id, uid),
        ).rowcount:
            return False
        message_id = None
    else:
        uid, message_id = row
    if not uid:
        return False
    if message_id:
        if not is_unclaimed_drop(con, guild.id, message_id):
            return False
        try:
            message = await channel.fetch_message(message_id)
        except discord.NotFound as exc:
            if exc.code == 10008:  # Unknown Message, release the unclaimed debit.
                cancel_unclaimed(con, guild.id, message_id)
            raise
        if any(r.me and str(r.emoji) == emoji for r in message.reactions):
            return False
    else:
        # Recheck the saved candidate on retries in case they have returned.
        if row is not None:
            try:
                await guild.fetch_member(uid)
                return False
            except discord.NotFound as exc:
                if exc.code != 10007:
                    raise
        if guild.get_member(uid) is not None or coin_total(con, guild.id, uid) != 1:
            return False
        message = await channel.send(
            "*Ogre found a spare coin under the table!*\nFirst to react keeps it.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if not bind_drop(con, guild.id, uid, message.id):
            await message.delete()
            return False
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException as exc:
        # On ambiguous network/server failures retry against the same message.
        if 400 <= exc.status < 500 and exc.status != 429:
            if cancel_unclaimed(con, guild.id, message.id):
                await message.delete()
        raise
    return True


def cancel_unclaimed(con, guild_id, message_id):
    """ON DELETE SET NULL releases the debit only if nobody won."""
    return con.execute(
        "DELETE FROM roll_coin_drops WHERE guild_id=? AND message_id=? "
        "AND claimed_by IS NULL AND message_id IN "
        "(SELECT message_id FROM roll_coin_returns WHERE guild_id=?)",
        (guild_id, message_id, guild_id),
    ).rowcount == 1
