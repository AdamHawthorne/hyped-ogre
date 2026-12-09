import json
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import aiohttp

from hyped_ogre.features.forever.news import Story, ForeverNews, WOWHEAD, stories, forum_stories, story_embed, NEWS_BODY_LIMIT, article, wowhead_article_text, clean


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

    async def test_long_story_retries_as_one_embed(self):
        cog = ForeverNews(None)
        channel = AsyncMock()
        channel.send.side_effect = RuntimeError("unavailable")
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
            self.assertLessEqual(len(embed.description), NEWS_BODY_LIMIT)
            self.assertEqual(embed.footer.text, "Wowhead")

    def test_lockout_summary_keeps_eu_time_and_drops_attunement_guide(self):
        story = Story("id", "Weekly lockouts confirmed", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", "", "", "Raids reset weekly.")
        body = "Region\nEurope\nWednesdays at 04:00 GMT\nGet Attuned to Onyxia"
        self.assertEqual(story_embed(story, body).description,
                         "Raids reset weekly.\n\n**EU reset** · Wednesdays at 04:00 GMT")


    def test_wowhead_uses_full_feed_body_not_only_teaser(self):
        summary = "Tier set bonuses were updated."
        detail = ("Tier set bonuses were updated.\nWarrior\n"
                  "• Two-piece bonus: revised damage bonus.\n"
                  "• Four-piece bonus: revised cooldown effect.\n"
                  "Priest\n• Healing bonus now affects additional spells.")
        story = Story("id", "Tier sets updated", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", detail, "", summary)
        embed = story_embed(story, detail)
        self.assertEqual(embed.description.count(summary), 1)
        for value in ("Two-piece bonus", "Four-piece bonus", "additional spells"):
            self.assertIn(value, embed.description)

    def test_hotfix_nested_labels_do_not_consume_change_slots(self):
        html = ("<p>December 3, 2026</p><p>Classes</p><ul>"
                "<li>Fixed a dungeon buff issue.</li>"
                "<li>Paladin<ul><li>Retribution<ul>"
                "<li>Fixed the talent effect.</li></ul></li></ul></li>"
                "</ul><p>Dungeons</p><ul><li>Fixed a gate issue.</li>"
                "<li>Fixed an encounter issue.</li></ul>")
        story = Story("id", "Hotfixes", "https://example.org",
                      datetime.now(timezone.utc), "Blizzard hotfixes", "", "")
        embed = story_embed(story, clean(html))
        self.assertEqual(embed.title, "WoW: Forever Hotfixes · December 3, 2026")
        self.assertIn("**Paladin · Retribution**", embed.description)
        for change in ("buff issue", "talent effect", "gate issue", "encounter issue"):
            self.assertIn(change, embed.description)
        self.assertNotIn("- Paladin", embed.description)

    async def test_teaser_only_attempts_scoped_public_article_and_falls_back(self):
        summary = "Tier set bonuses were updated."
        story = Story("id", "Tier changes", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", summary, "", summary)
        html = ("<nav>Unrelated news</nav><div class='news-post-content'>"
                "<p>Two-piece bonus changes affect several spells for the warrior class.</p>"
                "<p>Four-piece bonus changes affect the cooldown of another ability.</p>"
                "<div class='comments'>Unrelated comments</div>"
                "<script>irrelevant script</script></div><footer>Navigation</footer>")
        with patch("hyped_ogre.features.forever.news.read", new_callable=AsyncMock,
                   return_value=html) as fetch:
            body = await article(None, story)
            fetch.assert_awaited_once_with(None, story.url)
        self.assertIn("Two-piece", body)
        self.assertIn("Four-piece", story_embed(story, body).description)
        for noise in ("Unrelated", "script", "Navigation"):
            self.assertNotIn(noise, body)
        self.assertEqual(wowhead_article_text("<main>Not a recognised article body</main>"), "")
        with patch("hyped_ogre.features.forever.news.read", new_callable=AsyncMock,
                   side_effect=aiohttp.ClientError("Unavailable")):
            self.assertEqual(await article(None, story), summary)

    def test_long_hotfix_preview_keeps_multiple_changes_and_one_embed(self):
        story = Story("id", "Hotfixes", "https://example.org",
                      datetime.now(timezone.utc), "Blizzard hotfixes", "", "")
        body = "Classes\n" + "\n".join(
            f"• Change {i}: " + "A gameplay issue was corrected. " * 4 for i in range(30))
        embed = story_embed(story, body)
        self.assertIn("Change 5", embed.description)
        self.assertLessEqual(len(embed.description), NEWS_BODY_LIMIT)
        self.assertTrue(embed.description.endswith("…"))
