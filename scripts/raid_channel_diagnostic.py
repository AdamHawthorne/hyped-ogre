"""Read-only diagnosis of active dedicated raid channels.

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
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        events = [dict(row) for row in db.execute(
            "SELECT raid_id,raid_at,instance_1,instance_2,instance_3,dedicated_channel_id "
            "FROM raids WHERE archived_at IS NULL AND dedicated_channel_id IS NOT NULL"
        )]
    channels = get("/guilds/" + guild + "/channels")
    category = next((c for c in channels if c["id"] == "1582473842612379778"), None)
    dedicated = {int(c["id"]): c for c in channels
                 if c.get("parent_id") == "1582473842612379778" and c["type"] in (0, 5)}
    # Check the UK date independently even when the runtime module is unavailable.
    import sys
    sys.path.insert(0, "/app")
    try:
        from hyped_ogre.features.raids.channels import channel_name
    except Exception as exc:
        print("Raid migration diagnostic formatter", type(exc).__name__)
        channel_name = None
    owned = dated = matched = 0
    for event in events:
        channel = dedicated.get(event["dedicated_channel_id"])
        if not channel or channel.get("topic") != f"Hyped Ogre dedicated raid #{event['raid_id']}":
            continue
        owned += 1
        start = datetime.fromisoformat(event["raid_at"]).astimezone(ZoneInfo("Europe/London"))
        dated += channel["name"].endswith(f"-{start:%A}-{start.day}-{start:%b}".lower())
        if channel_name:
            matched += channel["name"] == channel_name(event)
    print(json.dumps({"active":len(events), "owned":owned, "correct_uk_weekday_date":dated,
                      "exact_channel_names":matched if channel_name else None}))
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
