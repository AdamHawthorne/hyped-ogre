import json
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import aiohttp

from hyped_ogre.features.forever.news import Story, ForeverNews, story_card, WOWHEAD, stories, forum_stories, story_copy, NEWS_BODY_LIMIT, article, wowhead_article_text, clean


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
                    topic_id=123, post_number=4, username="Kaivax", avatar_template="/avatars/staff/{size}.png", cooked="<p>Updated</p>",
                    created_at="2026-12-03T20:00:00Z")
        payload = json.dumps({"latest_posts": [post, dict(post, staff=False),
                              dict(post, category_id=12), dict(post, hidden=True)]})
        result = forum_stories(payload, "https://eu.forums.blizzard.com/en/wow/posts.json")
        self.assertEqual(result[0].avatar, "https://eu.forums.blizzard.com/avatars/staff/120.png")
        self.assertEqual(result[0].author, "Kaivax")
        self.assertEqual([(s.key, s.body) for s in result],
                         [("https://eu.forums.blizzard.com/en/wow/t/123/4", "Updated")])

    async def test_blue_card_uses_staff_avatar_and_article_image(self):
        post = dict(staff=True, category_id=360, topic_title="Dungeon update", topic_id=123,
                    post_number=5, username="Kaivax", avatar_template="/avatars/{size}.png",
                    cooked='<p>Dungeon update details.</p><img src="/uploads/dungeon.jpg">',
                    created_at="2026-12-09T09:00:00Z")
        feed = "https://eu.forums.blizzard.com/en/wow/posts.json"
        story, = forum_stories(json.dumps({"latest_posts": [post]}), feed)
        header, _, _, gallery, _ = story_card(story).to_components()[0]["components"]
        self.assertIn("Kaivax", header["components"][0]["content"])
        self.assertEqual(header["accessory"]["media"]["url"], "https://eu.forums.blizzard.com/avatars/120.png")
        self.assertEqual(gallery["items"][0]["media"]["url"], "https://eu.forums.blizzard.com/uploads/dungeon.jpg")

    async def test_news_subtext_keeps_flat_and_nested_hotfix_headings(self):
        body = ("December 18, 2026\nCamping\nCamping buffs are no longer lost.\n"
                "Developers’ notes: The buff resumes.\nClasses\nWarrior\n"
                "• Fixed an issue with Iron Will.\nDungeons and Raids\nBlackmaw Hold\n"
                "The door now opens.")
        story = Story("id", "Forever Hotfixes", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", body, "")
        header, _, details, _ = story_card(story).to_components()[0]["components"]
        self.assertIn("## Forever Hotfixes", header["content"])
        self.assertEqual(details["content"].splitlines(), [
            "December 18, 2026", "Camping", "-# Camping buffs are no longer lost.",
            "-# Developers’ notes: The buff resumes.", "Classes", "Warrior",
            "-# • Fixed an issue with Iron Will.", "Dungeons and Raids",
            "Blackmaw Hold", "-# The door now opens.",
        ])

    async def test_long_story_retries_as_one_embed(self):
        cog = ForeverNews(None)
        channel = AsyncMock()
        channel.send.side_effect = RuntimeError("unavailable")
        story = Story("id", "Raid changes", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", "a" * 3700 + "\n" + "b" * 800, "https://wow.zamimg.com/image.jpg")
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE forever_news(key TEXT PRIMARY KEY,next_page INTEGER DEFAULT 0,done INTEGER DEFAULT 0)")
            with self.assertRaises(RuntimeError):
                await cog.publish(db, None, channel, story)
            channel.send.reset_mock(side_effect=True)
            await cog.publish(db, None, channel, story)
            await cog.publish(db, None, channel, story)
            channel.send.assert_awaited_once()
            card = channel.send.await_args.kwargs["view"].to_components()[0]
            header, _, body, gallery, actions = card["components"]
            self.assertIn("Wowhead", header["content"])
            self.assertLessEqual(len(body["content"]), NEWS_BODY_LIMIT)
            self.assertEqual(gallery["items"][0]["media"]["url"], story.image)
            self.assertEqual(actions["components"][0]["url"], story.url)

    async def test_publication_cutoff(self):
        story = Story("id", "Dungeon XP", "https://example.org/post",
                      datetime(2026, 11, 8, tzinfo=timezone.utc), "Blizzard blue post", "XP increased.", "")
        for age, expected in [(48 * 3600, 1), (48 * 3600 + 1, 0), (30 * 86400, 0)]:
            with self.subTest(age=age), sqlite3.connect(":memory:") as db:
                db.execute("CREATE TABLE forever_news(key TEXT PRIMARY KEY,next_page INTEGER DEFAULT 0,done INTEGER DEFAULT 0)")
                channel = AsyncMock()
                with patch("hyped_ogre.features.forever.news.time.time", return_value=story.published.timestamp() + age):
                    await ForeverNews(None).publish(db, None, channel, story)
                self.assertEqual(channel.send.await_count, expected)
                self.assertEqual(db.execute("SELECT done FROM forever_news WHERE key='id'").fetchone(), (1,))

    def test_lockout_summary_keeps_eu_time_and_drops_attunement_guide(self):
        story = Story("id", "Weekly lockouts confirmed", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", "", "", "Raids reset weekly.")
        body = "Region\nEurope\nWednesdays at 04:00 GMT\nGet Attuned to Onyxia"
        self.assertEqual(story_copy(story, body)[1],
                         "Raids reset weekly.\n\n**EU reset** · Wednesdays at 04:00 GMT")


    def test_wowhead_uses_full_feed_body_not_only_teaser(self):
        summary = "Tier set bonuses were updated."
        detail = ("Tier set bonuses were updated.\nWarrior\n"
                  "• Two-piece bonus: revised damage bonus.\n"
                  "• Four-piece bonus: revised cooldown effect.\n"
                  "Priest\n• Healing bonus now affects additional spells.")
        story = Story("id", "Tier sets updated", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", detail, "", summary)
        title, description = story_copy(story, detail)
        self.assertEqual(description.count(summary), 1)
        for value in ("Two-piece bonus", "Four-piece bonus", "additional spells"):
            self.assertIn(value, description)

    async def test_recipe_preview_preserves_item_reagent_pairs(self):
        title = "Massive Crafting Cost Nerfs in WoW: Forever"
        intro = "Over 150 recipes now cost less to craft."
        markup = ("<p>" + intro + "</p><details><summary>Blacksmithing (32)</summary><ul>"
                  '<li><a href="/forever/item=123/enriched-thorium-breastplate"></a>'
                  " Reagent Heavy Thorium Bar amount decreased from 24 to 16.</li>"
                  "<li><a>Justicar's Pauldrons</a> Reagent Mithril Bar amount decreased from 20 to 12."
                  "<br>Reagent Globe of Water amount decreased from 8 to 4.</li>"
                  "<li>Reagent Golden Pearl amount decreased from 2 to 1.</li></ul></details>")
        xml = (f"<rss><channel><item><title>{title}</title><category>Forever</category>"
               "<link>https://www.wowhead.com/forever/news/example-123</link>"
               f"<description><![CDATA[{markup}]]></description>"
               "<pubDate>Wed, 09 Dec 2026 02:53:00 GMT</pubDate></item></channel></rss>")
        story, = stories(xml, WOWHEAD)
        expected = (intro + "\n\n**Blacksmithing (32)**\n"
                    "- **Enriched Thorium Breastplate** · Heavy Thorium Bar 24 → 16\n"
                    "- **Justicar's Pauldrons** · Mithril Bar 20 → 12, Globe of Water 8 → 4"
                    "\n\nSee the original article for the full recipe list.")
        self.assertEqual(story_copy(story, story.body)[1], expected)
        stripped = Story("id", title, story.url, story.published, "Wowhead",
                         intro + "\nReagent Heavy Thorium Bar amount decreased from 24 to 16.",
                         "https://wow.zamimg.com/cover.jpg", intro)
        self.assertNotIn("Heavy Thorium", story_copy(stripped, stripped.body)[1])
        with patch("hyped_ogre.features.forever.news.read", new_callable=AsyncMock,
                   return_value='<article itemprop="articleBody">' + markup + '</article>'):
            enriched = await article(None, stripped)
        self.assertEqual(story_copy(enriched, enriched.body)[1], expected)

    def test_hotfix_nested_labels_do_not_consume_change_slots(self):
        html = ("<p>December 3, 2026</p><p>Classes</p><ul>"
                "<li>Fixed a dungeon buff issue.</li>"
                "<li>Paladin<ul><li>Retribution<ul>"
                "<li>Fixed the talent effect.</li></ul></li></ul></li>"
                "</ul><p>Dungeons</p><ul><li>Fixed a gate issue.</li>"
                "<li>Fixed an encounter issue.</li></ul>")
        story = Story("id", "Hotfixes", "https://example.org",
                      datetime.now(timezone.utc), "Blizzard hotfixes", "", "")
        title, description = story_copy(story, clean(html))
        self.assertEqual(title, "WoW: Forever Hotfixes · December 3, 2026")
        self.assertIn("**Paladin · Retribution**", description)
        for change in ("buff issue", "talent effect", "gate issue", "encounter issue"):
            self.assertIn(change, description)
        self.assertNotIn("- Paladin", description)

    async def test_teaser_only_attempts_scoped_public_article_and_falls_back(self):
        summary = "Tier set bonuses were updated."
        story = Story("id", "Tier changes", "https://www.wowhead.com/news=123",
                      datetime.now(timezone.utc), "Wowhead", summary, "", summary)
        html = ('<meta property="og:image" content="https://wow.zamimg.com/tier.jpg">'
                "<nav>Unrelated news</nav><div class='news-post-content'>"
                "<p>Two-piece bonus changes affect several spells for the warrior class.</p>"
                "<p>Four-piece bonus changes affect the cooldown of another ability.</p>"
                "<div class='comments'>Unrelated comments</div>"
                "<script>irrelevant script</script></div><footer>Navigation</footer>")
        with patch("hyped_ogre.features.forever.news.read", new_callable=AsyncMock,
                   return_value=html) as fetch:
            enriched = await article(None, story)
            self.assertEqual(enriched.image, "https://wow.zamimg.com/tier.jpg")
            body = enriched.body
            fetch.assert_awaited_once_with(None, story.url)
        self.assertIn("Two-piece", body)
        self.assertIn("Four-piece", story_copy(story, body)[1])
        for noise in ("Unrelated", "script", "Navigation"):
            self.assertNotIn(noise, body)
        self.assertEqual(wowhead_article_text("<main>Not a recognised article body</main>"), "")
        with patch("hyped_ogre.features.forever.news.read", new_callable=AsyncMock,
                   side_effect=aiohttp.ClientError("Unavailable")):
            self.assertEqual((await article(None, story)).body, summary)

    def test_long_hotfix_preview_keeps_multiple_changes_and_one_embed(self):
        story = Story("id", "Hotfixes", "https://example.org",
                      datetime.now(timezone.utc), "Blizzard hotfixes", "", "")
        body = "Classes\n" + "\n".join(
            f"• Change {i}: " + "A gameplay issue was corrected. " * 4 for i in range(30))
        title, description = story_copy(story, body)
        self.assertIn("Change 5", description)
        self.assertLessEqual(len(description), NEWS_BODY_LIMIT)
        self.assertTrue(description.endswith("…"))

