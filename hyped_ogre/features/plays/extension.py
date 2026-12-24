"""Owner rehearsal only. No public message target and no shared economy."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from pathlib import Path

import discord
from discord.ext import commands

from .game import Ballot, Game, Pack, check_pack

LOG = logging.getLogger(__name__)
GUIDE = "Attach Hyped-Last-Kodo.zip to `!kodo` in this DM to start. Keep it zipped."
MAX_BYTES = 10 * 1024 * 1024


def atomic_write(path, content):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)


class Rehearsal:
    """One checkpoint per owner, independent of the guild databases."""

    def __init__(self, directory, owner):
        self.root = directory / "plays-test" / str(owner)
        self.archive = self.root / "campaign.zip"
        self.slot = self.root / "save.json"
        self.pack = None
        self.token = None
        self.owner = owner

    def install(self, raw):
        check_pack(raw)
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write(self.archive, raw)
        self.pack = None

    def load(self, restart=False):
        if not self.archive.exists():
            raise ValueError(GUIDE)
        if self.pack is None:
            self.pack = Pack(self.archive)
        if self.slot.exists() and not restart:
            saved = json.loads(self.slot.read_text(encoding="utf8"))
            return Game.restore(self.pack.data, saved["path"], saved["roll"])
        return Game(self.pack.data)

    def checkpoint(self, game, token):
        payload = json.dumps({"path": game.path, "roll": game.roll}).encode()
        atomic_write(self.slot, payload)
        self.token = token

    def move(self, owner, token, choice):
        if owner != self.owner or not token or token != self.token:
            raise ValueError("That vote has closed. Resume the current test.")
        game = self.load()
        ballot = Ballot("".join(game.page()["options"]))
        now = time.time()
        ballot.vote(owner, choice, now)
        game.cast(ballot.leaders(now)[0])
        return game


def render(pack, game, mode="play"):
    page = game.page()
    n = len(game.path) + 1
    idx = min(6, (n - 1) // 4)
    panel = page["id"]
    chapter = game.data["chapters"][idx]
    title = page["title"]
    body = page["story"]
    if game.last:
        body = f"**{game.last_title}**\n{game.last}\n\n{body}"
    if mode == "bag":
        panel, title, body = (
            game.inventory(),
            "Moss’s saddlebags",
            " · ".join(game.skills) or "No skills learned yet.",
        )
    elif mode == "roll":
        if game.roll is None:
            raise ValueError("No rescue roll has been made.")
        panel = f"Roll-{game.odds}-{'hit' if game.hit else 'miss'}"
        title, body = (
            "Rescue roll",
            f"Ogre rolled **{game.roll}/100**. Needed {101 - game.odds}+.",
        )
    elif mode.startswith("item"):
        pos = int(mode[-1]) - 1
        if pos < 0 or pos >= len(game.gear):
            raise ValueError("That loop is empty.")
        panel = f"Gear-{game.gear[pos] + 1:02}"
        title, body = "Equipment", f"Saddle loop {pos + 1} of 3"
    e = discord.Embed(title=title, description=body, colour=0xA34435)
    e.set_author(
        name=f"The Last Kodo  ·  {chapter}"
        if not game.done
        else "The Last Kodo  ·  Epilogue"
    )
    portrait = page["portrait"] + ".png"
    art = panel + ".webp"
    e.set_thumbnail(url="attachment://" + portrait)
    e.set_image(url="attachment://" + art)
    lvl = len(game.skills) + 1
    count = len(game.path)
    xp = (
        f" · {count - (0, 5, 13)[lvl - 1]}/{5 if lvl == 1 else 8} XP" if lvl < 4 else ""
    )
    status = "Complete" if game.done else f"Decision {n}/28"
    state = (
        "Independent"
        if game.path.startswith("B")
        else "Horde"
        if game.path
        else "Unsworn"
    )
    if mode == "play" and not game.done:
        info = [state, "12/12 vials"]
        if game.gear:
            info.extend(game.data["items"][i] for i in game.gear)
        if game.skills:
            info.extend(game.skills)
        e.add_field(name="Caravan", value=" · ".join(info), inline=False)
    e.set_footer(
        text=f"Private test · {status} · Level {lvl}{xp} · {game.gold}g · Gear {len(game.gear)}/3 · {panel}"
    )
    files = [
        discord.File(pack.image(portrait), filename=portrait),
        discord.File(
            pack.image(art), filename=art, description=game.data["alt"][panel][:1024]
        ),
    ]
    return e, files


class VoteView(discord.ui.View):
    def __init__(self, cog, page, token):
        super().__init__(timeout=1800)
        self.cog = cog
        self.token = token
        for vote in page["options"]:
            button = discord.ui.Button(
                label=vote,
                style=discord.ButtonStyle.secondary,
                custom_id=f"kodo:{token}:{vote}",
            )

            async def click(interaction, selected=vote):
                await self.cog.choose(interaction, self.token, selected)

            button.callback = click
            self.add_item(button)


class Plays(commands.Cog):
    def __init__(self, owner, directory):
        self.run = Rehearsal(directory, owner)
        self.lock = asyncio.Lock()

    async def screen(self, game, mode="play"):
        embed, files = await asyncio.to_thread(render, self.run.pack, game, mode)
        view = None
        if mode == "play":
            token = secrets.token_hex(10)
            if not game.done:
                view = VoteView(self, game.page(), token)
            await asyncio.to_thread(self.run.checkpoint, game, token)
        return {
            "embed": embed,
            "files": files,
            "view": view,
            "allowed_mentions": discord.AllowedMentions.none(),
        }

    async def choose(self, interaction, token, choice):
        if interaction.user.id != self.run.owner:
            await interaction.response.send_message(
                "Private test only.", ephemeral=True
            )
            return
        await interaction.response.defer()
        try:
            async with self.lock:
                game = await asyncio.to_thread(
                    self.run.move, interaction.user.id, token, choice
                )
                output = await self.screen(game)
                output["attachments"] = output.pop("files")
                await interaction.edit_original_response(**output)
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except (OSError, discord.HTTPException):
            LOG.exception("Private test could not update")
            await interaction.followup.send(
                "Resume the test to recover the last saved decision.", ephemeral=True
            )

    async def open_run(self, mode, attachment):
        if mode not in ("play", "new", "bag", "item1", "item2", "item3", "roll"):
            raise ValueError(
                "Use !kodo, !kodo new, !kodo bag, !kodo item1 (1 to 3) or !kodo roll."
            )
        if attachment:
            if attachment.size > MAX_BYTES:
                raise ValueError("Use the original test pack under 10 MB.")
            raw = await attachment.read()
            await asyncio.to_thread(self.run.install, raw)
        game = await asyncio.to_thread(self.run.load, mode == "new")
        return await self.screen(game, "play" if mode == "new" else mode)

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.id != self.run.owner or not isinstance(
            message.channel, discord.DMChannel
        ):
            return
        words = message.content.strip().lower().split(maxsplit=1)
        if (
            not words
            and len(message.attachments) == 1
            and message.attachments[0].filename == "Hyped-Last-Kodo.zip"
        ):
            words = ["!kodo"]
        if not words or words[0] != "!kodo":
            return
        async with self.lock:
            try:
                response = await self.open_run(
                    words[1] if len(words) > 1 else "play",
                    next(iter(message.attachments), None),
                )
                if response["view"] is None:
                    del response["view"]
                await message.channel.send(**response)
            except ValueError as exc:
                await message.channel.send(str(exc))
            except (discord.HTTPException, OSError):
                LOG.exception("Private DM rehearsal failed")
                await message.channel.send(
                    "Unable to open the test. Retry !kodo to resume."
                )


async def setup(bot):
    owner = int(os.getenv("OWNER_ID", "0"))
    if owner:
        await bot.add_cog(Plays(owner, Path(os.getenv("DB_PATH", "bot.db")).parent))
    else:
        LOG.warning("Private campaign disabled because OWNER_ID is unset")
