"""Read-only Gear Sim release check. Return status only, never message content."""
import json
import sqlite3
import urllib.request


def check_live_panel(guild, headers):
    from cogs.private_sims import LIVE_CHANNEL, SUMMARY, RUN_ID, ART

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
    parts = message["components"][0]["components"]
    intro = parts[0]
    buttons = parts[-1]["components"]
    if (intro["components"][0]["content"] != SUMMARY
            or intro["accessory"]["media"]["url"] != ART
            or len(buttons) != 1 or buttons[0].get("custom_id") != RUN_ID
            or buttons[0].get("style") != 3 or buttons[0].get("label") != "Sim"
            or buttons[0].get("disabled")):
        return "unexpected-layout"
    return "verified"
