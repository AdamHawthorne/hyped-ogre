"""Offline validation of the one-shot locked diagnostic."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

with patch.object(
    sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]
):
    import fly_release
    import market_probe


class ProbeTest(unittest.TestCase):
    def test_no_raw_output(self):
        for bad in ({"free_mib": "raw"}, {"free_mib": 3, "token": 123}, []):
            with self.assertRaises(RuntimeError):
                market_probe.sanitized({"exit_code": 0, "stdout": json.dumps(bad)})
        self.assertEqual(
            market_probe.sanitized({"exit_code": 0, "stdout": '{"free_mib":555}'}),
            {"free_mib": 555},
        )

    def test_diagnostic_only(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "out"
            with (
                patch.dict(
                    os.environ,
                    GITHUB_OUTPUT=str(path),
                    GITHUB_SHA="a" * 40,
                    GITHUB_EVENT_NAME="push",
                    GITHUB_REF="refs/heads/main",
                    GITHUB_RUN_ATTEMPT="1",
                ),
                patch.object(fly_release, "inspect_live", return_value=({}, {})),
                patch.object(
                    fly_release.subprocess,
                    "check_output",
                    return_value="scripts/market_probe.py\n",
                ),
                patch.object(market_probe, "run") as diagnostic,
                patch.object(fly_release, "runtime_changed") as changed,
            ):
                fly_release.candidate(None)
                changed.assert_not_called()
                diagnostic.assert_called_once()
                self.assertEqual(path.read_text(), "release=false\n")

    def test_guest_offline(self):
        namespace = {}
        exec(  # noqa: S102 - local constant with network stubbed
            market_probe.GUEST.split('if os.environ.get("FLY_APP_NAME")')[0], namespace
        )

        class Response:
            def __init__(self, status):
                self.status = status
                self.headers = {"Last-Modified": "Wed, 23 Dec 2026 19:14:57 GMT"}
                self.content = self

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def iter_chunked(self, size):
                yield b'{"auctions":[{"id":1,'
                yield b'"item":{"id":3},"quantity":1,"unit_price":12}]}'

        s = MagicMock()
        s.get.side_effect = [Response(200), Response(304)]
        out = {}
        asyncio.run(namespace["inspect_feed"](s, "/commodities", "commodities", out))
        self.assertEqual(out["commodities_schema"], 1)
        self.assertEqual(out["commodities_price"], 1)
        self.assertEqual(out["commodities_conditional"], 304)
        self.assertIn("/1/auctions/113/commodities", s.get.call_args.args[0])
        self.assertFalse(s.get.call_args.kwargs["allow_redirects"])
