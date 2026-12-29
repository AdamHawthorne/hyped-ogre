"""Read-only Gear Sim release check. Return status only, never message content."""
import json
import os
from pathlib import Path
import time
import sqlite3
import urllib.request


def check_live_panel(guild, headers):
    from cogs.private_sims import LIVE_CHANNEL, SUMMARY, RUN_ID, TANK_ID, BEST_ID, ART

    def read(path):
        url = "https://discord.com/api/v10/" + path
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=2) as response:
            return json.load(response)

    if read(f"channels/{LIVE_CHANNEL}").get("guild_id") != str(guild):
        return "wrong-guild"
    with sqlite3.connect("file:/data/patchwerk.db?mode=ro", uri=True, timeout=1) as db:
        row = db.execute("SELECT message FROM panels WHERE channel=?", (LIVE_CHANNEL,)).fetchone()
    if not row:
        return "missing"
    message = read(f"channels/{LIVE_CHANNEL}/messages/{int(row[0])}")
    if message["author"]["id"] != read("users/@me")["id"]:
        return "wrong-author"
    card, actions = message["components"]
    intro = card["components"][0]
    buttons = actions["components"]
    if card["type"] != 17 or actions["type"] != 1:
        return "unexpected-layout"
    if (intro["components"][0]["content"] != SUMMARY
            or intro["accessory"]["media"]["url"] != ART
            or len(buttons) != 3 or buttons[2].get("custom_id") != BEST_ID
            or buttons[2].get("disabled") or buttons[2].get("label") != "Umbrinoth · Best Gear"
            or buttons[2].get("style") != 1 or buttons[1].get("custom_id") != TANK_ID
            or buttons[1].get("disabled") or buttons[0].get("custom_id") != RUN_ID
            or buttons[0].get("style") != 3 or buttons[0].get("label") != "Sim"
            or buttons[0].get("disabled")):
        return "unexpected-layout"
    if any(not line.startswith(("-# • ", "### ")) for part in card["components"][1:]
           for line in part.get("content", "").splitlines() if line):
        return "unexpected-layout"
    return "verified"


def cpu_ticks():
    # Linux aggregate guest CPU time, excluding idle, iowait and stolen time from busy.
    values = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(values[:3]) + sum(values[5:7]), sum(values)


def seed_progress():
    from cogs.private_sims import LIVE_CHANNEL
    from cogs import sim_board, sim_local
    with sqlite3.connect("file:/data/patchwerk.db?mode=ro", uri=True, timeout=1) as db:
        row = db.execute("SELECT state FROM raider_seed WHERE channel=?", (LIVE_CHANNEL,)).fetchone()
        panel = db.execute("SELECT message FROM panels WHERE channel=?", (LIVE_CHANNEL,)).fetchone()
        previous = db.execute("SELECT COUNT(*) FROM scores WHERE channel=? AND rules=?",
                              (LIVE_CHANNEL, "Patchwerk · v1.0.161 · 3")).fetchone()[0]
    if row:
        state = json.loads(row[0])
        if state.get("rules") != sim_local.RULES:
            return
        print("complete" if state["complete"] else "pending", state["total"], state["missing"],
              state["skipped"], state["scored"], state["failed"])
        count, quick, top = sim_board.usage(LIVE_CHANNEL)
        busy, total = cpu_ticks()
        time.sleep(1)
        end_busy, end_total = cpu_ticks()
        # Independently count bullet rows in the live first card after refresh.
        bullets = 0
        if state["complete"] and panel:
            try:
                req = urllib.request.Request(
                    f"https://discord.com/api/v10/channels/{LIVE_CHANNEL}/messages/{int(panel[0])}",
                    headers={"Authorization":"Bot " + os.environ["DISCORD_TOKEN"],
                             "User-Agent":"DiscordBot (https://github.com/AdamHawthorne/hyped-ogre, 1.0)"})
                with urllib.request.urlopen(req, timeout=2) as response:
                    parts = json.load(response)["components"][0]["components"]
                bullets = sum(line.startswith("-# • ") for part in parts
                              for line in part.get("content","").splitlines())
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                pass
        print("usage", previous, count, quick, top, state.get("roster_healers",0),
              state.get("healing_specs",0), state.get("peak",0), state.get("available",0),
              state.get("ms",0), sim_local.memory(), round(os.getloadavg()[0]*100),
              round(100*(end_busy-busy)/max(1,end_total-total)), bullets)
