"""One production image update under the existing serialized release workflow.

Never called by an independent workflow. No automatic retry, restart, rollback,
or volume change. Only the approved private trial may resize the guest. The existing durable latch remains open
if anything here fails. A finite lease is allowed to expire on uncertainty.
"""
import copy
import http.client
import json
import os
import re
import sys
import time
from pathlib import Path

APP = "hyped-diceman"
HOST = "api.machines.dev"

class ReleaseUncertain(RuntimeError):
    pass

def api(method, path, token, *, body=None, nonce=None, timeout=30):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if nonce:
        headers["fly-machine-lease-nonce"] = nonce
    connection = http.client.HTTPSConnection(HOST, timeout=timeout)
    try:
        connection.request(method, path, body=json.dumps(body) if body is not None else None,
                           headers=headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            request_id = response.getheader("fly-request-id") or ""
            safe_id = request_id if re.fullmatch(r"[A-Za-z0-9-]{1,100}", request_id) else "unavailable"
            raise ReleaseUncertain(f"Fly {method} HTTP {response.status}, request ID {safe_id}; inspect, never retry")
        raw = response.read()
        return json.loads(raw) if raw else {}
    except (OSError, http.client.HTTPException, ValueError):
        raise ReleaseUncertain("Fly response uncertain; inspect, never retry") from None
    finally:
        connection.close()

def checked_config(machine, record):
    if (machine.get("id") != record["machine"] or machine.get("state") != "started"
            or machine.get("instance_id") != record["instance"]):
        raise ValueError("Machine ID, state or version changed after preflight")
    config = machine.get("config")
    if not isinstance(config, dict) or config.get("image") != record["rollback_image"]:
        raise ValueError("Running image changed after preflight")
    mounts = config.get("mounts") or []
    if len(mounts) != 1 or mounts[0].get("path") != "/data" or mounts[0].get("volume") != record["volume"]:
        raise ValueError("Unexpected /data mount")
    return copy.deepcopy(config)

def trial_config(config):
    updated = copy.deepcopy(config)
    guest = updated.get("guest") or {}
    env = updated.setdefault("env", {})
    if (guest.get("memory_mb") != 256 or guest.get("cpu_kind") != "shared"
            or guest.get("cpus") != 1 or env.get("SIM_CHANNEL_ID") not in (None, "1564594901746716713")):
        raise ValueError("Unexpected trial machine configuration")
    guest["memory_mb"] = 512
    env["SIM_CHANNEL_ID"] = "1564594901746716713"
    return updated


def release(record, *, sha, run_id, token):
    if not token or not re.fullmatch(r"[0-9a-f]{40}", sha or "") or not re.fullmatch(r"[0-9]+", run_id or ""):
        raise ValueError("Missing exact release identity or token")
    if (not re.fullmatch(r"[a-zA-Z0-9]+", record.get("machine") or "")
            or not re.fullmatch(r"vol_[a-zA-Z0-9]+", record.get("volume") or "")
            or not re.fullmatch(r"vs_[a-zA-Z0-9]+", record.get("snapshot") or "")
            or not record.get("instance")):
        raise ValueError("Valid preflight machine, version, volume and snapshot required")
    tag = f"git-{sha}-{run_id}"
    image = f"registry.fly.io/{APP}:{tag}"
    path = f"/v1/apps/{APP}/machines/{record['machine']}"
    before = api("GET", path, token)
    config = checked_config(before, record)
    target = trial_config(config) if record.get("private_sim_resize") is True else config
    if config["image"] == image:
        raise ValueError("Candidate already running")
    lease = api("POST", path + "/lease", token,
                body={"ttl": 500, "description": "Hyped Ogre release " + run_id}).get("data", {})
    nonce = lease.get("nonce")
    if (not nonce or lease.get("expires_at", 0) - time.time() < 390):
        raise ReleaseUncertain("Lease does not cover release window; let it expire")
    # Lease ownership is independent of Machine instance version. Check the
    # fresh machine under the lease, then pass current_version on update.
    locked = api("GET", path, token, nonce=nonce)
    if checked_config(locked, record) != config:
        raise ReleaseUncertain("Configuration changed after acquiring lease")
    mounts = copy.deepcopy(config["mounts"])
    config = target
    config["image"] = image
    # Exactly one update request. No retry, redirect, start or rollback.
    accepted = api("POST", path, token, nonce=nonce, timeout=210,
                   body={"config": config, "current_version": record["instance"]})
    version = accepted.get("instance_id")
    if accepted.get("id") != record["machine"] or not version or version == record["instance"]:
        raise ReleaseUncertain("Update response did not identify new expected version")
    deadline = time.monotonic() + 100
    stable = 0
    while time.monotonic() < deadline:
        if lease["expires_at"] - time.time() < 35:
            raise ReleaseUncertain("Lease expiry approaching; inspect read-only")
        current = api("GET", path, token, nonce=nonce)
        live = current.get("config") or {}
        if current.get("id") != record["machine"] or live.get("mounts") != mounts:
            raise ReleaseUncertain("Machine or mounts changed")
        selected = live.get("image") == image or (current.get("image_ref") or {}).get("tag") == tag
        if current.get("state") == "started" and current.get("instance_id") == version and selected:
            stable += 1
            if stable == 3:
                api("DELETE", path + "/lease", token, nonce=nonce)
                print("One update accepted; expected instance, image and original mount verified.")
                return
        else:
            stable = 0
        time.sleep(10)
    raise ReleaseUncertain("New instance not verified; leave latch open and inspect")

if __name__ == "__main__":
    if len(sys.argv) != 2 or os.environ.get("GITHUB_REF") != "refs/heads/main" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        raise SystemExit("Only a fresh central main release may invoke this controller.")
    release(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")),
            sha=os.environ["GITHUB_SHA"], run_id=os.environ["GITHUB_RUN_ID"],
            token=os.environ["FLY_API_TOKEN"])
