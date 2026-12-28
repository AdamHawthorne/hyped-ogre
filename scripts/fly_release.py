"""Release guard for the existing Hyped app. Never creates or restores volumes."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone

APP = "hyped-diceman"
MAX_SNAPSHOT_AGE = 3600
DATA_PATHS = {
    "DB_PATH": "/data/bot.db",
    "GUILD_SYNC_DB_PATH": "/data/guild_sync.db",
    "RAID_DB_PATH": "/data/raid_signup.db",
    "LFG_DB_PATH": "/data/lfg_board.db",
    "COUNTDOWN_DB_PATH": "/data/countdown.db",
    "STREAM_DB_PATH": "/data/streams.db",
    "POLL_DB_PATH": "/data/polls.db",
}


def fly(*args, json_output=False):
    command = ["flyctl", *args, "-a", APP]
    if json_output:
        command.append("--json")
    # Consume all output; early-closing grep pipes previously caused exit 141.
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=90
        )
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr.strip(), file=sys.stderr)
        raise
    return json.loads(result.stdout) if json_output else result.stdout


def inspect_live():
    volumes = fly("volumes", "list", json_output=True)
    volumes = [
        v
        for v in volumes
        if v.get("name") == "diceman_data" and v.get("state") == "created"
    ]
    machines = [
        m
        for m in fly("machine", "list", json_output=True)
        if m.get("state") != "destroyed"
    ]
    if len(volumes) != 1 or len(machines) != 1:
        raise ValueError("Expected one diceman_data volume and one bot Machine.")
    volume, machine = volumes[0], machines[0]
    mounts = machine.get("config", {}).get("mounts", [])
    if not any(
        m.get("volume") == volume["id"] and m.get("path") == "/data" for m in mounts
    ):
        raise ValueError(
            "The bot Machine is not attached to the expected /data volume."
        )
    if machine.get("state") != "started":
        raise ValueError("The existing bot Machine is not started.")
    return volume, machine


def recent_snapshot(rows, now):
    ready = []
    for row in rows:
        if row.get("status") != "created" or not re.fullmatch(
            r"vs_[A-Za-z0-9]+", row.get("id", "")
        ):
            continue
        try:
            created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
            age = (now - created).total_seconds()
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if 0 <= age <= MAX_SNAPSHOT_AGE:
            ready.append((created, row["id"]))
    return max(ready)[1] if ready else None


def ensure_snapshot(volume_id):
    def ready():
        return recent_snapshot(
            fly("volumes", "snapshots", "list", volume_id, json_output=True),
            datetime.now(timezone.utc),
        )

    snapshot = ready()
    if snapshot:
        return snapshot
    print(fly("volumes", "snapshots", "create", volume_id), end="")
    for _ in range(18):
        time.sleep(10)
        snapshot = ready()
        if snapshot:
            return snapshot
    raise ValueError(
        "Snapshot not ready after three minutes; deployment has not started."
    )


RUNTIME_PATHS = ("Dockerfile", "fly.toml", "requirements.txt", "requirements.lock",
                 "rollogre.py", "cogs", "hyped_ogre", "assets", "web")

def release_sha(machine):
    image = machine.get("config", {}).get("image", "")
    ref = machine.get("image_ref") or {}
    for tag in (ref.get("tag", ""), image.split("@")[0].rsplit(":", 1)[-1]):
        match = re.fullmatch(r"git-([0-9a-f]{40})-[0-9]+", tag or "")
        if match:
            return match.group(1)
    return None

def runtime_changed(previous, target):
    if previous == target:
        return False
    if not previous:
        return True
    known = subprocess.run(["git", "cat-file", "-e", previous + "^{commit}"],
                           capture_output=True, timeout=15)
    if known.returncode:
        # Unknown deployed revision: require normal fully-tested release.
        return True
    diff = subprocess.run(["git", "diff", "--quiet", previous, target, "--", *RUNTIME_PATHS],
                          capture_output=True, timeout=30)
    if diff.returncode not in (0, 1):
        raise ValueError("Could not compare running and candidate runtime.")
    return diff.returncode == 1

def candidate(_destination):
    volume, machine = inspect_live()
    target = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        raise ValueError("Invalid candidate revision.")
    # A diagnostics-only push runs under the existing production lock.
    # Never combine the check with a release, even if an older image is live.
    if (os.environ.get("GITHUB_EVENT_NAME") == "push"
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"):
        paths = subprocess.check_output(
            ["git", "diff", "--name-only", target + "^", target],
            text=True, timeout=15,
        ).splitlines()
        if ("scripts/market_probe.py" in paths
                and set(paths) <= {"scripts/market_probe.py", "scripts/fly_release.py",
                                   "tests/test_market_probe.py"}):
            from market_probe import run
            run(machine, volume, inspect_live)
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
                stream.write("release=false\n")
            return
    changed = runtime_changed(release_sha(machine), target)
    print("Runtime update available." if changed else "No runtime changes; no deployment.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(f"release={str(changed).lower()}\n")

def prepare(destination):
    config = tomllib.loads(Path("fly.toml").read_text(encoding="utf-8"))
    if config.get("app") != APP or config.get("mounts") != [
        {"source": "diceman_data", "destination": "/data"}
    ]:
        raise ValueError("Unexpected Fly app or persistent mount configuration.")
    if any(
        config.get("env", {}).get(key) != value for key, value in DATA_PATHS.items()
    ):
        raise ValueError(
            "Persistent database paths changed; review the migration before deploying."
        )
    if not os.environ.get("FLY_API_TOKEN"):
        raise ValueError("FLY_API_TOKEN secret is missing.")
    volume, machine = inspect_live()
    image = machine.get("config", {}).get("image", "")
    if (
        not re.fullmatch(
            r"registry\.fly\.io/hyped-diceman(?::[A-Za-z0-9_.-]+)?(?:@sha256:[0-9a-f]{64})?",
            image,
        )
        or image == "registry.fly.io/hyped-diceman"
    ):
        raise ValueError("Could not identify the current rollback image.")
    # Only the approved migration from a 256 MB machine may opt in.
    resize = (machine["config"].get("guest", {}).get("memory_mb") == 256
              and config.get("vm") == [{"cpu_kind": "shared", "cpus": 1, "memory": "512mb"}]
              and config.get("env", {}).get("SIM_CHANNEL_ID") == "1564594901746716713")
    snapshot = ensure_snapshot(volume["id"])
    record = {
        "volume": volume["id"],
        "machine": machine["id"],
        "instance": machine.get("instance_id"),
        "rollback_image": image,
        "snapshot": snapshot,
    }
    if resize:
        record["private_sim_resize"] = True
    destination.write_text(json.dumps(record), encoding="utf-8")
    summary = (
        f"## Hyped Ogre release\n\nCommit: `{os.environ.get('GITHUB_SHA', 'local')}`\n\n"
        f"Volume: `{volume['id']}`\n\nCompleted snapshot: `{snapshot}`\n\n"
        f"Rollback image: `{image}`\n\n"
        f"Rollback image recorded for supervised recovery: `--image {image} --ha=false`. Do not run an independent rollback.\n"
    )
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(summary)


def verify(source):
    previous = json.loads(source.read_text(encoding="utf-8"))
    volume, machine = inspect_live()
    if volume["id"] != previous["volume"] or machine["id"] != previous["machine"]:
        raise ValueError(
            "Machine or data volume changed unexpectedly; inspect Fly before further changes."
        )
    if previous.get("private_sim_resize"):
        actual = machine["config"]
        if (actual.get("guest", {}).get("memory_mb") != 512
                or actual.get("env", {}).get("SIM_CHANNEL_ID") != "1564594901746716713"):
            raise ValueError("Private trial memory or channel not applied")
        print("512 MB and private simulation channel verified.")
    expected = os.environ.get("EXPECTED_IMAGE_TAG")
    if expected:
        # The single-request controller already observed three consecutive
        # started states; this is the final independent identity check.
        image = machine.get("config", {}).get("image", "")
        image_ref = machine.get("image_ref") or {}
        if image.split("@")[0].rsplit(":", 1)[-1] != expected and image_ref.get("tag") != expected:
            raise ValueError("Expected release image not verified; do not retry blindly.")
    print(f"Machine {machine['id']} started with the same /data volume {volume['id']}.")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(
                "\nDeployment completed; the same Machine is started with the same data volume. Check a harmless Discord interaction next.\n"
            )


def preflight(source):
    previous = json.loads(source.read_text(encoding="utf-8"))
    # The update controller rechecks the same version and full config under
    # the lease; a fixed additional 30-second sleep adds no safety guarantee.
    volume, machine = inspect_live()
    if (volume["id"] != previous["volume"] or machine["id"] != previous["machine"]
            or machine.get("config", {}).get("image") != previous["rollback_image"]
            or machine.get("instance_id") != previous.get("instance")):
        raise ValueError("Production changed during preflight; do not deploy.")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in {"prepare", "verify", "preflight", "candidate"}:
        raise ValueError("Use fly_release.py prepare|verify|preflight|candidate RECORD_PATH.")
    {"prepare": prepare, "verify": verify, "preflight": preflight, "candidate": candidate}[args[0]](Path(args[1]))


if __name__ == "__main__":
    main()
