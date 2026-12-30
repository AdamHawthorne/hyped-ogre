"""Build one explicitly chosen raid team's HGT raid plan (no Discord writes)."""
from dataclasses import dataclass
import re
import time

TEAM_LIMITS = {"Ony": 40, "Hyjal": 20, "Hyjal 🔸": 20, "Hyjal 🔹": 20,
               "Barrows 🔸": 10, "Barrows 🔹": 10, "Barrows Chill": 10, "UBRS": 10}
TEAM_SLUGS = {"Ony": "ony", "Hyjal": "hyjal", "Hyjal 🔸": "hyjal-orange",
              "Hyjal 🔹": "hyjal-blue", "Barrows 🔸": "barrows-orange",
              "Barrows 🔹": "barrows-blue", "Barrows Chill": "barrows-chill", "UBRS": "ubrs"}
CLASSES = {"warrior", "paladin", "hunter", "rogue", "priest", "shaman",
           "mage", "warlock", "druid"}

def key(name):
    # Same-realm Forever names sometimes display a hyphen in the native roster.
    return " ".join(name.replace("-", " ").split()).lower()

@dataclass(frozen=True)
class Raider:
    name: str
    klass: str
    role: str
    spec: str

    @property
    def melee(self):
        return self.klass in {"warrior", "rogue"} or (
            self.klass, self.spec) in {("paladin", "retribution"), ("druid", "feral"),
                                      ("shaman", "enhancement"), ("hunter", "survival")}

    @property
    def mana_support(self):
        return (self.klass, self.spec) in {("shaman", "restoration"),
                                          ("priest", "shadow"), ("shaman", "enhancement")}

    @property
    def tag(self):
        return {"tank": "T", "healer": "H"}.get(self.role, "M" if self.melee else "R")


def select_team(entries, team):
    if team not in TEAM_LIMITS:
        raise ValueError("Choose a specific raid team.")
    split = any("hyjal 🔸" in row[2].lower() or "hyjal 🔹" in row[2].lower() for row in entries)
    if team == "Hyjal" and split:
        raise ValueError("Hyjal is split. Choose Orange or Blue.")
    result, seen, ids = [], set(), set()
    for discord_id, name, assignment, klass, role, spec in entries:
        tokens = {s.strip().lower() for s in assignment.split(",")}
        target = team.lower()
        match = target in tokens or (team == "Hyjal 🔸" and split and "hyjal" in tokens)
        if not match:
            continue
        if team == "Hyjal 🔸" and not split:
            raise ValueError("This is a single Hyjal team. Choose Hyjal.")
        # Names are inert fields and later passed to the game's invite API.
        # Allow Unicode letters/numbers, spaces, apostrophes and hyphens only.
        if not (2 <= len(name.encode("utf-8")) <= 80 and name == name.strip()
                and any(c.isalpha() for c in name)
                and all(c.isalnum() or c in " '-" for c in name)):
            raise ValueError(f"Invalid character name: {name!r}")
        normalized = key(name)
        if normalized in seen or (discord_id and discord_id in ids):
            raise ValueError(f"Duplicate selected character/member: {name}")
        seen.add(normalized)
        if discord_id:
            ids.add(discord_id)
        klass, role, spec = klass.lower().strip(), role.lower().strip(), spec.lower().strip()
        role = {"heal": "healer", "offtank": "tank", "off-tank": "tank",
                "melee": "dps", "ranged": "dps"}.get(role, role)
        if klass not in CLASSES or role not in {"tank", "healer", "dps"}:
            raise ValueError(f"Missing class or role for {name}; correct the roster.")
        result.append(Raider(name, klass, role, spec))
    if not result:
        raise ValueError(f"No selected raiders for {team}. Check the published roster and team.")
    if len(result) > TEAM_LIMITS[team]:
        raise ValueError(f"{team} exceeds {TEAM_LIMITS[team]} raiders; fix the selection.")
    return result


def optimise(raiders, limit):
    """Conservative Hyped-style layout, not a claim about exact talent/buff coverage.

    Tanks with physical support, healer/mana clusters, then hunters/melee/casters.
    All selections kept; no invented characters; stable ordering independent of Sheet order.
    """
    pool = sorted(raiders, key=lambda r: (key(r.name) != "big snore", key(r.name)))
    parties = [[] for _ in range(limit // 5)]

    def take(group, predicate, count=5):
        for r in list(pool):
            if len(group) >= 5 or count <= 0:
                break
            if predicate(r):
                group.append(r)
                pool.remove(r)
                count -= 1

    tanks = sum(r.role == "tank" for r in pool)
    healers = sum(r.role == "healer" for r in pool)
    # Reserve room for a healer group rather than filling all groups with physical DPS.
    tank_groups = min((tanks + 2) // 3, len(parties)) if tanks else 0
    for i in range(tank_groups):
        take(parties[i], lambda r: r.role == "tank", 3)
    # Any additional tanks can occupy unfilled slots; never drop a tank.
    for g in parties:
        take(g, lambda r: r.role == "tank")

    healer_groups = min((healers + 3) // 4, len(parties) - tank_groups) if healers else 0
    # In 40-player raids preserve physical group numbering before healers when possible.
    healer_start = tank_groups if limit < 40 else max(tank_groups, min(4, len(parties)-healer_groups))
    if limit == 20 and tank_groups < 2 and healer_groups and len(parties) > healer_groups + tank_groups:
        healer_start = 2
    healer_start = min(healer_start, len(parties) - healer_groups)
    healing = parties[healer_start:healer_start+healer_groups]
    # Allocate healer slots in round robin; prefer restoration shamans as anchors.
    for g in healing:
        take(g, lambda r: r.role == "healer" and r.klass == "shaman", 1)
    while any(r.role == "healer" for r in pool) and any(len(g) < 4 for g in healing):
        for g in healing:
            if len(g) < 4:
                take(g, lambda r: r.role == "healer", 1)
    for g in healing:
        take(g, lambda r: r.role == "dps" and r.mana_support, 1)
        take(g, lambda r: r.role == "healer")
        take(g, lambda r: r.role == "dps" and not r.melee and r.klass != "hunter")
    for g in parties[:tank_groups]:
        take(g, lambda r: r.role == "dps" and r.klass == "shaman" and r.melee, 1)
        take(g, lambda r: r.role == "dps" and r.melee)
    for i, g in enumerate(parties):
        if healer_start <= i < healer_start + healer_groups or len(g) == 5:
            continue
        take(g, lambda r: r.role == "healer")
        if sum(r.klass == "hunter" for r in pool) >= 2 and (not g or all(r.klass == "hunter" for r in g)):
            take(g, lambda r: r.role == "dps" and r.klass == "hunter")
        take(g, lambda r: r.role == "dps" and r.melee)
    for g in parties:
        take(g, lambda r: r.role == "healer")
        take(g, lambda r: True)
    assert not pool
    return parties


def explicit_plan(raiders, text, limit):
    """Optional complete override: G1: name, name; G2: name, name."""
    by_name = {key(r.name): r for r in raiders}
    parties = [[] for _ in range(limit // 5)]
    seen, groups_seen = set(), set()
    for line in re.split(r"[;\n]+", text.strip()):
        m = re.fullmatch(r"\s*[Gg]([1-8])\s*:\s*(.+?)\s*", line)
        if not m:
            raise ValueError("Use G1: Name, Name; G2: Name, Name.")
        group = int(m[1])
        if group > len(parties) or group in groups_seen:
            raise ValueError(f"Invalid or repeated group G{group}.")
        groups_seen.add(group)
        for name in m[2].split(","):
            normalized = key(name)
            if normalized not in by_name or normalized in seen:
                raise ValueError(f"Unknown or duplicate character in party plan: {name.strip()}")
            seen.add(normalized)
            parties[group-1].append(by_name[normalized])
        if len(parties[group-1]) > 5:
            raise ValueError(f"G{group} exceeds five players.")
    missing = sorted(r.name for k, r in by_name.items() if k not in seen)
    if missing:
        raise ValueError("Missing selected characters: " + ", ".join(missing))
    return parties


def build_export(raid_id, team, entries, override=None, now=None, *, include_specs=False):
    raiders = select_team(entries, team)
    limit = TEAM_LIMITS[team]
    parties = explicit_plan(raiders, override, limit) if override else optimise(raiders, limit)
    lines = [f"HGT|1|RAID|Hyped|{raid_id}|{TEAM_SLUGS[team]}|{int(time.time() if now is None else now)}|{limit}"]
    preview = []
    for number, members in enumerate(parties, 1):
        if not members:
            continue
        preview.append(f"**G{number}** " + ", ".join(f"{r.name} ({r.tag})" for r in members))
        for r in members:
            spec = re.sub(r"[^a-z0-9 -]", "", r.spec)[:30] or "unknown"
            lines.append(f"CHAR|{number}|{r.name}|{r.klass.upper()}|{r.tag}" +
                         (f"|{spec}" if include_specs else ""))
    return "\n".join(lines + ["END"]) + "\n", "\n".join(preview), len(raiders)


def build_bundle(raid_id, entries, now=None):
    """One copy/paste for all selected instance/split plans; never mix teams."""
    stamp = int(time.time() if now is None else now)
    tokens = {token.strip().lower() for row in entries
              for token in row[2].split(",")}
    split = bool(tokens & {"hyjal 🔸", "hyjal 🔹"})
    teams = []
    for team in TEAM_LIMITS:
        if team == "Hyjal" and split:
            continue
        if team == "Hyjal 🔸" and split and "hyjal" in tokens:
            teams.append(team)
        elif team.lower() in tokens:
            teams.append(team)
    if not teams:
        raise ValueError("No assigned raid teams. Check the selected Sheet rows.")
    data, summary = [], []
    for team in teams:
        plan, _, count = build_export(raid_id, team, entries, now=stamp, include_specs=True)
        data.append(plan)
        summary.append(f"{team}: {count}")
    combined = "".join(data)
    if len(combined.encode("utf-8")) > 32768:
        raise ValueError("All-team export is too large; export individual teams.")
    return combined, " · ".join(summary)


def bundle_attachment(raid_id, entries):
    """Discord adapter; roster publication has already been committed."""
    from io import BytesIO
    import discord
    data, summary = build_bundle(raid_id, entries)
    return (f"**Raid addon export** — {summary}\nOpen the attachment, copy all, /hyped import, then paste.",
            discord.File(BytesIO(data.encode("utf-8")), filename=f"hyped-raid-{raid_id}-all.txt"))
