import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from production_policy import check

class ProductionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.env = {"HYPED_PRODUCTION_ENABLED":"true","CONFIRM_SHA":"a"*40,
                    "GITHUB_SHA":"a"*40,"GITHUB_REF":"refs/heads/main","GITHUB_RUN_ATTEMPT":"1"}
        self.safe = datetime(2026,12,9,12,tzinfo=timezone.utc)
    def test_valid(self):
        check(self.env,self.safe)
    def test_manual_run_on_selected_main_needs_no_sha_copy(self):
        check({**self.env, "GITHUB_EVENT_NAME":"workflow_dispatch", "CONFIRM_SHA":""}, self.safe)

    def test_fail_closed(self):
        for key,value in [("HYPED_PRODUCTION_ENABLED",""),("CONFIRM_SHA","b"*40),
                          ("GITHUB_REF","refs/heads/other"),("GITHUB_RUN_ATTEMPT","2")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check({**self.env,key:value},self.safe)
    def test_releases_allowed_during_former_raid_windows(self):
        for value in ["2026-12-09T23:00:00+00:00","2026-12-10T02:59:00+00:00",
                      "2026-12-13T20:00:00+00:00","2027-07-04T17:00:00+00:00",
                      "2026-12-10T03:00:00+00:00"]:
            now = datetime.fromisoformat(value)
            with self.subTest(value=value):
                check(self.env, now)
                check({**self.env, "GITHUB_EVENT_NAME":"push",
                       "HYPED_AUTO_DEPLOY_ENABLED":"true"}, now)
                with self.assertRaises(ValueError):
                    check({**self.env, "HYPED_PRODUCTION_ENABLED":""}, now)

    def test_scheduled_releases_need_one_time_opt_in(self):
        auto = {**self.env, "GITHUB_EVENT_NAME":"schedule", "CONFIRM_SHA":""}
        with self.assertRaises(ValueError):
            check(auto,self.safe)
        check({**auto,"HYPED_AUTO_DEPLOY_ENABLED":"true"},self.safe)
        with self.assertRaises(ValueError):
            check({**auto,"HYPED_AUTO_DEPLOY_ENABLED":"true","GITHUB_RUN_ATTEMPT":"2"},self.safe)

    def test_push_requires_opt_in_and_fresh_main(self):
        auto = {**self.env, "GITHUB_EVENT_NAME":"push", "CONFIRM_SHA":""}
        with self.assertRaises(ValueError):
            check(auto,self.safe)
        enabled = {**auto,"HYPED_AUTO_DEPLOY_ENABLED":"true"}
        check(enabled,self.safe)
        for key,value in [("GITHUB_REF","refs/heads/dev"),("GITHUB_RUN_ATTEMPT","2"),
                          ("HYPED_PRODUCTION_ENABLED","false")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check({**enabled,key:value},self.safe)
