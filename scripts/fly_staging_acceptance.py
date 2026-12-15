"""Controlled, staging-only acceptance exercise. Never contacts production."""
import http.client
import json
import os
import re
import time
from fly_single_request import APP, HOST, plan, update_once, UncertainUpdate

def request(method, path, token, *, body=None, nonce=None):
    conn = http.client.HTTPSConnection(HOST, timeout=30)
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if nonce:
        headers["fly-machine-lease-nonce"] = nonce
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None,
                     headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise UncertainUpdate(f"Staging {method} returned HTTP {response.status}; stop and inspect")
        return json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError):
        raise UncertainUpdate("Staging API outcome uncertain; stop and inspect") from None
    finally:
        conn.close()

def exercise(*, machine_id, volume, image, token):
    if not token or not re.fullmatch(r"[a-zA-Z0-9]+", machine_id or ""):
        raise ValueError("Staging token and machine ID required")
    if not re.fullmatch(r"vol_[a-zA-Z0-9]+", volume or ""):
        raise ValueError("Explicit staging volume required")
    if volume == "vol_v3go8m103yo68014" or machine_id == "874deea0e11368":
        raise ValueError("Production identifiers are forbidden")
    path = f"/v1/apps/{APP}/machines/{machine_id}"
    before = request("GET", path, token)
    version = before.get("instance_id")
    # Refuse bad candidates before acquiring a lease.
    plan(before, expected_id=machine_id, expected_version=version,
         expected_volume=volume, image=image)
    lease = request("POST", path + "/lease", token,
                    body={"ttl": 500, "description": "Hyped staging acceptance"})["data"]
    nonce = lease["nonce"]
    if not nonce or lease.get("version") != version or lease.get("expires_at", 0) - time.time() < 420:
        raise ValueError("Lease does not cover this version or acceptance window; let it expire")
    locked = request("GET", path, token, nonce=nonce)
    accepted = update_once(app=APP, machine=locked, expected_id=machine_id,
                           expected_version=version, expected_volume=volume,
                           image=image, token=token, lease_nonce=nonce)
    expected_version = accepted.get("instance_id")
    if not expected_version or expected_version == version:
        raise UncertainUpdate("No new instance version returned; inspect read-only")
    digest = image.split("@", 1)[1]
    # Read-only polling. Never issue another update/start/rollback.
    stable = 0
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        current = request("GET", path, token, nonce=nonce)
        if (current.get("id") != machine_id or
            current.get("config", {}).get("mounts") != before["config"]["mounts"]):
            raise UncertainUpdate("Machine or mounts changed")
        if (current.get("state") == "started" and
            current.get("instance_id") == expected_version and
            current.get("image_ref", {}).get("digest") == digest):
            stable += 1
            if stable == 3:
                request("DELETE", path + "/lease", token, nonce=nonce)
                print("Staging Machine: same mount, new expected image, three started observations.")
                return
        else:
            stable = 0
        time.sleep(15)
    raise UncertainUpdate("Staging readiness not established; inspect read-only, allow lease to expire")

if __name__ == "__main__":
    exercise(machine_id=os.environ["STAGING_MACHINE_ID"],
             volume=os.environ["STAGING_VOLUME_ID"],
             image=os.environ["STAGING_IMAGE"],
             token=os.environ["STAGING_FLY_API_TOKEN"])
