"""Private guild roster matching the compact RaidEventPanel V2 structure.

One V2 container with the guild thumbnail and role-grouped TextDisplays,
followed by a row of interactive controls. A second message is created only
if Discord's display limits make a single message impossible.
"""
import discord

from cogs.emojis import markup
from hyped_ogre.features.raids.schedule import signup_role_group
from . import roster, attunement

ACCENT = 0xA87535
HEADER_IMAGE = roster.ROSTER_IMAGE
ROLE_ORDER = ("Tanks", "Healers", "Melee", "Ranged")
SECTION_CHAR_LIMIT = 3700
PAGE_CHAR_LIMIT = 14500
MAX_BLOCKS = 8

SPEC_SHORT = {
    "Protection": "Prot",
    "Restoration": "Resto",
    "Discipline": "Disc",
    "Retribution": "Ret",
    "Enhancement": "Enh",
    "Elemental": "Ele",
    "Beast Mastery": "BM",
    "Marksmanship": "MM",
}


def groups(characters):
    """Keep all registered mains and alts in the four raid-signup role groups."""
    by_role = {role: [] for role in ROLE_ORDER}
    for record in characters:
        role = signup_role_group(
            record.get("class_name"), record.get("spec"), record.get("role")
        )
        by_role[role].append(record)
    for role in ROLE_ORDER:
        by_role[role].sort(key=lambda row: (
            not bool(row.get("is_main")), roster.roster_sort_key(row),
        ))
    return [(role, by_role[role]) for role in ROLE_ORDER if by_role[role]]


def safe(text):
    return discord.utils.escape_mentions(
        discord.utils.escape_markdown(str(text or ""))
    )


def discord_name(guild, user_id, verified=None):
    """Retain accurate Discord identity for the existing leadership controls."""
    info = (verified or {}).get(user_id)
    if info and info[0] == "departed":
        return f"Discord ID {user_id} (left server)"
    if info and info[0] == "member":
        return f"[{safe(info[1])}](https://discord.com/users/{user_id})"
    member = guild.get_member(user_id) if guild else None
    if member:
        name = safe(
            getattr(member, "display_name", "") or getattr(member, "name", "")
        )
        return f"[{name}](https://discord.com/users/{user_id})"
    return f"Discord ID {user_id} (unverified)"


def profession_summary(value):
    """Compact primary professions with validated, reported skill points.

    Never display two full profession names or a repeated 'Profs: N/A'
    on every character. Unknown professions are simply omitted.
    """
    if not isinstance(value, str) or not value or value == "N/A":
        return ""
    aliases = {
        "Mining": "Min", "Min": "Min",
        "Herbalism": "Herb", "Herb": "Herb",
        "Engineering": "Eng", "Eng": "Eng",
        "Enchanting": "Ench", "Ench": "Ench",
        "Alchemy": "Alch", "Alch": "Alch",
        "Blacksmithing": "BS", "BS": "BS",
        "Leatherworking": "LW", "LW": "LW",
        "Skinning": "Skin", "Skin": "Skin",
        "Tailoring": "Tail", "Tail": "Tail",
        "Jewelcrafting": "JC", "JC": "JC",
        "Inscription": "Insc", "Insc": "Insc",
    }
    parts = []
    for item in value.split(" / ")[:2]:
        label, sep, level = item.partition(":")
        short = aliases.get(label.strip(), label.strip()[:8])
        if not short:
            continue
        skill = level.strip()
        # Keep the original profession abbreviations and skill values.
        parts.append(f"{short}({skill})" if sep and skill.isdecimal()
                     else short)
    return " / ".join(parts)


def character_line(record, guild=None, verified=None):
    """One concise raid-style line; omit unknown statistics rather than clutter."""
    klass = str(record.get("class_name") or "Unknown")
    spec = str(record.get("spec") or "")
    display_spec = SPEC_SHORT.get(spec, spec)
    name = safe(record.get("name"))
    icon = markup(klass) or ""
    ilvl = roster.display_ilvl(record.get("ilvl"))
    attendance = record.get("attendance") or "N/A"
    is_main = bool(record.get("is_main"))
    label = f"**{name}**" if is_main else name
    tag = "" if is_main else "Alt: "
    line_parts = [f"{tag}{icon} {label}".strip()]
    spec_class = " ".join(p for p in (display_spec, klass) if p)
    if spec_class:
        line_parts.append(safe(spec_class))
    if ilvl not in (None, "", "N/A"):
        line_parts.append(f"iLvl {safe(str(ilvl))}")
    ony = attunement.display(record.get("ony_completed"), guild)
    if ony:
        line_parts.append(f"Ony {ony}")
    line_parts.append(f"Att {safe(attendance)}")
    # Historical departures are an ownership check, not a signal to delete.
    uid = int(record["discord_id"])
    if (verified or {}).get(uid, ("", ""))[0] == "departed":
        line_parts.append("Left Discord")
    return "-# " + " · ".join(line_parts)


def _role_blocks(role, members, guild, verified):
    """Exactly the raid sign-up's small muted heading and character lines."""
    heading = f"-# **{role} ({len(members)})**"
    current = heading
    for member in members:
        line = character_line(member, guild, verified)
        if len(current) + len(line) + 1 > SECTION_CHAR_LIMIT and current != heading:
            yield current
            current = heading + " · continued"
        current += "\n" + line
    if current != heading:
        yield current


def chunks(grouped, guild=None, verified=None):
    """A single page for normal guild size; lossless overflow only when needed."""
    blocks = [
        block for role, members in grouped
        for block in _role_blocks(role, members, guild, verified)
    ]
    pages = [[]]
    total = 0
    for block in blocks:
        if pages[-1] and (total + len(block) > PAGE_CHAR_LIMIT
                          or len(pages[-1]) >= MAX_BLOCKS):
            pages.append([])
            total = 0
        pages[-1].append(block)
        total += len(block)
    return pages


class CharacterBoardV2(discord.ui.LayoutView):
    """One raid-style V2 container with logo, role lists and action buttons."""

    def __init__(self, cog, channel_id, guild=None, *, grouped=(),
                 continuation=False):
        super().__init__(timeout=None)
        self.cog, self.channel_id = cog, channel_id
        elements = []
        if not continuation:
            elements.append(discord.ui.Section(
                discord.ui.TextDisplay(
                    "## <Hyped> Characters\n"
                    "-# Guild roster · Main characters and alts"
                ),
                accessory=discord.ui.Thumbnail(
                    HEADER_IMAGE, description="Hyped guild logo",
                ),
            ))
        for text in grouped:
            elements.append(discord.ui.TextDisplay(text))
        if not grouped:
            elements.append(discord.ui.TextDisplay(
                "-# No characters registered." if not continuation
                else "-# No further characters."
            ))
        self.add_item(discord.ui.Container(*elements, accent_color=ACCENT))
        if not continuation:
            controls = discord.ui.ActionRow()
            definitions = [
                ("Add", discord.ButtonStyle.success,
                 "hyped_characters_v2_add", self.add_character),
                ("Edit", discord.ButtonStyle.secondary,
                 "hyped_characters_v2_manage", self.edit_character),
                ("WoWSims", discord.ButtonStyle.secondary,
                 "hyped_characters_v2_wse", self.wowsims),
                ("Remove / Absent", discord.ButtonStyle.danger,
                 "hyped_characters_v2_remove", self.remove),
                ("Leadership", discord.ButtonStyle.secondary,
                 "hyped_characters_v2_leadership", self.leadership),
            ]
            for label, style, cid, callback in definitions:
                button = discord.ui.Button(
                    label=label, style=style, custom_id=cid,
                )
                button.callback = callback
                controls.add_item(button)
            self.add_item(controls)

    async def interaction_check(self, interaction):
        from hyped_ogre.features.classrooms.config import GUILD_ID
        if interaction.guild_id == GUILD_ID:
            return True
        await interaction.response.send_message(
            "This board belongs to Hyped.", ephemeral=True)
        return False

    async def add_character(self, interaction):
        # Reuse the main/alt database and LFG duplicate-prevention controls.
        from .hub import RosterAddView
        await interaction.response.send_message(
            "Add an existing character or register a new one.",
            view=RosterAddView(
                self.cog, self.channel_id, interaction.user.id
            ), ephemeral=True,
        )

    async def edit_character(self, interaction):
        await self.cog.open_characters(interaction)

    async def wowsims(self, interaction):
        cog = self.cog.bot.get_cog("RaidPrototype")
        if cog is None:
            await interaction.response.send_message(
                "Ogre's WoWSims menu is temporarily unavailable.",
                ephemeral=True)
            return
        await cog.on_gear(interaction)

    async def leadership(self, interaction):
        from .admin_ui import authorised, LeaderCharacterPicker
        if not authorised(interaction):
            await interaction.response.send_message(
                "Leadership corrections are only available to the guild "
                "owner in Ogre's private channel.", ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Select a character. Rename, change main, remove from the "
            "visible roster or delete an unused registration.",
            view=LeaderCharacterPicker(
                self.cog, interaction.user.id,
            ),
            ephemeral=True,
        )

    async def remove(self, interaction):
        from .absence_ui import AbsenceActions
        await interaction.response.send_message(
            "Choose Remove character to delete unused entries. Characters "
            "with raid history are protected from deletion.",
            view=AbsenceActions(interaction.user.id), ephemeral=True,
        )


PUBLIC_TEXT_LIMIT = 3900  # Leave room for the logo and title within 4000.


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def rank_order(row):
    name = row["name"].strip().casefold()
    return (name != "big snore", not row.get("raider"),
            (row.get("board_name") or name).casefold(), row["character_id"])


def rank_label(row):
    count = row.get("missing_enchants")
    if count is None:
        return " (Raider, enchants unknown)"
    return f" (Raider, missing {count} enchant{'s' if count != 1 else ''})"


def public_pages(characters, *, armory_links=False, preview=False):
    """Keep direct links if they fit, otherwise put them in the private directory."""
    visible = [row for row in characters
               if row.get("is_main") and not row.get("board_hidden")]
    grouped = {role: [] for role in ROLE_ORDER}
    for row in visible:
        grouped[signup_role_group(
            row.get("class_name"), row.get("spec"), row.get("role")
        )].append(row)
    for role, members in grouped.items():
        if preview:
            def order(row):
                klass = (row.get("class_name") or "").casefold()
                return (role == "Tanks" and klass != "warrior", klass, rank_order(row))
            members.sort(key=order)
        else:
            members.sort(key=roster.v1_class_ilvl_sort_key)

    pages = _public_blocks(grouped, preview=preview, linked=True)
    if not armory_links and len(pages) > 1:
        pages = _public_blocks(grouped, preview=preview, linked=False)
    return len(visible), pages


def _public_blocks(grouped, *, linked, preview=False):
    limit = 3650 if preview else PUBLIC_TEXT_LIMIT
    from . import armory

    pages = [[]]
    used = 0
    for role, members in grouped.items():
        if not members:
            continue
        heading = f"**{role} ({len(members)})**"
        lines = []
        for row in members:
            label = safe(row.get("board_name") or row["name"])
            url = armory.public_url(row["name"]) if linked else None
            if url:
                label = f"[{label}]({url})"
            if row.get("raider"):
                label += rank_label(row) if preview else " (Raider)"
            icon = markup(row.get("class_name") or "Unknown") or ""
            lines.append("-# " + " ".join(part for part in (icon, label) if part))

        # Prefer a clean break between roles. Even oversized groups start
        # with their heading and first character on the same page.
        size = _units("\n".join([heading, *lines]))
        if used and used + size > limit:
            pages.append([])
            used = 0
        block = [heading]
        used += _units(heading)
        for line in lines:
            length = _units(line)
            if used + 1 + length > limit:
                pages[-1].append("\n".join(block))
                pages.append([])
                block = []
                used = 0
            used += length + bool(block)
            block.append(line)
        pages[-1].append("\n".join(block))
    if not pages[0]:
        pages[0].append("-# No mains registered.")
    return pages
