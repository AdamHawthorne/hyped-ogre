"""Read-only Gear Sim release check. Return status only, never message content."""
import json
import os
from pathlib import Path
import time
import sqlite3
import urllib.request


def check_live_panel(guild, headers):
    from cogs.private_sims import LIVE_CHANNEL, SUMMARY, RUN_ID, UMBRINOTH_ID, REMOVE_ID, ART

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
            or [(b.get("custom_id"), b.get("label"), b.get("style")) for b in buttons] != [
                (RUN_ID, "Sim", 2), (UMBRINOTH_ID, "Umbrinoth Sim", 2), (REMOVE_ID, "Remove Sim", 4)]
            or any(b.get("disabled") for b in buttons)):
        return "unexpected-layout"
    if any(not line.startswith(("-# • ", "### ")) for part in card["components"][1:]
           for line in part.get("content", "").splitlines() if line):
        return "unexpected-layout"
    return "verified"


def cpu_ticks():
    # Linux aggregate guest CPU time, excluding idle, iowait and stolen time from busy.
    values = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(values[:3]) + sum(values[5:7]), sum(values)


def board_usage():
    from cogs.private_sims import LIVE_CHANNEL
    from cogs import sim_board, sim_local
    with sqlite3.connect("file:/data/patchwerk.db?mode=ro", uri=True, timeout=1) as db:
        panel = db.execute("SELECT message FROM panels WHERE channel=?", (LIVE_CHANNEL,)).fetchone()
        previous = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scores'").fetchone():
            previous = db.execute("SELECT COUNT(*) FROM scores WHERE channel=? AND rules=?",
                                  (LIVE_CHANNEL, sim_local.RULES)).fetchone()[0]
    count, quick, top = sim_board.usage(LIVE_CHANNEL)
    busy, total = cpu_ticks()
    time.sleep(1)
    end_busy, end_total = cpu_ticks()
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{LIVE_CHANNEL}/messages/{int(panel[0])}",
        headers={"Authorization":"Bot " + os.environ["DISCORD_TOKEN"],
                 "User-Agent":"DiscordBot (https://github.com/AdamHawthorne/hyped-ogre, 1.0)"})
    with urllib.request.urlopen(req, timeout=2) as response:
        parts = json.load(response)["components"][0]["components"]
    bullets = sum(line.startswith("-# • ") for part in parts[1:]
                  for line in part.get("content","").splitlines())
    print("usage", previous, count, quick, top, sim_local.memory(), round(os.getloadavg()[0]*100),
          round(100*(end_busy-busy)/max(1,end_total-total)), bullets)
