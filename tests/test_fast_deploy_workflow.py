"""Fast production deploy keeps release safeguards without replaying PR tests."""
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / ".github" / "workflows" / "deploy-manual.yml"
SAFETY = ROOT / ".github" / "workflows" / "safety.yml"


class FastDeployWorkflowTests(unittest.TestCase):
    def test_main_merges_request_immediate_release_and_fast_retest(self):
        workflow = DEPLOY.read_text(encoding="utf-8")
        self.assertIn("push:\n    branches: [main]", workflow)
        self.assertNotIn("run: sleep 120", workflow)
        self.assertIn("fast_release: true", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("schedule:", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertLess(workflow.index("--build-only --push"), workflow.index("fly_release.py prepare"))
        self.assertLess(workflow.index("production_policy.py open"), workflow.index("Deploy once"))
        self.assertLess(workflow.index("fly_release.py verify"), workflow.index("production_policy.py close"))
        self.assertIn("\n  deploy:\n", workflow)
        self.assertIn("\n  checks:\n", workflow)
        self.assertIn("needs: [plan, checks]", workflow)
        self.assertIn("uses: ./.github/workflows/safety.yml", workflow)
        self.assertNotIn("Run offline tests on Windows", workflow)
        self.assertNotIn("python -m unittest", workflow)

    def test_backup_rollback_data_and_serial_deployment_are_preserved(self):
        workflow = DEPLOY.read_text(encoding="utf-8")
        for required in (
            "group: hyped-ogre-production-deploy",
            "cancel-in-progress: false",
            "environment: production",
            "python scripts/fly_release.py prepare",
            "python scripts/fly_production_once.py",
            "python scripts/fly_release.py verify",
            "FLY_API_TOKEN:",
        ):
            with self.subTest(required=required):
                self.assertIn(required, workflow)

    def test_machine_update_does_not_use_retrying_cli(self):
        workflow = DEPLOY.read_text(encoding="utf-8")
        self.assertEqual(workflow.count("flyctl deploy "), 1)
        self.assertIn("--build-only --push", workflow)
        self.assertNotIn("github.event_name != 'workflow_dispatch'", workflow)
        self.assertLess(workflow.index("fly_readonly_probe.py release"), workflow.index("production_policy.py close"))
        self.assertLess(workflow.index("production_policy.py open"), workflow.index("fly_production_once.py"))

    def test_inspect_uses_attached_volume_not_historical_volume(self):
        workflow = DEPLOY.read_text(encoding="utf-8")
        inspection = workflow.split("\n  inspect:\n", 1)[1]
        self.assertIn('select(.path == "/data")', inspection)
        self.assertIn('select(.id == $v and .name == "diceman_data"', inspection)
        self.assertIn('snapshots list "$volume"', inspection)
        self.assertNotIn("vol_42kplo0e06jq2x04", inspection)

    def test_full_linux_safety_checks_still_run_on_pull_requests(self):
        workflow = SAFETY.read_text(encoding="utf-8")
        for required in (
            "pull_request:",
            "branches: [main]",
            "Run migration regression guards",
            "docker build -t hyped-ogre-test .",
            "verify-windows:",
            "Run offline tests on Windows",
            "fast_release:",
            "if: ${{ !inputs.fast_release }}",
            "if: github.event_name == 'workflow_dispatch' && !inputs.fast_release",
        ):
            with self.subTest(required=required):
                self.assertIn(required, workflow)


if __name__ == "__main__":
    unittest.main()
