import sys
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import production_policy as p
import fly_release as f

class ControllerTests(unittest.TestCase):
    def test_open_release_latch_blocks_new_sha(self):
        env = {"HYPED_PRODUCTION_ENABLED":"true", "HYPED_AUTO_DEPLOY_ENABLED":"true",
               "GITHUB_EVENT_NAME":"schedule", "GITHUB_SHA":"a"*40,
               "GITHUB_REF":"refs/heads/main", "GITHUB_RUN_ATTEMPT":"1",
               "GITHUB_REPOSITORY":"example/repo"}
        with patch.object(p,"gh",return_value='{"object":{"sha":"'+"a"*40+'"}}'), patch.object(p,"open_latches",return_value=[3]):
            with self.assertRaisesRegex(ValueError,"latch"):
                p.check_live_policy(env, datetime(2026,12,9,12,tzinfo=timezone.utc))
    def test_latch_discovery_excludes_pull_requests(self):
        import json
        with patch.object(p,"gh",return_value=json.dumps([[{"title":p.LATCH_TITLE,"number":1,"pull_request":{}},{"title":p.LATCH_TITLE,"number":2}],[{"title":"unrelated","number":3}]])):
            self.assertEqual(p.open_latches("example/repo"), [2])
    def test_running_image_exact_sha(self):
        sha = "b"*40
        self.assertEqual(f.release_sha({"config":{"image":"registry.fly.io/hyped-diceman:git-"+sha+"-123"}}),sha)
        self.assertIsNone(f.release_sha({"config":{"image":"legacy"}}))
        self.assertFalse(f.runtime_changed(sha,sha))
        self.assertTrue(f.runtime_changed(None,sha))
