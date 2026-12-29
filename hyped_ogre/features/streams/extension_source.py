"""Twitch and YouTube: signup, moderation and live-only notices."""
import asyncio
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from hyped_ogre.features.streams import youtube

GUILD_ID = int(os.getenv("HYPED_GUILD_ID", "0"))
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
PREVIEW_CHANNEL_ID = 1564594901746716713
PUBLIC_CHANNEL_ID = 1562121249176424619  # Streams panel and live announcements
OGRE_STREAM_ICON = "https://i.vgy.me/DSSi6n.png"
ACCENT = 0x8C5A3C
STREAM_DB = os.getenv("STREAM_DB_PATH", "/data/streams.db" if os.path.isdir("/data") else "streams.db")
MAX_PER_MEMBER = 3


def twitch_name(value):
    value = value.strip().lower().rstrip("/")
    match = re.fullmatch(r"(?:https?://)?(?:www\.)?twitch\.tv/([a-z0-9_]{4,25})", value)
    if match:
        return match.group(1)
    return value if re.fullmatch(r"[a-z0-9_]{4,25}", value) else None


def stream_link(name, label=None):
    if name.startswith("yt:"):
        title = discord.utils.escape_mentions(discord.utils.escape_markdown((label or name[3:]).replace("[", "(").replace("]", ")")))
        return f"[{title}](https://www.youtube.com/channel/{name[3:]}) · YouTube"
    return f"[{name}](https://www.twitch.tv/{name}) · Twitch"


class TwitchPanel(discord.ui.LayoutView):
    def __init__(self, cog=None, *, preview=True, streams=()):
        super().__init__(timeout=300 if preview else None)
        entries = [
            f"• {link} · {status}" for link, status in streams
        ]
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "## Streams:\n"
                    "Give Ogre Twitch or YouTube channel. Me shout when live."
                ),
                accessory=discord.ui.Thumbnail(
                    OGRE_STREAM_ICON, description="Hyped Ogre livestream icon",
                ),
            ),
            discord.ui.TextDisplay(
                "### Watching:\n"
                + ("\n".join(entries) if entries else "-# No streams registered yet.")
            ),
            accent_color=ACCENT,
        ))
        self.add_item(discord.ui.ActionRow(TwitchRegisterButton(cog), YouTubeButton(cog)))


class TwitchLiveNotice(discord.ui.LayoutView):
    """Live stream notice using real metadata when available."""
    def __init__(self, *, name, title, game, avatar_url=None, stream_thumbnail=None, video_id=None):
        super().__init__(timeout=None)
        platform = "YouTube" if video_id else "Twitch"
        url = (f"https://www.youtube.com/watch?v={video_id}" if video_id
               else f"https://www.twitch.tv/{name}")
        link = "YouTube Live" if video_id else f"twitch.tv/{name}"
        playing = "" if video_id else f"**Playing:** {discord.utils.escape_mentions(discord.utils.escape_markdown(game or 'Unknown'))}\n"
        content = discord.ui.TextDisplay(
            "## Ogre spot stream!\n"
            f"**{discord.utils.escape_mentions(discord.utils.escape_markdown(name))}** streaming on {platform}!\n\n"
            f"{playing}**Stream:** {discord.utils.escape_mentions(discord.utils.escape_markdown(title or 'Live on ' + platform))}\n\n"
            f"[{link}]({url})"
        )
        icon = avatar_url if avatar_url and avatar_url.startswith("https://") else OGRE_STREAM_ICON
        self.add_item(discord.ui.Container(
            discord.ui.Section(content, accessory=discord.ui.Thumbnail(icon)),
            accent_color=0xFF0033 if video_id else 0x9146FF,
        ))
        # Show the stream picture above the Watch button.
        if stream_thumbnail and stream_thumbnail.startswith("https://"):
            self.children[0].add_item(discord.ui.MediaGallery(
                discord.MediaGalleryItem(media=stream_thumbnail, description=f"Live {platform} stream thumbnail"),
            ))
        self.children[0].add_item(discord.ui.ActionRow(discord.ui.Button(
            label="Watch stream", style=discord.ButtonStyle.link,
            url=url,
        )))

class TwitchRegistration(discord.ui.Modal, title="Register Twitch streamer"):
    streamer = discord.ui.TextInput(
        label="Twitch name or URL", placeholder="Twitch username or channel URL",
        max_length=100, min_length=4,
    )

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.register(interaction, str(self.streamer.value))


class TwitchRegisterButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(label="Twitch", style=discord.ButtonStyle.secondary,
                         custom_id="hyped_streams_twitch_v1", disabled=cog is None)
        self.cog = cog

    async def callback(self, interaction):
        if interaction.guild_id != GUILD_ID or interaction.channel_id != PUBLIC_CHANNEL_ID:
            await interaction.response.send_message("Use the Streams panel in the public streams channel.", ephemeral=True)
            return
        await interaction.response.send_modal(TwitchRegistration(self.cog))


class YouTubeRegistration(discord.ui.Modal, title="Register YouTube channel"):
    streamer = discord.ui.TextInput(label="YouTube @handle, channel ID or URL",
                                    placeholder="youtube.com/@YourChannel", max_length=256)

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.register(interaction, self.streamer.value, is_youtube=True)


class YouTubeButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(label="YouTube", style=discord.ButtonStyle.secondary,
                         custom_id="hyped_streams_youtube_v1", disabled=cog is None)
        self.cog = cog

    async def callback(self, interaction):
        if interaction.guild_id != GUILD_ID or interaction.channel_id != PUBLIC_CHANNEL_ID:
            await interaction.response.send_message("Use the public Streams panel.", ephemeral=True)
            return
        await interaction.response.send_modal(YouTubeRegistration(self.cog))


class RemoveTwitchButton(discord.ui.Button):
    def __init__(self, cog, name):
        super().__init__(label="Remove streamer", style=discord.ButtonStyle.danger,
                         custom_id=f"hyped_stream_remove_{name}")
        self.cog = cog
        self.name = name

    async def callback(self, interaction):
        if interaction.guild_id != GUILD_ID or interaction.channel_id != PREVIEW_CHANNEL_ID:
            await interaction.response.send_message("Private testing only.", ephemeral=True)
            return
        if not (interaction.user.guild_permissions.manage_guild or interaction.user.id == OWNER_ID):
            await interaction.response.send_message("Only leadership can remove streamers.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await self.cog.remove_streamer(self.name)
        await interaction.followup.send(f"Removed **{self.name}** from Ogre's watchlist.", ephemeral=True)


class RemoveTwitchView(discord.ui.View):
    def __init__(self, cog, name):
        super().__init__(timeout=None)
        self.add_item(RemoveTwitchButton(cog, name))


@app_commands.guilds(discord.Object(id=GUILD_ID))
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
class StreamsCog(commands.GroupCog, group_name="streams",
                 group_description="Hyped Twitch and YouTube streams"):
    def __init__(self, bot):
        self.bot = bot
        self.task = None
        self.youtube_key = os.getenv("YOUTUBE_API_KEY", "").strip()
        self.youtube_offset = 0
        self.notice_lock = asyncio.Lock()
        self.token = None
        self.token_expires = 0
        self.client_id = os.getenv("STREAMS_CLIENT_ID", "")
        self.client_secret = os.getenv("STREAMS_CLIENT_SECRET", "")
        os.makedirs(os.path.dirname(os.path.abspath(STREAM_DB)), exist_ok=True)
        with self.database() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
                name TEXT PRIMARY KEY, submitter INTEGER NOT NULL,
                last_live INTEGER, message_id INTEGER, was_live INTEGER NOT NULL DEFAULT 0
            )""")

            con.execute("""CREATE TABLE IF NOT EXISTS youtube_channels (
                name TEXT PRIMARY KEY, label TEXT NOT NULL, avatar TEXT, uploads TEXT NOT NULL,
                video_id TEXT
            )""")

    @contextmanager
    def database(self):
        # sqlite3's built-in context manager commits but does not close.
        # Explicit closure avoids locked Twitch DB files on Windows and restarts.
        con = sqlite3.connect(STREAM_DB, timeout=20)
        try:
            with con:
                yield con
        finally:
            con.close()

    def rows(self):
        with self.database() as con:
            return con.execute(
                "SELECT name, submitter, last_live, message_id, was_live FROM subscriptions ORDER BY name"
            ).fetchall()

    async def cog_load(self):
        self.bot.add_view(TwitchPanel(self, preview=False, streams=[]))
        for name, *_ in self.rows():
            self.bot.add_view(RemoveTwitchView(self, name))
        self.task = asyncio.create_task(self.watch_loop())

    def cog_unload(self):
        if self.task:
            self.task.cancel()

    async def channel(self):
        return self.bot.get_channel(PUBLIC_CHANNEL_ID) or await self.bot.fetch_channel(PUBLIC_CHANNEL_ID)

    async def log_channel(self):
        return self.bot.get_channel(PREVIEW_CHANNEL_ID) or await self.bot.fetch_channel(PREVIEW_CHANNEL_ID)

    def panel_entries(self):
        with self.database() as con:
            labels = dict(con.execute("SELECT name,label FROM youtube_channels"))
        entries = []
        for name, _, last, _, live in self.rows():
            status = "Live" if live else (f"Last live: <t:{last}:R>" if last else "Offline")
            if name.startswith("yt:") and not self.youtube_key:
                status = "Tracking paused"
            entries.append((stream_link(name, labels.get(name)), status))
        return entries

    async def refresh_panel(self):
        with self.database() as con:
            con.execute("CREATE TABLE IF NOT EXISTS stream_settings (key TEXT PRIMARY KEY, value TEXT)")
            setting = con.execute("SELECT value FROM stream_settings WHERE key='panel_id'").fetchone()
        if not setting:
            return
        streams = self.panel_entries()
        try:
            await (await self.channel()).get_partial_message(int(setting[0])).edit(
                view=TwitchPanel(self, preview=False, streams=streams))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            logging.exception('STREAMS PANEL REFRESH FAILED')

    async def register(self, interaction, text, *, is_youtube=False):
        if interaction.guild_id != GUILD_ID or interaction.channel_id != PUBLIC_CHANNEL_ID:
            await interaction.response.send_message('Use the public Streams channel to register.', ephemeral=True)
            return
        metadata = None
        if is_youtube:
            query = youtube.channel_filter(text)
            if not query or not self.youtube_key:
                msg = ("Use a YouTube @handle or channel link, not a video." if not query else
                       "YouTube tracking needs a YouTube Data API key. Please contact leadership.")
                await interaction.response.send_message(msg, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            reply = interaction.followup.send
            try:
                metadata = await youtube.resolve(self.youtube_key, query)
            except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, AttributeError, ValueError):
                await reply("Ogre couldn't check YouTube. Try again later.", ephemeral=True)
                return
            if not metadata:
                await reply("No YouTube channel found. Check the handle or channel URL.", ephemeral=True)
                return
            name, label, _, _ = metadata
        else:
            reply = interaction.response.send_message
            name = label = twitch_name(text)
            if not name:
                await reply("Use a Twitch channel name or twitch.tv link.", ephemeral=True)
                return
        with self.database() as con:
            count = con.execute("SELECT COUNT(*) FROM subscriptions WHERE submitter=?", (interaction.user.id,)).fetchone()[0]
            existing = con.execute("SELECT 1 FROM subscriptions WHERE name=?", (name,)).fetchone()
            if existing:
                outcome = "Ogre already watching that streamer."
            elif count >= MAX_PER_MEMBER:
                outcome = "Ogre already watching three streamers for you."
            else:
                con.execute("INSERT INTO subscriptions(name,submitter) VALUES(?,?)", (name, interaction.user.id))
                if metadata:
                    con.execute("INSERT INTO youtube_channels(name,label,avatar,uploads) VALUES(?,?,?,?)", metadata)
                outcome = None
        if outcome:
            await reply(outcome, ephemeral=True)
            return
        self.bot.add_view(RemoveTwitchView(self, name))
        ready = is_youtube or bool(self.client_id and self.client_secret)
        link = stream_link(name, label)
        acknowledgement = (f"Ogre watching {link} now." if ready else
                           f"Registered **{name}**. Twitch API keys needed before live alerts work.")
        await reply(acknowledgement, ephemeral=True)
        await self.refresh_panel()
        await (await self.log_channel()).send(
            f"**{'YouTube' if is_youtube else 'Twitch'} added** · {link} · submitted by <@{interaction.user.id}>",
            view=RemoveTwitchView(self, name),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def remove_streamer(self, name):
        async with self.notice_lock:
            await self._remove(name)

    async def _remove(self, name):
        with self.database() as con:
            row = con.execute("SELECT message_id FROM subscriptions WHERE name=?", (name,)).fetchone()
            con.execute("DELETE FROM youtube_channels WHERE name=?", (name,))
            con.execute("DELETE FROM subscriptions WHERE name=?", (name,))
        if row and row[0]:
            try:
                await (await self.channel()).get_partial_message(row[0]).delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        await self.refresh_panel()

    async def twitch_data(self):
        if not self.client_id or not self.client_secret:
            return None
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if not self.token or time.time() >= self.token_expires - 120:
                async with session.post(
                    "https://id.twitch.tv/oauth2/token",
                    params={"client_id": self.client_id, "client_secret": self.client_secret,
                            "grant_type": "client_credentials"},
                ) as response:
                    response.raise_for_status()
                    auth = await response.json()
                self.token = auth["access_token"]
                self.token_expires = time.time() + auth["expires_in"]
            names = [row[0] for row in self.rows() if not row[0].startswith("yt:")]
            if not names:
                return {}
            result = {}
            headers = {"Client-ID": self.client_id, "Authorization": f"Bearer {self.token}"}
            for i in range(0, len(names), 100):
                params = [("user_login", name) for name in names[i:i+100]]
                async with session.get("https://api.twitch.tv/helix/streams", params=params, headers=headers) as response:
                    response.raise_for_status()
                    data = await response.json()
                for stream in data.get("data", []):
                    result[stream["user_login"].lower()] = stream
            # Twitch stream payloads do not contain profile images.
            # Fetch avatars separately, using the same app token.
            for i in range(0, len(names), 100):
                params = [("login", name) for name in names[i:i+100]]
                async with session.get("https://api.twitch.tv/helix/users",
                                       params=params, headers=headers) as response:
                    response.raise_for_status()
                    profiles = await response.json()
                for user in profiles.get("data", []):
                    key = user["login"].lower()
                    if key in result:
                        result[key]["profile_image_url"] = user.get("profile_image_url")
            return result

    async def youtube_data(self):
        if not self.youtube_key:
            return {}
        with self.database() as con:
            rows = con.execute("SELECT name,label,avatar,uploads,video_id FROM youtube_channels ORDER BY name").fetchall()
        if not rows:
            return {}
        # Six channels x two units x 720 cycles = at most 8640 units per day.
        start = self.youtube_offset % len(rows)
        batch = (rows[start:] + rows[:start])[:6]
        self.youtube_offset = (start + len(batch)) % len(rows)
        return await youtube.poll(self.youtube_key, batch)

    async def reconcile(self):
        async def sync(fetch, is_youtube):
            try:
                data = await fetch()
                if data is None:
                    return
                async with self.notice_lock:
                    await self.apply_notices(data, is_youtube)
            except Exception:
                logging.exception("Stream sync failed for %s", fetch.__name__)
        await asyncio.gather(sync(self.twitch_data, False), sync(self.youtube_data, True))

    async def apply_notices(self, live, is_youtube):
        changed = False
        channel = None
        for name, submitter, last_live, message_id, was_live in self.rows():
            if name.startswith("yt:") != is_youtube or (is_youtube and name not in live):
                continue
            info = live.get(name)
            if not info and not (message_id or was_live):
                continue
            channel = channel or await self.channel()
            if info:
                thumbnail = (info.get('thumbnail_url') or '').replace('{width}', '640').replace('{height}', '360')
                if thumbnail:
                    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
                    parts = urlsplit(thumbnail)
                    if parts.scheme == 'https' and parts.hostname and (parts.hostname == 'jtvnw.net' or parts.hostname.endswith('.jtvnw.net') or parts.hostname == 'ttvnw.net' or parts.hostname.endswith('.ttvnw.net')):
                        params = [(k, v) for k, v in parse_qsl(parts.query) if k != 'ogre_refresh']
                        params.append(('ogre_refresh', str(int(time.time() // 120))))
                        thumbnail = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ''))
                notice = TwitchLiveNotice(
                    name=info.get('label', name), video_id=info.get('video_id'),
                    title=info.get('title') or '', game=info.get('game_name') or '',
                    avatar_url=info.get('profile_image_url'), stream_thumbnail=thumbnail,
                )
                if message_id:
                    try:
                        await channel.get_partial_message(message_id).edit(view=notice)
                    except discord.NotFound:
                        message_id = None
                    except (discord.Forbidden, discord.HTTPException):
                        logging.exception('STREAM LIVE NOTICE EDIT FAILED streamer=%s', name)
                        continue
                if not message_id:
                    message = await channel.send(
                        view=notice, allowed_mentions=discord.AllowedMentions.none(),
                    )
                    message_id = message.id
                    changed = True
                with self.database() as con:
                    if is_youtube:
                        con.execute("UPDATE youtube_channels SET video_id=? WHERE name=?", (info["video_id"], name))
                    con.execute(
                        'UPDATE subscriptions SET was_live=1, message_id=?, last_live=? WHERE name=?',
                        (message_id, int(time.time()), name),
                    )
            else:
                if message_id:
                    try:
                        await channel.get_partial_message(message_id).delete()
                    except discord.NotFound:
                        pass
                    except (discord.Forbidden, discord.HTTPException):
                        continue
                with self.database() as con:
                    if is_youtube:
                        con.execute("UPDATE youtube_channels SET video_id=NULL WHERE name=?", (name,))
                    con.execute(
                        "UPDATE subscriptions SET was_live=0, message_id=NULL WHERE name=?", (name,)
                    )
                if was_live or message_id:
                    changed = True
        if changed:
            await self.refresh_panel()

    async def watch_loop(self):
        await self.bot.wait_until_ready()
        await self.refresh_panel()
        while not self.bot.is_closed():
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception("STREAMS SYNC FAILED")
            await asyncio.sleep(120)

    async def _permission(self, interaction, *, private=False):
        expected_channel = PREVIEW_CHANNEL_ID if private else PUBLIC_CHANNEL_ID
        if interaction.user.id != OWNER_ID or interaction.guild_id != GUILD_ID:
            await interaction.response.send_message("Only Ogre owner can run this command.", ephemeral=True)
            return False
        if interaction.channel_id != expected_channel:
            destination = "private #ogre" if private else "public Streams channel"
            await interaction.response.send_message(f"Run this command in {destination}.", ephemeral=True)
            return False
        return True
    @app_commands.command(name="setup", description="Post Twitch and YouTube registration in public Streams")
    async def setup_panel(self, interaction: discord.Interaction):
        if not await self._permission(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        streams = self.panel_entries()
        try:
            message = await (await self.channel()).send(
                view=TwitchPanel(self, preview=False, streams=streams),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            with self.database() as con:
                con.execute("CREATE TABLE IF NOT EXISTS stream_settings (key TEXT PRIMARY KEY, value TEXT)")
                con.execute("INSERT OR REPLACE INTO stream_settings(key,value) VALUES('panel_id',?)", (str(message.id),))
            await interaction.followup.send(
                f"Ogre posted the Streams sign-up panel: {message.jump_url}",
                ephemeral=True,
            )
        except (discord.Forbidden, discord.HTTPException):
            logging.exception("STREAMS SETUP FAILED")
            await interaction.followup.send("Ogre cannot post in public Streams.", ephemeral=True)

    @app_commands.command(name="previewlive", description="Privately preview the actual Twitch live announcement")
    async def preview_live(self, interaction: discord.Interaction):
        if not await self._permission(interaction, private=True):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = "horriblesnore"
        title, game, avatar, thumbnail = "Sample Twitch stream title", "World of Warcraft", None, None
        try:
            data = await self.twitch_data()
            if data and name in data:
                info = data[name]
                title = info.get("title") or title
                game = info.get("game_name") or game
                avatar = info.get("profile_image_url")
                thumbnail = (info.get("thumbnail_url") or "").replace("{width}", "640").replace("{height}", "360")
        except Exception:
            logging.exception("STREAMS PRIVATE LIVE PREVIEW LOOKUP FAILED")
        await interaction.followup.send(
            view=TwitchLiveNotice(name=name, title=title, game=game, avatar_url=avatar, stream_thumbnail=thumbnail),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    await bot.add_cog(StreamsCog(bot))
