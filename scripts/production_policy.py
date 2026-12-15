"""Fail-closed release policy. No Fly or Discord operations."""
import os
import re
import json
import subprocess
import sys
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
    if env.get("GITHUB_EVENT_NAME") in {"schedule", "push"}:
        if env.get("HYPED_AUTO_DEPLOY_ENABLED") != "true":
            raise ValueError("Automatic releases are disabled.")
        confirmed = sha
    else:
        confirmed = env.get("CONFIRM_SHA") or sha
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or confirmed != sha:
        raise ValueError("Selected main SHA is invalid or does not match the optional pinned SHA.")
    if env.get("GITHUB_REF") != "refs/heads/main" or env.get("GITHUB_RUN_ATTEMPT") != "1":
        raise ValueError("Only fresh main release requests may mutate production.")
    if raid_window(now):
        raise ValueError("Raid protection window: no routine production deployment.")

LATCH_TITLE = "Hyped Ogre production release latch - do not close until verified"

def gh(*args):
    return subprocess.run(["gh", "api", *args], check=True, capture_output=True,
                          text=True, timeout=30).stdout

def open_latches(repo):
    pages = json.loads(gh("--paginate", "--slurp",
                          f"repos/{repo}/issues?state=open&per_page=100"))
    return [row["number"] for page in pages for row in page
            if row.get("title") == LATCH_TITLE and "pull_request" not in row]

def check_live_policy(env, now):
    check(env, now)
    repo = env["GITHUB_REPOSITORY"]
    sha = env["GITHUB_SHA"]
    actual = json.loads(gh(f"repos/{repo}/git/ref/heads/main"))["object"]["sha"]
    if actual != sha:
        raise ValueError("Main changed; next batch will consider the newer commit.")
    if open_latches(repo):
        raise ValueError("Production release latch is open; investigate incident first.")

def output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(f"{name}={value}\n")

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    env = os.environ
    repo = env["GITHUB_REPOSITORY"]
    if mode == "close":
        issue = int(env["LATCH_ISSUE"])
        row = json.loads(gh(f"repos/{repo}/issues/{issue}"))
        if row.get("title") != LATCH_TITLE or row.get("state") != "open":
            raise ValueError("Unexpected release latch; refuse to close.")
        gh("-X", "PATCH", f"repos/{repo}/issues/{issue}", "-f", "state=closed")
        return
    try:
        check_live_policy(env, datetime.now(ZoneInfo("UTC")))
    except ValueError as exc:
        if mode != "plan":
            raise
        print(f"Release deferred: {exc}")
        output("allowed", "false")
        return
    if mode == "plan":
        output("allowed", "true")
    elif mode == "open":
        row = json.loads(gh("-X", "POST", f"repos/{repo}/issues",
                            "-f", f"title={LATCH_TITLE}",
                            "-f", f"body=Release {env['GITHUB_SHA']} in Actions run {env['GITHUB_RUN_ID']}. "
                            "If open after the run, do not retry. Inspect Fly and Discord; close only after verified recovery."))
        output("issue", int(row["number"]))
    elif mode != "check":
        raise ValueError("Unknown release policy mode.")

if __name__ == "__main__":
    main()
