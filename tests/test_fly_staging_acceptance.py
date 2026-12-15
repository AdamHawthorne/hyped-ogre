"""Network-free acceptance controller tests."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fly_staging_acceptance as stage

DIGEST = "sha256:" + "a" * 64
IMAGE = "registry.fly.io/hyped-ogre-staging@" + DIGEST
BEFORE = {"id": "stage123", "instance_id": "v1", "state": "started",
          "config": {"image": "old", "mounts": [{"volume": "vol_stage", "path": "/data"}]}}
AFTER = {**BEFORE, "instance_id": "v2", "image_ref": {"digest": DIGEST},
         "config": {**BEFORE["config"], "image": IMAGE}}
ARGS = dict(machine_id="stage123", volume="vol_stage", image=IMAGE, token="test")
LEASE = {"data": {"nonce": "lease", "version": "v1", "expires_at": 1500}}

class StagingAcceptanceTests(unittest.TestCase):
    def test_three_observations_and_release(self):
        with patch.object(stage, "request", side_effect=[BEFORE, LEASE, BEFORE, AFTER, AFTER, AFTER, {}]) as req, \
             patch.object(stage, "update_once", return_value={"instance_id": "v2"}) as upd, \
             patch.object(stage.time, "time", return_value=1000), patch.object(stage.time, "sleep"):
            stage.exercise(**ARGS)
            upd.assert_called_once()
            self.assertEqual([c.args[0] for c in req.call_args_list], ["GET", "POST", "GET", "GET", "GET", "GET", "DELETE"])
    def test_timeout_does_not_retry_or_release_ambiguous_update(self):
        with patch.object(stage, "request", side_effect=[BEFORE, LEASE, BEFORE]) as req, \
             patch.object(stage, "update_once", side_effect=stage.UncertainUpdate("timeout")) as upd, \
             patch.object(stage.time, "time", return_value=1000):
            with self.assertRaises(stage.UncertainUpdate):
                stage.exercise(**ARGS)
            upd.assert_called_once()
            self.assertEqual(req.call_count, 3)
    def test_production_identifiers_are_rejected_before_network(self):
        for changed in ({"machine_id": "874deea0e11368"}, {"volume": "vol_v3go8m103yo68014"}):
            with patch.object(stage, "request") as req:
                with self.assertRaises(ValueError):
                    stage.exercise(**(ARGS | changed))
                req.assert_not_called()
