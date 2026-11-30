"""Regressions for compact pinned professions V2 and 15-minute API refresh."""
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hyped_ogre.features.characters import crafting, armory
from hyped_ogre.features.characters import professions_channel as p


class ProfessionsV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "guild.db")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executescript("""
                CREATE TABLE characters (
                  character_id INTEGER PRIMARY KEY, discord_id INTEGER,
                  name TEXT, is_main INTEGER, roster_visible INTEGER);
                CREATE TABLE character_board_overrides (
                  character_id INTEGER PRIMARY KEY, hidden INTEGER);
            """)
            con.executemany("INSERT INTO characters VALUES (?,?,?,?,?)", [
                (1, 1, "First Crafter", 1, 1),
                (2, 2, "Second Crafter", 1, 1),
            ])
        crafting.initialise(self.path)
        armory.initialise(self.path)

    def test_verified_artisan_count_not_profession_skill_orders_crafters(self):
        crafting.save_catalog(self.path, [
            {"id": 17187, "name": "Transmute: Arcanite",
             "profession": "Alchemy", "skill_required": 275},
        ])
        crafting.save_profile(self.path, 1, {
            "primaries": [{
                "profession": {"name": "Alchemy"},
                "skill_points": 275,
                "known_recipes": [{"id": 17187, "name": "Transmute: Arcanite"}],
            }],
            "secondaries": [],
        })
        crafting.save_profile(self.path, 2, {
            "primaries": [{
                "profession": {"name": "Alchemy"},
                "skill_points": 300,
                "known_recipes": [],
            }],
            "secondaries": [],
        })
        people = crafting.board_rows(self.path)["Alchemy"]
        self.assertEqual(people[0]["name"], "First Crafter")
        self.assertEqual(people[0]["artisan_count"], 1)
        self.assertEqual(people[1]["artisan_count"], 0)
        self.assertNotIn("featured_count", people[0])

    def test_artisan_counts_rank_three_contacts_with_total_recipe_counts(self):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executemany("INSERT INTO characters VALUES (?,?,?,?,?)", [
                (3, 3, "Third Crafter", 1, 1),
                (4, 4, "Fourth Crafter", 1, 1),
            ])
        crafting.save_catalog(self.path, [
            {"id": 80001, "name": "Artisan Brew A",
             "profession": "Alchemy", "skill_required": 300},
            {"id": 80002, "name": "Artisan Brew B",
             "profession": "Alchemy", "skill_required": 300},
            {"id": 80003, "name": "Alchemy Laboratory",
             "profession": "Alchemy"},  # Guide whitelist
            {"id": 80004, "name": "Regular Potion",
             "profession": "Alchemy", "skill_required": 250},
            {"id": 80005, "name": "Other Potion",
             "profession": "Alchemy", "skill_required": 275},
        ])
        def payload(known, skill):
            return {"primaries": [{
                "profession": {"name": "Alchemy"},
                "skill_points": skill,
                "known_recipes": [
                    {"id": ident, "name": {
                        80001: "Artisan Brew A", 80002: "Artisan Brew B",
                        80003: "Alchemy Laboratory",
                        80004: "Regular Potion", 80005: "Other Potion",
                    }[ident]} for ident in known
                ],
            }], "secondaries": []}
        for ident, recipes, skill in [
            (1, [80001, 80002, 80003], 300),
            (2, [80001], 325),
            (3, [80004, 80005], 350),
            (4, [], 350),
        ]:
            crafting.save_profile(self.path, ident, payload(recipes, skill))
        people = crafting.board_rows(self.path)["Alchemy"]
        self.assertEqual(
            [r["name"] for r in people[:3]],
            ["First Crafter", "Third Crafter", "Second Crafter"],
        )
        self.assertEqual([r["artisan_count"] for r in people], [3, 2, 1, 0])
        view = p.ProfessionsV2({"Alchemy": people},
                                SimpleNamespace(emojis=[]))
        text = self.content(view)
        self.assertIn("- **First Crafter** · <@1> - 300 skill, 3 recipes", text)
        self.assertIn("- **Third Crafter** · <@3> - 350 skill, 2 recipes", text)
        self.assertIn("- **Second Crafter** · <@2> - 325 skill, 1 recipe", text)
        self.assertLess(text.index("**First Crafter**"), text.index("**Third Crafter**"))
        self.assertLess(text.index("**Third Crafter**"), text.index("**Second Crafter**"))
        self.assertNotIn("**Fourth Crafter**", text)
        self.assertNotIn("Artisan recipe", text)

    def test_unverified_and_zero_recipe_crafters_have_distinct_counts(self):
        sample = [
            {"name": "WoWSims-only", "skill": 350, "discord_id": 1,
             "recipe_count": -1, "artisan_count": None},
            {"name": "Verified zero", "skill": 300, "discord_id": 2,
             "recipe_count": 0, "artisan_count": 0},
        ]
        board = p.ProfessionsV2({"Blacksmithing": sample},
                                SimpleNamespace(emojis=[]))
        contents = self.content(board)
        self.assertIn("- **WoWSims-only** · <@1> - 350 skill, recipes unverified", contents)
        self.assertIn("- **Verified zero** · <@2> - 300 skill, 0 recipes", contents)
        self.assertNotIn("Artisan recipe", contents)
        self.assertNotIn("350 skill, 0 recipes", contents)

    def test_only_three_distinct_registered_discord_members(self):
        candidates = [
            {"name": "Unregistered", "discord_id": None, "artisan_count": 100},
            {"name": "a", "discord_id": 10, "artisan_count": 12},
            {"name": "a-alt", "discord_id": 10, "artisan_count": 11},
            {"name": "b", "discord_id": 20, "artisan_count": 9},
            {"name": "c", "discord_id": 30, "artisan_count": 8},
            {"name": "d", "discord_id": 40, "artisan_count": 7},
        ]
        selected = p.featured_selection("Alchemy", candidates)
        self.assertEqual([r["name"] for r in selected], ["a", "b", "c"])
        contents = self.content(p.ProfessionsV2(
            {"Alchemy": candidates}, SimpleNamespace(emojis=[])))
        self.assertIn("**Alchemy (4)**", contents)
        self.assertNotIn("Unregistered", contents)
        self.assertNotIn("a-alt", contents)
        self.assertNotIn("**d**", contents)

    def test_leadership_role_prioritises_contacts_in_each_profession(self):
        guild = SimpleNamespace(
            emojis=[],
            get_role=lambda role_id: SimpleNamespace(
                members=[SimpleNamespace(id=40)]
            ) if role_id == p.LEADERSHIP_ROLE_ID else None,
        )
        people = [
            {"name": "First", "discord_id": 10, "artisan_count": 20},
            {"name": "Second", "discord_id": 20, "artisan_count": 15},
            {"name": "Third", "discord_id": 30, "artisan_count": 10},
            {"name": "Fu Ming", "discord_id": 40, "artisan_count": 0},
        ]
        for profession in ("Enchanting", "Tailoring"):
            contents = self.content(p.ProfessionsV2({profession: people}, guild))
            self.assertLess(contents.index("**Fu Ming**"), contents.index("**First**"))
            self.assertLess(contents.index("**First**"), contents.index("**Second**"))
            self.assertNotIn("**Third**", contents)
            self.assertNotIn("Artisan recipe", contents)
        self.assertEqual(
            [r["name"] for r in p.featured_selection("Enchanting", people, {20, 40})],
            ["Second", "Fu Ming", "First"],
        )

    def test_header_prompt_and_crafter_discord_handles(self):
        guild = SimpleNamespace(emojis=[])
        grouped = {"Alchemy": [
            {"name": "Character One", "skill": 300, "discord_id": 123456789},
            {"name": "Character Two", "skill": 299, "discord_id": None},
        ]}
        view = p.ProfessionsV2(grouped, guild, updated_at=1795460000)
        blocks = [
            getattr(component, "content", "")
            for child in view.children
            for component in getattr(child, "children", [])
        ]
        # Header is displayed in the Section rather than the container's
        # standalone text elements.
        section = next(
            component for child in view.children
            for component in getattr(child, "children", [])
            if isinstance(component, p.discord.ui.Section)
        )
        header = section.children[0].content
        self.assertIn("## <Hyped> Guild Crafters", header)
        self.assertIn(
            'Ask Ogre, "Who can enchant Crusader?", '
            '"Who can make Devilsaur Gauntlets?"', header
        )
        self.assertEqual(
            sum("Ask Ogre" in item for item in blocks), 0
        )
        roster = "\\n".join(blocks)
        self.assertIn("**Character One** · <@123456789>", roster)
        self.assertNotIn("Character Two", roster)
        self.assertNotIn("Artisan recipe", roster)
        self.assertNotIn("<@None>", roster)

    def test_v2_footer_timestamp_and_exact_top_three(self):
        guild = SimpleNamespace(emojis=[])
        grouped = {"Alchemy": [
            {"name": f"Crafter {number}", "skill": 300,
             "discord_id": number}
            for number in range(1, 7)
        ]}
        view = p.ProfessionsV2(grouped, guild, updated_at=1795460000)
        contents = "\n".join(
            getattr(component, "content", "")
            for child in view.children
            for component in getattr(child, "children", [])
        )
        self.assertIn(
            "Last updated: <t:1795460000:f> · <t:1795460000:R>",
            contents,
        )
        for name in ("Crafter 1", "Crafter 2", "Crafter 3"):
            self.assertIn(name, contents)
        for name in ("Crafter 4", "Crafter 5", "Crafter 6"):
            self.assertNotIn(name, contents)

    def test_v2_removes_secondary_and_extra_instructions(self):
        guild = SimpleNamespace(emojis=[])
        grouped = {
            "Cooking": [{"name": "Cook", "skill": 300}],
            "Mining": [{"name": "Miner", "skill": 300}],
            "Alchemy": [{"name": "Alchemist", "skill": 300, "discord_id": 1}],
        }
        view = p.ProfessionsV2(grouped, guild)
        self.assertIsInstance(view, p.discord.ui.LayoutView)
        contents = "\n".join(
            getattr(component, "content", "")
            for child in view.children
            for component in getattr(child, "children", [])
        )
        self.assertIn("Primary professions", contents)
        self.assertIn("Gathering", contents)
        self.assertNotIn("Requested recipes with no guild crafter:", contents)
        self.assertNotIn("New recipes", contents)
        # The example moved into the header Section.
        self.assertNotIn("Ask Ogre", contents)
        self.assertNotIn("Secondary professions", contents)
        self.assertNotIn("Cook", contents)
        self.assertNotIn("featured", contents)
        self.assertNotIn("Private pilot", contents)
        self.assertNotIn("Skill 200+", contents)

    @staticmethod
    def content(view):
        return "\n".join(
            getattr(component, "content", "")
            for child in view.children
            for component in getattr(child, "children", [])
        )

    def test_new_recipe_feed_is_gone_and_targeted_heading_exists(self):
        guild = SimpleNamespace(emojis=[])
        main = self.content(p.ProfessionsV2({}, guild))
        self.assertNotIn("Requested recipes with no guild crafter:", main)
        view = p.RequestedRecipesV2([], guild)
        contents = self.content(view)
        self.assertIn("Requested recipes with no guild crafter:", contents)
        self.assertNotIn("New recipes", contents)
        self.assertNotIn("Newly learned Artisan recipes", contents)
        self.assertIn("Ogre's still checking the recipe book", contents)

    def test_wanted_ten_items_render_with_wowhead_links_and_no_eleventh(self):
        from urllib.parse import quote
        wanted = [
            {"name": f"Wanted Pattern {i}", "requesters": 2 if i == 1 else 0}
            for i in range(1, 22)
        ]
        view = p.RequestedRecipesV2(wanted, SimpleNamespace(emojis=[]))
        contents = self.content(view)
        self.assertIn("### Requested recipes with no guild crafter:", contents)
        for i in range(1, 11):
            self.assertIn(f"Wanted Pattern {i}", contents)
            self.assertIn(
                "https://www.wowhead.com/forever/search?q="
                + quote(f"Wanted Pattern {i}", safe=""), contents,
            )
        self.assertNotIn("Wanted Pattern 11", contents)
        self.assertNotIn("Guild requests first", contents)
        self.assertIn("2 asking", contents)
        self.assertLessEqual(view.content_length(), 4000)

    def test_gathering_compact_counts_uses_uploaded_emoji_identifiers(self):
        grouped = {
            "Herbalism": [
                {"name": "Herbalist", "skill": 300},
                {"name": "Herbalist Two", "skill": 250},
            ],
            "Mining": [{"name": "Miner", "skill": 300}],
            "Skinning": [{"name": "Skinner", "skill": 300}] * 3,
        }
        view = p.ProfessionsV2(grouped, SimpleNamespace(emojis=[]))
        contents = self.content(view)
        self.assertIn("### Gathering", contents)
        for line in (
            "<:herbalism:1574519484604088411> Herbalism (2)",
            "<:mining:1574519523355140107> Mining (1)",
            "<:skinning:1574519544943214592> Skinning (3)",
        ):
            self.assertIn(line, contents)
        self.assertNotIn("Herbalist Two", contents)
        self.assertNotIn("Miner · 300 skill", contents)
        self.assertNotIn("Skinner · 300 skill", contents)
        self.assertNotIn("New recipes", contents)

    def test_ten_linked_targets_and_crafters_fit_the_board(self):
        grouped = {
            profession: [{
                "name": f"{profession} Character With Long Player Name {i}",
                "discord_id": 10**17 + i,
                "skill": 300,
            } for i in range(1, 4)]
            for profession in crafting.CRAFTING_PROFESSIONS
        }
        wanted = [
            {"name": f"Enchant Weapon - Sought After Raid Recipe Number {i:02d}",
             "requesters": 1 if i == 1 else 0}
            for i in range(1, 21)
        ]
        view = p.ProfessionsV2(
            grouped, SimpleNamespace(emojis=[]),
        )
        contents = self.content(view)
        requested = p.RequestedRecipesV2(wanted, SimpleNamespace(emojis=[]))
        self.assertIn("Enchant Weapon - Sought After Raid Recipe Number 10", self.content(requested))
        self.assertLessEqual(requested.content_length(), 4000)
        for people in grouped.values():
            for person in people:
                self.assertIn(person["name"], contents)
        self.assertIn("### Primary professions", contents)
        self.assertIn("### Gathering", contents)
        self.assertLessEqual(view.content_length(), 4000)

    def test_updates_note_emoji_reused_for_targeted_section(self):
        class TestEmoji:
            name = "updates_note"
            def __str__(self):
                return "<:updates_note:123456>"
        guild = SimpleNamespace(emojis=[TestEmoji()])
        view = p.RequestedRecipesV2([], guild)
        contents = self.content(view)
        self.assertIn("### <:updates_note:123456> Requested recipes with no guild crafter:",
                      contents)
        self.assertNotIn("New recipes", contents)

    def test_tailoring_icon_alias_and_no_fake_emoji(self):
        self.assertEqual(
            p.profession_emoji(SimpleNamespace(emojis=[]), "Tailoring"), ""
        )

    def test_crafting_refresh_is_stale_after_fifteen_minutes(self):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute(
                "INSERT INTO character_armory_cache "
                "(character_id,character_name,level,updated_at) "
                "VALUES (1,'First Crafter',60,1000)")
        crafting.save_profile(self.path, 1, {
            "primaries": [{"profession": {"name": "Alchemy"},
                           "skill_points": 300, "known_recipes": []}],
        })
        self.assertNotIn(
            (1, "First Crafter"),
            armory.candidates(self.path, now=1100, for_crafting=True),
        )
        self.assertIn(
            (1, "First Crafter"),
            armory.candidates(self.path, now=1901, for_crafting=True),
        )


if __name__ == "__main__":
    unittest.main()
