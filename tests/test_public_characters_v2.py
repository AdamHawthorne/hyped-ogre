import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import discord

from hyped_ogre.features.characters import v2, hub


def row(cid, name, **kwargs):
    return dict(character_id=cid, name=name, class_name="Warrior",
                spec="Protection", role="Tank", is_main=True, **kwargs)


class PublicCharactersTests(unittest.TestCase):
    def test_main_visibility_canonical_url_and_clean_role_heading(self):
        entries = [
            row(1, "Big Snore", board_name="Snore"),
            {**row(2, "Hidden Main"), "board_hidden": True},
            {**row(3, "An Alt"), "is_main": False},
            row(4, "Other Warrior", ilvl=60, attendance="100%"),
        ]
        with patch.object(v2, "markup", return_value="ICON"):
            count, pages = v2.public_pages(entries)
        self.assertEqual(count, 2)
        self.assertEqual(len(pages), 1)
        block = pages[0][0]
        self.assertTrue(block.startswith("**Tanks (2)**\\n".replace("\\n", "\n")))
        self.assertEqual(block.splitlines()[1], "-# \u2800")
        self.assertIn("-# ICON [Snore](https://worldofwarcraft.blizzard.com/en-gb/forever/eu/armory/character/big-snore)", block)
        self.assertIn("/other-warrior)", block)
        self.assertNotIn("Hidden Main", block)
        self.assertNotIn("An Alt", block)
        self.assertNotIn("iLvl", block)
        self.assertNotIn("100%", block)

    def test_large_roster_retains_every_link(self):
        entries = [row(i, f"Warrior Name{i}") for i in range(100)]
        count, pages = v2.public_pages(entries)
        self.assertEqual(count, 100)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(sum(map(len, page)) <= v2.PUBLIC_TEXT_LIMIT for page in pages))
        text = "\n".join(block for page in pages for block in page)
        self.assertNotIn("continued", text)
        self.assertEqual(text.count("**Tanks (100)**"), 1)
        for i in range(100):
            self.assertEqual(text.count(f"/warrior-name{i})"), 1)

    def test_normal_roles_never_split_across_pages(self):
        entries = [row(i, f"Warrior Name{i}") for i in range(24)]
        entries += [
            {**row(i+24, f"Hunter Name{i}"), "class_name": "Hunter",
             "spec": "Marksmanship", "role": "DPS"} for i in range(24)
        ]
        with patch.object(v2, "markup", return_value="<:warrior:123456789012345678>"):
            count, pages = v2.public_pages(entries)
        self.assertEqual(count, 48)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len(pages[0]), 1)
        self.assertEqual(len(pages[1]), 1)
        self.assertTrue(pages[0][0].startswith("**Tanks (24)**"))
        self.assertTrue(pages[1][0].startswith("**Ranged (24)**"))
        self.assertNotIn("continued", str(pages))

    def test_invalid_legacy_name_is_not_linked_to_fake_profile(self):
        _, pages = v2.public_pages([row(1, "Single")])
        self.assertIn("Single", pages[0][0])
        self.assertNotIn("https://", pages[0][0])


class PublicCharactersViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_controls_match_legacy_public_controls(self):
        old = hub.HubView(None, 123)
        logo = "<:hyped_roster_logo:123456789012345678>"
        view = hub.PublicCharacterBoard(None, 123, total=1, blocks=["**Tanks (1)**"], logo_markup=logo)
        self.assertTrue(view.is_persistent())
        container, controls = view.children
        self.assertIsInstance(container, discord.ui.Container)
        header = container.children[0]
        self.assertIsInstance(header, discord.ui.TextDisplay)
        self.assertEqual(header.content, f"{logo} **Characters (1)**")
        self.assertEqual([(x.label, x.custom_id, x.style) for x in controls.children],
                         [(x.label, x.custom_id, x.style) for x in old.children])
        extra = hub.PublicCharacterBoard(None, 123, blocks=["extra"], continuation=True, show_controls=False, logo_markup=logo)
        self.assertEqual(len(extra.children), 1)
        self.assertFalse(any(isinstance(item, discord.ui.Section)
                             for item in extra.children[0].children))
        first = hub.PublicCharacterBoard(None, 123, total=1, blocks=["first"], show_controls=False)
        self.assertEqual(len(first.children), 1)
        last = hub.PublicCharacterBoard(None, 123, blocks=["last"], continuation=True, show_controls=True)
        self.assertTrue(last.is_persistent())
        self.assertEqual(len(last.children), 2)
        self.assertEqual([x.custom_id for x in last.children[1].children], [x.custom_id for x in old.children])
        for page in (view, first, last):
            self.assertEqual(page.children[0].children[-1].content,
                             v2.PUBLIC_WIDTH_PADDING)
        self.assertEqual(len(v2.PUBLIC_WIDTH_PADDING), 28)
        self.assertLessEqual(v2.PUBLIC_TEXT_LIMIT + len(v2.PUBLIC_WIDTH_PADDING)
                             + 3 + len(logo + " **Characters (999999)**"), 4000)


    async def test_equal_blank_lines_between_role_groups(self):
        roles = ["**Tanks (1)**", "**Healers (1)**", "**Melee (1)**"]
        view = hub.PublicCharacterBoard(None, 123, total=3, blocks=roles)
        header, *body = view.children[0].children
        contents = [header.content] + [item.content for item in body]
        self.assertEqual(contents, [
            "**Characters (3)**", roles[0], "\u2800", roles[1],
            "\u2800", roles[2], v2.PUBLIC_WIDTH_PADDING,
        ])

    async def test_reuses_application_logo_without_creating_duplicate(self):
        logo = SimpleNamespace(name="hyped_roster_logo")
        bot = SimpleNamespace(application_id=123, fetch_application_emojis=AsyncMock(return_value=[logo]),
                              create_application_emoji=AsyncMock())
        cog = hub.CharacterHub(bot)
        self.assertEqual(await cog.get_public_logo_markup(), str(logo))
        self.assertEqual(await cog.get_public_logo_markup(), str(logo))
        bot.fetch_application_emojis.assert_awaited_once()
        bot.create_application_emoji.assert_not_awaited()
