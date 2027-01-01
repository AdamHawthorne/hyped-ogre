"""Read-only guest and Discord REST checks, no bot messages or database writes."""
import json
import os
import re
import subprocess
import time
import sys
from pathlib import Path

from fly_production_once import APP, api, ReleaseUncertain

# No live identifiers, token values, SQL records or response bodies are printed.
# Only emit predefined statistic names. Never return player data or API labels.
WRAPPED_LABELS = (
    "Auction purchases", "Auctions posted", "Average gold earned per day",
    "Gold earned from auctions", "Gold from quest rewards", "Gold from vendors",
    "Gold looted", "Gold spent at barber shops", "Gold spent on postage",
    "Gold spent on talent tree respecs", "Gold spent on travel",
    "Most expensive auction sold", "Most expensive bid on auction",
    "Most gold ever owned", "Total gold acquired", "Gold spent on repairs",
    "Largest heal cast", "Largest hit dealt", "Total damage done", "Total healing done",
    "Mana potions consumed", "Health potions consumed", "Flasks consumed",
    "Elixirs consumed", "Need rolls made on loot", "Greed rolls made on loot",
    "Talent tree respecs", "Food eaten", "Bandages used", "Total deaths",
    "Emperor Dagran Thaurissan kills (Blackrock Depths)", "King Gordok kills (Dire Maul)",
    "Overlord Wyrmthalak kills (Lower Blackrock Spire)", "General Drakkisath kills (Blackrock Spire)",
    "Darkmaster Gandling kills (Scholomance)", "Baron Rivendare kills (Stratholme)",
    "Nanaya kills (Shaper's Terrace)", "Varrox Bleakhoof kills (Blackmaw Hold)",
    "Alzzin the Wildshaper kills (Dire Maul)", "Prince Tortheldrin kills (Dire Maul)",
    "Balnazzar kills (Stratholme)",
)

GUEST = r'''
import os, pathlib, sqlite3, urllib.request
def check():
    if os.environ.get("FLY_APP_NAME") != "hyped-diceman":
        raise ValueError("wrong app")
    if not any(len(p) > 4 and p[4] == "/data" for p in
               (l.split() for l in pathlib.Path("/proc/self/mountinfo").read_text().splitlines())):
        raise ValueError("missing mount")
    for key, name, tables in (
        ("DB_PATH", "bot.db", ("roll_coin_awards",)),
        ("RAID_DB_PATH", "raid_signup.db", ("characters", "signups", "raids")),
    ):
        path = pathlib.Path("/data") / name
        if os.environ.get(key) != str(path) or not path.is_file() or path.is_symlink():
            raise ValueError("missing database")
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3) as con:
            con.execute("PRAGMA query_only=ON")
            if con.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
                raise ValueError("database integrity")
            for table in tables:
                if con.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone() is None:
                    raise ValueError("missing guild records")
    # A living bot process, plus its valid token and guild REST access. No post.
    running = False
    for p in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = p.read_bytes().split(b"\0")
        except OSError:
            continue
        if any(x.rsplit(b"/", 1)[-1] == b"rollogre.py" for x in args):
            running = True
            break
    if not running:
        raise ValueError("bot process not found")
    token = os.environ["DISCORD_TOKEN"]
    guild = str(int(os.environ["HYPED_GUILD_ID"]))
    request = urllib.request.Request("https://discord.com/api/v10/guilds/" + guild,
        headers={"Authorization": "Bot " + token, "User-Agent": "DiscordBot (https://github.com/AdamHawthorne/hyped-ogre, 1.0)"})
    with urllib.request.urlopen(request, timeout=6) as response:
        if response.status != 200:
            raise ValueError("Discord REST unavailable")
    return guild, request.headers


def coin_status(guild, headers):
    # Report only the state of this request. No identifiers or message content.
    path = pathlib.Path("/data/bot.db")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as con:
        con.execute("PRAGMA query_only=ON")
        row = con.execute("""
            SELECT r.user_id IS NOT NULL, r.message_id, d.claimed_by IS NOT NULL
            FROM roll_coin_returns r LEFT JOIN roll_coin_drops d
            ON r.message_id=d.message_id AND r.guild_id=d.guild_id WHERE r.guild_id=?
        """, (int(guild),)).fetchone()
    if not row:
        return "pending"
    if not row[0]:
        return "no-unique-holder"
    if row[2]:
        return "claimed"
    if not row[1]:
        return "pending"
    import json
    channel = int(os.environ["ROLL_CHANNEL_ID"])
    url = f"https://discord.com/api/v10/channels/{channel}/messages/{int(row[1])}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=3) as response:
        reactions = json.load(response).get("reactions", [])
    if any(r.get("me") and r["emoji"]["name"] == "ogrecoin" for r in reactions):
        return "reaction-ready"
    return "pending"


def raid_names(guild, headers):
    """Compare the active, dedicated raid channels without exposing names or IDs."""
    import json
    # Machine exec does not always inherit Docker's working directory.
    import sys
    sys.path.insert(0, "/app")
    from hyped_ogre.features.raids.channels import CATEGORY_ID, channel_name, marker
    import time
    from hyped_ogre.features.raids.schedule import raid_display_title
    path = pathlib.Path("/data/raid_signup.db")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as con:
        con.row_factory = sqlite3.Row
        events = [dict(row) for row in con.execute(
            "SELECT raid_id,raid_at,instance_1,instance_2,instance_3,dedicated_channel_id,"
            "custom_title,panel_channel_id,panel_message_id "
            "FROM raids WHERE archived_at IS NULL AND dedicated_channel_id IS NOT NULL"
        )]
    url = f"https://discord.com/api/v10/guilds/{guild}/channels"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=3) as response:
        channels = {int(c["id"]): c for c in json.load(response)
                    if c.get("parent_id") == str(CATEGORY_ID) and c["type"] in (0, 5)}
    matched = posters = 0
    deadline = time.monotonic() + 4
    for event in events:
        channel = channels.get(event["dedicated_channel_id"])
        if (channel and channel.get("topic") == marker(event["raid_id"])
                and channel["name"] == channel_name(event)):
            matched += 1
            # Read only the tracked panel in its owned channel. Keep all
            # message data in the guest and share only the exact match count.
            if (event["panel_channel_id"] != event["dedicated_channel_id"]
                    or not event["panel_message_id"] or time.monotonic() >= deadline):
                continue
            url = (f"https://discord.com/api/v10/channels/{int(event['panel_channel_id'])}"
                   f"/messages/{int(event['panel_message_id'])}")
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=1) as response:
                    card = json.load(response)["components"][0]
                intro = card["components"][0]["components"][0]["content"]
                posters += intro.splitlines()[0] == "## " + raid_display_title(event)
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                continue
    return f"{matched}/{len(events)}", f"{posters}/{len(events)}"


def character_board(guild, headers):
    """Read only the tracked public card. Return aggregate counts, never names."""
    import json
    path = pathlib.Path("/data/raid_signup.db")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as con:
        channel, message = con.execute(
            "SELECT channel_id,message_id FROM character_panels WHERE guild_id=? "
            "ORDER BY message_id DESC LIMIT 1", (int(guild),)
        ).fetchone()
        parts = con.execute(
            "SELECT COUNT(*) FROM character_panel_parts WHERE channel_id=?", (channel,)
        ).fetchone()[0]
    url = f"https://discord.com/api/v10/channels/{int(channel)}/messages/{int(message)}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=2) as response:
        card, controls = json.load(response)["components"]
    if not any(b.get("custom_id") == "hyped_characters:armory:v1" for b in controls["components"]):
        return "unavailable"
    lines = [line for item in card["components"] for line in item["content"].splitlines()
             if line.startswith("-# ")]
    return f"{1 + parts}/{len(lines)}/{sum(line.endswith(' (Raider)') for line in lines)}"


try:
    guild, headers = check()
except Exception:
    print("READ_ONLY_PROBE_FAILED")
    raise SystemExit(1)
try:
    status = coin_status(guild, headers)
except Exception:
    status = "unavailable"
try:
    names, posters = raid_names(guild, headers)
except Exception:
    names = posters = "unavailable"
try:
    board = character_board(guild, headers)
except Exception:
    board = "unavailable"
try:
    import sys
    sys.path.insert(0, "/app")
    from cogs.sim_probe import check_live_panel
    live_panel = check_live_panel(guild, headers)
except Exception:
    live_panel = "unavailable"
def wrapped_coverage():
    import json
    path = pathlib.Path("/data/wrapped.db")
    if not path.is_file() or path.is_symlink():
        return "unavailable"
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as con:
        row = con.execute("SELECT payload FROM snapshots WHERE daily=1 "
                          "ORDER BY stamp DESC LIMIT 1").fetchone()
    if not row:
        return "unavailable"
    labels = {key.split(" [", 1)[0].casefold() for stats in
              json.loads(row[0])["rows"].values() for key in stats}
    return "".join("1" if label.casefold() in labels else "0" for label in __LABELS__)

try:
    coverage = wrapped_coverage()
except Exception:
    coverage = "unavailable"
print("READ_ONLY_PROBE_OK", status, names, posters, board, live_panel, "wrapped=" + coverage)
'''.replace('__LABELS__', repr(WRAPPED_LABELS))

def probe(machine_id, volume, tag, token):
    if not re.fullmatch(r"[a-zA-Z0-9]+", machine_id or "") or not re.fullmatch(r"vol_[a-zA-Z0-9]+", volume or ""):
        raise ValueError("Explicit machine and volume required")
    path = f"/v1/apps/{APP}/machines/{machine_id}"
    def state():
        m = api("GET", path, token)
        c = m.get("config") or {}
        image_tag = c.get("image", "").split("@")[0].rsplit(":", 1)[-1]
        if (m.get("id") != machine_id or m.get("state") != "started"
                or not m.get("instance_id")
                or not any(x.get("volume") == volume and x.get("path") == "/data" for x in c.get("mounts", []))
                or tag not in (image_tag, (m.get("image_ref") or {}).get("tag"))):
            raise ReleaseUncertain("Recovery probe: unexpected machine, volume, image or state")
        return m["instance_id"]
    version = state()
    result = api("POST", path + "/exec", token,
                 body={"command": ["python", "-c", GUEST], "timeout": 25}, timeout=35)
    verified = re.fullmatch(
        r"READ_ONLY_PROBE_OK(?: (claimed|reaction-ready|pending|no-unique-holder|unavailable))?"
        r"(?: ([0-9]{1,5}/[0-9]{1,5}|unavailable)(?: ([0-9]{1,5}/[0-9]{1,5}|unavailable))?)?"
        r"(?: ([0-9]{1,5}/[0-9]{1,5}/[0-9]{1,5}|unavailable))?"
        r"(?: (verified|missing|wrong-guild|wrong-author|unexpected-layout|unavailable))?"
        rf"(?: wrapped=([01]{{{len(WRAPPED_LABELS)}}}|unavailable))?",
        result.get("stdout", "").strip(),
    )
    if result.get("exit_code") != 0 or not verified:
        raise ReleaseUncertain("Read-only application probe did not pass; no guest output logged")
    if state() != version:
        raise ReleaseUncertain("Machine changed during read-only probe")
    if verified[1]:
        print("Returned coin status:", verified[1])
    if verified[2]:
        print("Active raid channel names verified:", verified[2])
    if verified[3]:
        print("Active raid poster headings verified:", verified[3])
    if verified[5]:
        print("Live Gear Sim panel:", verified[5])
    if verified[6] and verified[6] != "unavailable":
        for label, bit in zip(WRAPPED_LABELS, verified[6]):
            if bit == "1":
                print("Wrapped counter present:", label)
    if verified[4]:
        print("Public character board (messages/first card mains/Raiders):", verified[4])
    print("Read-only application verification passed: existing mount, SQLite integrity and nonempty guild tables, bot process, Discord guild REST.")

# Query Discord's own command registry. Only return fixed status labels, never
# response bodies, credentials, channel names, user data or message content.
SIM_REGISTRY = r'''
import json, os, urllib.request

def get(path):
    request = urllib.request.Request("https://discord.com/api/v10/" + path,
        headers={"Authorization": "Bot " + os.environ["DISCORD_TOKEN"],
                 "User-Agent": "DiscordBot (https://github.com/AdamHawthorne/hyped-ogre, 1.0)"})
    with urllib.request.urlopen(request, timeout=4) as response:
        return json.load(response)

def status():
    guild = int(os.environ["HYPED_GUILD_ID"])
    channel = int(os.environ["SIM_CHANNEL_ID"])
    if not int(os.getenv("OWNER_ID") or 0):
        return "owner-missing"
    if get(f"channels/{channel}").get("guild_id") != str(guild):
        return "wrong-guild"
    app = int(get("oauth2/applications/@me")["id"])
    commands = {c["name"]: c for c in get(f"applications/{app}/guilds/{guild}/commands")
                if c.get("type") == 1}
    if not {"sim", "simcheck"} <= commands.keys():
        return "missing"
    options = [(o["name"], o["type"], o.get("required", False))
               for o in commands["sim"].get("options", [])]
    if options != [("equipped", 11, True), ("bags", 11, False)]:
        return "wrong-options"
    import sqlite3
    with sqlite3.connect("file:/data/patchwerk.db?mode=ro", uri=True) as con:
        row = con.execute("SELECT message FROM panels WHERE channel=?", (channel,)).fetchone()
    if not row:
        return "panel-missing"
    message = get(f"channels/{channel}/messages/{int(row[0])}")
    def walk(nodes):
        for node in nodes:
            yield node
            yield from walk(node.get("components", []))
    nodes = list(walk(message.get("components", [])))
    controls = [(n.get("custom_id"), n.get("label"), n.get("style")) for n in nodes if n.get("custom_id")]
    if (message.get("author", {}).get("id") != str(app)
            or controls != [("hyped:patchwerk:run", "Sim", 2), ("hyped:umbrinoth:run", "Umbrinoth Sim", 2),
                            ("hyped:patchwerk:remove", "Remove Sim", 4)]
            or not any(n.get("content", "").startswith("## Gear Sim using WoWSims") for n in nodes)
            or not any(n.get("accessory", {}).get("media", {}).get("url") ==
                       "https://i.vgy.me/oZlERl.png" for n in nodes)):
        return "panel-missing"
    return "both-registered-panel-verified"

try:
    print(status())
except Exception:
    print("unavailable")
'''


# One read-only check on introduction of Swept Away. Release logs only contain
# numeric aggregate coverage, never report codes, player names or credentials.
SWEEP_CHECK = r"""
import asyncio, json, pathlib, re, sqlite3, sys
sys.path.insert(0, "/app")
from hyped_ogre.features.characters import wrapped_raids as raids

async def check():
    path = pathlib.Path("/data/wrapped.db")
    if path.is_symlink() or not path.is_file():
        return
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as con:
        row = con.execute("SELECT payload FROM snapshots WHERE daily=1 ORDER BY stamp DESC LIMIT 1").fetchone()
    if not row:
        return
    roster = list(json.loads(row[0])["rows"])
    rows, status = await raids.collect(roster, sweeps_only=True)
    match = re.fullmatch(r"Warcraft Logs: (\d+) public guild reports checked\.", status)
    if match and rows and all(raids.SWEEPS in v for v in rows.values()):
        counts = [v[raids.SWEEPS] for v in rows.values()]
        print("sweeps", match[1], sum(n > 0 for n in counts), sum(counts), max(counts))

asyncio.run(asyncio.wait_for(check(), timeout=40))
"""


def verify_sweeps(record, token):
    prev = subprocess.run(
        ["git", "show", "HEAD^:hyped_ogre/features/characters/wrapped_raids.py"],
        capture_output=True, timeout=3, text=True)
    if prev.returncode or "SWEEPS =" in prev.stdout:
        return
    result = api("POST", f"/v1/apps/{APP}/machines/{record['machine']}/exec", token,
                 body={"command": ["python", "-c", SWEEP_CHECK], "timeout": 48}, timeout=55)
    value = result.get("stdout", "").strip()
    if result.get("exit_code") == 0 and re.fullmatch(r"sweeps(?: [0-9]{1,7}){4}", value):
        print("Wrapped WCL (reports/players hit/total hits/highest):", value[7:])
    else:
        print("Wrapped WCL coverage unavailable")


# Read only the bot's fixed outcome label. No names, message contents or IDs.
FLOOR_STATUS = r"""
import os, pathlib, sqlite3
base = pathlib.Path(os.getenv("DB_PATH", "/data/bot.db"))
path = pathlib.Path(os.getenv("WRAPPED_DB_PATH", str(base.with_name("wrapped.db"))))
if path.is_file() and not path.is_symlink():
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wrapped_floor_review'").fetchone():
            row = db.execute("SELECT state FROM wrapped_floor_review LIMIT 1").fetchone()
            if row:
                print(row[0])
"""


def verify_floor_review(record, token):
    diff = subprocess.run(
        ["git", "diff", "--quiet", "HEAD^", "HEAD", "--",
         "hyped_ogre/features/characters/wrapped_repair.py"], timeout=5)
    if diff.returncode != 1:
        return
    path = f"/v1/apps/{APP}/machines/{record['machine']}/exec"
    deadline = time.monotonic() + 480
    for attempt in range(26):
        result = api("POST", path, token,
                     body={"command": ["python", "-c", FLOOR_STATUS], "timeout": 6}, timeout=12)
        status = result.get("stdout", "").strip()
        if result.get("exit_code") != 0 or status not in (
            "", "checking", "incomplete", "missing", "wrong-board", "no-snapshot",
            "pending-floor", "verified-floor", "pending-changed", "pending-same", "verified-changed", "verified-same",
            "failed", "coverage-mismatch", "forbidden", "not-found"
        ):
            print("Wrapped board review unavailable")
            return
        print("Wrapped board review:", status or "starting", flush=True)
        if status in ("verified-floor", "verified-changed", "verified-same", "wrong-board", "missing",
                      "no-snapshot", "coverage-mismatch", "forbidden", "not-found"):
            return
        if time.monotonic() >= deadline or (not status and attempt >= 3):
            return
        time.sleep(20)


def verify_sim_registry(record, token):
    path = f"/v1/apps/{APP}/machines/{record['machine']}"
    result = api("POST", path + "/exec", token,
                 body={"command": ["python", "-c", SIM_REGISTRY], "timeout": 16}, timeout=23)
    status = result.get("stdout", "").strip()
    if result.get("exit_code") != 0 or status not in (
        "owner-missing", "wrong-guild", "missing", "wrong-options", "panel-missing", "both-registered-panel-verified"
    ):
        status = "unavailable"
    print("Discord guild /simcheck and /sim registry:", status)


def verify_sim_usage(record, token):
    path = f"/v1/apps/{APP}/machines/{record['machine']}/exec"
    code = ("import sys;sys.path.insert(0,'/app');"
            "from cogs.sim_probe import board_usage;board_usage()")
    response = api("POST", path, token,
                   body={"command": ["python", "-c", code], "timeout": 8}, timeout=14)
    stats = response.get("stdout", "").strip()
    if response.get("exit_code") == 0 and re.fullmatch(r"usage(?: [0-9]{1,9}){8}", stats):
        print("Gear Sim usage (archived, member scores, quick, top, available MiB, "
              "load x100, CPU percent, visible scores):", *stats.split()[1:], flush=True)
    else:
        print("Gear Sim usage unavailable")


def benchmark_trial(record, token):
    # One read-only trial on the resized machine. Never retry failed runs.
    path = f"/v1/apps/{APP}/machines/{record['machine']}"
    machine = api("GET", path, token)
    config = machine.get("config", {})
    if (machine.get("state") != "started" or config.get("guest", {}).get("memory_mb") != 512
            or not any(m.get("volume") == record["volume"] and m.get("path") == "/data"
                       for m in config.get("mounts", []))):
        raise ReleaseUncertain("Trial machine changed")
    trial = api("POST", path + "/exec", token,
                body={"command": ["python", "/app/smoke.py", "--live"], "timeout": 95},
                timeout=105)
    rows = trial.get("stdout", "").strip().splitlines()
    if (trial.get("exit_code") == 0 and len(rows) == 2 and all(
            re.fullmatch(r"SIM_OK [0-9]{1,6}\.[0-9]{2} [0-9]{1,3}\.[0-9]{2}", row) for row in rows)):
        for label, row in zip(("Quick Sim", "Top Gear"), rows):
            _, score, seconds = row.split()
            print(f"Private trial {label} {score} DPS in {seconds}s")
    else:
        print("Private trial inconclusive. Check /simcheck before testing in Discord.")


def main():
    token = os.environ["FLY_API_TOKEN"]
    if sys.argv[1] == "incident":
        issue = json.loads(subprocess.run(["gh", "api", "repos/" + os.environ["GITHUB_REPOSITORY"] + "/issues/195"], check=True, capture_output=True, text=True, timeout=20).stdout)
        if issue.get("state") != "open" or issue.get("title") != "Hyped Ogre production release latch - do not close until verified":
            print("No active original incident to inspect.")
            return
        probe("874deea0e11368", "vol_v3go8m103yo68014",
              "git-c9d595bf4ab8ae23cb739805f86818b4436c889e-48304083137", token)
    elif sys.argv[1] == "release":
        record = json.loads(Path(sys.argv[2]).read_text())
        probe(record["machine"], record["volume"],
              "git-" + os.environ["GITHUB_SHA"] + "-" + os.environ["GITHUB_RUN_ID"], token)
        try:
            verify_sim_registry(record, token)
        except ReleaseUncertain:
            print("Discord simulation registry unavailable")
        try:
            verify_sim_usage(record, token)
        except ReleaseUncertain:
            print("Gear Sim usage unavailable")
        try:
            verify_sweeps(record, token)
        except (ReleaseUncertain, OSError, subprocess.SubprocessError, ValueError):
            print("Wrapped WCL coverage unavailable")
        try:
            verify_floor_review(record, token)
        except (ReleaseUncertain, OSError, subprocess.SubprocessError, ValueError):
            print("Wrapped board review unavailable")
        if record.get("private_sim_resize"):
            try:
                benchmark_trial(record, token)
            except ReleaseUncertain:
                print("Private benchmark unavailable. No automatic retry.")
    else:
        raise ValueError("Unknown probe mode")

if __name__ == "__main__":
    main()
