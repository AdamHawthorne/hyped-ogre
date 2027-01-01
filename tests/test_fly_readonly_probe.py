"""Probe wiring and safety tests, no network or production data."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fly_readonly_probe as probe

M = {"id": "abc", "state": "started", "instance_id": "v1",
     "config": {"image": "registry.fly.io/hyped-diceman:tag", "mounts": [{"volume": "vol_test", "path": "/data"}]}}
OK = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK\n"}

class ProbeTests(unittest.TestCase):
    def test_wrapped_review_status_is_read_only_and_redacted(self):
        compile(probe.FLOOR_STATUS, "<floor>", "exec")
        self.assertIn("mode=ro", probe.FLOOR_STATUS)
        for state in ("verified-floor", "private"):
            with patch.object(probe.subprocess, "run") as diff, patch.object(probe, "api") as api, patch("builtins.print") as log:
                diff.return_value.returncode = 1
                api.return_value = dict(exit_code=0, stdout=state)
                probe.verify_floor_review({"machine": "abc"}, "synthetic")
                self.assertNotIn("private", str(log.call_args_list))
                self.assertEqual("verified-floor" in str(log.call_args_list), state == "verified-floor")

    def test_usage_accepts_only_numeric_aggregates(self):
        for tail in ("usage 25 21 0 0 300 11 2 21", "usage private"):
            data = dict(exit_code=0, stdout=tail)
            with patch.object(probe, "api", return_value=data), patch("builtins.print") as log:
                probe.verify_sim_usage({"machine":"abc"}, "synthetic")
                self.assertNotIn("private", str(log.call_args_list))
                self.assertEqual(log.call_count, 1)
                self.assertEqual("unavailable" in str(log.call_args_list), "private" in tail)

    def test_live_sim_status_is_reported(self):
        result = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK claimed 1/1 1/1 1/23/10 verified"}
        with patch.object(probe, "api", side_effect=[M, result, M]), patch("builtins.print") as log:
            probe.probe("abc", "vol_test", "tag", "synthetic")
            log.assert_any_call("Live Gear Sim panel:", "verified")


    def test_probe_is_bounded_and_checks_same_version(self):
        with patch.object(probe, "api", side_effect=[M, OK, M]) as api:
            probe.probe("abc", "vol_test", "tag", "synthetic")
            self.assertEqual([x.args[0] for x in api.call_args_list], ["GET", "POST", "GET"])
            self.assertTrue(api.call_args_list[1].args[1].endswith("/exec"))
            self.assertIn("mode=ro", api.call_args_list[1].kwargs["body"]["command"][2])
    def test_unexpected_volume_or_guest_failure_blocks(self):
        with patch.object(probe, "api", return_value=M) as api:
            with self.assertRaises(probe.ReleaseUncertain):
                probe.probe("abc", "vol_other", "tag", "synthetic")
            api.assert_called_once()
        with patch.object(probe, "api", side_effect=[M, {"exit_code": 1, "stdout": "secret"}]):
            with self.assertRaisesRegex(probe.ReleaseUncertain, "no guest output logged"):
                probe.probe("abc", "vol_test", "tag", "synthetic")
    def test_only_known_coin_status_is_reported(self):
        compile(probe.GUEST, "<probe>", "exec")
        for status in ("claimed", "reaction-ready", "pending", "no-unique-holder", "unavailable", "unexpected"):
            reply = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK " + status}
            with patch.object(probe, "api", side_effect=[M, reply, M]), patch("builtins.print") as log:
                if status == "unexpected":
                    with self.assertRaises(probe.ReleaseUncertain):
                        probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_not_called()
                else:
                    probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_any_call("Returned coin status:", status)

    def test_raid_name_check_reports_counts_only(self):
        for value in ("2/2", "1/2", "unavailable", "unexpected"):
            reply = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK claimed " + value}
            with patch.object(probe, "api", side_effect=[M, reply, M]), patch("builtins.print") as log:
                if value == "unexpected":
                    with self.assertRaises(probe.ReleaseUncertain):
                        probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_not_called()
                else:
                    probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_any_call("Active raid channel names verified:", value)

    def test_poster_heading_report_only_exposes_counts(self):
        reply = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK claimed 5/5 4/5"}
        with patch.object(probe, "api", side_effect=[M, reply, M]), patch("builtins.print") as log:
            probe.probe("abc", "vol_test", "tag", "synthetic")
            log.assert_any_call("Active raid poster headings verified:", "4/5")

    def test_character_board_only_reports_counts(self):
        for value in ("1/47/33", "unavailable", "private"):
            reply = {"exit_code": 0, "stdout": "READ_ONLY_PROBE_OK pending 2/2 2/2 " + value}
            with patch.object(probe, "api", side_effect=[M, reply, M]), patch("builtins.print") as log:
                if value == "private":
                    with self.assertRaises(probe.ReleaseUncertain):
                        probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_not_called()
                else:
                    probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_any_call("Public character board (messages/first card mains/Raiders):", value)

    def test_instance_change_blocks(self):
        with patch.object(probe, "api", side_effect=[M, OK, {**M, "instance_id": "v2"}]):
            with self.assertRaises(probe.ReleaseUncertain):
                probe.probe("abc", "vol_test", "tag", "synthetic")

    def test_wrapped_coverage_only_accepts_fixed_flags(self):
        prefix = "READ_ONLY_PROBE_OK pending 0/0 0/0 1/1/1 verified wrapped="
        flags = "1" + "0" * (len(probe.WRAPPED_LABELS) - 1)
        for value in (flags, "private"):
            reply = {"exit_code": 0, "stdout": prefix + value}
            with patch.object(probe, "api", side_effect=[M, reply, M]), patch("builtins.print") as log:
                if value == flags:
                    probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_any_call("Wrapped counter present:", "Auction purchases")
                else:
                    with self.assertRaises(probe.ReleaseUncertain):
                        probe.probe("abc", "vol_test", "tag", "synthetic")
                    log.assert_not_called()

    def test_sweep_probe_bounds_and_sanitizes_output(self):
        compile(probe.SWEEP_CHECK, "<sweeps>", "exec")
        with patch.object(probe.subprocess, "run") as run, patch.object(probe, "api") as api, patch("builtins.print") as log:
            run.return_value.returncode = 0
            run.return_value.stdout = "previous version"
            api.return_value = dict(exit_code=0, stdout="sweeps 7 4 12 5")
            probe.verify_sweeps({"machine": "abc"}, "synthetic")
            log.assert_called_with("Wrapped WCL (reports/players hit/total hits/highest):", "7 4 12 5")
            api.return_value = dict(exit_code=0, stdout="sweeps private")
            probe.verify_sweeps({"machine": "abc"}, "synthetic")
            self.assertNotIn("private", str(log.call_args_list))
            run.return_value.stdout = "SWEEPS = 'already installed'"
            probe.verify_sweeps({"machine": "abc"}, "synthetic")
            self.assertEqual(api.call_count, 2)
