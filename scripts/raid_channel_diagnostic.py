"""Read-only diagnosis for the two explicitly selected raid dates.

Uses the production bot's existing credentials in the guest. No tokens,
member names, signup details, or raw response bodies are logged.
"""
import json
import os
import subprocess
import re
from fly_production_once import api, APP

GUEST = r'''
import json, os, sqlite3, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

def get(path):
    req = urllib.request.Request("https://discord.com/api/v10" + path,
        headers={"Authorization":"Bot " + os.environ["DISCORD_TOKEN"],
                 "User-Agent":"DiscordBot (https://github.com/AdamHawthorne/hyped-ogre, 1.0)"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)

def report():
    guild = str(int(os.environ["HYPED_GUILD_ID"]))
    path = Path(os.environ["RAID_DB_PATH"])
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3) as db:
        db.row_factory = sqlite3.Row
        for r in db.execute("SELECT * FROM raids"):
            try:
                start = datetime.fromisoformat(r["raid_at"]).astimezone(ZoneInfo("Europe/London"))
            except (TypeError, ValueError):
                continue
            if start.date().isoformat() not in {"2026-12-16","2026-12-20"}:
                continue
            d = dict(r)
            print(json.dumps({"raid":d["raid_id"], "date":start.isoformat(),
                "primary":str(d.get("instance_1") or "")[:80],
                "secondary":str(d.get("instance_2") or "")[:80],
                "signup_open":bool(d.get("signup_open")), "published":bool(d.get("roster_published")),
                "archived":bool(d.get("archived_at")), "old_panel":bool(d.get("panel_message_id")),
                "dedicated_id":d.get("dedicated_channel_id"), "migrated":bool(d.get("dedicated_migrated"))}))
    channels = get("/guilds/" + guild + "/channels")
    print(json.dumps({"channel_types":sorted({c["type"] for c in channels})}))
    category = next((c for c in channels if c["id"] == "1582473842612379778"), None)
    print(json.dumps({"category_found":bool(category), "type":category.get("type") if category else None,
                     "dedicated_channels":[c["name"] for c in channels if c.get("parent_id")=="1582473842612379778"
                                           and c.get("name","").startswith("hyjal-")]}))
    if not category:
        return
    bot = get("/users/@me")
    member = get("/guilds/" + guild + "/members/" + bot["id"])
    roles = get("/guilds/" + guild + "/roles")
    role_ids = set(member["roles"]) | {guild}
    perms = 0
    for role in roles:
        if role["id"] in role_ids:
            perms |= int(role["permissions"])
    if perms & 8:
        perms = (1 << 64) - 1
    else:
        ow = category.get("permission_overwrites") or []
        for x in ow:
            if x["id"] == guild and x["type"] == 0:
                perms = (perms & ~int(x["deny"])) | int(x["allow"])
        deny = allow = 0
        for x in ow:
            if x["type"] == 0 and x["id"] in role_ids and x["id"] != guild:
                deny |= int(x["deny"])
                allow |= int(x["allow"])
        perms = (perms & ~deny) | allow
        for x in ow:
            if x["type"] == 1 and x["id"] == bot["id"]:
                perms = (perms & ~int(x["deny"])) | int(x["allow"])
    print(json.dumps({"manage_channels":bool(perms & 16), "view_channel":bool(perms & 1024),
        "send_messages":bool(perms & 2048), "read_history":bool(perms & 65536)}))
try:
    report()
except urllib.error.HTTPError as exc:
    print("Raid migration diagnostic Discord HTTP", exc.code)
except Exception as exc:
    print("Raid migration diagnostic error", type(exc).__name__)
'''

if __name__ == "__main__":
    token = os.environ["FLY_API_TOKEN"]
    machines = api("GET", f"/v1/apps/{APP}/machines", token)
    active = [m for m in machines if m.get("state") == "started"]
    if len(active) != 1:
        raise SystemExit("Read-only raid diagnosis requires one started machine.")
    machine = active[0]
    result = api("POST", f"/v1/apps/{APP}/machines/{machine['id']}/exec", token,
                 body={"command":["python","-c",GUEST],"timeout":30},timeout=40)
    # Guest emits only bounded operational metadata; never print stderr.
    for line in result.get("stdout","").splitlines()[:25]:
        if line.startswith("{") or line.startswith("Raid migration diagnostic"):
            print(line[:1000])

    # Capture only narrowly scoped raid channel errors from Fly's recent logs.
    # No raw stdout, player content, environment or credentials are emitted.
    try:
        out = subprocess.run(["flyctl", "logs", "-a", APP, "--no-tail"],
                             capture_output=True, text=True, timeout=20)
        for line in out.stdout.splitlines()[-400:]:
            if any(x in line for x in ("Dedicated raid channel", "dedicated channel resolved",
                    "creating dedicated channel", "migration delayed", "posting dedicated signup",
                    "features/raids/channels.py", "signup_extension_source.py")):
                if "File " in line:
                    match = re.search(r'File "([^"]*(?:channels.py|signup_extension_source.py))", line (\d+), in (\w+)', line)
                    if match:
                        print("Raid trace:", *match.groups())
                elif not any(x in line.lower() for x in ("token", "secret", "authorization", "password")):
                    print("Raid channel trace:", line[-350:])
            elif re.search(r"(AttributeError|TypeError|ValueError|Forbidden|HTTPException|InvalidData):", line):
                if any(x in line for x in ("category", "channel", "guild", "position", "permission", "NoneType", "await", "unexpected keyword", "Unknown channel type")):
                    print("Raid exception type:", re.search(r"(AttributeError|TypeError|ValueError|Forbidden|HTTPException|InvalidData):", line).group(1))
    except (OSError, subprocess.TimeoutExpired):
        print("Recent Fly log diagnostic unavailable")
