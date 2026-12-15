"""Forever API routing and link-only fallback, no Discord or WCL network."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from hyped_ogre.features.raids import logs, logs_extension as ext

CODE = "8Lg2vGCTWH6Xt9fQ"
URL = f"https://{logs.FOREVER_HOST}/reports/{CODE}"

class ApiRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_forever_discovery_and_report_share_documented_main_api(self):
        client = logs.WarcraftLogsClient("test", "test")
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(side_effect=[
            {"data": {"reportData": {"reports": {"data": [{"code": CODE}]}}}},
            {"data": {"reportData": {"report": {"code": CODE, "startTime": 1000,
                                                 "endTime": 2000, "fights": []}}}},
        ])
        manager = MagicMock()
        manager.__aenter__.return_value = session
        with patch("aiohttp.ClientSession", return_value=manager), \
             patch.object(client, "_authorise", new=AsyncMock(return_value="token")):
            self.assertEqual(await client.discover(834237), [{"code": CODE}])
            summary = await client.fetch(URL)
        self.assertEqual(summary["url"], URL)
        self.assertEqual([c.args[0] for c in session.post.call_args_list],
                         ["https://www.warcraftlogs.com/api/v2/client"] * 2)
        self.assertTrue(all(c.kwargs["allow_redirects"] is False for c in session.post.call_args_list))
        self.assertEqual(logs.api_host("classic.warcraftlogs.com"), "classic.warcraftlogs.com")

    def test_link_only_card_has_link_and_does_not_claim_no_report(self):
        panel = ext.LogsPanel(object(), report_url=URL, error="API failed")
        self.assertIn(URL, str(panel.to_components()))
        text = ext.panel_text(None, None, "API failed", linked=True)
        self.assertIn("statistics are currently unavailable", text)
        self.assertNotIn("No raid report", text)

class Channel:
    def __init__(self):
        self.guild = SimpleNamespace(id=ext.GUILD_ID)
        self.message = SimpleNamespace(id=567, edit=AsyncMock())
        self.send = AsyncMock(return_value=self.message)
        self.fetch_message = AsyncMock(return_value=self.message)
    async def history(self, **kwargs):
        for row in []:
            yield row

class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_outage_posts_explicit_link_once_then_enriches(self):
        channel = Channel()
        bot = SimpleNamespace(user=SimpleNamespace(id=123),
                              get_channel=lambda _: channel)
        cog = ext.LogsCog(bot)
        now = 1797350000000
        report = {"code": CODE, "startTime": now - 60000, "endTime": -1, "linked": True}
        known = []
        def remember(code, message_id, end):
            known[:] = [(code, message_id, end)]
        summary = logs.summarize_report({"code": CODE, "startTime": now - 60000,
                                         "endTime": now, "fights": []}, URL)
        cog.client = SimpleNamespace(configured=True,
                                     discover=AsyncMock(side_effect=logs.WCLReportError("outage")))
        cog.snapshot = AsyncMock(return_value=((None, URL), None, "API unavailable"))
        with patch.object(ext.discord, "TextChannel", Channel), \
             patch.object(ext.time, "time", return_value=now / 1000), \
             patch.object(ext, "recent_linked_reports", return_value=[report]), \
             patch.object(ext, "discovery_cutoff", return_value=now - 100000), \
             patch.object(ext, "discovery_posts", side_effect=lambda: list(known)), \
             patch.object(ext, "remember_discovery", side_effect=remember):
            await cog.discover_reports()
            self.assertEqual(known, [(CODE, 567, -1)])
            await cog.discover_reports()
            channel.send.assert_awaited_once()
            channel.message.edit.assert_not_awaited()
            cog.snapshot.return_value = ((None, URL), summary, "")
            await cog.discover_reports()
            channel.message.edit.assert_awaited_once()
            self.assertEqual(known, [(CODE, 567, now)])
            await cog.discover_reports()
            channel.send.assert_awaited_once()
            channel.message.edit.assert_awaited_once()

class InlineBreakdownTests(unittest.TestCase):
    def test_new_art_and_breakdown_only_link_button(self):
        summary = logs.summarize_report({"code": CODE, "startTime": 1000, "endTime": 5000,
            "fights": [{"id": 1, "encounterID": 2, "name": "Test Boss", "startTime": 10,
                        "endTime": 1000, "kill": True}]}, URL)
        panel = ext.LogsPanel(object(), summary=summary, report_url=URL)
        components = str(panel.to_components())
        self.assertIn("https://i.vgy.me/dy0EEH.png", components)
        self.assertIn("Test Boss", components)
        self.assertIn("1 pull", components)
        self.assertIn("Killed", components)
        self.assertIn("View report", components)
        self.assertNotIn("hyped_logs:bosses", components)
        self.assertNotIn("hyped_logs:refresh", components)
        empty = ext.LogsPanel(object())
        self.assertEqual(len(empty.children), 1)

class ExistingCardRestyleTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_card_is_edited_once_even_outside_discovery(self):
        channel = Channel()
        bot = SimpleNamespace(user=SimpleNamespace(id=123), get_channel=lambda _: channel)
        cog = ext.LogsCog(bot)
        now = 1797350000000
        end = now - 72 * 3600000
        summary = logs.summarize_report({"code": CODE, "startTime": end - 60000,
                                         "endTime": end, "fights": []}, URL)
        cog.client = SimpleNamespace(configured=True, discover=AsyncMock(return_value=[]))
        cog.snapshot = AsyncMock(return_value=((None, URL), summary, ""))
        cog._restyle_pending = {CODE}
        with patch.object(ext.discord, "TextChannel", Channel), \
             patch.object(ext.time, "time", return_value=now / 1000), \
             patch.object(ext, "recent_linked_reports", return_value=[]), \
             patch.object(ext, "discovery_cutoff", return_value=now - 100000), \
             patch.object(ext, "discovery_posts", return_value=[(CODE, 567, end)]), \
             patch.object(ext, "remember_discovery"):
            await cog.discover_reports()
            await cog.discover_reports()
        channel.message.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        self.assertEqual(cog._restyle_pending, set())
