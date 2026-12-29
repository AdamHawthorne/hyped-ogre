import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cogs import sim_updates as updates

TAG = "v9.3.1"
SHA = "a"*40


class ReleaseDiscovery(unittest.TestCase):
    def test_exclude_unstable_equal_and_older(self):
        for tag, flag in [(updates.VERSION, {}), ("v1.0.1",{}), ("latest",{}),
                          (TAG,{"draft":True}), (TAG,{"prerelease":True}), ("v3.0.1-rc1",{})]:
            with patch.object(updates,"github",return_value={"tag_name":tag, **flag}) as fetch:
                self.assertIsNone(updates.latest())
                fetch.assert_called_once()

    def test_latest_keeps_scores_only_for_unambiguous_documentation(self):
        for change, rules in [({"files":[{"filename":"README.md"}]}, updates.SCORES),
                              ({"files":[{"filename":"docs/a.md","previous_filename":"sim/a.go"}]},TAG),
                              ({"files":[{"filename":"ui/specs/b.siml"}]},TAG),
                              ({"files":[{"filename":"sim/a.go"}]},TAG),
                              ({"files":[{"filename":"docs/a.md"}]*300},TAG), (OSError(),TAG)]:
            with patch.object(updates,"github",side_effect=[{"tag_name":TAG,"body":"notes"},{"sha":SHA},change]):
                release = updates.latest()
                self.assertEqual(release.pin,f"{TAG} {SHA} {rules}")
                self.assertEqual(release.notes,"notes")

    def test_require_exact_job_and_repository(self):
        release = updates.Release(TAG,SHA,TAG,"notes")
        run = dict(id=27, event="schedule",head_branch="main",head_repository={"full_name":updates.REPO},
                   status="completed",conclusion="success")
        job = dict(name="Test WoWSims "+release.pin,conclusion="success")
        for change, jobchange, state in [
            ({}, {}, "passed"), ({"conclusion":"failure"}, {}, "failed"),
            ({}, {"conclusion":"skipped"}, "failed"), ({"status":"in_progress"}, {}, "pending"),
            ({"event":"pull_request"}, {}, "pending"), ({"head_branch":"other"}, {}, "pending"),
            ({"head_repository":{"full_name":"someone/other"}}, {}, "pending"),
            ({}, {"name":job["name"].replace(SHA,"b"*40)}, "pending")]:
            with patch.object(updates,"github",side_effect=[
                    {"workflow_runs":[{**run, **change}]},{"jobs":[{**job, **jobchange}]}]):
                self.assertEqual(updates.checks(release)[0],state)

    def test_stage_only_in_disposable_runner(self):
        r = updates.Release(TAG,SHA,TAG,"notes")
        with tempfile.TemporaryDirectory() as d, patch.object(updates,"LOCK",Path(d)/"pin"), \
                patch.dict(os.environ, GITHUB_OUTPUT=d+"/out",GITHUB_ACTIONS="false",
                           GITHUB_REPOSITORY=updates.REPO,CANDIDATE_PIN=r.pin):
            with patch.object(updates,"latest",return_value=r):
                updates.main("discover")
            self.assertEqual((Path(d)/"out").read_text().strip(),"pin="+r.pin)
            with self.assertRaises(ValueError):
                updates.main("stage")
            os.environ["GITHUB_ACTIONS"]="true"
            updates.main("stage")
            self.assertEqual(updates.LOCK.read_text(),r.pin+"\n")
            for pin in ["bad",r.pin+"\nextra=x",f"{TAG} {SHA} v7.4.1"]:
                os.environ["CANDIDATE_PIN"]=pin
                with self.assertRaises(ValueError):
                    updates.main("stage")

    def test_no_repository_writes_or_production_secrets(self):
        source = (Path(__file__).resolve().parents[1]/".github/workflows"/updates.WORKFLOW).read_text()
        self.assertIn("contents: read", source)
        for value in ("secrets.",": write","flyctl","git push","pull_request_target"):
            self.assertNotIn(value,source)
