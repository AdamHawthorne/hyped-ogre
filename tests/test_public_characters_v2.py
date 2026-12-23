import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import discord

from hyped_ogre.features.characters import v2, hub


def row(cid, name, **kwargs):
    return dict(character_id=cid, name=name, class_name="Warrior",
                spec="Protection", role="Tank", is_main=True, **kwargs)


class PublicCharactersTests(unittest.TestCase):
    def test_private_rank_preview(self):
        entries = [row(1, "Zed", raider=True, missing_enchants=1),
                   row(2, "Adam"), row(3, "Big Snore", raider=True, missing_enchants=0),
                   row(4, "Ben", raider=True), row(5, "Bear", raider=True)]
        entries[-1].update(class_name="Druid", spec="Feral")
        entries.append(row(6, "Hidden", board_hidden=True, raider=True))
        total, raiders, pages = hub.board_pages(entries)
        self.assertEqual(raiders, 4)
        self.assertEqual(total, 5)
        lines = pages[0][0].splitlines()[1:]
        for line, name in zip(lines, ["Big Snore", "Ben", "Zed", "Adam", "Bear"], strict=True):
            self.assertIn(name, line)
        self.assertIn("missing 0 enchants", lines[0])
        self.assertIn("enchants unknown", lines[1])
        self.assertTrue(lines[2].endswith("(Raider, missing 1 enchant)"))
        self.assertNotIn("Raider", lines[3])

    def test_main_visibility_canonical_url_and_clean_role_heading(self):
        entries = [
            row(1, "Big Snore", board_name="Snore", raider=True),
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
        self.assertTrue(block.splitlines()[1].endswith("/big-snore) (Raider)"))
        self.assertEqual(block.count("(Raider)"), 1)
        self.assertIn("-# ICON [Snore](https://worldofwarcraft.blizzard.com/en-gb/forever/eu/armory/character/big-snore)", block)
        self.assertIn("/other-warrior)", block)
        self.assertNotIn("Hidden Main", block)
        self.assertNotIn("An Alt", block)
        self.assertNotIn("iLvl", block)
        self.assertNotIn("100%", block)

    def test_large_roster_retains_every_link(self):
        entries = [row(i, f"Warrior Name{i}") for i in range(100)]
        count, pages = v2.public_pages(entries, armory_links=True)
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
            count, pages = v2.public_pages(entries, armory_links=True)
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
    async def test_private_header(self):
        view = hub.PublicCharacterBoard(None, 123, total=3, raiders=2, show_controls=False)
        self.assertEqual(len(view.children), 1)
        header = view.children[0].children[0].content
        self.assertIn("Rostered characters (3) Raiders (2)", header)
        self.assertIn("3 of the last 4 raids, show up prepared and perform well", header)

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
        self.assertEqual(len(controls.children), 5)

    async def test_guild_roster_one_card_no_spacer_rows_and_private_links(self):
        entries = []
        for size, klass, spec, role in (
            (5, "Warrior", "Protection", "Tank"),
            (10, "Priest", "Holy", "Healer"),
            (12, "Rogue", "Combat", "DPS"),
            (20, "Mage", "Frost", "DPS"),
        ):
            for _ in range(size):
                i = len(entries)
                entries.append({**row(i, f"Test Player{i:02}", raider=i < 33),
                                "class_name": klass, "spec": spec, "role": role})
        entries.append(row(99, "Invisible Main", board_hidden=True, raider=True))
        count, pages = v2.public_pages(entries)
        self.assertEqual((count, len(pages)), (47, 1))
        view = hub.PublicCharacterBoard(None, 123, total=count, blocks=pages[0],
                                        logo_markup="<:hyped_roster_logo:1234567890123456789>")
        texts = [item.content for item in view.children[0].children]
        self.assertEqual([len(t.splitlines()) for t in texts], [1, 6, 11, 13, 21])
        self.assertLessEqual(sum(map(v2._units, texts)), 4000)
        text = "\n".join(texts)
        self.assertNotIn("\u2800", text)
        self.assertNotIn("Invisible", text)
        self.assertNotIn("https://", text)
        self.assertEqual(text.count("(Raider)"), 33)
        for entry in entries[:-1]:
            self.assertEqual(text.count(entry["name"]), 1)

        interaction = SimpleNamespace(response=AsyncMock(), followup=AsyncMock())
        with patch.object(hub, "rows", return_value=entries):
            await view.children[1].children[-1].callback(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        sent = interaction.followup.send.await_args.kwargs
        self.assertTrue(sent["ephemeral"])
        directory = sent["view"]
        self.assertTrue(directory.previous.disabled)
        links = sent["embed"].description
        while not directory.next_page.disabled:
            await directory.next_page.callback(interaction)
            links += interaction.response.edit_message.await_args.kwargs["embed"].description
        self.assertNotIn("Invisible", links)
        self.assertEqual(links.count("https://"), 47)
        await directory.previous.callback(interaction)
        self.assertFalse(directory.next_page.disabled)

    async def test_oversized_compact_roster_still_keeps_every_main(self):
        entries = [row(i, f"Test Name{i:03}", raider=True) for i in range(150)]
        count, pages = v2.public_pages(entries)
        self.assertEqual(count, 150)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(sum(map(v2._units, p)) <= v2.PUBLIC_TEXT_LIMIT for p in pages))
        self.assertEqual(str(pages).count("(Raider)"), 150)
        for entry in entries:
            self.assertEqual(str(pages).count(entry["name"]), 1)

    async def test_reuses_application_logo_without_creating_duplicate(self):
        logo = SimpleNamespace(name="hyped_roster_logo")
        bot = SimpleNamespace(application_id=123, fetch_application_emojis=AsyncMock(return_value=[logo]),
                              create_application_emoji=AsyncMock())
        cog = hub.CharacterHub(bot)
        self.assertEqual(await cog.get_public_logo_markup(), str(logo))
        self.assertEqual(await cog.get_public_logo_markup(), str(logo))
        bot.fetch_application_emojis.assert_awaited_once()
        bot.create_application_emoji.assert_not_awaited()
