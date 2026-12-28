"""Gargul CSV import and compact Forever raid loot posts."""
import csv
import io
import json
import logging
import re
import sqlite3
from collections import defaultdict
from contextlib import closing

import discord
from hyped_ogre.features.characters import armory, items
from hyped_ogre.core.emojis import markup

CHANNEL_ID = 1582922705311760504
ACCENT = 0xA335EE
MAX_CSV = 100_000
LOGGER = logging.getLogger(__name__)
OGRE_PHRASES = (
    "You got lucky?",
    "Rubbish! Ogre wanted shinies.",
    "Shiny things! Ogre approves.",
    "Big rolls. Little brains.",
    "Ogre count loot. Ogre count good.",
    "All this loot and none for Ogre?",
    "More smashing. More shinies.",
)
DUPLICATE_WINDOW = 120
# Seed mapping from the 16 December Hyjal loot export.
HYJAL = {
    278210: ("Bandalar", "Moonwake Bands"),
    278206: ("Bandalar", "Dreamcaller's Visage"),
    278248: ("Ancient of Decay", "Leggings of Forgotten Duty"),
    278236: ("Ancient of Decay", "Robe of Withered Boughs"),
    278266: ("Time-Lost Battalion", "Legionstriders"),
    278526: ("Time-Lost Battalion", "Pauldrons of Zin-Azshari"),
    278280: ("Sylvestris Dusksong", "Tempestwing Circlet"),
    278547: ("Sylvestris Dusksong", "Nighthunt Signet"),
    278426: ("Old Gloomlurker", "Gloomrunner's Ring"),
    278508: ("Old Gloomlurker", "Last Seer's Handwraps"),
    279492: ("Gharalis the Abyssal", "Boots of Gentle Rain"),
    278434: ("Gharalis the Abyssal", "Specterskin Bracers"),
    279028: ("Kathris the Haunted", "Corrupted Pauldrons of the Warden"),
    278450: ("Kathris the Haunted", "Phantomspeaker Mask"),
    278302: ("Anara Chillwind", "Crown of the Crescent Hunt"),
    278307: ("Anara Chillwind", "Starshaper Vestments"),
    278319: ("Elder Minderel", "Leggings of the White Summit"),
    278315: ("Elder Minderel", "Helm of the Unbreakable"),
    278502: ("Tracker Stillwind", "Stillwind's Bindings"),
    279041: ("Tracker Stillwind", "Corrupted Boots of the Sentinel"),
}
EXTRA = {
    "Bandalar": "Dreampiercer|Bandalar's Grasp|Eskhandar's Left Claw|Seed of Eternity|Votive Ring|Drape of the Black Thorn|Moonwoven Leggings|Mantle of the Greatstag|Vest of the Lightless Sky|Wildkeeper's Cord|Grovewalker Treads|Stormroot Bindings|Longwatch Handguards|Starbreaker Gauntlets|Ironoak Breastplate|Belt of Fallen Kingdoms|Rootbreaker Boots",
    "Time-Lost Battalion": "Rumination|Wraithfang Knives|Basaltus' Seal|Phantom Commander Cloak|Astral Veil|Spritewing Mantle|Moonscribe Trousers|Footwraps of the Fallen Watch|Echoesworn Brigandine|Vaelorian's Clutches|Spiritbound Wristguards|Belt of Endless Marches|Starcaller Cord|Greathelm of the Colossus|Girdle of Living Granite|Legguards of the Last Stand",
    "Old Gloomlurker": "Dreadmire Hatchet|Wand of Forgotten Wails|Old Gloomlurker Eye|Shroud of Bygone Thrones|Robe of Unseen Whispers|Mirewoven Mitts|Spaulders of Lost Paths|Miststalker Leggings|Boots of Hidden Tracks|Helm of the Murkwatch|Gloomhide Chestguard|Thunderwake Handguards|Belt of Faded Steps|Patient Terror Pauldrons|Suffocating Gauntlets|Girdle of the Drowned",
    "Kathris the Haunted": "Soulrip Staff|Whisperchain Amulet|Shackles of Lost Sisters|Tunic of the Restless|Vambraces of Bound Spirit|Legplates of Mourning|Corrupted Pauldrons of the Harbinger|Corrupted Pauldrons of the Sentinel",
    "Elder Minderel": "Beastbreaker|Shroud of Vitality|Headdress of Enduring Faith|Frozen Shoulderpads|Vest of Unshackled Beasts|Blackthorne Boots|Cowl of Winter's Grace|Dreamsap Wristguards|Foreststalker Treads|Chain of the Dark Elder|Wildfang Chainmail|Snowdrift Bindings|Waistband of Ala'ro|Bearclaw Bracers",
    "Council of Thorns": "Sacred Glade Talwar|Wild God's Blessing|Gloves of Flourishing Grace|Starsong Circlet|Nightsaber Leggings|Rootbinder's Boots|Ashleaf Treads|Final Bloom Spaulders|Leggings of Ancient Council",
    "Ancient of Decay": "Wyr'raendor, the Rotcleaver|Bulwark of Lost Seasons|Seed of Unreason|Decayer's Drape|Hood of Twisted Renewal|Shawl of the Seventh Vision|Mask of Festering Madness|Sporebloom Bracers|Gloves of Unbound Thought|Cord of Ancient Burden|Blightbark Hauberk|Kaldorei Resistance Leggings|Thornrot Treads|Dynastic Breastplate|Grips of Fading Life|Rootbound Girdle|Valiant's Waistguard|Fallen Grove Sabatons",
    "Sylvestris Dusksong": "Eskhandar's Right Claw|Stormwraith's Talon|Featherstorm Longbow|Libram of the Wild Sky|Shockseed Amulet|Skywarden Pendant|Belt of Restorative Gales|Roostkeeper's Visage|Dusksong Dungarees|Summitrider Footpads|Cuirass of the Broken Oath|Girdle of Soothing Winds|Thundercrest Pauldrons|Aerieguard Breastplate|Great-Horn Gauntlets|Huntmaster's Gauntlets",
    "Gharalis the Abyssal": "Halberd of Regret|Abysswalker Greathammer|Totem of The Undergrove|Loop of Lingering Echoes|Gharalis' Nightmare|Cincture of Possession|Stagspeaker Sash|Sunken Spaulders|Bands of the Abyss|Rothide Handguards|Pauldrons of the Hollow God|Soulwake Gauntlets|Leggings of Borrowed Flesh|Helm of the Empty Vessel|Dawnbloom Bracers|Monolith Sabatons",
    "Anara Chillwind": "Eventide Blade|Wand of Pale Light|Prism of Duality|Ring of Last Light|Oath of Elune|Shoulders of the First Priestess|Robe of Veiled Stars|Moonstep Slippers|Astral Bindings|Moon Guard Warhelm|Starfall Leggings|Phasewalkers|Gauntlets of Lunar Resolve|Shattering Star Girdle",
    "Tracker Stillwind": "Cloak of the Unerring|Wildweave Pants|Godhunter Grips|Spaulders of the King's Hunt|Corrupted Boots of the Harbinger|Corrupted Boots of the Warden|Tome of Tranquilizing Shot",
    "Nythus the Dreambound": "Twisted Bough of the World Tree|Despair's End|Gorget of Remorse|Dreambound Husk|Gloves of Bitter Service|Sky-Shorn Bracers|Drake Root Pauldrons",
    "The Wild King": "Sorlandris, Branch of a Thousand Shapes|Darkened Apotheosis Signet|Corrupted Chestguard of the Harbinger|Corrupted Chestguard of the Sentinel|Corrupted Chestguard of the Warden",
    "Trash": "Dream's Divide|Nordrassil's Ward|Springtide Sash|Howling Peak Helm|Overgrowth Leggings|Frost Giant Belt|Gift of Cenarius",
}
NAME_BOSS = {n.casefold(): b for b, names in EXTRA.items() for n in names.split("|")}
REQUIRED = {"datetime", "character", "itemid", "offspec", "id"}


CLASS_NAMES = {1:"Warrior", 2:"Paladin", 3:"Hunter", 4:"Rogue",
               5:"Priest", 7:"Shaman", 8:"Mage", 9:"Warlock", 11:"Druid"}


def duplicate_checksums(entries):
    """Suppress only an unreceived, GUID-less repeat of one real award.

    Require identical nonempty roll history, same winner/item/context and
    a single earlier physical item GUID within two minutes. Real second
    GUIDs, rerolls, other recipients and uncertain cases remain untouched.
    """
    def signature(entry):
        rolls = entry.get("Rolls")
        timestamp = entry.get("timestamp")
        if not isinstance(rolls, list) or not rolls or type(timestamp) is not int:
            return None
        if not all(isinstance(r, dict) and type(r.get("time")) is int for r in rolls):
            return None
        return (entry.get("itemID"), entry["awardedTo"].strip().casefold(),
                entry.get("winningRollType"), entry.get("OS") is True,
                entry.get("SR") is True, entry.get("softresID"),
                entry.get("awardedBy"), entry.get("isBonusLoot") is True,
                json.dumps(rolls, sort_keys=True, ensure_ascii=False, separators=(",", ":")))

    anchors = defaultdict(list)
    candidates = []
    for entry in entries:
        key = signature(entry)
        if key is None:
            continue
        guid = entry.get("itemGUID")
        if isinstance(guid, str) and guid.strip():
            anchors[key].append(entry)
        elif guid in (None, "") and entry.get("received") is False:
            candidates.append((key, entry))
    suppressed = set()
    for key, entry in candidates:
        earlier = [a for a in anchors[key]
                   if 0 <= entry["timestamp"] - a["timestamp"] <= DUPLICATE_WINDOW
                   and a["checksum"] != entry["checksum"]]
        # Multiple physical items with identical rolls are ambiguous.
        if len({a["itemGUID"] for a in earlier}) == 1:
            suppressed.add(entry["checksum"])
    return suppressed


def parse_json(raw):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid Gargul JSON.") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("Expected a non-empty Gargul JSON award array.")
    result = {}
    for entry in data:
        if not isinstance(entry, dict):
            raise ValueError("Invalid Gargul JSON award.")
        award, item, char = entry.get("checksum"), entry.get("itemID"), entry.get("awardedTo")
        if (not isinstance(award, str) or not re.fullmatch(r"\d{1,40}", award)
                or type(item) is not int or not 0 < item < 1_000_000_000
                or not isinstance(char, str) or not char.strip() or len(char) > 80):
            raise ValueError("Invalid Gargul JSON award fields.")
        char = char.strip()
        if char.casefold() in ("|de|", "_disenchanted"):
            char = "_disenchanted"
        classification = entry.get("winningRollType")
        offspec = entry.get("OS") is True or classification == "OS"
        rolls = entry.get("Rolls", [])
        if not isinstance(rolls, list):
            raise ValueError("Invalid Gargul roll history.")
        # The actual awarded recipient and winning classification are authoritative.
        # A reroll can retain older rolls: choose the latest matching valid roll.
        matching = [r for r in rolls if isinstance(r, dict)
                    and isinstance(r.get("player"), str)
                    and r["player"].strip().casefold() == char.casefold()
                    and (not classification or r.get("classification") == classification)
                    and type(r.get("amount")) is int and 0 <= r["amount"] <= 1_000_000
                    and type(r.get("time")) is int
                    and (type(entry.get("timestamp")) is not int or r["time"] <= entry["timestamp"])]
        winner = max(enumerate(matching), key=lambda pair: (pair[1]["time"], pair[0]))[1] if matching else {}
        name = entry.get("itemLink")
        name = name[1:-1] if isinstance(name, str) and name.startswith("[") and name.endswith("]") else ""
        if len(name) > 120 or "|" in name:
            name = ""
        softres = entry.get("softresID")
        softres = softres if isinstance(softres, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", softres) else ""
        klass = entry.get("winnerClass")
        rec = dict(id=award, item_id=item, character=char, offspec=offspec,
                   roll=str(winner["amount"]) if winner and char != "_disenchanted" else "",
                   boss="", name=name, sr=entry.get("SR") is True,
                   class_name=CLASS_NAMES.get(klass, "") if type(klass) is int else "",
                   softres_id=softres, received=entry.get("received") is True,
                   item_guid=entry.get("itemGUID") if isinstance(entry.get("itemGUID"), str) else "")
        if award in result and result[award] != rec:
            raise ValueError("Conflicting duplicate Gargul award ID.")
        result[award] = rec
    suppressed = duplicate_checksums(data)
    return [row for key, row in result.items() if key not in suppressed]


def parse(raw):
    if not raw or len(raw) > MAX_CSV:
        raise ValueError("Gargul CSV is empty or too large.")
    if raw.strip().lstrip("\ufeff").startswith("["):
        return parse_json(raw.strip().lstrip("\ufeff"))
    reader = csv.DictReader(io.StringIO(raw.strip().lstrip("\ufeff")), strict=True)
    headers = [h.strip().casefold() for h in (reader.fieldnames or [])]
    if not REQUIRED.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Expected Gargul CSV: dateTime,character,itemID,offspec,id.")
    reader.fieldnames = headers
    result = {}
    try:
        for row in reader:
            if None in row or any(row.get(k) is None for k in REQUIRED):
                raise ValueError("Incomplete Gargul CSV row.")
            char, award, item, off = (row[k].strip() for k in ("character", "id", "itemid", "offspec"))
            if (not char or len(char) > 80 or not re.fullmatch(r"\d{1,40}", award)
                    or not re.fullmatch(r"\d{1,9}", item) or int(item) == 0
                    or off not in ("0", "1")):
                raise ValueError("Invalid Gargul award on line %s." % reader.line_num)
            roll = (row.get("roll") or row.get("rollamount") or "").strip()
            rec = dict(id=award, character=char, item_id=int(item), offspec=off == "1",
                       roll=roll if re.fullmatch(r"\d{1,9}", roll) else "",
                       boss=(row.get("boss") or row.get("encounter") or "").strip()[:100])
            if award in result and result[award] != rec:
                raise ValueError("Conflicting duplicate Gargul award ID.")
            result[award] = rec
    except csv.Error as exc:
        raise ValueError("Invalid Gargul CSV.") from exc
    if not result:
        raise ValueError("No loot awards in CSV.")
    return list(result.values())


def parse_exports(exports):
    """Keep independent master looters' award ID spaces separate."""
    if len(exports) == 1:
        return parse(exports[0]), exports[0]
    if len(exports) != 2 or exports[0] == exports[1]:
        raise ValueError("Provide one or two distinct loot exports.")
    rows = []
    for index, raw in enumerate(exports, 1):
        try:
            awards = parse(raw)
        except ValueError as exc:
            raise ValueError(f"Export {index}: {exc}") from exc
        rows.extend(dict(row, id=f"{index}:{row['id']}", export=index) for row in awards)
    return rows, json.dumps({"exports": exports}, ensure_ascii=False)


def enrich(path, rows):
    catalog = items.catalog(path)
    result = []
    for row in rows:
        rec = dict(row)
        known = HYJAL.get(rec["item_id"])
        name = rec.get("name") or items.lookup(catalog, rec["item_id"]).get("name") or (
            known[1] if known else "Item %s" % rec["item_id"])
        rec["name"] = name
        rec["boss"] = rec["boss"] or (known[0] if known else NAME_BOSS.get(
            name.casefold(), "Unassigned / unknown source"))
        result.append(rec)
    return result


def safe(value):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value).replace("\n", " ").replace("\r", " ")))


def groups(rows, guild=None, armory_links=True, icons=True, item_links=True):
    by_boss = defaultdict(list)
    emoji = {e.name: str(e) for e in getattr(guild, "emojis", ())} if icons else {}
    for row in rows:
        item_id = row["item_id"]
        name = safe(row["name"])
        item = f"[{name}]({items.WOWHEAD_BASE}{item_id})" if item_links else name
        icon = emoji.get(f"item_{item_id}", "")
        char = row["character"]
        if char.casefold() == "_disenchanted":
            winner = "Disenchanted"
        else:
            winner = safe(char)
            url = armory.public_url(char) if armory_links else None
            if url:
                winner = f"[{winner}]({url})"
            if icons and row.get("class_name"):
                klass_icon = markup(row["class_name"])
                if klass_icon:
                    winner = klass_icon + " " + winner
            tags = []
            if row.get("sr"):
                tags.append("SR")
            if row["offspec"]:
                tags.append("OS")
            if row["roll"]:
                tags.append(row["roll"])
            if tags:
                winner += " (" + " · ".join(tags) + ")"
        heading = row["boss"]
        if row.get("export"):
            heading = f"Export {row['export']} · {heading}"
        by_boss[heading].append(f"{icon + ' ' if icon else ''}{item} · {winner}")
    return [f"**{safe(boss)}**\n" + "\n".join(lines) for boss, lines in by_boss.items()]


def payload(event, raid_id, rows, guild=None, *, prefer_v2=True):
    title = safe(event.get("title") or "Raid")
    date = str(event.get("raid_at") or "")[:10]
    marker = f"Raid #{raid_id}"
    phrase = OGRE_PHRASES[int(raid_id) % len(OGRE_PHRASES)]
    head = f"## {title} | Loot\n-# {date} · {marker}\n*{phrase}*"
    ids = {r["softres_id"] for r in rows if r.get("softres_id")}
    sr_url = event.get("softres_url") or ("https://softres.it/raid/" + next(iter(ids)) if len(ids) == 1 else None)
    links = [(label, url) for label, url in (
        ("Warcraft Logs", event.get("wcl_url")),
        ("Warcraft Logs 2", event.get("second_wcl_url")), ("SoftRes", sr_url))
        if url and str(url).startswith("https://")]
    for arm, icons in (((True, True), (False, True), (False, False)) if prefer_v2 else ()):
        blocks = groups(rows, guild, arm, icons)
        if len("\n\n".join([head] + blocks)) <= 3900:
            view = discord.ui.LayoutView(timeout=None)
            parts = [discord.ui.TextDisplay(head)]
            if 2 * len(blocks) + 8 <= 40:
                for block in blocks:
                    parts.extend([discord.ui.Separator(), discord.ui.TextDisplay(block)])
            else:
                parts.append(discord.ui.TextDisplay("\n\n".join(blocks)))
            if links:
                buttons = discord.ui.ActionRow()
                for label, url in links:
                    buttons.add_item(discord.ui.Button(label=label, url=url))
                parts.extend([discord.ui.Separator(), buttons])
            view.add_item(discord.ui.Container(*parts, accent_color=ACCENT))
            return {"view": view}
    embed = discord.Embed(title=f"{title} | Loot", description=date + "\n*" + phrase + "*", colour=ACCENT)
    embed.set_footer(text=marker)
    for block in groups(rows, guild, False, False):
        label, _, body = block.partition("\n")
        chunk = ""
        for line in body.splitlines():
            if chunk and len(chunk) + len(line) + 1 > 1024:
                embed.add_field(name=label.strip("*"), value=chunk, inline=False)
                chunk = ""
            chunk += ("\n" if chunk else "") + line
        if chunk:
            embed.add_field(name=label.strip("*"), value=chunk, inline=False)
    view = discord.ui.View(timeout=None)
    for label, url in links:
        view.add_item(discord.ui.Button(label=label, url=url))
    result = {"embed": embed, **({"view": view} if links else {})}
    if len(embed) > 6000 or len(embed.fields) > 25 or any(len(f.value) > 1024 for f in embed.fields):
        embed.clear_fields()
        embed.description = date + "\n*" + phrase + "*\nFull boss-grouped loot list attached (Discord size limit)."
        plain = "\n\n".join(groups(rows, guild, False, False, False))
        result["file"] = discord.File(io.BytesIO(plain.encode("utf-8")), filename=f"raid-{raid_id}-loot.txt")
    return result


def _schema(con):
    con.execute("""CREATE TABLE IF NOT EXISTS raid_loot_posts (
        raid_id INTEGER PRIMARY KEY, awards_json TEXT NOT NULL,
        raw_csv TEXT NOT NULL, message_id TEXT)""")


def stage(path, raid_id, rows, raw):
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        _schema(con)
        con.execute("""INSERT INTO raid_loot_posts (raid_id, awards_json, raw_csv)
            VALUES (?, ?, ?) ON CONFLICT(raid_id) DO UPDATE SET
            awards_json=excluded.awards_json, raw_csv=excluded.raw_csv
            WHERE raid_loot_posts.message_id IS NULL""",
            (raid_id, json.dumps(rows, ensure_ascii=False), raw))


def load(path, raid_id):
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        _schema(con)
        row = con.execute("SELECT awards_json, raw_csv, message_id FROM raid_loot_posts WHERE raid_id=?",
                          (raid_id,)).fetchone()
    return (json.loads(row[0]), row[1], row[2]) if row else None


def remember(path, raid_id, message_id):
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        _schema(con)
        con.execute("UPDATE raid_loot_posts SET message_id=? WHERE raid_id=?", (str(message_id), raid_id))


def corrected_rows(rows, raw):
    """Filter stored enriched rows using the original export, not display text."""
    if raw.startswith('{"exports":'):
        parsed, _ = parse_exports(json.loads(raw)["exports"])
    elif raw.strip().lstrip("\ufeff").startswith("["):
        parsed = parse(raw)
    else:
        return rows
    kept = {row["id"] for row in parsed}
    stored = {row["id"] for row in rows}
    # A mismatch in saved metadata is not a license to rewrite the post.
    if not kept.issubset(stored):
        raise ValueError("Saved loot does not match original Gargul export.")
    return [row for row in rows if row["id"] in kept]


def published_raids(path):
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        _schema(con)
        return [row[0] for row in con.execute(
            "SELECT raid_id FROM raid_loot_posts WHERE message_id IS NOT NULL")]


def save_corrected(path, raid_id, rows, message_id):
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        _schema(con)
        con.execute("UPDATE raid_loot_posts SET awards_json=? WHERE raid_id=? AND message_id=?",
                    (json.dumps(rows, ensure_ascii=False), raid_id, str(message_id)))


async def refresh(bot, path, event, raid_id, guild_id, *, force=False):
    """Edit the original bot-owned loot message; never send a replacement."""
    if not event or not event.get("archived_at"):
        raise ValueError("Choose a completed raid.")
    saved = load(path, raid_id)
    if not saved or not saved[2]:
        raise ValueError("No published loot board for this raid.")
    rows, raw, message_id = saved
    corrected = corrected_rows(rows, raw)
    removed = len(rows) - len(corrected)
    link = f"https://discord.com/channels/{guild_id}/{CHANNEL_ID}/{message_id}"
    if not removed and not force:
        return link, 0
    channel = bot.get_channel(CHANNEL_ID) or await bot.fetch_channel(CHANNEL_ID)
    if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
        raise ValueError("Loot channel does not belong to the configured guild.")
    message = await channel.fetch_message(int(message_id))
    if message.author.id != bot.user.id:
        raise ValueError("Stored loot message is not owned by Ogre.")
    is_v2 = bool(message.flags.components_v2)
    result = payload(event, raid_id, corrected, channel.guild, prefer_v2=is_v2)
    if is_v2 and "embed" in result:
        raise ValueError("Cannot safely change a V2 loot board into V1.")
    file = result.pop("file", None)
    if not is_v2:
        result["attachments"] = [file] if file else []
        result.setdefault("view", None)
    await message.edit(**result, allowed_mentions=discord.AllowedMentions.none())
    save_corrected(path, raid_id, corrected, message_id)
    return link, removed


async def publish(bot, path, event, raid_id, guild_id):
    if not event or not event.get("archived_at"):
        raise ValueError("Complete the raid before publishing loot.")
    saved = load(path, raid_id)
    if not saved:
        raise ValueError("No saved Gargul export for this raid.")
    rows, raw, message_id = saved
    if message_id:
        return f"https://discord.com/channels/{guild_id}/{CHANNEL_ID}/{message_id}"
    channel = bot.get_channel(CHANNEL_ID) or await bot.fetch_channel(CHANNEL_ID)
    if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
        raise ValueError("Loot channel does not belong to the configured guild.")
    target = f"Raid #{raid_id}"
    async for msg in channel.history(limit=200):
        if msg.author.id != bot.user.id:
            continue
        found = any(getattr(e.footer, "text", None) == target for e in msg.embeds)
        if not found and msg.components:
            def texts(nodes):
                for node in nodes:
                    if getattr(node, "content", None):
                        yield node.content
                    yield from texts(getattr(node, "children", ()) or ())
            found = any(
                any(line.endswith(" · " + target) for line in t.splitlines())
                for t in texts(msg.components))
        if found:
            remember(path, raid_id, msg.id)
            return msg.jump_url
    message = await channel.send(**payload(event, raid_id, rows, channel.guild),
                                 allowed_mentions=discord.AllowedMentions.none())
    remember(path, raid_id, message.id)
    return message.jump_url
