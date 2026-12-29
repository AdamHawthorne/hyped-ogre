"""Offline checks for annual raid participation and optional API failures."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from hyped_ogre.features.characters import wrapped_raids as r

ROSTER = {"Big Snore": {}, "Fu Ming": {}, "Missing Alt": {}}


def report(code="abcdefgh", offset=0, players=None, kills=True):
    return {
        "code": code, "endTime": r.YEAR_START + 3000000 + offset, "startTime": r.YEAR_START + 1000000 + offset,
        "masterData": {"actors": [
            {"id": 1, "name": "Big Snore", "type": "Player"},
            {"id": 2, "name": "Fu-Ming", "type": "Player"},
            {"id": 3, "name": "Missing Alt", "type": "Pet"},
            {"id": 4, "name": "Other Guild", "type": "Player"},
        ]},
        "fights": [
            {"encounterID": 1084, "startTime": 0, "endTime": 360000,
             "kill": kills, "inProgress": False, "size": 20,
             "friendlyPlayers": players or [1, 2, 3, 4]},
            {"encounterID": 1084, "startTime": 600000, "endTime": 960000,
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
            *[{"data": {"reportData": {"report": {"code": code, "events": {
                "data": [{"type": "damage", "timestamp": 2000, "sourceID": 1,
                          "targetID": 2, "abilityGameID": 15847, "amount": 800, "overkill": 100}],
                "nextPageTimestamp": None}}}}}
              for code in ("abcdefgh", "ijklmnop")],
            *[{"data": {"reportData": {"report": {"code": code, "events": {
                "data": [{"type": "cast", "timestamp": 2000, "sourceID": 1,
                          "abilityGameID": 17531}], "nextPageTimestamp": None}}}}}
              for code in ("abcdefgh", "ijklmnop")],
        ])
        session.post.return_value.__aenter__.return_value = response
        with patch.object(r.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = session
            rows, status = await r.collect(ROSTER, client=client)
            self.assertEqual(rows["Big Snore"][r.KILLS], 1)
            self.assertIn("2 public guild reports", status)
            self.assertEqual(session.post.call_count, 8)
            self.assertEqual(rows["Fu Ming"][r.SWEEPS], 1)
            self.assertEqual(rows["Big Snore"][r.SWEEPS], 0)
            self.assertIn("DamageTaken", session.post.call_args_list[4].kwargs["json"]["query"])
            self.assertEqual(rows["Big Snore"][r.POTIONS], 1)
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
            *[{"data": {"reportData": {"report": {"code": code, "events": {
                "data": [{"type": "cast", "timestamp": 2000, "sourceID": 1,
                          "abilityGameID": 17531}], "nextPageTimestamp": None}}}}}
              for code in ("abcdefgh", "ijklmnop")],
        ])
        session.post.return_value.__aenter__.return_value = response
        with patch.object(r.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = session
            rows, status = await r.collect(ROSTER, client=client)
            self.assertEqual(rows, {})
            self.assertIn("omitted", status)
        self.assertEqual((await r.collect(ROSTER, client=MagicMock(configured=False)))[0], {})

    async def test_consumables_match_pulls_actors_and_duplicate_uploads(self):
        a, b = report(), report("ijklmnop", offset=200)
        a["endTime"] = a["startTime"] + 1800000

        def cast(t, actor, spell, kind="cast"):
            return dict(timestamp=t, sourceID=actor, abilityGameID=spell, type=kind)

        def page(events, cursor=None):
            return {"report": {"code": a["code"], "events": {
                "data": events, "nextPageTimestamp": cursor}}}

        query = AsyncMock(side_effect=[
            page([cast(10, 1, 1251932), cast(15, 1, 1251932, "begincast"),
                  cast(20, 1, 18385), cast(30, 3, 17531), cast(40, 1, 13241),
                  cast(50, 2, 17534), cast(51, 2, 17534, "heal")], 60),
            page([cast(360000, 1, 17531), cast(600010, 1, 27869),
                  cast(600020, 2, 17531), cast(1050000, 1, 17531)])])
        await r.fetch_casts(a, query)
        self.assertEqual(query.await_args.args[1]["left"], 60)
        self.assertNotIn(r.POTIONS, r.summarize([a, b], ROSTER)["Big Snore"])
        b["item_casts"] = {(11, 1, 1251932)}
        rows = r.summarize([a, b], ROSTER)
        self.assertEqual(rows["Big Snore"][r.POTIONS], 1)
        self.assertEqual(rows["Big Snore"][r.CONSUMES], 3)
        self.assertEqual(rows["Fu Ming"][r.CONSUMES], 1)
        self.assertNotIn("Missing Alt", rows)

    async def test_bad_cursor_never_publishes_partial_casts(self):
        a = report()
        a["endTime"] = a["startTime"] + 10000
        query = AsyncMock(return_value={"report": {"code": a["code"], "events": {
            "data": [], "nextPageTimestamp": 0}}})
        with self.assertRaises(r.WCLReportError):
            await r.fetch_casts(a, query)
        self.assertNotIn("item_casts", a)

    async def test_damage_filters_and_partial_coverage(self):
        a = report()
        def hit(stamp, actor, spell):
            return dict(timestamp=stamp, type="damage", targetID=actor,
                        abilityGameID=spell, amount=25)
        page = {"data": [hit(10, 1, 1292753), hit(10, 1, 15847), hit(10, 1, 15847),
                         hit(10, 3, 15847), hit(400000, 1, 15847),
                         hit(650000, 1, 15847), hit(650000, 2, 15847),
                         dict(hit(11, 1, 15847), amount=0, absorbed=400),
                         dict(hit(12, 1, 15847), amount=0, hitType=10),
                         hit(13, 1, 1310753)],
                "nextPageTimestamp": None}
        query = AsyncMock(return_value={"report": {"code": a["code"], "events": page}})
        await r.fetch_events(a, query, damage=True)
        self.assertEqual(r.summarize([a], ROSTER)["Big Snore"][r.SWEEPS], 3)
        self.assertEqual(r.summarize([a], ROSTER)["Fu Ming"][r.SWEEPS], 0)
        self.assertNotIn(r.SWEEPS, r.summarize([a, report()], ROSTER)["Big Snore"])

    def test_other_encounters_never_score_tail_hits(self):
        a = report()
        a["tail_hits"] = {(10, 1), (500, 2)}
        a["fights"][0]["encounterID"] = 3490
        self.assertEqual(r.summarize([a], ROSTER)["Big Snore"][r.SWEEPS], 0)
        a["fights"][0]["name"] = "Onyxia"
        self.assertEqual(r.summarize([a, a], ROSTER)["Big Snore"][r.SWEEPS], 1)
