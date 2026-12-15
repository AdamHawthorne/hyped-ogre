"""Staging-only prototype: one existing-Machine image update, no retries.

Not wired into any workflow. Do not use against production. The caller must
obtain and manage a staging lease and inspect the machine under that lease.
"""
import copy
import http.client
import json
import re

APP = "hyped-ogre-staging"
HOST = "api.machines.dev"

class UncertainUpdate(RuntimeError):
    """Stop and inspect; do not retry or roll back automatically."""

def plan(machine, *, expected_id, expected_version, expected_volume, image):
    if not re.fullmatch(r"[a-zA-Z0-9]+", expected_id or ""):
        raise ValueError("Invalid machine ID")
    if not expected_version or machine.get("instance_id") != expected_version:
        raise ValueError("Machine version changed")
    if machine.get("id") != expected_id or machine.get("state") != "started":
        raise ValueError("Expected started staging machine")
    config = copy.deepcopy(machine.get("config"))
    if not isinstance(config, dict) or not config.get("image"):
        raise ValueError("Full machine configuration required")
    if not expected_volume or config.get("mounts") != [
        {"volume": expected_volume, "path": "/data"}
    ]:
        raise ValueError("Unexpected staging volume or mount configuration")
    if not re.fullmatch(r"registry\.fly\.io/hyped-ogre-staging@sha256:[0-9a-f]{64}", image):
        raise ValueError("Expected immutable staging image digest")
    if config["image"] == image:
        raise ValueError("Image already selected; do not mutate")
    config["image"] = image
    return {"config": config, "current_version": expected_version}

def update_once(*, app, machine, expected_id, expected_version,
                expected_volume, image, token, lease_nonce):
    if app != APP:
        raise ValueError("Prototype is staging only")
    if not token or not lease_nonce:
        raise ValueError("Scoped staging token and existing lease required")
    body = json.dumps(plan(machine, expected_id=expected_id,
                           expected_version=expected_version,
                           expected_volume=expected_volume, image=image))
    conn = http.client.HTTPSConnection(HOST, timeout=210)
    try:
        # Exactly one POST, no redirect, retry loop, or automatic rollback.
        conn.request("POST", f"/v1/apps/{APP}/machines/{expected_id}",
                     body=body, headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json",
                     "fly-machine-lease-nonce": lease_nonce})
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise UncertainUpdate(f"Machine update HTTP {response.status}; inspect read-only")
        result = json.loads(response.read())
        if not isinstance(result, dict) or result.get("id") != expected_id:
            raise UncertainUpdate("Unexpected response; inspect read-only")
        # Acceptance is not proof of readiness or of the running image.
        return {"id": expected_id, "instance_id": result.get("instance_id"),
                "state": result.get("state")}
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # Suppress raw response/configuration/credentials from diagnostic logs.
        raise UncertainUpdate("Update outcome uncertain; inspect read-only") from None
    finally:
        conn.close()
