"""Components V2 daily roll and all-time coin leaderboard."""
from datetime import date
from io import BytesIO

import discord

from hyped_ogre.core.emojis import option_emoji, roll_dice_emoji

COIN_IMAGE = "https://i.vgy.me/agW53e.png"
SUNDAY_DICE_IMAGE = "https://imagizer.imageshack.com/img924/9212/xkmy2Y.png"
WEEKDAY_DICE_IMAGE = "https://imagizer.imageshack.com/img923/9120/KmjqUP.png"
LEDGER_IMAGE = "https://i.vgy.me/n5T2kU.png"
GOLD = 0xD19A3B
LEDGER_TEXT_LIMIT = 4000


class DailyRollPanel(discord.ui.LayoutView):
    def __init__(self, *, day, winner_text, tagline, on_roll, on_leaderboard,
                 on_stats, top_five=(), coin_emoji="gold coin", ogre_id=0,
                 preview=False, on_gamble=None):
        super().__init__(timeout=60 if preview else None)
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "## Hyped Rolls · Daily Reset\n"
                    f"**{tagline}**\n\n"
                    "One roll per day. Ogre give coin to highest."
                ),
                accessory=discord.ui.Thumbnail(
                    SUNDAY_DICE_IMAGE if date.fromisoformat(day).weekday() == 6 else WEEKDAY_DICE_IMAGE,
                    description="Hyped dice",
                ),
            ),
            discord.ui.TextDisplay(
                "\n\n\n## Ogre's Ledger\n"
                + ("\n".join(
                    f"<@{ogre_id if row['user_id'] == 0 and ogre_id else row['user_id']}> · **{row['coins']}** "
                    + coin_emoji
                    for row in list(top_five)[:5]
                ) or "No gold coins awarded yet.")
            ),
            accent_color=GOLD,
        ))
        controls = discord.ui.ActionRow()
        actions = [
            ("Roll", "hyped_ogre_daily_roll_v2", on_roll),
            ("Leaderboard", "hyped_ogre_coin_leaderboard", on_leaderboard),
            ("My stats", "hyped_ogre_roll_stats", on_stats),
        ]
        if on_gamble is not None:
            actions.insert(1, ("Gamble", "hyped_ogre_coin_gamble_v1", on_gamble))
        for label, custom_id, callback in actions:
            button = discord.ui.Button(
                label=label, custom_id=custom_id,
                emoji=(roll_dice_emoji(date.fromisoformat(day)) if label == "Roll" else
                       option_emoji("ogrecoin") if label == "Gamble" else None),
                style=(discord.ButtonStyle.success if label == "Roll" else
                       discord.ButtonStyle.danger if label == "Gamble" else
                       discord.ButtonStyle.secondary),
                disabled=preview,
            )
            button.callback = callback
            controls.add_item(button)
        self.add_item(controls)


class CoinLeaderboard(discord.ui.LayoutView):
    """One static Ledger. No requester-specific controls to expire after posting."""

    def __init__(self, rows, *, coin_emoji="gold coin", ogre_id=0, guild=None):
        super().__init__(timeout=None)
        self.files = []
        entries = [(r["user_id"] or ogre_id, r["coins"]) for r in rows]
        total = sum(coins for _, coins in entries)
        header = "## Ogre's Ledger\n"
        footer = f"\n\n-# Ogre give out {total} {'coin' if total == 1 else 'coins'}."
        lines = [f"<@{uid}> · **{coins}** {coin_emoji}" for uid, coins in entries]
        body = "\n".join(lines) or "No gold coins awarded yet. First award at midnight UK time."

        if len(header + body + footer) > LEDGER_TEXT_LIMIT:
            # Keep all mentions and balances inline before resorting to a file.
            body = "\n".join(f"<@{uid}> · **{coins}**" for uid, coins in entries)
        if len(header + body + footer) > LEDGER_TEXT_LIMIT:
            body = "\n".join(lines[:10]) + f"\n-# Top 10 of {len(entries)}. Full standings attached."
            standings = ["Coins    Member"]
            for uid, coins in entries:
                member = guild.get_member(uid) if guild else None
                name = member.display_name if member else str(uid)
                standings.append(f"{coins:>5}    {name}")
            data = BytesIO("\n".join(standings).encode("utf-8"))
            self.files.append(discord.File(data, filename="ogres-ledger.txt"))

        card = discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay(header + body + footer),
                accessory=discord.ui.Thumbnail(LEDGER_IMAGE, description="Ogre's Ledger"),
            ),
            accent_color=GOLD,
        )
        for file in self.files:
            card.add_item(discord.ui.File(file))
        self.add_item(card)
