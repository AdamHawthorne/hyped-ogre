"""Hyped professions directory in the existing guild professions channel."""
import asyncio
import logging
import os
import re
import sqlite3
import time
from datetime import time as clock_time
from urllib.parse import quote
from zoneinfo import ZoneInfo

import discord
import aiohttp
from discord import app_commands
from discord.ext import commands, tasks

from cogs import raid_signup as raid
from hyped_ogre.features.classrooms.config import GUILD_ID, LEADERSHIP_ROLE_ID
from . import (crafting, craft_catalog, armory, camp_tools, priority_recipes,
               guild_craft_sync, craft_wanted, craft_target_alerts)

LOG = logging.getLogger(__name__)
COLOUR = 0xA87535
CHANNEL_NAME = "professions"
AUTO_CREATED_TOPIC = "Ask Ogre who can make a craft. Verified guild recipes and crafters."
MAX_PER_PROFESSION = 6
REFRESH_SECONDS = 900


def format_crafters(grouped, status=None):
    """V2: one full-width section per profession, with crafters beneath it."""
    embed = discord.Embed(
        title="<Hyped> Professions V2",
        description=(
            "**Guild crafters · 200+ skill**\n"
            "Ordered by confirmed learned recipes. Unknown recipe totals "
            "appear last and are never treated as zero.\n"
            "Ask: **Who can make Devilsaur Gauntlets?**"
        ),
        colour=COLOUR,
    )
    total = 0
    for profession in crafting.PROFESSIONS:
        people = grouped.get(profession, [])
        if not people:
            continue
        total += len(people)
        lines = []
        for person in people[:MAX_PER_PROFESSION]:
            name = discord.utils.escape_markdown(person["name"])
            count = person["recipe_count"]
            label = (
                f"{count} recipes"
                if type(count) is int and count >= 0
                else "recipes not verified"
            )
            source = (
                " · WSE" if person.get("source") == "WoWSims"
                else ""
            )
            lines.append(f"**{name}** · {person['skill']}/300 · {label}{source}")
        if len(people) > MAX_PER_PROFESSION:
            lines.append(f"*+{len(people) - MAX_PER_PROFESSION} others*")
        embed.add_field(
            name=f"{profession}  ({len(people)})",
            value="\n".join(lines)[:1024],
            inline=False,
        )
    if not total:
        embed.add_field(
            name="No eligible professions recorded",
            value=(
                "Ogre hasn't confirmed any 200+ profession skills yet. "
                "Use **/profession-status** in private Ogre to check "
                "Blizzard connectivity and WoWSims data."
            ),
            inline=False,
        )
    if status:
        credential = (
            "configured" if status.get("credentials") else "NOT configured"
        )
        embed.set_footer(text=(
            f"Private pilot · Blizzard credentials {credential} · "
            f"{status.get('blizzard_characters', 0)} API profiles · "
            f"{status.get('wowsims_exports', 0)} WoWSims exports · "
            f"{status.get('verified_recipes', 0)} verified recipe records"
        )[:2048])
    else:
        embed.set_footer(text="Private pilot · Verified counts only")
    return embed

def featured_selection(profession, people, leadership_ids=()):
    """Prioritise leadership, preserving recipe ranking within each group."""
    leadership_ids = set(leadership_ids)
    selected, seen = [], set()
    for person in sorted(people, key=lambda p: p.get("discord_id") not in leadership_ids):
        discord_id = person.get("discord_id")
        if type(discord_id) is not int or discord_id <= 0 or discord_id in seen:
            continue
        seen.add(discord_id)
        selected.append(person)
        if len(selected) == 3:
            break
    return selected


def profession_emoji(guild, profession):
    """Custom Discord emoji only, when the guild has uploaded that icon."""
    stem = crafting.PROFESSION_ICON_NAMES.get(profession, "")
    if not guild or not stem:
        return ""
    candidates = (
        stem, "prof_" + profession.casefold().replace(" ", ""),
        profession.casefold().replace(" ", ""),
    )
    # User-uploaded :tailoring: may not have the UI_Profession prefix.
    if profession == "Tailoring":
        candidates += ("tailoring",)
    for name in candidates:
        emoji = discord.utils.get(guild.emojis, name=name)
        if emoji:
            return str(emoji)
    return ""


# The uploaded Hyped gathering icons remain available if guild emoji
# metadata is temporarily unavailable to the bot.
GATHERING_EMOJI_FALLBACKS = {
    "Herbalism": "<:herbalism:1574519484604088411>",
    "Mining": "<:mining:1574519523355140107>",
    "Skinning": "<:skinning:1574519544943214592>",
}
BOARD_TEXT_BUDGET = 3900  # Discord limits combined V2 text to 4,000.


class ProfessionsV2(discord.ui.LayoutView):
    """Pinned board: registered crafters, compact gathering."""

    def __init__(self, grouped, guild=None, *, camp_owners=None,
                 updated_at=None):
        super().__init__(timeout=None)
        from . import roster
        updated_at = int(time.time() if updated_at is None else updated_at)
        header_text = (
            '## <Hyped> Guild Crafters\n'
            'Ask Ogre, "Who can enchant Crusader?", '
            '"Who can make Devilsaur Gauntlets?", etc.'
        )
        header = discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(
                roster.ROSTER_IMAGE, description="Hyped guild logo"
            ),
        )
        footer = (f"-# Last updated: <t:{updated_at}:f> · "
                  f"<t:{updated_at}:R>")

        # Gathering shows only class totals, never individual characters.
        gather_lines = []
        for profession in crafting.GATHERING_PROFESSIONS:
            icon = (profession_emoji(guild, profession)
                    or GATHERING_EMOJI_FALLBACKS[profession])
            gather_lines.append(
                f"**{icon} {profession} ({len(grouped.get(profession, []))})**"
            )
        gathering_text = "### Gathering\n" + "  ".join(gather_lines)

        # Use the actual Discord role, not hard-coded character names.
        leadership_ids = set()
        if guild and hasattr(guild, "get_role"):
            role = guild.get_role(LEADERSHIP_ROLE_ID)
            if role:
                leadership_ids = {member.id for member in role.members}

        def primary_text(featured):
            blocks = []
            for profession in crafting.CRAFTING_PROFESSIONS:
                people = grouped.get(profession, [])
                # The wider guild census includes characters who never
                # registered with Ogre. Only registered Discord members
                # belong on this public contact list.
                registered = {
                    person["discord_id"]
                    for person in people
                    if type(person.get("discord_id")) is int
                    and person["discord_id"] > 0
                }
                if not registered:
                    continue
                icon = profession_emoji(guild, profession)
                heading = (
                    f"-# **{icon + ' ' if icon else ''}{profession} ({len(registered)})**"
                    + camp_tools.heading_suffix(profession, camp_owners or {})
                )
                lines = [heading]
                for person in featured_selection(profession, people, leadership_ids)[:featured]:
                    name = discord.utils.escape_mentions(
                        discord.utils.escape_markdown(person["name"])
                    )
                    skill = person.get("skill")
                    skill_text = f"{skill} skill" if type(skill) is int and skill >= 0 else "skill unverified"
                    count = person.get("recipe_count")
                    if type(count) is int and count >= 0:
                        recipe_text = f"{count} recipe" + ("" if count == 1 else "s")
                    else:
                        recipe_text = "recipes unverified"
                    lines.append(
                        f"- **{name}** · <@{person['discord_id']}> - "
                        f"{skill_text}, {recipe_text}"
                    )
                blocks.append("\n".join(lines))
            return "### Primary professions\n" + "\n\n".join(blocks) if blocks else ""

        primary = primary_text(3)
        for featured in (2, 1, 0):
            if sum(map(len, (header_text, primary, gathering_text, footer))) <= BOARD_TEXT_BUDGET:
                break
            primary = primary_text(featured)
        elements = [header]
        if primary:
            elements.append(discord.ui.TextDisplay(primary))
        else:
            elements.append(discord.ui.TextDisplay(
                "-# No eligible guild crafters found yet."
            ))
        elements.append(discord.ui.TextDisplay(gathering_text))
        elements.append(discord.ui.TextDisplay(footer))
        self.add_item(discord.ui.Container(*elements, accent_color=COLOUR))


REQUESTED_HEADING = "Requested recipes with no guild crafter:"


class RequestedRecipesV2(discord.ui.LayoutView):
    """Independent persistent board with ten clickable recipe searches."""

    def __init__(self, wanted, guild=None):
        super().__init__(timeout=None)
        note = discord.utils.get(
            guild.emojis, name="updates_note"
        ) if guild else None
        note_emoji = str(note) + " " if note else ""
        targeted_heading = f"### {note_emoji}{REQUESTED_HEADING}"
        wanted = list(wanted[:10])
        def targeted_text():
            lines = [targeted_heading]
            for index, recipe in enumerate(wanted, 1):
                raw_name = str(recipe["name"])[:100]
                name = discord.utils.escape_mentions(
                    discord.utils.escape_markdown(raw_name)
                )
                url = ("https://www.wowhead.com/forever/search?q="
                       + quote(str(recipe["name"]), safe=""))
                title = f"[{name}](<{url}>)"
                asked = (f" · {recipe['requesters']} asking"
                         if recipe.get("requesters") else "")
                lines.append(f"-# {index}. {title}{asked}")
            if not wanted:
                lines.append("-# Ogre's still checking the recipe book.")
            return "\n".join(lines)

        lines = targeted_text().splitlines()
        while len(lines) > 1 and len("\n".join(lines)) > BOARD_TEXT_BUDGET:
            lines.pop()
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay("\n".join(lines)), accent_color=COLOUR,
        ))


def is_requested_panel(message):
    """Recognise our separate V2 panel for recovery after an interrupted send."""
    for container in getattr(message, "components", ()):
        for component in getattr(container, "children", ()):
            if REQUESTED_HEADING in (getattr(component, "content", "") or ""):
                return True
    return False


def extract_question(content):
    """Recognise common crafting requests without replying to general chat.

    A question need not use one particular template. Gate on either a
    craft/action verb, a recipe/profession keyword, or a short 'who can'
    construction. Exact recipe verification still happens in crafting.query.
    """
    text = " ".join(str(content or "").split()).strip()
    if not 3 <= len(text) <= 240:
        return None
    # Remove mentions/addressing Ogre and trailing punctuation.
    text = re.sub(r"^(?:(?:hey|hi|ogre|hyped ogre)[,:! ]+)+", "",
                  text, flags=re.IGNORECASE).strip()
    text = re.sub(r"[?!.]+$", "", text).strip()
    if not text:
        return None

    # Specific request wordings, including informal guild chat.
    patterns = (
        # Acquisition and reagent requests (never invent source/materials).
        r"^(?:where (?:can|do) (?:i|we) (?:get|learn|find|buy) "
        r"|where does (?:the )?|how (?:do|can) (?:i|we) "
        r"(?:get|learn|find) )(?:the )?(?:recipe for )?(.+)$",
        r"^(?:what (?:mats|materials|reagents|ingredients) "
        r"(?:are needed for|do i need for|for|to (?:make|craft|enchant)) "
        r"|(?:mats|materials|reagents|ingredients) "
        r"(?:for|needed for) )(.+)$",
        # Recognise a member supplying a full canonical enchant name.
        r"^(?:(?:chest|weapon|gloves|boots|bracer|bracers|cloak|shield)"
        r"\s*:\s*)?((?:enchant|transmute|recipe|pattern|schematic|plans)"
        r"\s+.+)$",
        r"^(?:who (?:has|knows|does|can do|can make|can craft|can enchant)"
        r"\s+)(.+)$",
        r"^(?:can (?:we|someone|anybody|anyone) (?:get|sort|provide|do)"
        r"\s+)(.+)$",
        r"^(?:anyone (?:for|with)\s+)(.+)$",
        r"^(?:who(?:'s| is)? (?:able to |around to )?"
        r"(?:can |could |knows how to |knows |has )?)"
        r"(?:make|craft|enchant|transmute|forge|smith|brew|sew|do|learned|got|know)"
        r"\s+(.+)$",
        r"^(?:can|could|does|is) (?:anyone|anybody|someone|somebody|you|we)"
        r"\s+(?:(?:here|in (?:the )?guild)\s+)?"
        r"(?:(?:make|craft|enchant|transmute|forge|smith|brew|sew|do|know|"
        r"have|got|learned|provide|create)\s+)(.+)$",
        r"^(?:anyone|anybody|someone|somebody)\s+"
        r"(?:able to |who can |that can |know |knows |got |have |has |"
        r"make |makes |craft |crafts |enchant |enchants |do |does |"
        r"transmute |transmutes )(.+)$",
        r"^(?:(?:i(?:'m| am)? )?(?:looking for|after|needing|need|want|"
        r"looking to get|could use)|(?:lf|wtb|lfg))\s+(.+)$",
        r"^(?:do (?:we|you) have|is there (?:anyone|a crafter) (?:for|who can))"
        r"\s+(.+)$",
        r"^(?:(?:please |could you |can you )?(?:find|show|tell me|"
        r"check|ask ogre)\s+(?:me )?(?:a |someone |who |whether )?"
        r"(?:can |to )?(?:make|craft|enchant|transmute|do)?\s*)(.+)$",
        r"^(?:make|craft|enchant|transmute|forge|smith|brew|sew)\s+(.+)$",
    )
    request = None
    for pattern in patterns:
        match = re.match(pattern, text, flags=re.IGNORECASE)
        if match:
            request = match.group(1).strip(" ,.!?")
            break
    if request is None:
        # Shorthand requests like "Crusader enchant?", "Arcanite bar crafter?"
        # need an explicit profession/craft noun to avoid unrelated replies.
        if re.search(
            r"\b(?:enchant(?:ment|ing|er)?|crafter|crafting|recipe|"
            r"transmute|transmutation|blacksmith|alchemist|tailor|"
            r"leatherworker|engineer)\b", text, flags=re.IGNORECASE
        ) and (text.endswith("?") or "?" in str(content)):
            request = text
        else:
            return None
    request = re.sub(
        r"\s+(?:drop|drops|recipe|pattern|plans|schematic)$",
        "", request, flags=re.IGNORECASE
    ).strip()
    # Preserve canonical recipe names, e.g. "Enchant Chest - Major
    # Health", when supplied in full in a follow-up or sourcing question.
    if re.match(
        r"^(?:enchant|transmute) (?:chest|weapon|boots|gloves|"
        r"bracer|bracers|cloak|shield)\b",
        request, flags=re.IGNORECASE
    ):
        return request
    # Strip boilerplate without removing meaningful recipe names.
    request = re.sub(
        r"^(?:someone (?:to|who can) |"
        r"(?:to |for |me |us |a |an |the |some |any )+|"
        r"(?:a )?crafter (?:for|to) |"
        r"(?:someone )?(?:to )?(?:make|craft|do|enchant|transmute|"
        r"forge|smith|brew|sew)\s+)",
        "", request, flags=re.IGNORECASE
    ).strip(" ,.!?")
    request = re.sub(
        r"^(?:(?:someone|somebody) (?:to|who can) |"
        r"(?:a )?crafter (?:for|to) |"
        r"(?:make|craft|do|enchant|transmute|forge|smith|brew|sew) )+",
        "", request, flags=re.IGNORECASE
    ).strip()
    request = re.sub(
        r"^(?:a |an |the |some |my |their |our |one |"
        r"recipe (?:for |to )?|enchant (?:for |on |my |the )?)+",
        "", request, flags=re.IGNORECASE
    ).strip()
    return request if len(request) >= 3 else None

def request_kind(content):
    """Return the response family without inferring unverified item data."""
    text = str(content or "").lower().strip()
    if re.match(
        r"^(?:where (?:can|do|does)|how (?:do|can) (?:i|we) (?:get|learn|find))",
        text
    ):
        return "source"
    if re.match(
        r"^(?:what (?:mats|materials|reagents|ingredients)|"
        r"(?:mats|materials|reagents|ingredients) (?:for|needed for))",
        text
    ):
        return "materials"
    return "crafter"


def _recipe_link(name):
    url = "https://www.wowhead.com/forever/search?q=" + quote(name, safe="")
    return f"[Wowhead](<{url}>)"


def _recipe_owners(people, *, limit=3):
    """Keep real Blizzard recipe holders distinct from mere profession skills."""
    unique, display = set(), []
    for player in people:
        name = discord.utils.escape_mentions(
            discord.utils.escape_markdown(player["name"]))
        if name.casefold() in unique:
            continue
        unique.add(name.casefold())
        discord_id = player.get("discord_id")
        display.append(
            f"<@{discord_id}> ({name})"
            if type(discord_id) is int and discord_id > 0 else name
        )
        if len(display) >= limit:
            break
    return ", ".join(display)


def _recipe_line(recipe, people, *, kind):
    name = discord.utils.escape_mentions(
        discord.utils.escape_markdown(recipe["name"]))
    link = _recipe_link(recipe["name"])
    if kind == "source":
        if recipe.get("verified") and recipe.get("acquisition"):
            return f"**{name}**: {recipe['acquisition']} · {link}"
        return f"**{name}** · {link}"
    if kind == "materials":
        return f"**{name}** · {link} (materials)"
    holders = _recipe_owners(people)
    if holders:
        return f"**{name}**: {holders} · {link}"
    source = (f" · {recipe['acquisition']}"
              if recipe.get("verified") and recipe.get("acquisition") else "")
    return f"**{name}**: still hunting a guild crafter{source} · {link}"


def answer(path, term, *, kind="crafter", result=None):
    """Answer plausible variants together instead of forcing slot clarification."""
    result = result if result is not None else crafting.query(path, term)
    safe_term = discord.utils.escape_mentions(discord.utils.escape_markdown(term))
    if not result or result["status"] == "unknown":
        suggestions = (result or {}).get("suggestions", [])
        if suggestions:
            alternatives = ", ".join(
                f"[{discord.utils.escape_markdown(name)}]"
                f"(<https://www.wowhead.com/forever/search?q={quote(name, safe='')}>)"
                for name in suggestions[:3]
            )
            return f"Ogre found a few close to **{safe_term}**: {alternatives}."
        return f"No match for **{safe_term}** yet. {_recipe_link(term)} might help."
    if result["status"] == "unavailable":
        return "Ogre's recipe book is loading. Give it another go after the next scan."
    if result["status"] == "ambiguous":
        lines = []
        for name in result["matches"][:5]:
            # Exact-name lookups retrieve verified holders for each variant.
            # Multiple recipe IDs bearing the same name are handled together.
            variant = crafting.query(path, name)
            if not variant or variant["status"] != "found":
                continue
            lines.append(_recipe_line(
                variant["recipes"][0], variant["crafters"], kind=kind
            ))
        if not lines:
            return f"Ogre found several matches for **{safe_term}**. {_recipe_link(term)}"
        more = result.get("remaining", 0)
        tail = (f"\n-# {more} more matches. Add the item or slot to narrow it down."
                if more else "")
        return "Ogre found a few that fit:\n" + "\n".join(
            f"- {line}" for line in lines
        ) + tail
    recipes = result["recipes"]
    people = result["crafters"]
    recipe = recipes[0]
    if kind == "materials":
        return _recipe_line(recipe, people, kind="materials")
    if kind == "source":
        return _recipe_line(recipe, people, kind="source")
    owners = _recipe_owners(people)
    if owners:
        return f"Ogre's found **{discord.utils.escape_markdown(recipe['name'])}**: {owners}. {_recipe_link(recipe['name'])}"
    source = (f" · {recipe['acquisition']}"
              if recipe.get("verified") and recipe.get("acquisition") else "")
    return (f"Still hunting a crafter for "
            f"**{discord.utils.escape_markdown(recipe['name'])}**."
            f"{source} {_recipe_link(recipe['name'])}")


def format_target_announcement(event):
    """Natural Ogre voice without pinging, inventing sources or learning dates."""
    character = discord.utils.escape_mentions(
        discord.utils.escape_markdown(event["character_name"])
    )
    recipe = discord.utils.escape_mentions(
        discord.utils.escape_markdown(event["recipe_name"])
    )
    url = ("https://www.wowhead.com/forever/search?q="
           + quote(event["recipe_name"], safe=""))
    return (f"**{character}** has learned **{recipe}**. Nice work! "
            f"[Wowhead](<{url}>)")


class ProfessionBoard(commands.GroupCog, group_name="professions",
                      group_description="Manage Hyped's crafting channel"):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.refresh_at = 0.0
        self.catalog_at = 0.0
        self.scheduled = {}
        self.previous_signature = None
        self.public_activation_done = False
        self.guild_scan_lock = asyncio.Lock()

    async def cog_load(self):
        if int(os.getenv("HYPED_GUILD_ID") or 0) != GUILD_ID:
            return
        await asyncio.to_thread(crafting.initialise, raid.RAID_DB)
        self.maintenance.start()
        self.nightly_cleanup.start()

    async def cog_unload(self):
        self.maintenance.cancel()
        self.nightly_cleanup.cancel()
        for task in self.scheduled.values():
            task.cancel()

    async def _channel(self):
        """Resolve only a previously configured existing guild text channel."""
        record = await asyncio.to_thread(crafting.channel, raid.RAID_DB, GUILD_ID)
        if not record:
            return None
        channel = self.bot.get_channel(record[0])
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(record[0])
            except (discord.NotFound, discord.Forbidden):
                return None
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
            return None
        return channel

    async def activate_existing_public_channel(self):
        """Release ONLY an existing unambiguous #professions channel.

        Never create/delete a channel or select one in a different guild.
        Previously hidden channels are made public again by restoring
        @everyone visibility while leaving other overwrites untouched.
        """
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return False
        channels = [
            channel for channel in guild.text_channels
            if channel.name == CHANNEL_NAME and channel.id != raid.TEST_CHANNEL_ID
        ]
        if len(channels) != 1:
            LOG.warning(
                "Professions release needs exactly one existing #%s channel; found %s. "
                "No public channel created or changed.",
                CHANNEL_NAME, len(channels),
            )
            return False
        channel = channels[0]
        existing = await asyncio.to_thread(
            crafting.channel, raid.RAID_DB, GUILD_ID
        )
        try:
            # The earlier private-pilot rollback explicitly hid @everyone.
            # Restore visibility without replacing other role/user settings.
            overwrite = channel.overwrites_for(guild.default_role)
            if overwrite.view_channel is False:
                overwrite.view_channel = True
                await channel.set_permissions(
                    guild.default_role, overwrite=overwrite,
                    reason="Guild leader approved public professions release",
                )
            # Preserve the existing board ID across routine retries.
            if not existing or existing[0] != channel.id:
                await asyncio.to_thread(
                    crafting.set_channel, raid.RAID_DB, GUILD_ID, channel.id, 0,
                )
            LOG.info("Professions now active in existing public channel %s", channel.id)
            return True
        except (discord.Forbidden, discord.HTTPException, sqlite3.Error):
            LOG.exception("Cannot activate existing public professions channel")
            return False

    async def announce_target_learnings(self, channel, current_targets):
        """Announce confirmed new recipes once; keep failures queued for retry."""
        if channel.id == raid.TEST_CHANNEL_ID or channel.name != CHANNEL_NAME:
            return 0
        notices = await asyncio.to_thread(
            craft_target_alerts.sync_targets, raid.RAID_DB, current_targets,
        )
        sent = 0
        for notice in notices:
            try:
                await channel.send(
                    format_target_announcement(notice),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await asyncio.to_thread(
                    craft_target_alerts.mark_announced, raid.RAID_DB,
                    character_id=notice["character_id"],
                    profession=notice["profession"],
                    recipe_id=notice["recipe_id"],
                )
                sent += 1
            except discord.HTTPException:
                LOG.warning("Targeted recipe announcement delayed by Discord.")
                break
        return sent

    async def publish_panel(self, *, bump=False):
        channel = await self._channel()
        if channel is None:
            return False
        async with self.lock:
            record = await asyncio.to_thread(
                crafting.channel, raid.RAID_DB, GUILD_ID)
            grouped = await asyncio.to_thread(crafting.board_rows, raid.RAID_DB)
            wanted = await asyncio.to_thread(
                craft_wanted.top_ten, raid.RAID_DB, 10
            )
            learned_tools = await asyncio.to_thread(
                camp_tools.owners, raid.RAID_DB
            )
            panel = ProfessionsV2(
                grouped, channel.guild,
                camp_owners=learned_tools,
            )
            prior = None
            if record and record[1]:
                try:
                    prior = await channel.fetch_message(record[1])
                except (discord.NotFound, discord.Forbidden):
                    pass
            if prior is None and channel.id != raid.TEST_CHANNEL_ID:
                # On migration, look for a single old bot-created legacy
                # professions board before posting a new one.
                candidates = []
                async for item in channel.history(limit=50):
                    if (self.bot.user and item.author.id == self.bot.user.id
                            and any(
                                embed.title in ("<Hyped> Guild Crafters",
                                                "<Hyped> Professions V2")
                                for embed in item.embeds
                            )):
                        candidates.append(item)
                if len(candidates) == 1:
                    prior = candidates[0]
            if prior:
                # Never delete/repost the large board in response to chat.
                await prior.edit(
                    content=None, embed=None, view=panel,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                if not prior.pinned:
                    try:
                        await prior.pin(reason="Hyped crafting reference board")
                    except discord.HTTPException:
                        LOG.warning("Could not pin crafter board")
                if not record or record[1] != prior.id:
                    await asyncio.to_thread(
                        crafting.set_panel, raid.RAID_DB, GUILD_ID,
                        channel.id, prior.id,
                    )
            else:
                new = await channel.send(
                    view=panel, allowed_mentions=discord.AllowedMentions.none()
                )
                await asyncio.to_thread(
                    crafting.set_panel, raid.RAID_DB, GUILD_ID, channel.id, new.id)
                try:
                    await new.pin(reason="Hyped crafting reference board")
                except discord.HTTPException:
                    LOG.warning("Could not pin crafter board")
            await self.publish_requested_panel(channel, wanted["recipes"])
            await self.announce_target_learnings(channel, wanted["recipes"])
        return True

    async def publish_requested_panel(self, channel, wanted):
        """Called under the board lock; reuse a tracked or recovered message."""
        saved = await asyncio.to_thread(
            crafting.requested_panel, raid.RAID_DB, GUILD_ID, channel.id)
        prior = None
        if saved:
            try:
                prior = await channel.fetch_message(saved)
            except discord.NotFound:
                pass
        if prior is not None and (
            not self.bot.user or prior.author.id != self.bot.user.id
            or not is_requested_panel(prior)
        ):
            raise ValueError("Saved requested recipes panel is not Ogre's board")
        if prior is None:
            candidates = [
                item async for item in channel.history(limit=50)
                if self.bot.user and item.author.id == self.bot.user.id
                and is_requested_panel(item)
            ]
            if len(candidates) > 1:
                raise ValueError("Multiple requested recipe boards; refusing duplicate")
            prior = candidates[0] if candidates else None
        view = RequestedRecipesV2(wanted, channel.guild)
        if prior is None:
            prior = await channel.send(
                view=view, allowed_mentions=discord.AllowedMentions.none())
        else:
            await prior.edit(content=None, embed=None, view=view,
                             allowed_mentions=discord.AllowedMentions.none())
        await asyncio.to_thread(
            crafting.set_requested_panel, raid.RAID_DB, GUILD_ID, channel.id, prior.id)
        if not prior.pinned:
            await prior.pin(reason="Hyped requested recipes reference board")

    @commands.Cog.listener()
    async def on_message(self, message):
        if (message.author.bot or message.guild is None
                or message.guild.id != GUILD_ID):
            return
        record = await asyncio.to_thread(
            crafting.channel, raid.RAID_DB, GUILD_ID)
        if (not record or not record[1]
                or message.channel.id != record[0]):
            return
        term = extract_question(message.content)
        if not term:
            # In #professions, a bare/partial recipe name is a valid request.
            # Do not treat unrelated guild chatter as a request.
            candidate = str(message.content or "").strip(" ?!.")
            if not (3 <= len(candidate) <= 120
                    and "://" not in candidate and "<@" not in candidate):
                return
            lookup = await asyncio.to_thread(crafting.query, raid.RAID_DB, candidate)
            if not lookup or lookup["status"] not in ("found", "ambiguous"):
                return
            term = candidate
        result = await asyncio.to_thread(crafting.query, raid.RAID_DB, term)
        if result and result["status"] in ("found", "ambiguous"):
            ident = (result["recipes"][0]["recipe_id"]
                     if result["status"] == "found" else None)
            await asyncio.to_thread(
                crafting.store_desire, raid.RAID_DB,
                request_id=message.id, guild_id=GUILD_ID,
                user_id=message.author.id, term=term,
                recipe_id=ident, recipe_ids=result.get("recipe_ids"),
                requested_at=int(message.created_at.timestamp()),
            )
        reply_id = None
        try:
            answer_text = await asyncio.to_thread(
                answer, raid.RAID_DB, term,
                kind=request_kind(message.content), result=result,
            )
            reply = await message.reply(
                answer_text, mention_author=False,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=False,
                    replied_user=False,
                ),
            )
            reply_id = reply.id
        except (sqlite3.Error, discord.HTTPException):
            LOG.exception("Crafting answer unavailable")
        check = discord.utils.get(message.guild.emojis, name="check")
        if check is not None:
            try:
                await message.add_reaction(check)
            except discord.HTTPException:
                LOG.warning("Could not add custom :check: reaction to craft request")
        else:
            LOG.warning("Guild :check: emoji missing; crafting request tracked without tick")
        await asyncio.to_thread(
            crafting.store_request, raid.RAID_DB,
            request_id=message.id, guild_id=GUILD_ID,
            channel_id=message.channel.id, reply_id=reply_id,
            requested_at=int(message.created_at.timestamp()),
        )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        if (payload.guild_id != GUILD_ID
                or (self.bot.user and payload.user_id == self.bot.user.id)):
            return
        guild = self.bot.get_guild(GUILD_ID)
        check = discord.utils.get(guild.emojis, name="check") if guild else None
        if check is None or payload.emoji.id != check.id:
            return
        record = await asyncio.to_thread(
            crafting.channel, raid.RAID_DB, GUILD_ID
        )
        if not record or payload.channel_id != record[0]:
            return
        if not await asyncio.to_thread(
            crafting.request_exists, raid.RAID_DB,
            payload.message_id, payload.channel_id,
        ):
            return
        await asyncio.to_thread(
            crafting.resolve_request, raid.RAID_DB,
            request_id=payload.message_id, user_id=payload.user_id,
        )

    async def expire_requests(self):
        """Clean ONLY tracked craft requests and their bot replies.

        A tick starts a one-day timer; otherwise requests expire three
        days after the original message, even across bot restarts.
        """
        due = await asyncio.to_thread(
            crafting.expired_requests, raid.RAID_DB)
        if not due:
            return 0
        channel = await self._channel()
        if channel is None:
            return 0
        removed = 0
        for request in due:
            if request["channel_id"] != channel.id:
                continue
            try:
                request_msg = await channel.fetch_message(request["request_id"])
                await request_msg.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOG.warning("Unable to delete expired crafting request")
                continue
            if request["reply_id"]:
                try:
                    reply_msg = await channel.fetch_message(request["reply_id"])
                    if reply_msg.author.id == self.bot.user.id:
                        await reply_msg.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    LOG.warning("Unable to delete old Ogre crafting reply")
                    continue
            await asyncio.to_thread(
                crafting.forget_request, raid.RAID_DB,
                request["request_id"],
            )
            removed += 1
        return removed

    async def clean_professions(self, *, reason):
        """Purge only the configured #professions channel, preserving its board.

        Fail closed unless Ogre's original pinned board is independently
        fetched and validated. Never delete a board, other channels or a
        private pilot channel. Discord handles old messages individually.
        """
        channel = await self._channel()
        if (channel is None or channel.name != CHANNEL_NAME
                or channel.id == raid.TEST_CHANNEL_ID):
            return {"ok": False, "message": "No configured public #professions channel."}
        async with self.lock:
            record = await asyncio.to_thread(
                crafting.channel, raid.RAID_DB, GUILD_ID
            )
            if (not record or record[0] != channel.id or not record[1]
                    or not self.bot.user):
                return {"ok": False, "message": "No saved professions board. Run /professions preview first."}
            try:
                board = await channel.fetch_message(record[1])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return {"ok": False, "message": "Ogre cannot verify the pinned board; nothing deleted."}
            if (board.author.id != self.bot.user.id or not board.pinned
                    or board.channel.id != channel.id):
                return {"ok": False, "message": "Pinned board check failed; nothing deleted."}
            requested_id = await asyncio.to_thread(
                crafting.requested_panel, raid.RAID_DB, GUILD_ID, channel.id)
            if not requested_id or requested_id == board.id:
                return {"ok": False, "message": "Requested recipes board not saved; nothing deleted."}
            try:
                requested = await channel.fetch_message(requested_id)
            except discord.HTTPException:
                return {"ok": False, "message": "Cannot verify requested recipes board; nothing deleted."}
            if (requested.author.id != self.bot.user.id or not requested.pinned
                    or requested.channel.id != channel.id or not is_requested_panel(requested)):
                return {"ok": False, "message": "Requested recipes board check failed; nothing deleted."}
            protected = {board.id, requested.id}
            deleted = await channel.purge(
                limit=None, check=lambda message: message.id not in protected,
                bulk=True, reason=reason,
            )
            return {"ok": True, "deleted": len(deleted)}

    @tasks.loop(time=clock_time(hour=2, minute=0, tzinfo=ZoneInfo("Europe/London")))
    async def nightly_cleanup(self):
        try:
            result = await self.clean_professions(
                reason="Daily 02:00 UK Hyped professions channel cleanup"
            )
            if result["ok"]:
                LOG.info("Professions daily cleanup removed %s messages",
                         result["deleted"])
            else:
                LOG.warning("Professions daily cleanup skipped: %s",
                            result["message"])
        except (discord.HTTPException, sqlite3.Error):
            LOG.exception("Professions daily cleanup failed")

    @nightly_cleanup.before_loop
    async def before_nightly_cleanup(self):
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=REFRESH_SECONDS)
    async def maintenance(self):
        try:
            if not self.public_activation_done:
                self.public_activation_done = await self.activate_existing_public_channel()
            # Scan the whole Blizzard guild roster, including unregistered
            # members. Registered character snapshots remain available.
            if armory.credentials_configured():
                try:
                    async with self.guild_scan_lock:
                        await guild_craft_sync.refresh(raid.RAID_DB)
                    await armory.refresh(
                        raid.RAID_DB, for_crafting=True, limit=18,
                    )
                except (sqlite3.Error, ValueError, aiohttp.ClientError):
                    LOG.warning("Guild profession API refresh delayed.")
            await craft_catalog.refresh(raid.RAID_DB)
            await self.expire_requests()
            record = await asyncio.to_thread(
                crafting.channel, raid.RAID_DB, GUILD_ID)
            if record and record[0] != raid.TEST_CHANNEL_ID:
                await self.publish_panel()
        except (discord.HTTPException, sqlite3.Error, ValueError):
            LOG.exception("Crafting channel maintenance delayed")

    @maintenance.before_loop
    async def before_maintenance(self):
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="clean", description="Guild owner: clear #professions except its pinned board",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def clean(self, interaction: discord.Interaction):
        owner_id = int(os.getenv("OWNER_ID") or 0)
        if (interaction.guild_id != GUILD_ID
                or interaction.user.id not in (
                    owner_id, getattr(interaction.guild, "owner_id", None)
                )):
            await interaction.response.send_message(
                "Guild owner only.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            result = await self.clean_professions(
                reason=f"Manual Hyped professions cleanup by {interaction.user.id}"
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "Ogre needs Manage Messages and Read Message History to clean #professions.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.followup.send(
                "Discord interrupted the cleanup. The pinned board was protected; "
                "some messages may remain. Run /professions clean again.",
                ephemeral=True,
            )
            return
        if result["ok"]:
            await interaction.followup.send(
                f"Ogre swept #professions clean: {result['deleted']} messages "
                "removed. Pinned board stays.", ephemeral=True,
            )
        else:
            await interaction.followup.send(result["message"], ephemeral=True)

    @app_commands.command(
        name="wanted", description="Ogre's ten most wanted guild recipes",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def wanted(self, interaction: discord.Interaction):
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message("Hyped only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        results = await asyncio.to_thread(craft_wanted.top_ten, raid.RAID_DB)
        await interaction.followup.send(
            craft_wanted.format_wanted(results), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(
        name="scan", description="Guild owner: refresh Blizzard guild recipe census",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def scan(self, interaction: discord.Interaction):
        owner_id = int(os.getenv("OWNER_ID") or 0)
        if interaction.guild_id != GUILD_ID or interaction.user.id not in (
                owner_id, getattr(interaction.guild, "owner_id", None)):
            await interaction.response.send_message("Guild owner only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if self.guild_scan_lock.locked():
            await interaction.followup.send(
                "Ogre's already checking the guild. Try again shortly.",
                ephemeral=True,
            )
            return
        async with self.guild_scan_lock:
            status = await guild_craft_sync.refresh(
                raid.RAID_DB, force_roster=True,
                force_profiles=True, max_profiles=36,
            )
        stats = await asyncio.to_thread(crafting.guild_statistics, raid.RAID_DB)
        try:
            await self.publish_panel()
        except discord.HTTPException:
            LOG.warning("Guild scan succeeded but Discord board refresh failed.")
        await interaction.followup.send(
            f"**Ogre's guild recipe census**\n"
            f"Guild members found: {stats['members']}\n"
            f"Members checked: {stats['checked']}\n"
            f"Profiles attempted now: {status['attempted']}\n"
            f"Recipe profiles imported now: {status['verified']}\n"
            f"Missing/blocked: {status['not_found']}; errors: {status['errors']}\n"
            + ("Blizzard slowed Ogre down. Rest will retry."
               if status['rate_limited'] else "Ogre will keep scanning in the background."),
            ephemeral=True,
        )

    @app_commands.command(
        name="priorities",
        description="See important crafting recipes and verified guild crafters",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    @app_commands.describe(
        profession="Profession whose priority recipes you want to check",
    )
    @app_commands.choices(profession=[
        app_commands.Choice(name=name, value=name)
        for name in priority_recipes.PRIORITIES
    ])
    async def priorities(
        self, interaction: discord.Interaction,
        profession: app_commands.Choice[str],
    ):
        # Read-only and ephemeral: no unsolicited multi-page list in
        # the public channel, and no owner permissions needed to check.
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message(
                "This list is only available in Hyped.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            rows = await asyncio.to_thread(priority_recipes.audit, raid.RAID_DB, profession.value)
        except (sqlite3.Error, ValueError):
            LOG.exception("Priority recipe lookup failed")
            await interaction.followup.send("Recipe lookup failed. Try again after the next sync.", ephemeral=True)
            return
        output = priority_recipes.format_audit(rows, profession.value)
        while output:
            end = len(output) if len(output) <= 1900 else output.rfind("\n", 0, 1901)
            if end <= 0:
                end = min(1900, len(output))
            await interaction.followup.send(output[:end], ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())
            output = output[end:].lstrip("\n")

    @app_commands.command(
        name="preview",
        description="Guild owner: post or update the public professions board",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def preview(self, interaction: discord.Interaction):
        owner_id = int(os.getenv("OWNER_ID") or 0)
        if (interaction.guild_id != GUILD_ID
                or interaction.user.id not in (owner_id, interaction.guild.owner_id)):
            await interaction.response.send_message(
                "Only the guild owner can post the professions board.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            refreshed = await armory.refresh(
                raid.RAID_DB, for_crafting=True, limit=6,
            )
            active = await self.activate_existing_public_channel()
            if not active:
                await interaction.followup.send(
                    "Ogre can't find exactly one existing #professions channel. "
                    "No channel was created. Restore/create one manually and try again.",
                    ephemeral=True,
                )
                return
            self.public_activation_done = True
            posted = await self.publish_panel(bump=True)
            status = await asyncio.to_thread(crafting.diagnostics, raid.RAID_DB)
            await interaction.followup.send(
                ("Guild professions board posted. " if posted else
                 "Ogre could not post the guild professions board. ")
                + f"Refreshed {refreshed} Armory profiles; "
                + f"{status['blizzard_characters']} with recorded professions; "
                + f"{status['verified_recipes']} confirmed recipe records. "
                + ("Blizzard credentials are configured." if status['credentials']
                   else "Blizzard credentials are NOT configured on Fly.io. ")
                + "Use /profession-status for details.",
                ephemeral=True,
            )
        except (sqlite3.Error, discord.HTTPException, ValueError):
            LOG.exception("Private crafting preview failed")
            await interaction.followup.send(
                "Ogre could not post the guild crafter board.", ephemeral=True,
            )

    @app_commands.command(name="refresh", description="Refresh the existing professions board")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def refresh(self, interaction: discord.Interaction):
        member = interaction.user
        owner_id = int(os.getenv("OWNER_ID") or 0)
        if (interaction.guild_id != GUILD_ID
                or interaction.user.id not in (owner_id, interaction.guild.owner_id)):

            await interaction.response.send_message("Guild owner only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            async with self.guild_scan_lock:
                await guild_craft_sync.refresh(
                    raid.RAID_DB, force_roster=True,
                    force_profiles=True, max_profiles=18,
                )
            await craft_catalog.refresh(raid.RAID_DB)
            active = await self.activate_existing_public_channel()
            posted = await self.publish_panel(bump=True) if active else False
            await interaction.followup.send(
                "Ogre refreshed the public crafting board." if posted
                else "No existing #professions destination found.", ephemeral=True)
        except (sqlite3.Error, discord.HTTPException, ValueError) as exc:
            await interaction.followup.send(f"Crafting refresh failed: {exc}", ephemeral=True)


class ProfessionPilotCommands(commands.Cog):
    """Guild-owner management of the existing professions channel."""

    def __init__(self, bot, board):
        self.bot = bot
        self.board = board

    @staticmethod
    def authorised(interaction):
        owner_id = int(os.getenv("OWNER_ID") or 0)
        return (
            interaction.guild_id == GUILD_ID
            and interaction.user.id in (
                owner_id, getattr(interaction.guild, "owner_id", None)
            )
        )

    @app_commands.command(
        name="postprofessions-v2",
        description="Guild owner: post the V2 board in existing #professions",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def post_professions(self, interaction: discord.Interaction):
        # Delegate to the same owner-only handler as /professions preview.
        await self.board.preview.callback(self.board, interaction)

    @app_commands.command(
        name="profession-status",
        description="Guild owner: inspect Blizzard professions API coverage",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def profession_status(self, interaction: discord.Interaction):
        if not self.authorised(interaction):
            await interaction.response.send_message(
                "Guild owner only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        stats = await asyncio.to_thread(crafting.diagnostics, raid.RAID_DB)
        await interaction.followup.send(
            "**Ogre professions diagnostics**\n"
            f"Blizzard credentials: **{'configured' if stats['credentials'] else 'MISSING'}**\n"
            f"Registered visible characters: **{stats['visible']}**\n"
            f"Characters with Blizzard professions: **{stats['blizzard_characters']}**\n"
            f"Profession entries with verified recipe lists: **{stats['verified_professions']}**\n"
            f"Individual learned-recipe records: **{stats['verified_recipes']}**\n"
            f"Official recipe catalogue: **{stats['catalog']}**\n"
            f"Guild members in Blizzard roster: **{stats['guild_census']['members']}**\n"
            f"Guild profiles checked: **{stats['guild_census']['checked']}**\n"
            f"Guild profiles with verified recipes: **{stats['guild_census']['verified']}**\n"
            f"Saved WoWSims gear exports: **{stats['wowsims_exports']}**\n"
            "WoWSims supplies profession skills only, not verified recipe ownership. "
            "If credentials are missing, configure BLIZZARD_CLIENT_ID and "
            "BLIZZARD_CLIENT_SECRET on Fly.io.",
            ephemeral=True,
        )


async def setup(bot):
    board = ProfessionBoard(bot)
    await bot.add_cog(board)
    await bot.add_cog(ProfessionPilotCommands(bot, board))
