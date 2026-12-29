"""Guild Gear Sim with a separate owner-only test board."""
import asyncio
import io
import json
import logging
import os
import sqlite3
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands
from cogs import sim_local, sim_board, umbrinoth
from cogs.emojis import markup
from cogs.sim_review import Watcher

GUILD_ID = int(os.getenv("HYPED_GUILD_ID") or 0)
CHANNEL = int(os.getenv("SIM_CHANNEL_ID") or 0)  # Private diagnostics and test scores only.
LIVE_CHANNEL = 1587275771431362590
LOG = logging.getLogger(__name__)
GOLD = 0xE9B95C
TITLE = "Gear Sim using WoWSims"
ART = "https://i.vgy.me/oZlERl.png"
RUN_ID = "hyped:patchwerk:run"
UMBRINOTH_ID = "hyped:umbrinoth:run"
REMOVE_ID = "hyped:patchwerk:remove"
SUMMARY = (f"## {TITLE}\n"
           "-# Sim your gear and optional bag items using /wse export\n"
           "-# • **Patchwerk** · 180s · 3,000 iterations · Fixed raid buffs, debuffs and consumables. "
           "Your best equipped DPS goes on the board.\n"
           "-# • **Umbrinoth** · 493 ± 22s · Private results ranked by survival for tanks and DPS for other specs.")
MARKER = "Hyped Ogre · Patchwerk"
NONE = discord.AllowedMentions.none()


def trial_access(interaction):
    owner = int(os.getenv("OWNER_ID") or 0)
    return (GUILD_ID > 0 and interaction.guild_id == GUILD_ID and CHANNEL > 0
            and interaction.channel_id == CHANNEL and owner > 0 and interaction.user.id == owner)


def live_access(interaction):
    return (GUILD_ID > 0 and interaction.guild_id == GUILD_ID
            and interaction.channel_id == LIVE_CHANNEL and not getattr(interaction.user, "bot", False))


def sim_access(interaction):
    return live_access(interaction) or trial_access(interaction)


def header(text):
    return discord.ui.Section(discord.ui.TextDisplay(text), accessory=discord.ui.Thumbnail(ART))


def leaderboard(rows):
    """Keep all class scores, repeating the class heading across message boundaries."""
    grouped = defaultdict(list)
    for klass, name, spec, dps in rows:
        grouped[klass].append((name, spec, dps))
    pages = [""]
    for klass in sorted(grouped):
        title = f"### {markup(klass)} {klass}"
        group = sorted(grouped[klass], key=lambda r: (-r[2], r[0].casefold()))
        for rank, (name, spec, dps) in enumerate(group, 1):
            line = f"-# • **{name}** · {spec} · **{dps:,.1f} DPS**"
            block = f"{title}\n{line}" if rank == 1 else line
            body = (pages[-1] + "\n" + block).strip()
            if len((SUMMARY + body).encode("utf-16-le")) > 7800:
                pages.append(f"{title}\n{line}")
            else:
                pages[-1] = body
    return pages


def result_view(klass, name, spec, content, has_file, *, filename="top-gear.txt"):
    headline, _, body = content.partition("\n")
    parts = [header(f"## {markup(klass)} {name} · {spec}\n{headline}")]
    if body:
        parts.append(discord.ui.TextDisplay(body))
    if has_file:
        parts.append(discord.ui.File(f"attachment://{filename}"))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*parts, accent_color=GOLD))
    return view


class PasteSim(discord.ui.Modal, title=TITLE):
    equipped = discord.ui.TextInput(label="Equipped export · name and DPS shown", style=discord.TextStyle.paragraph,
                                   placeholder='Paste the full character JSON with gear and talents', max_length=4000)
    bags = discord.ui.TextInput(label="Bagged gear (optional)", style=discord.TextStyle.paragraph,
                               placeholder='Paste the bags JSON to compare sets', required=False, max_length=4000)

    def __init__(self, cog):
        super().__init__(timeout=600)
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.submit(interaction, self.equipped.value, self.bags.value.strip() or None)


ROTATION_LABELS = {
    "weave": "Melee Weave (Max)", "melee": "Survival Melee", "turret": "Survival Turret",
    "ffb": "Frostfire",
    "shadow": "Shadow Brand", "arcane fire": "Arcane Fire",
}


class RotationPicker(discord.ui.View):
    """Keep exports in this member's ephemeral view until selection or timeout."""
    def __init__(self, cog, interaction, key, profile, bags, boss):
        super().__init__(timeout=180)
        self.cog = cog
        self.origin = interaction
        self.payload = (profile, bags)
        self.boss = boss
        choices = sim_local.CHOICES[key]
        options = [discord.SelectOption(label="Auto", value="auto",
                   description="Let Ogre choose from your talents and weapons")]
        for value in choices:
            label = "Fire Brand" if key == "demonology" and value == "fire" else ROTATION_LABELS.get(value, value.title())
            options.append(discord.SelectOption(label=label, value=value))
        self.menu = discord.ui.Select(placeholder="Choose a rotation to run the sim", options=options)
        self.menu.callback = self.pick
        self.add_item(self.menu)

    async def pick(self, interaction):
        if (not sim_access(interaction) or interaction.user.id != self.origin.user.id
                or interaction.channel_id != self.origin.channel_id or not self.payload
                or len(self.menu.values) != 1 or self.menu.values[0] not in {o.value for o in self.menu.options}):
            await interaction.response.send_message("Use your own current rotation menu.", ephemeral=True)
            return
        if self.cog.manual.locked():
            await interaction.response.send_message("Ogre is busy. Choose again shortly.", ephemeral=True)
            return
        profile, bags = self.payload
        choice = self.menu.values[0]
        self.payload = None
        self.stop()
        await self.cog.submit(interaction, profile, bags, boss=self.boss, choice=choice)

    async def on_timeout(self):
        self.payload = None
        try:
            await self.origin.edit_original_response(content="Rotation menu expired. Import your gear again.", view=None)
        except discord.HTTPException:
            pass


class SimButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(label="Sim", style=discord.ButtonStyle.secondary, custom_id=RUN_ID)
        self.cog = cog

    async def callback(self, interaction):
        await interaction.response.send_modal(PasteSim(self.cog))


class PasteUmbrinoth(PasteSim, title="Umbrinoth Sim"):
    equipped = discord.ui.TextInput(label="Equipped /wse export · private result",
        style=discord.TextStyle.paragraph, max_length=4000,
        placeholder="Protection or Bear ranks by survival. Other supported specs rank by DPS.")
    bags = discord.ui.TextInput(label="Bagged gear (optional)", style=discord.TextStyle.paragraph,
        placeholder="Paste up to 40 bag items to compare your five best sets against equipped gear.",
        required=False, max_length=4000)

    async def on_submit(self, interaction):
        await self.cog.submit(interaction, self.equipped.value, self.bags.value.strip() or None,
                              boss=True)


class UmbrinothButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(label="Umbrinoth Sim", style=discord.ButtonStyle.secondary, custom_id=UMBRINOTH_ID)
        self.cog = cog

    async def callback(self, interaction):
        await interaction.response.send_modal(PasteUmbrinoth(self.cog))


class RemoveSimView(discord.ui.View):
    """A private, short-lived choice of the submitter's own current scores."""
    def __init__(self, cog, interaction, rows):
        super().__init__(timeout=120)
        self.cog = cog
        self.channel_id = interaction.channel_id
        self.member_id = interaction.user.id
        self.rows = rows
        self.page = 0
        self.selected = rows[0] if len(rows) == 1 else None
        if self.selected:
            self.remove_item(self.menu)
        else:
            self.fill_menu()
        if len(rows) <= 25:
            self.remove_item(self.more)
        self.confirm.disabled = not self.selected

    def fill_menu(self):
        start = self.page * 25
        self.menu.options = [discord.SelectOption(
            label=f"{name} · {klass}", description=f"{spec} · {dps:,.1f} DPS",
            value=str(entry)) for entry, _, name, klass, spec, dps in self.rows[start:start+25]]

    def prompt(self):
        if not self.selected:
            return "Choose one of your characters to remove from the Patchwerk leaderboard."
        _, _, name, klass, spec, dps = self.selected
        return (f"Remove **{name}** · {klass} · {spec} · **{dps:,.1f} DPS** from the leaderboard?"
                "\nYou can run Sim again to put this character back.")

    async def interaction_check(self, interaction):
        if (sim_access(interaction) and interaction.channel_id == self.channel_id
                and interaction.user.id == self.member_id and not self.is_finished()):
            return True
        await interaction.response.send_message("Open your own Remove Sim menu.", ephemeral=True)
        return False

    @discord.ui.select(placeholder="Select your character", row=0)
    async def menu(self, interaction, select):
        self.selected = next((r for r in self.rows if str(r[0]) == select.values[0]), None)
        self.confirm.disabled = not self.selected
        await interaction.response.edit_message(content=self.prompt(), view=self, allowed_mentions=NONE)

    @discord.ui.button(label="More characters", style=discord.ButtonStyle.secondary, row=1)
    async def more(self, interaction, button):
        self.page = (self.page + 1) % ((len(self.rows)+24)//25)
        self.selected = None
        self.confirm.disabled = True
        self.fill_menu()
        await interaction.response.edit_message(content=self.prompt(), view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Your score is unchanged.", view=None)

    @discord.ui.button(label="Remove Sim", style=discord.ButtonStyle.danger, row=1)
    async def confirm(self, interaction, button):
        if not self.selected or not await self.interaction_check(interaction):
            return
        entry, revision, name, *_ = self.selected
        self.stop()
        await interaction.response.defer()
        try:
            removed = await asyncio.to_thread(sim_board.remove, self.channel_id,
                                              interaction.user.id, entry, revision)
        except sqlite3.Error:
            LOG.exception("Could not remove Gear Sim score")
            message = "Could not remove this score. Try again shortly."
        else:
            if removed:
                message = f"Removed **{name}** from the Patchwerk leaderboard."
                try:
                    await self.cog.refresh(self.channel_id)
                except (ValueError, sqlite3.Error, OSError, discord.HTTPException):
                    LOG.exception("Could not refresh Gear Sim after removal")
                    message += " The board will catch up on its next refresh."
            else:
                message = "That score changed or was already removed. Open Remove Sim again."
        await interaction.edit_original_response(content=message, view=None, allowed_mentions=NONE)


class RemoveSimButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(label="Remove Sim", style=discord.ButtonStyle.danger, custom_id=REMOVE_ID)
        self.cog = cog

    async def callback(self, interaction):
        if not sim_access(interaction):
            await interaction.response.send_message("Use the Gear Sim channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            rows = await asyncio.to_thread(sim_board.submissions, interaction.channel_id, interaction.user.id)
        except sqlite3.Error:
            LOG.exception("Could not load Gear Sim submissions")
            await interaction.edit_original_response(content="Could not load your scores. Try again shortly.")
            return
        if not rows:
            await interaction.edit_original_response(content="You have no Patchwerk scores on this board.")
            return
        view = RemoveSimView(self.cog, interaction, rows)
        await interaction.edit_original_response(content=view.prompt(), view=view, allowed_mentions=NONE)


class Panel(discord.ui.LayoutView):
    def __init__(self, cog, body=""):
        super().__init__(timeout=None)
        self.launch = SimButton(cog)
        self.umbrinoth = UmbrinothButton(cog)
        self.remove_sim = RemoveSimButton(cog)
        parts = [header(SUMMARY)]
        if body:
            parts.append(discord.ui.TextDisplay(body))
        self.add_item(discord.ui.Container(*parts, accent_color=GOLD))
        self.add_item(discord.ui.ActionRow(self.launch, self.umbrinoth, self.remove_sim))

    async def interaction_check(self, interaction):
        if sim_access(interaction):
            return True
        await interaction.response.send_message("Use the Gear Sim channel.", ephemeral=True)
        return False


def is_panel(message):
    if any((embed.footer.text or "").startswith(MARKER) for embed in message.embeds):
        return True
    return any(getattr(item, "custom_id", None) == RUN_ID
               for item in discord.ui.LayoutView.from_message(message).walk_children())


class PrivateSims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = asyncio.Lock()
        self.manual = asyncio.Lock()
        self.board_lock = asyncio.Lock()
        self.panel = Panel(self)
        self.reviews = Watcher(bot, GUILD_ID, CHANNEL, trial_access)

    async def cog_load(self):
        self.bot.add_view(self.panel)
        self.bot.add_view(self.reviews.view)

    async def cog_unload(self):
        self.panel.stop()
        await self.reviews.close()

    @commands.Cog.listener()
    async def on_ready(self):
        self.reviews.start()
        for channel_id in (LIVE_CHANNEL, CHANNEL):
            try:
                await self.refresh(channel_id)
            except (discord.HTTPException, OSError, sqlite3.Error, ValueError):
                LOG.exception("Could not restore Gear Sim panel in %s", channel_id)

    async def refresh(self, channel_id=CHANNEL):
        if channel_id not in (LIVE_CHANNEL, CHANNEL):
            raise ValueError("Unexpected simulation channel")
        async with self.board_lock:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
                raise ValueError("Wrong simulation channel")
            mid, rows = await asyncio.to_thread(sim_board.store, channel_id)
            message = None
            if mid:
                try:
                    message = await channel.fetch_message(mid)
                except discord.NotFound:
                    pass
            if not message:
                async for candidate in channel.history(limit=50):
                    if candidate.author.id == self.bot.user.id and is_panel(candidate):
                        message = candidate
                        break
            pages = leaderboard(rows)
            payload = dict(view=Panel(self, pages[0]), allowed_mentions=NONE)
            if message:
                if message.author.id != self.bot.user.id:
                    raise ValueError("Wrong panel author")
                await message.edit(content=None, embed=None, attachments=[], **payload)
            else:
                message = await channel.send(**payload)
            if message.id != mid:
                await asyncio.to_thread(sim_board.store, channel_id, message=message.id)

            await self.continuations(channel, channel_id, pages[1:])

    async def continuations(self, channel, channel_id, pages):
        ids = await asyncio.to_thread(sim_board.extra_pages, channel_id)
        for index in range(max(len(pages), len(ids))):
            message = None
            if index < len(ids):
                try:
                    message = await channel.fetch_message(ids[index])
                except discord.NotFound:
                    pass
                if message and message.author.id != self.bot.user.id:
                    raise ValueError("Wrong continuation author")
            if index >= len(pages):
                if message:
                    await message.delete()
                continue
            view = discord.ui.LayoutView(timeout=None)
            view.add_item(discord.ui.Container(
                discord.ui.TextDisplay(f"## {TITLE} · {index+2}\n{pages[index]}"), accent_color=GOLD))
            if message:
                await message.edit(view=view, allowed_mentions=NONE)
            else:
                message = await channel.send(view=view, allowed_mentions=NONE)
                ids[index:index+1] = [message.id]
                await asyncio.to_thread(sim_board.extra_pages, channel_id, ids)
        if len(ids) > len(pages):
            await asyncio.to_thread(sim_board.extra_pages, channel_id, ids[:len(pages)])

    @app_commands.command(name="simcheck", description="Check available memory before a private simulation")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def simcheck(self, interaction: discord.Interaction):
        if not trial_access(interaction):
            await interaction.response.send_message("Private Ogre diagnostics only.", ephemeral=True)
            return
        summary = f"{sim_local.memory()} MiB available · 1-minute load {os.getloadavg()[0]:.2f}"
        try:
            count, quick, top = await asyncio.to_thread(sim_board.usage, LIVE_CHANNEL)
            summary += (f"\nLive board · {count} characters"
                        f"\nCompleted manual runs this ruleset · {quick} Quick Sim · {top} Top Gear")
        except (sqlite3.Error, OSError):
            summary += "\nBoard statistics unavailable."
        await interaction.response.send_message(
            summary,
            ephemeral=True)

    @app_commands.command(name="sim", description="Run the same Patchwerk test using optional file imports")
    @app_commands.describe(bags="Attach WoWSims bag JSON for Top Gear, omit for Quick Sim")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def sim(self, interaction: discord.Interaction, equipped: discord.Attachment,
                  bags: discord.Attachment | None = None):
        await self.submit(interaction, equipped, bags)

    async def submit(self, interaction, equipped, bags, *, boss=False, choice=""):
        if not sim_access(interaction):
            await interaction.response.send_message("Use the Gear Sim channel.", ephemeral=True)
            return
        if self.manual.locked():
            await interaction.response.send_message("Ogre is already simming.", ephemeral=True)
            return
        async with self.manual:
            if choice:
                await interaction.response.edit_message(content="Running your sim…", view=None)
            else:
                await interaction.response.defer(ephemeral=True, thinking=True)
            edit = interaction.edit_original_response
            try:
                async def decode(source):
                    if isinstance(source, str):
                        return json.loads(source.strip().removeprefix("```json").strip("` \r\n"))
                    if source.size > 100000:
                        raise ValueError
                    return json.loads(await source.read())
                if choice:
                    profile, bag_data = equipped, bags
                else:
                    profile = await decode(equipped)
                    bag_data = await decode(bags) if bags else None
                name = sim_board.character_name(profile)
                klass, spec, key = sim_local.identity(profile)
                if boss and key in sim_local.TANKS:
                    sim_local.build_key(key, profile["talents"], choice)
                    payload = umbrinoth.request(profile, bag_data)
                else:
                    payload = sim_local.request(profile, bag_data, choice=choice)
            except sim_local.RotationError as exc:
                await edit(content=str(exc))
                return
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, discord.HTTPException):
                await edit(content="Use the full level 60 Forever DPS or tank character export in the first box. "
                                   "Paste up to 40 bag items in the second box or leave it empty.")
                return
            if not choice and key in sim_local.CHOICES:
                menu = RotationPicker(self, interaction, key, profile, bag_data, boss)
                encounter = "Umbrinoth" if boss else "Patchwerk"
                await edit(content=f"**{name} · {spec} · {encounter}**\nSelect your rotation (APL) to start.",
                           view=menu, allowed_mentions=NONE)
                return
            try:
                async with self.busy:
                    result = await sim_local.run(payload, umbrinoth=boss)
                if result.get("error") == "requires-two-daggers":
                    await edit(content="Mutilate requires a dagger in each hand. Equip both and paste a new /wse export.")
                    return
                if "error" in result:
                    if boss:
                        await edit(content="Umbrinoth could not finish within Ogre’s resource limits. Try again later.")
                        return
                    await edit(content="Ogre couldn’t finish that sim. Try again with equipped gear only."
                               if live_access(interaction) else result["error"])
                    return
                if boss:
                    content, report = umbrinoth.comparison(result, profile["gear"]["items"])
                    filename = "umbrinoth-dps.txt" if result.get("byDPS") else "umbrinoth-gear.txt"
                    card = result_view(klass, name, spec, content, bool(report), filename=filename)
                    files = [discord.File(io.BytesIO(report.encode()), filename=filename)] if report else []
                    await edit(content=None, view=card, attachments=files, allowed_mentions=NONE)
                    return
                content, report = sim_local.render(result, profile["gear"]["items"])
                score = (klass, name, spec, result["dps"])
            except (ValueError, TypeError, KeyError, OSError, TimeoutError, AttributeError):
                await edit(content="The sim did not finish. Try equipped gear alone or a smaller bag selection.")
                return
            try:
                await asyncio.to_thread(sim_board.store, interaction.channel_id, score=score,
                                        manual="top" if bag_data is not None else "quick",
                                        submitter=interaction.user.id)
                await self.refresh(interaction.channel_id)
            except sim_board.ClaimedCharacter:
                content += "\nAnother member has posted this character. Your result stays private."
            except (ValueError, OSError, sqlite3.Error, discord.HTTPException):
                LOG.exception("Could not update Gear Sim board")
                content += "\nCould not refresh the board. Your private results are below."
            card = result_view(klass, name, spec, content, bool(report))
            files = [discord.File(io.BytesIO(report.encode()), filename="top-gear.txt")] if report else []
            await edit(content=None, view=card, attachments=files, allowed_mentions=NONE)


async def setup(bot):
    if GUILD_ID and CHANNEL:
        await bot.add_cog(PrivateSims(bot))
