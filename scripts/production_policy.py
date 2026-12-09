"""Fail-closed release policy. No Fly or Discord operations."""
import os
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo

def raid_window(now):
    local = now.astimezone(ZoneInfo("Europe/London"))
    day, clock = local.weekday(), local.time()
    return ((day in (2, 6) and clock >= time(18)) or
            (day in (0, 3) and clock < time(3)))

def check(env, now):
    if env.get("HYPED_PRODUCTION_ENABLED") != "true":
        raise ValueError("Production release gate is closed; an owner must enable it.")
    sha = env.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or env.get("CONFIRM_SHA") != sha:
        raise ValueError("Exact selected main SHA must be confirmed.")
    if env.get("GITHUB_REF") != "refs/heads/main" or env.get("GITHUB_RUN_ATTEMPT") != "1":
        raise ValueError("Only fresh main release requests may mutate production.")
    if raid_window(now):
        raise ValueError("Raid protection window: no routine production deployment.")

if __name__ == "__main__":
    check(os.environ, datetime.now(ZoneInfo("UTC")))
