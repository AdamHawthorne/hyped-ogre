"""Network-free tests for the staging-only update prototype."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fly_single_request as update

IMAGE = "registry.fly.io/hyped-ogre-staging@sha256:" + "a" * 64
MACHINE = {"id": "abc123", "instance_id": "version1", "state": "started",
           "config": {"image": "old", "mounts": [{"volume": "vol_test", "path": "/data"}],
                      "env": {"EXAMPLE": "synthetic"}, "guest": {"memory_mb": 512}}}

class SingleRequestTests(unittest.TestCase):
    def args(self):
        return dict(app=update.APP, machine=copy.deepcopy(MACHINE),
                    expected_id="abc123", expected_version="version1",
                    expected_volume="vol_test", image=IMAGE,
                    token="test-token", lease_nonce="test-lease")

    def test_success_changes_only_image_and_posts_once(self):
        args = self.args()
        with patch.object(update.http.client, "HTTPSConnection") as connection:
            conn = connection.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"id":"abc123","instance_id":"version2","state":"starting"}'
            result = update.update_once(**args)
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args, ("POST", "/v1/apps/hyped-ogre-staging/machines/abc123"))
            body = json.loads(conn.request.call_args.kwargs["body"])
            expected = copy.deepcopy(MACHINE["config"])
            expected["image"] = IMAGE
            self.assertEqual(body, {"config": expected, "current_version": "version1"})
            self.assertEqual(conn.request.call_args.kwargs["headers"]["fly-machine-lease-nonce"], "test-lease")
            self.assertEqual(result["state"], "starting")
            self.assertEqual(args["machine"], MACHINE)
            conn.close.assert_called_once()

    def test_timeout_conflict_server_error_and_redirect_never_retry(self):
        for code in (408, 409, 500, 307, 503, None):
            with self.subTest(code=code), patch.object(update.http.client, "HTTPSConnection") as connection:
                conn = connection.return_value
                if code is None:
                    conn.getresponse.side_effect = TimeoutError()
                else:
                    conn.getresponse.return_value.status = code
                with self.assertRaises(update.UncertainUpdate):
                    update.update_once(**self.args())
                conn.request.assert_called_once()
                conn.close.assert_called_once()

    def test_rejects_production_stale_machine_wrong_volume_and_mutable_image(self):
        for changes in ({"app": "hyped-diceman"}, {"expected_version": "stale"},
                        {"expected_volume": "wrong"}, {"image": "latest"},
                        {"lease_nonce": ""}, {"machine": {**MACHINE, "state": "replacing"}}):
            with self.subTest(changes=changes), patch.object(update.http.client, "HTTPSConnection") as connection:
                with self.assertRaises(ValueError):
                    update.update_once(**(self.args() | changes))
                connection.assert_not_called()

    def test_bad_success_body_is_ambiguous_and_not_retried(self):
        with patch.object(update.http.client, "HTTPSConnection") as connection:
            conn = connection.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'not-json'
            with self.assertRaises(update.UncertainUpdate):
                update.update_once(**self.args())
            conn.request.assert_called_once()

if __name__ == "__main__":
    unittest.main()
