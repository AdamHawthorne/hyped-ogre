"""Offline checks for annual raid participation and optional API failures."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from hyped_ogre.features.characters import wrapped_raids as r

ROSTER = {"Big Snore": {}, "Fu Ming": {}, "Missing Alt": {}}


def report(code="abcdefgh", offset=0, players=None, kills=True):
    return {
        "code": code, "startTime": r.YEAR_START + 1000000 + offset,
        "masterData": {"actors": [
            {"id": 1, "name": "Big Snore", "type": "Player"},
            {"id": 2, "name": "Fu-Ming", "type": "Player"},
            {"id": 3, "name": "Missing Alt", "type": "Pet"},
            {"id": 4, "name": "Other Guild", "type": "Player"},
        ]},
        "fights": [
            {"encounterID": 11, "startTime": 0, "endTime": 360000,
             "kill": kills, "inProgress": False, "size": 20,
             "friendlyPlayers": players or [1, 2, 3, 4]},
            {"encounterID": 11, "startTime": 600000, "endTime": 960000,
             "kill": False, "inProgress": False, "size": 20,
             "friendlyPlayers": [1]},
            {"encounterID": 12, "startTime": 1000000, "endTime": 1100000,
             "kill": True, "inProgress": False, "size": 5, "friendlyPlayers": [1]},
            {"encounterID": 0, "startTime": 1200000, "endTime": 1300000,
             "kill": True, "inProgress": False, "size": 20, "friendlyPlayers": [1]},
            {"encounterID": 12, "startTime": 1400000, "endTime": 1500000,
             "kill": True, "inProgress": True, "size": 20, "friendlyPlayers": [1]},
        ],
    }


class RaidAwardsTests(unittest.IsolatedAsyncioTestCase):
    def test_duplicate_uploads_not_counted_and_unmatched_ignored(self):
        totals = r.summarize([report(), report("ijklmnop", offset=1000)], ROSTER)
        self.assertEqual(totals["Big Snore"], {r.KILLS: 1, r.PULLS: 2, r.HOURS: 0.2})
        self.assertEqual(totals["Fu Ming"], {r.KILLS: 1, r.PULLS: 1, r.HOURS: 0.1})
        self.assertNotIn("Missing Alt", totals)
        self.assertNotIn("Other Guild", totals)

    def test_separate_attempts_and_overlapping_different_players(self):
        a = report(players=[1])
        b = report("ijklmnop", players=[2])
        b["fights"] = b["fights"][:1]
        c = report("qrstuvwx", offset=3600000)
        self.assertEqual(r.summarize([a, b, c], ROSTER)["Big Snore"][r.KILLS], 2)
        self.assertEqual(r.summarize([a, b, c], ROSTER)["Fu Ming"][r.KILLS], 2)

    def test_outside_year_excluded_and_malformed_rejected(self):
        self.assertEqual(r.summarize([report(offset=-2000000)], ROSTER), {})
        broken = report()
        del broken["masterData"]
        with self.assertRaises(r.WCLReportError):
            r.summarize([broken], ROSTER)

    async def test_paged_discovery_and_complete_report_fetch(self):
        client = MagicMock(configured=True)
        client._authorise = AsyncMock(return_value="token")
        session = MagicMock()
        response = MagicMock(status=200)
        response.json = AsyncMock(side_effect=[
            {"data": {"reportData": {"reports": {"current_page": 1,
                "has_more_pages": True, "data": [{"code": "abcdefgh"}]}}}},
            {"data": {"reportData": {"reports": {"current_page": 2,
                "has_more_pages": False, "data": [{"code": "abcdefgh"}, {"code": "ijklmnop"}]}}}},
            {"data": {"reportData": {"report": report()}}},
            {"data": {"reportData": {"report": report("ijklmnop", offset=1000)}}},
        ])
        session.post.return_value.__aenter__.return_value = response
        with patch.object(r.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = session
            rows, status = await r.collect(ROSTER, client=client)
            self.assertEqual(rows["Big Snore"][r.KILLS], 1)
            self.assertIn("2 public guild reports", status)
            self.assertEqual(session.post.call_count, 4)
            self.assertEqual(session.post.call_args_list[0].kwargs["json"]["variables"]["guild"], r.WCL_GUILD_ID)
            self.assertEqual(session.post.call_args_list[1].kwargs["json"]["variables"]["page"], 2)

    async def test_missing_report_omits_awards(self):
        client = MagicMock(configured=True)
        client._authorise = AsyncMock(return_value="token")
        session = MagicMock()
        response = MagicMock(status=200)
        response.json = AsyncMock(side_effect=[
            {"data": {"reportData": {"reports": {"current_page": 1,
                "has_more_pages": False, "data": [{"code": "abcdefgh"}]}}}},
            {"data": {"reportData": {"report": None}}},
        ])
        session.post.return_value.__aenter__.return_value = response
        with patch.object(r.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = session
            rows, status = await r.collect(ROSTER, client=client)
            self.assertEqual(rows, {})
            self.assertIn("omitted", status)
        self.assertEqual((await r.collect(ROSTER, client=MagicMock(configured=False)))[0], {})
