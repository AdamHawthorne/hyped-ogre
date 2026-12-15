"""Offline regression tests for the one-request production controller."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fly_production_once as prod

SHA = "a" * 40
IMAGE = "registry.fly.io/hyped-diceman:git-" + SHA + "-123"
RECORD = {"machine": "test123", "volume": "vol_test", "instance": "v1",
          "rollback_image": "registry.fly.io/hyped-diceman:old", "snapshot": "vs_test"}
BEFORE = {"id": "test123", "state": "started", "instance_id": "v1",
          "config": {"image": RECORD["rollback_image"], "mounts": [{"volume": "vol_test", "path": "/data"}],
                     "guest": {"memory_mb": 512}, "env": {"SYNTHETIC": "true"}}}
AFTER = {**BEFORE, "instance_id": "v2", "config": {**BEFORE["config"], "image": IMAGE}}
LEASE = {"data": {"nonce": "test", "version": "lease-version", "expires_at": 1500}}
PATH = "/v1/apps/hyped-diceman/machines/test123"
KW = dict(sha=SHA, run_id="123", token="synthetic")

class ProductionOnceTests(unittest.TestCase):
    def test_only_image_changed_and_update_sent_once(self):
        with patch.object(prod, "api", side_effect=[BEFORE, LEASE, BEFORE, AFTER, AFTER, AFTER, AFTER, {}]) as api, \
             patch.object(prod.time, "time", return_value=1000), patch.object(prod.time, "sleep"):
            prod.release(RECORD, **KW)
            updates = [c for c in api.call_args_list if c.args[:2] == ("POST", PATH)]
            self.assertEqual(len(updates), 1)
            config = copy.deepcopy(BEFORE["config"])
            config["image"] = IMAGE
            self.assertEqual(updates[0].kwargs["body"], {"config": config, "current_version": "v1"})
            self.assertEqual(updates[0].kwargs["nonce"], "test")
            self.assertEqual(api.call_args.args[:2], ("DELETE", PATH + "/lease"))

    def test_ambiguous_response_does_not_retry_or_release_lease(self):
        with patch.object(prod, "api", side_effect=[BEFORE, LEASE, BEFORE, prod.ReleaseUncertain("408")]) as api, \
             patch.object(prod.time, "time", return_value=1000):
            with self.assertRaises(prod.ReleaseUncertain):
                prod.release(RECORD, **KW)
            self.assertEqual(api.call_count, 4)
            self.assertEqual(api.call_args.args[:2], ("POST", PATH))

    def test_stale_version_wrong_volume_and_missing_snapshot_fail_closed(self):
        for changes in ({"instance": "stale"}, {"volume": "vol_other"}, {"snapshot": ""}):
            with patch.object(prod, "api", return_value=BEFORE) as api:
                with self.assertRaises(ValueError):
                    prod.release(RECORD | changes, **KW)
                self.assertLessEqual(api.call_count, 1)

    def test_http_timeout_and_errors_are_not_retried(self):
        for code in (408, 409, 503, 307, None):
            with self.subTest(code=code), patch.object(prod.http.client, "HTTPSConnection") as connection:
                conn = connection.return_value
                if code is None:
                    conn.getresponse.side_effect = TimeoutError()
                else:
                    conn.getresponse.return_value.status = code
                    conn.getresponse.return_value.getheader.return_value = "test-id"
                with self.assertRaises(prod.ReleaseUncertain):
                    prod.api("POST", PATH, "synthetic", body={})
                conn.request.assert_called_once()
                conn.close.assert_called_once()
