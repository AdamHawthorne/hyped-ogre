"""Dedicated raid sign-up channels: existing raid identity, bounded migration,
and deletion only after explicitly recorded attendance completion.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace
import asyncio
import logging
import re
import sqlite3

import discord
from .schedule import combined_raid_label, database, read_raid

CATEGORY_ID = 1582473842612379778
UK = ZoneInfo("Europe/London")
MIGRATION_DATES = {"2026-12-16", "2026-12-20"}
LOG = logging.getLogger(__name__)


async def bounded(awaitable, step, *, timeout=15):
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise ValueError(f"Discord timed out during {step}. Existing sign-ups remain saved.") from exc


async def fetch_raid_channels(guild):
    """An unrelated unsupported guild channel type must not block raid channels.

    Retain a fresh API inventory, including IDs of unsupported types, so
    duplicate detection and deletion never rely on a potentially stale cache.
    """
    try:
        return await bounded(guild.fetch_channels(), "fetching raid category channels")
    except discord.InvalidData:
        LOG.warning("Guild channel type unsupported; reading only text channels and categories")
    rows = await bounded(guild._state.http.get_all_guild_channels(guild.id),
                         "fetching compatible raid channels")
    result = []
    for row in rows:
        kind = row.get("type")
        if kind in (0, 5):
            result.append(discord.TextChannel(state=guild._state, guild=guild, data=row))
        elif kind == 4:
            result.append(discord.CategoryChannel(state=guild._state, guild=guild, data=row))
        else:
            # Keep IDs visible to ownership checks, but never edit or delete
            # unsupported channel types.
            result.append(SimpleNamespace(id=int(row["id"])))
    return result


def channel_name(event):
    if event.get("day"):
        day = datetime.fromisoformat(event["day"])
    else:
        day = datetime.fromisoformat(event["raid_at"]).astimezone(UK)
    # Keep the familiar Ony + Hyjal order regardless of the picker slots.
    combined = combined_raid_label(event)
    raids = ["ony", "hyj"] if combined else []
    for slot in ("instance_1", "instance_2", "instance_3"):
        raw = (event.get(slot) or "").partition("(")[0].strip().lower()
        if combined and raw in {"ony", "onyxia", "onyxia's lair", "hyjal", "mount hyjal"}:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
        if slug and slug not in raids:
            raids.append(slug)
    prefix = "-".join(raids)[:75].rstrip("-") or "raid"
    return f"{prefix}-{day:%A}-{day.day}-{day:%b}".lower()


async def sync_channel_name(channel, event):
    expected = channel_name(event)
    if channel.name != expected:
        await bounded(channel.edit(name=expected, reason="Raid schedule updated"),
                      "renaming raid channel")


def raid_picker_label(event):
    date = datetime.fromisoformat(event["raid_at"]).astimezone(UK)
    combined = combined_raid_label(event)
    title = (event.get("custom_title") or combined or event.get("instance_1")
             or event.get("title") or "Raid").strip()
    if combined and title.casefold() != combined.casefold():
        title = f"{combined} · {title}"
    suffix = f" · {date.strftime('%a')} {date.day} {date.strftime('%b')} · #{event['raid_id']}"
    return title[:100-len(suffix)] + suffix


def marker(number):
    return f"Hyped Ogre dedicated raid #{int(number)}"


def all_events(path):
    with database(path) as con:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute("SELECT * FROM raids")]


def migration_candidates(events, now):
    # The owner specifically selected the two upcoming dates. A legacy raid
    # may have a different first instance, a missing panel ID, or a confirmed
    # roster with signup_open false. Never recreate or complete a raid.
    by_day = {}
    for event in events:
        if event.get("archived_at") or event.get("dedicated_migrated"):
            continue
        if not (event.get("signup_open") or event.get("roster_published")):
            continue
        try:
            start = datetime.fromisoformat(event["raid_at"])
            if start.tzinfo is None:
                start = start.replace(tzinfo=UK)
            start = start.astimezone(UK)
        except (TypeError, ValueError, KeyError):
            continue
        day = start.date().isoformat()
        if start > now and day in MIGRATION_DATES:
            by_day.setdefault(day, []).append(event)
    result = []
    for day, rows in sorted(by_day.items()):
        hyjal = [e for e in rows if any("hyjal" in str(e.get(k) or "").lower()
                 for k in ("instance_1", "instance_2", "instance_3", "custom_title", "title"))]
        preferred = hyjal or rows
        if len(preferred) == 1:
            result.append(preferred[0])
        else:
            LOG.warning("Raid migration ambiguous on %s; owner can use the explicit command", day)
    return result


def owned(channel, guild, event):
    return (isinstance(channel, discord.TextChannel)
            and channel.guild.id == guild.id
            and channel.category_id == CATEGORY_ID
            and channel.topic == marker(event["raid_id"]))


def category_for(guild, channels):
    category = next((c for c in channels if c.id == CATEGORY_ID), None)
    if not isinstance(category, discord.CategoryChannel) or category.guild.id != guild.id:
        raise ValueError("Configured raid category is missing or inaccessible.")
    return category


async def ensure_channel(guild, path, event):
    channels = await fetch_raid_channels(guild)
    category = category_for(guild, channels)
    existing = [c for c in channels if owned(c, guild, event)]
    if len(existing) > 1:
        raise ValueError("Multiple marked channels exist for this raid; no duplicate created.")
    if existing:
        channel = existing[0]
        saved = event.get("dedicated_channel_id")
        if saved and saved != channel.id:
            raise ValueError("Saved dedicated channel ID differs from marked channel.")
        await sync_channel_name(channel, event)
    else:
        if not category.permissions_for(guild.me).manage_channels:
            raise ValueError("Ogre needs Manage Channels in the configured raid category.")
        if event.get("dedicated_channel_id") and any(
                c.id == event["dedicated_channel_id"] for c in channels):
            raise ValueError("Saved dedicated channel no longer matches its ownership marker.")
        LOG.info("Raid #%s creating dedicated channel", event["raid_id"])
        channel = await bounded(guild.create_text_channel(
            channel_name(event), category=category, topic=marker(event["raid_id"]),
            reason=f"Ogre raid #{event['raid_id']} sign-ups",
        ), "creating the dedicated channel")
    with database(path) as con:
        con.execute("UPDATE raids SET dedicated_channel_id=? WHERE raid_id=?",
                    (channel.id, event["raid_id"]))
    return channel


def is_panel(message, bot_id, number):
    if message.author.id != bot_id:
        return False
    def walk(components):
        for item in components:
            yield item
            yield from walk(getattr(item, "children", ()))
    return any(getattr(c, "custom_id", None) == f"hyped_raid_{number}_signup"
               for c in walk(message.components))


async def redirect_previous(bot, path, event, message):
    old_channel = event.get("previous_panel_channel_id")
    old_message = event.get("previous_panel_message_id")
    if not old_channel or not old_message:
        return
    try:
        channel = bot.get_channel(old_channel) or await bot.fetch_channel(old_channel)
        original = await channel.fetch_message(old_message)
        if original.author.id == bot.user.id:
            redirect = discord.ui.LayoutView()
            redirect.add_item(discord.ui.TextDisplay(
                f"Raid sign-ups moved to <#{message.channel.id}>. [Open raid sign-up]({message.jump_url})"))
            await original.edit(view=redirect, allowed_mentions=discord.AllowedMentions.none())
    except discord.NotFound:
        pass
    with database(path) as con:
        con.execute("UPDATE raids SET previous_panel_channel_id=NULL, "
                    "previous_panel_message_id=NULL WHERE raid_id=?", (event["raid_id"],))


async def publish(cog, guild, path, event, *, ping_role_ids=None, creator_id=None):
    if event.get("archived_at"):
        raise ValueError("Cannot publish a completed raid.")
    channel = await ensure_channel(guild, path, event)
    LOG.info("Raid #%s dedicated channel resolved", event["raid_id"])
    permissions = channel.permissions_for(guild.me)
    if not (permissions.view_channel and permissions.send_messages and permissions.read_message_history):
        raise ValueError("Ogre needs View Channel, Send Messages and Read Message History in the dedicated raid channel.")
    old_channel, old_message = event.get("panel_channel_id"), event.get("panel_message_id")
    message = None
    if old_channel == channel.id and old_message:
        try:
            message = await bounded(channel.fetch_message(old_message), "reading the saved raid poster")
            if message.author.id != cog.bot.user.id:
                raise ValueError("Saved raid message is not owned by Ogre.")
        except discord.NotFound:
            pass
    if message is None:
        # Recover a send that succeeded just before a process interruption.
        async def find_existing():
            async for candidate in channel.history(limit=50):
                if is_panel(candidate, cog.bot.user.id, event["raid_id"]):
                    return candidate
            return None
        message = await bounded(find_existing(), "checking for an existing raid poster")
    if message is not None:
        await bounded(message.edit(view=cog.make_panel(event)), "updating raid poster")
    else:
        LOG.info("Raid #%s posting dedicated signup", event["raid_id"])
        panel = cog.make_panel(event)
        ping = None
        if not old_message and ping_role_ids:
            roles = [r for r in guild.roles if r.id in set(ping_role_ids) and r.id != guild.id]
            if not permissions.mention_everyone:
                roles = [r for r in roles if r.mentionable]
            if roles:
                try:
                    ping = await channel.send(
                        " ".join(r.mention for r in roles) + " Ogre got raid sign-ups ready!",
                        allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=roles))
                except discord.HTTPException:
                    LOG.warning("Raid #%s optional role ping failed", event["raid_id"])
        try:
            message = await bounded(channel.send(
                view=panel, allowed_mentions=discord.AllowedMentions.none()), "posting raid signup")
        except Exception:
            if ping is not None:
                try:
                    await ping.delete()
                except discord.HTTPException:
                    LOG.warning("Raid #%s could not remove orphaned ping", event["raid_id"])
            raise
    with database(path) as con:
        con.execute("""UPDATE raids SET panel_channel_id=?, panel_message_id=?,
            created_by=COALESCE(created_by, ?), dedicated_migrated=1,
            previous_panel_channel_id=COALESCE(?, previous_panel_channel_id),
            previous_panel_message_id=COALESCE(?, previous_panel_message_id)
            WHERE raid_id=?""",
            (channel.id, message.id, str(creator_id) if creator_id is not None else None,
             old_channel if old_channel != channel.id and old_message else None,
             old_message if old_channel != channel.id else None, event["raid_id"]))
    try:
        await bounded(redirect_previous(cog.bot, path, read_raid(path, event["raid_id"]), message),
                      "redirecting the old poster", timeout=10)
    except (discord.HTTPException, ValueError, TypeError, AttributeError):
        LOG.warning("Raid #%s old poster redirect delayed", event["raid_id"])
    return message


def ordered_events(events, now):
    return sorted((e for e in events if e.get("dedicated_channel_id") and not e.get("archived_at")),
                  key=lambda e: (datetime.fromisoformat(e["raid_at"]) < now,
                                 datetime.fromisoformat(e["raid_at"]), e["raid_id"]))


async def order_channels(guild, path):
    channels = await fetch_raid_channels(guild)
    category_for(guild, channels)
    siblings = sorted((c for c in channels if isinstance(c, discord.TextChannel)
                       and c.category_id == CATEGORY_ID),
                      key=lambda c: (c.position, c.id))
    by_id = {c.id: c for c in siblings}
    managed = []
    for event in ordered_events(all_events(path), datetime.now(timezone.utc)):
        channel = by_id.get(event["dedicated_channel_id"])
        if owned(channel, guild, event):
            managed.append(channel)
            # Startup and regular maintenance also cover already published
            # raids, even when the channel positions are already correct.
            try:
                await sync_channel_name(channel, event)
            except (discord.HTTPException, ValueError):
                LOG.warning("Raid #%s channel rename delayed", event["raid_id"], exc_info=True)
    if not managed:
        return
    ordered = managed + [c for c in siblings if c.id not in {m.id for m in managed}]
    if [c.id for c in siblings] == [c.id for c in ordered]:
        return
    # Discord's bulk channel-position endpoint, used by discord.py move/edit.
    # Touch only text channels in this category and retain their parent/permissions.
    positions = sorted(c.position for c in siblings)
    start = positions[0]
    await bounded(guild._state.http.bulk_channel_update(
        guild.id, [{"id": c.id, "position": start + i} for i, c in enumerate(ordered)],
        reason="Upcoming raids first"), "ordering raid channels")


def mark_completed(path, number):
    with database(path) as con:
        con.execute("UPDATE raids SET dedicated_cleanup_pending=1 WHERE raid_id=? "
                    "AND archived_at IS NOT NULL AND dedicated_channel_id IS NOT NULL",
                    (number,))


async def delete_completed(guild, path, number):
    event = read_raid(path, number)
    if not event or not event.get("archived_at") or not event.get("dedicated_cleanup_pending"):
        return
    target = event.get("dedicated_channel_id")
    if not target:
        return
    channels = await fetch_raid_channels(guild)
    channel = next((c for c in channels if c.id == target), None)
    if channel is not None:
        if not owned(channel, guild, event):
            raise ValueError("Refusing to delete channel outside the configured category or without raid marker.")
        if any(e["raid_id"] != number and (e.get("panel_channel_id") == target
                                          or e.get("dedicated_channel_id") == target)
               for e in all_events(path)):
            raise ValueError("Refusing to delete shared raid channel.")
        try:
            await channel.delete(reason=f"Raid #{number} completed; attendance saved")
        except discord.NotFound:
            pass
    with database(path) as con:
        con.execute("""UPDATE raids SET dedicated_cleanup_pending=0, dedicated_channel_id=NULL,
            panel_message_id=CASE WHEN panel_channel_id=? THEN NULL ELSE panel_message_id END,
            panel_channel_id=CASE WHEN panel_channel_id=? THEN NULL ELSE panel_channel_id END
            WHERE raid_id=?""", (target, target, number))


async def maintain(cog, guild, path):
    events = all_events(path)
    for event in migration_candidates(events, datetime.now(timezone.utc)):
        try:
            await publish(cog, guild, path, event)
            LOG.info("Migrated existing Raid #%s to its dedicated channel", event["raid_id"])
        except Exception:
            LOG.exception("Raid #%s migration delayed", event["raid_id"])
    for event in all_events(path):
        try:
            if event.get("dedicated_cleanup_pending"):
                await delete_completed(guild, path, event["raid_id"])
            elif event.get("previous_panel_message_id") and event.get("panel_message_id"):
                channel = cog.bot.get_channel(event["panel_channel_id"]) or await cog.bot.fetch_channel(event["panel_channel_id"])
                message = await channel.fetch_message(event["panel_message_id"])
                await redirect_previous(cog.bot, path, event, message)
        except (discord.HTTPException, ValueError, sqlite3.Error):
            LOG.exception("Raid #%s channel maintenance delayed", event["raid_id"])
    if any(e.get("dedicated_channel_id") for e in all_events(path)):
        await order_channels(guild, path)
