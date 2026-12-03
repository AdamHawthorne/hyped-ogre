import json
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from hyped_ogre.features.forever.news import Story, ForeverNews, WOWHEAD, stories, forum_stories


class ForeverNewsTests(unittest.IsolatedAsyncioTestCase):
    def test_editorial_filter(self):
        def feed(title, category="Forever", body="Quest details"):
            return f"""<rss><channel><item><title>{title}</title><category>{category}</category>
            <link>https://www.wowhead.com/news=123/test</link><description>{body}</description>
            <pubDate>Thu, 03 Dec 2026 09:00:00 -0600</pubDate></item></channel></rss>"""

        self.assertEqual(len(stories(feed("New raid quests"), WOWHEAD)), 1)
        self.assertEqual(len(stories(feed("New hotfix notes"), WOWHEAD)), 1)
        self.assertEqual(len(stories(feed("An announcement for Forever"), WOWHEAD)), 1)
        for xml in (feed("Raid preview", "Retail"), feed("WoW Weekly raid roundup"),
                    feed("Raid preview", body="Sponsored content"), feed("Streamer interview")):
            self.assertFalse(stories(xml, WOWHEAD))

    def test_direct_forum_posts_share_tracker_identity(self):
        post = dict(staff=True, category_id=360, topic_title="New dungeon",
                    topic_id=123, post_number=4, cooked="<p>Updated</p>",
                    created_at="2026-12-03T20:00:00Z")
        payload = json.dumps({"latest_posts": [post, dict(post, staff=False),
                              dict(post, category_id=12), dict(post, hidden=True)]})
        result = forum_stories(payload, "https://eu.forums.blizzard.com/en/wow/posts.json")
        self.assertEqual([(s.key, s.body) for s in result],
                         [("https://eu.forums.blizzard.com/en/wow/t/123/4", "Updated")])

    async def test_delivery_resumes_after_second_page_fails(self):
        cog = ForeverNews(None)
        channel = AsyncMock()
        channel.send.side_effect = [None, RuntimeError("unavailable")]
        story = Story("id", "Raid changes", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", "a" * 3700 + "\n" + "b" * 800, "")
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE forever_news(key TEXT PRIMARY KEY,next_page INTEGER DEFAULT 0,done INTEGER DEFAULT 0)")
            with self.assertRaises(RuntimeError):
                await cog.publish(db, None, channel, story)
            channel.send.reset_mock(side_effect=True)
            await cog.publish(db, None, channel, story)
            await cog.publish(db, None, channel, story)
            channel.send.assert_awaited_once()
            embed = channel.send.await_args.kwargs["embed"]
            self.assertEqual(embed.description, "b" * 800)
            self.assertIn("2/2", embed.footer.text)
