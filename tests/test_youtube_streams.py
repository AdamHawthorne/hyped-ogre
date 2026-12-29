import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs import streams as s
from hyped_ogre.features.streams import youtube as yt


CID = "UC" + "Ab" * 11
KEY = "yt:" + CID
META = (KEY, "Hyped", None, "uploads")
VIDEO = "abc12345678"


class YouTubeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(s, "STREAM_DB", directory.name + "/streams.db"))
        self.cog = s.StreamsCog(Mock())
        self.cog.youtube_key = "example"
        self.channel = Mock(send=AsyncMock(return_value=Mock(id=99)))
        self.message = self.channel.get_partial_message.return_value
        self.message.delete = AsyncMock()
        self.message.edit = AsyncMock()
        self.cog.channel = AsyncMock(return_value=self.channel)
        self.cog.log_channel = AsyncMock(return_value=Mock(send=AsyncMock()))
        self.user = Mock(guild_id=s.GUILD_ID, channel_id=s.PUBLIC_CHANNEL_ID,
                         user=Mock(id=5), response=AsyncMock(), followup=AsyncMock())

    def test_filters(self):
        for raw in ("@Hyped", "https://www.youtube.com/@Hyped/live?si=test", "youtube.com/@Hyped/streams"):
            self.assertEqual(yt.channel_filter(raw), {"forHandle": "@Hyped"})
        self.assertEqual(yt.channel_filter("youtube.com/channel/" + CID), {"id": CID})
        for raw in ("youtube.com.evil/@Hyped", "youtu.be/" + VIDEO, "https://youtube.com/watch?v=" + VIDEO):
            self.assertIsNone(yt.channel_filter(raw))

    async def register(self):
        with patch.object(yt, "resolve", AsyncMock(return_value=META)):
            await self.cog.register(self.user, "@Hyped", is_youtube=True)

    async def test_panel_and_limit(self):
        await self.register()
        await self.register()
        await self.cog.register(self.user, "hyped")
        await self.cog.register(self.user, "other")
        await self.cog.register(self.user, "fourth")
        self.assertEqual(len(self.cog.rows()), 3)
        panel = s.TwitchPanel(self.cog, preview=False, streams=self.cog.panel_entries())
        self.assertTrue(panel.is_persistent())
        self.assertIn("hyped_streams_youtube_v1", str(panel.to_components()))
        self.assertIn("hyped_streams_twitch_v1", str(panel.to_components()))
        self.assertIn(CID, str(panel.to_components()))

    async def test_missing_key(self):
        self.cog.youtube_key = ""
        await self.register()
        self.assertFalse(self.cog.rows())
        self.user.response.send_message.assert_awaited_once()

    async def test_lifecycle(self):
        await self.register()
        self.cog.twitch_data = AsyncMock(return_value={})
        self.cog.youtube_data = AsyncMock(return_value={KEY: dict(label="Hyped", video_id=VIDEO)})
        await self.cog.reconcile()
        self.assertIn("watch?v=" + VIDEO, str(self.channel.send.call_args.kwargs["view"].to_components()))
        await self.cog.reconcile()
        self.channel.send.assert_awaited_once()
        self.message.edit.assert_awaited_once()
        self.cog.youtube_data.return_value = {}
        await self.cog.reconcile()
        self.message.delete.assert_not_awaited()
        self.cog.youtube_data.return_value = {KEY: None}
        await self.cog.reconcile()
        self.message.delete.assert_awaited_once()
        self.assertIn("Last live", self.cog.panel_entries()[0][1])
        await self.cog.remove_streamer(KEY)
        self.assertFalse(self.cog.rows())
        del self.cog.youtube_data
        self.assertEqual(await self.cog.youtube_data(), {})

    async def test_public_live_only(self):
        for state, privacy in (("upcoming", "public"), ("none", "public"), ("live", "unlisted"), ("live", "public")):
            video = dict(id=VIDEO, snippet=dict(channelId=CID, title="Test", liveBroadcastContent=state),
                         status=dict(privacyStatus=privacy))
            with patch.object(yt, "items", AsyncMock(side_effect=[[], [video]])):
                got = await yt.current(None, *META, VIDEO)
            self.assertEqual(bool(got), (state, privacy) == ("live", "public"))

    async def test_timeout_is_unknown(self):
        with patch.object(yt, "items", AsyncMock(side_effect=TimeoutError)):
            self.assertEqual(await yt.poll("example", [(*META, None)]), {})
