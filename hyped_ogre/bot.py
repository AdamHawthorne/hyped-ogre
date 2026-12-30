# -----------------------------------------
# Hyped Ogre – daily roll Discord bot for the Hyped community
# Derived from RollF by hegernat/plutonium87
# Original source: https://github.com/hegernat/rollf-bot
# Copyright (c) 2026 hegernat/plutonium87
# Modifications Copyright (c) 2026 AdamHawthorne
# Licensed under the MIT License. See LICENSE.
# -----------------------------------------

import threading
import aiohttp
import asyncio
import sqlite3
import secrets
import time
import csv
import re
import io
import os
import discord
from cogs.forever_role import ForeverRoleView, ForeverRoleV2Panel
from cogs.flameboard import FlameboardEvents
from cogs.roll_reactions import RollReactions
from cogs.roll_coins import (
    UK, ensure_coin_schema, settle_completed_days, coin_total, day_award,
    coin_standings, award_missing_day, claim_public_coin_leaderboard,
    release_public_coin_leaderboard, daily_coin_prize,
)
from cogs.roll_panels import DailyRollPanel, CoinLeaderboard
from cogs.roll_gamble import gamble_once, GambleError
from hyped_ogre.features.rolls.ogre_events import (
    previous_day_ogre_won, reserve_ogre_event, register_drop,
    claim_drop, is_unclaimed_drop,
)
from hyped_ogre.features.rolls.returned_coin import return_coin
from hyped_ogre.features.rolls.scoring import reconcile_scores
from hyped_ogre.features.rolls.crown import eligible_lucky_gamer
from cogs.ogre_voice import pick as ogre_say
from hyped_ogre.features.startup_greeting import StartupGreeting
from cogs.emojis import markup as guild_emoji, roll_dice_markup, roll_dice_emoji
import logging
import json
import hmac
import hashlib
from logging.handlers import TimedRotatingFileHandler
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from aiohttp import web


# ---------------- CONFIG ----------------

load_dotenv()

TZ = ZoneInfo(os.getenv("BOT_TIMEZONE", "Europe/London"))
BOT_NAME = os.getenv("BOT_NAME", "Hyped Ogre")
DB_PATH = os.getenv("DB_PATH", "bot.db")

HYPED_GUILD_ID = int(os.getenv("HYPED_GUILD_ID", "0"))
ROLL_CHANNEL_ID = int(os.getenv("ROLL_CHANNEL_ID", "0"))
HIGH_ROLLER_ROLE_ID = int(os.getenv("HIGH_ROLLER_ROLE_ID", "0"))
FOREVER_ROLE_ID = int(os.getenv("FOREVER_ROLE_ID", "0"))
FLAMEBOARD_CHANNEL_ID = int(os.getenv("FLAMEBOARD_CHANNEL_ID", "0"))
FLAMEBOARD_THRESHOLD = int(os.getenv("FLAMEBOARD_THRESHOLD", "3"))
FLAMEBOARD_CAST_URL = "https://i.vgy.me/nS4L0z.png"

BOTLIST_COMMANDS = [
    {"command": "roll", "description": "Roll your daily number (1–100)"},
    {"command": "leaderboard", "description": "View the server gold coin leaderboard"},
    {"command": "stats", "description": "View detailed statistics"},
    {"command": "setchannel", "description": "Set the channel for daily bot rolls"},
    {"command": "help", "description": "Show setup instructions"}
]

ENABLE_COMMAND_LOGGING = (
    os.getenv("ENABLE_COMMAND_LOGGING", "false").lower()
    == "true"
)
LOG_RETENTION_DAYS = 30
DAILY_ROLL_TASK = None
CROWN_RESET_TASK = None
DAILY_POST_TASK = None
SUNDAY_BONUS_TASK = None
DAILY_POST_LOCK = asyncio.Lock()
# Serialise reaction updates so the same source cannot be posted twice concurrently.
FLAMEBOARD_SYNC_LOCK = asyncio.Lock()

VOTE_COLORS = [
    (255, 255, 204),  # Pale Yellow
    (255, 204, 255),  # Pale Pink
    (204, 153, 255),  # Purple
    (204, 204, 255),  # Lavender
    (153, 204, 255),  # Blue
    (204, 255, 255),  # Cyan
    (153, 255, 204),  # Mint Green
    (204, 255, 204),  # Pale Green
    (204, 255, 153),  # Lime
]

# ---------------- ADMIN ----------------

ADMIN_MODE = os.getenv("ADMIN_MODE") == "true"
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
ADMIN_GUILD_ID = int(os.getenv("ADMIN_GUILD_ID", "0"))
TOKEN = os.getenv("DISCORD_TOKEN")
BOTLIST_TOKEN = os.getenv("BOTLIST_TOKEN")
TOPGG_TOKEN = os.getenv("TOPGG_TOKEN")
TOPGG_WEBHOOK_SECRET = os.getenv("TOPGG_WEBHOOK_SECRET")

ONBOARDING_TEXT = (
    "**Hyped Ogre is ready.**\n\n"
    "Use `/roll` once per day, `/leaderboard` for gold coins, "
    "and `/stats` for your roll history."
)

# ---------------- DB ----------------

async def post_bot_stats():

    guild_count = len(bot.guilds)
    bot_id = bot.user.id

    async with aiohttp.ClientSession() as session:

        if BOTLIST_TOKEN:
            try:
                async with session.post(
                    f"https://discordbotlist.com/api/v1/bots/{bot_id}/stats",
                    json={"guilds": guild_count},
                    headers={"Authorization": BOTLIST_TOKEN},
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    await resp.read()
            except Exception:
                log_error("BOTLIST STATS UPDATE FAILED")

        if TOPGG_TOKEN:
            try:
                async with session.post(
                    f"https://top.gg/api/bots/{bot_id}/stats",
                    json={"server_count": guild_count},
                    headers={"Authorization": TOPGG_TOKEN},
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    await resp.read()
            except Exception:
                log_error("TOPGG STATS UPDATE FAILED")

async def post_botlist_commands():

    if not BOTLIST_TOKEN:
        return

    bot_id = bot.user.id

    async with aiohttp.ClientSession() as session:
        try:
            async with session.post(
                f"https://discordbotlist.com/api/v1/bots/{bot_id}/commands",
                json=BOTLIST_COMMANDS,
                headers={"Authorization": BOTLIST_TOKEN},
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                await resp.read()
        except Exception:
            log_error(
                "BOTLIST COMMAND UPDATE FAILED"
            )

async def topgg_webhook(request):

    raw_body = await request.text()

    signature = request.headers.get("X-Topgg-Signature")

    if not TOPGG_WEBHOOK_SECRET:
        log_error("TOPGG_WEBHOOK_SECRET is missing")
        return web.Response(
            status=500,
            text="Server configuration error"
        )

    if not signature:
        log_event("TOPGG MISSING SIGNATURE")
        return web.Response(
            status=401,
            text="Unauthorized"
        )

    try:
        parts = dict(
            item.split("=", 1)
            for item in signature.split(",")
        )

        timestamp = parts["t"]
        received_sig = parts["v1"]

    except Exception:
        log_event("TOPGG BAD SIGNATURE HEADER")
        return web.Response(
            status=401,
            text="Unauthorized"
        )

    expected_sig = hmac.new(
        TOPGG_WEBHOOK_SECRET.encode(),
        f"{timestamp}.{raw_body}".encode(),
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_sig, received_sig):
        log_event(
            f"TOPGG INVALID SIGNATURE ip={request.remote}"
        )
        return web.Response(
            status=401,
            text="Unauthorized"
        )

    if abs(time.time() - int(timestamp)) > 300:
        log_event(f"TOPGG EXPIRED SIGNATURE ip={request.remote}")
        return web.Response(
           status=401,
           text="Unauthorized"
        )

    data = json.loads(raw_body)

    event_type = data.get("type")

    if event_type == "webhook.test":
        return web.Response(text="OK")

    if event_type != "vote.create":
        log_event(f"TOPGG UNKNOWN EVENT {event_type}")
        return web.Response(text="OK")

    user_id = int(data["data"]["user"]["platform_id"])

    expires = (
        datetime.fromisoformat(
            data["data"]["expires_at"]
        ) + timedelta(hours=12)
    )

    valid_until = int(expires.timestamp())

    with db() as con:

        old = con.execute("""
            SELECT color_index
            FROM topgg_votes
            WHERE user_id = ?
        """, (user_id,)).fetchone()

        old_index = old["color_index"] if old else None

        available = list(range(len(VOTE_COLORS)))

        if old_index is not None and old_index in available:
            available.remove(old_index)

        color_index = secrets.choice(available)

        con.execute("""
            INSERT INTO topgg_votes
                (user_id, valid_until, color_index)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET
                valid_until=excluded.valid_until,
                color_index=excluded.color_index
        """, (user_id, valid_until, color_index))

    log_event(f"TOPGG VOTE user={user_id} color={color_index}")

    return web.Response(text="OK")

WEBHOOK_RUNNER = None

async def start_webhook():
    global WEBHOOK_RUNNER
    if WEBHOOK_RUNNER is not None:
        return
    app = web.Application()

    async def remove_server_header(request, response):
        response.headers.pop("Server", None)

    app.on_response_prepare.append(remove_server_header)
    if os.getenv("HYPED_SYNC_ENABLED") == "true":
        from hyped_ogre.features.guild_sync import register_route
        register_route(app, bot)

    if os.getenv("ENABLE_WEBHOOK") == "true":
        app.router.add_post("/topgg", topgg_webhook)

    app.router.add_get(
        "/privacy",
        lambda request: web.FileResponse("web/privacy.html")
    )

    app.router.add_get(
        "/terms",
        lambda request: web.FileResponse("web/terms.html")
    )

    app.router.add_get(
        "/static/rollf.css",
        lambda request: web.FileResponse("web/rollf.css")
    )

    runner = web.AppRunner(app)

    await runner.setup()

    site = web.TCPSite(
        runner,
        "0.0.0.0",
        8080
    )

    await site.start()
    WEBHOOK_RUNNER = runner

def ensure_schema():

    with db() as con:

        # Upstream RollF deployments may already have these tables in bot.db.
        # Creating them here makes a fresh clone safe to start from an empty DB.
        con.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS rolls (
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            value INTEGER NOT NULL,
            rolled_at INTEGER NOT NULL,
            actor_type TEXT NOT NULL,
            roll_date TEXT
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS guild_channels (
            guild_id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            set_at INTEGER NOT NULL
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS guild_meta (
            guild_id INTEGER PRIMARY KEY,
            onboarding_sent INTEGER NOT NULL DEFAULT 0
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS crown_state (
            guild_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            score INTEGER NOT NULL,
            roll_date TEXT NOT NULL
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS daily_reset_posts (
            roll_date TEXT PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS flameboard_posts (
            source_message_id INTEGER PRIMARY KEY,
            source_channel_id INTEGER NOT NULL,
            flameboard_message_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        )
        """)

        cols = con.execute("PRAGMA table_info(rolls)").fetchall()
        names = {c[1] for c in cols}

        if "roll_date" not in names:
            con.execute("ALTER TABLE rolls ADD COLUMN roll_date TEXT")

        con.execute("""
        UPDATE rolls
        SET roll_date = date(rolled_at, 'unixepoch')
        WHERE roll_date IS NULL
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS daily_scores (
            user_id INTEGER,
            roll_date TEXT,
            score INTEGER NOT NULL,
            rolls INTEGER NOT NULL,
            PRIMARY KEY(user_id, roll_date)
        )
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS topgg_votes (
            user_id INTEGER PRIMARY KEY,
            valid_until INTEGER NOT NULL,
            color_index INTEGER NOT NULL
        )
        """)

        count = con.execute(
            "SELECT COUNT(*) FROM daily_scores"
        ).fetchone()[0]

        if count == 0:
            con.execute("""
            INSERT INTO daily_scores (user_id, roll_date, score, rolls)
            SELECT
                user_id,
                roll_date,
                SUM(value),
                COUNT(*)
            FROM rolls
            WHERE actor_type = 'user'
              AND roll_date IS NOT NULL
            GROUP BY user_id, roll_date
            """)

_local = threading.local()

def db():
    con = getattr(_local, "con", None)

    if con is None:
        con = sqlite3.connect(
            DB_PATH,
            timeout=30,
            isolation_level=None
        )
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA temp_store=MEMORY")
        con.execute("PRAGMA foreign_keys=ON")
        _local.con = con

    return con

def ensure_indexes():
    with db() as con:

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_guild_channels_guild
        ON guild_channels(guild_id)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_guild_channels_channel
        ON guild_channels(channel_id)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_actor_date
        ON rolls(actor_type, roll_date)
        """)

        con.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_one_roll_per_day
        ON rolls(user_id, roll_date)
        WHERE actor_type='user'
        """)
        con.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_one_gamble_roll_per_day
        ON rolls(user_id, roll_date)
        WHERE actor_type='gamble'
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_daily_scores_date
        ON daily_scores(roll_date)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_actor_time_user
        ON rolls(actor_type, rolled_at, user_id)
        """)

        con.execute("""
        CREATE TABLE IF NOT EXISTS user_scores (
            user_id INTEGER PRIMARY KEY,
            score INTEGER NOT NULL DEFAULT 0,
            rolls INTEGER NOT NULL DEFAULT 0,
            best INTEGER NOT NULL DEFAULT 0
        )
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_scores_score
        ON user_scores(score DESC)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_user_time
        ON rolls(user_id, rolled_at)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_time
        ON rolls(rolled_at)
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_user_period
        ON rolls(rolled_at, user_id)
        WHERE actor_type='user'
        """)

        con.execute("""
        CREATE INDEX IF NOT EXISTS idx_rolls_user_date
        ON rolls(user_id, roll_date)
        WHERE actor_type='user'
        """)

        count = con.execute("SELECT COUNT(*) FROM user_scores").fetchone()[0]

        if count == 0:
            con.execute("""
            INSERT INTO user_scores (user_id, score, rolls, best)
            SELECT
                user_id,
                SUM(value),
                COUNT(*),
                MAX(value)
            FROM rolls
            WHERE actor_type = 'user'
            GROUP BY user_id
            """)

            print("Backfilled user_scores from rolls table")

        # Restore competitive highs from existing saved gamble rolls. This
        # repairs today's Sley-style 7→85 without rolling again or touching
        # any coin stake, award, or individual roll row.
        reconcile_scores(con)


def today_range():
    now = datetime.now(TZ)
    start = datetime(now.year, now.month, now.day, tzinfo=TZ)
    end = start + timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())

def bot_rolled_today():
    start, end = today_range()
    with db() as con:
        cur = con.execute(
            """SELECT 1 FROM rolls
               WHERE actor_type='bot'
               AND rolled_at >= ? AND rolled_at < ?
               LIMIT 1""",
            (start, end)
        )
        return cur.fetchone() is not None

def upsert_user(user_id: int, username: str):
    now = int(time.time())
    with db() as con:
        con.execute(
            """
            INSERT INTO users (user_id, username, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET
                username = excluded.username,
                updated_at = excluded.updated_at
            """,
            (user_id, username, now)
        )

def insert_roll(user_id, username, value, actor_type, *, timestamp=None):

    ts = int(time.time()) if timestamp is None else int(timestamp)
    roll_date = datetime.fromtimestamp(ts, TZ).date().isoformat()
    con = db()

    # db() uses autocommit for the long-lived connection. A savepoint makes the
    # canonical roll and its derived score rows all-or-nothing without changing
    # the connection mode used elsewhere in the bot.
    con.execute("SAVEPOINT insert_roll")
    try:
        if actor_type == "bot":
            # One atomic write per UK day, even across task restarts.
            day_start = int(datetime.combine(datetime.fromtimestamp(ts, TZ).date(),
                                             datetime.min.time(), TZ).timestamp())
            next_day = datetime.fromtimestamp(ts, TZ).date() + timedelta(days=1)
            day_end = int(datetime.combine(next_day, datetime.min.time(), TZ).timestamp())
            inserted = con.execute(
                """INSERT INTO rolls (user_id, username, value, rolled_at, actor_type, roll_date)
                   SELECT ?, ?, ?, ?, ?, ?
                   WHERE NOT EXISTS (
                       SELECT 1 FROM rolls WHERE actor_type='bot'
                       AND rolled_at >= ? AND rolled_at < ?
                   )""",
                (user_id, username, value, ts, actor_type, roll_date, day_start, day_end),
            )
            if inserted.rowcount != 1:
                con.execute("ROLLBACK TO insert_roll")
                con.execute("RELEASE insert_roll")
                return False
        else:
            try:
                con.execute(
                    """INSERT INTO rolls (user_id, username, value, rolled_at, actor_type, roll_date)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (user_id, username, value, ts, actor_type, roll_date),
                )
            except sqlite3.IntegrityError:
                # The one-roll-per-day index rejected a duplicate. Do not touch
                # either aggregate table.
                con.execute("ROLLBACK TO insert_roll")
                con.execute("RELEASE insert_roll")
                return False

        # A higher gamble upgrades the *same* day's competitive result.
        # The free roll remains the one counted participation event. The
        # upgrade and the saved roll share the same transaction/savepoint.
        if actor_type == 'gamble':
            current = con.execute(
                "SELECT score FROM daily_scores WHERE user_id=? AND roll_date=?",
                (user_id, roll_date),
            ).fetchone()
            if current is None:
                raise sqlite3.IntegrityError(
                    "Gamble cannot update an absent daily free-roll score."
                )
            improvement = max(0, value - current[0])
            if improvement:
                con.execute(
                    "UPDATE daily_scores SET score=? "
                    "WHERE user_id=? AND roll_date=?",
                    (value, user_id, roll_date),
                )
                con.execute(
                    "UPDATE user_scores SET score=score+?, best=MAX(best, ?) "
                    "WHERE user_id=?",
                    (improvement, value, user_id),
                )
        if actor_type == 'user':
            con.execute("""
            INSERT INTO user_scores (user_id, score, rolls, best)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                score = score + excluded.score,
                rolls = rolls + 1,
                best = MAX(best, excluded.best)
            """, (user_id, value, value))

            con.execute("""
            INSERT INTO daily_scores (user_id, roll_date, score, rolls)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id, roll_date) DO UPDATE SET
                score = score + excluded.score,
                rolls = rolls + 1
            """, (user_id, roll_date, value))
    except Exception:
        # A failure after the canonical insert must never leave a saved roll
        # without its matching counters (or vice versa).
        con.execute("ROLLBACK TO insert_roll")
        con.execute("RELEASE insert_roll")
        raise

    con.execute("RELEASE insert_roll")
    return True

def setup_logging():

    if not ENABLE_COMMAND_LOGGING:
        return None

    os.makedirs("logs", exist_ok=True)

    handler = TimedRotatingFileHandler(
        filename="logs/rollf.log",
        when="midnight",
        interval=1,
        backupCount=LOG_RETENTION_DAYS,
        encoding="utf-8"
    )

    handler.suffix = "%Y%m%d"

    def custom_log_namer(default_name):
        base = os.path.basename(default_name)

        if ".log." in base:
            date_part = base.split(".log.")[1]
            return os.path.join(
                "logs",
                f"rollf_{date_part}.log"
            )

        return default_name

    handler.namer = custom_log_namer

    formatter = logging.Formatter(
        "[%(asctime)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    handler.setFormatter(formatter)

    logger = logging.getLogger("rollf")
    logger.setLevel(logging.INFO)

    if not logger.handlers:
        logger.addHandler(handler)

    return logger

def log_command(
    interaction: discord.Interaction,
    command_name: str
):
    if not LOGGER:
        return

    LOGGER.info(
        "COMMAND %s user=%s",
        command_name,
        interaction.user.id
    )

LOGGER = setup_logging()

def log_event(message: str):
    print(message, flush=True)
    if LOGGER:
        LOGGER.info(message)


def log_error(message: str):
    print(f"ERROR: {message}", flush=True)
    if LOGGER:
        LOGGER.error(message, exc_info=True)

def trim(name, max_len=18):
    return name[:max_len-1] + "…" if len(name) > max_len else name

def get_user_stats(user_id: int):
    with db() as con:
        total = con.execute(
            """
            SELECT
                COUNT(*) AS rolls,
                SUM(score) AS score,
                MAX(score) AS best,
                AVG(score) AS avg,
                SUM(CASE WHEN score = 100 THEN 1 ELSE 0 END) AS perfects
            FROM daily_scores
            WHERE user_id = ?
            """,
            (user_id,)
        ).fetchone()

        last10 = con.execute(
            """
            SELECT AVG(score)
            FROM (
                SELECT score
                FROM daily_scores
                WHERE user_id = ?
                ORDER BY roll_date DESC
                LIMIT 10
            )
            """,
            (user_id,)
        ).fetchone()[0]

        rank = con.execute(
            """
            SELECT COUNT(*) + 1
            FROM user_scores
            WHERE score >
            (
                SELECT score
                FROM user_scores
                WHERE user_id = ?
            )
            """,
            (user_id,)
        ).fetchone()[0]

        first_roll = con.execute("""
            SELECT MIN(rolled_at)
            FROM rolls
            WHERE user_id = ?
            AND actor_type = 'user'
        """, (user_id,)).fetchone()[0]

    return {
        "rolls": total[0] or 0,
        "score": total[1] or 0,
        "best": total[2] or 0,
        "avg": float(total[3]) if total[3] else 0.0,
        "perfects": total[4] or 0,
        "avg10": float(last10) if last10 else 0.0,
        "first_roll": first_roll,
        "rank": rank
    }

def calculate_streaks(user_id: int):

    with db() as con:
        rows = con.execute("""
            SELECT DISTINCT roll_date
            FROM rolls
            WHERE user_id = ?
              AND actor_type = 'user'
            ORDER BY roll_date
        """, (user_id,)).fetchall()

    if not rows:
        return 0, 0

    dates = [datetime.fromisoformat(r[0]).date() for r in rows if r[0]]

    best = 0
    current_run = 0
    prev_date = None

    for d in dates:

        if prev_date is None:
            current_run = 1

        elif d == prev_date + timedelta(days=1):
            current_run += 1

        else:
            current_run = 1

        best = max(best, current_run)
        prev_date = d

    today = datetime.now(TZ).date()

    date_set = set(dates)

    if today not in date_set:
        current = 0
    else:
        current = 1
        check_day = today

        while True:
            check_day -= timedelta(days=1)

            if check_day in date_set:
                current += 1
            else:
                break

    return current, best

def get_period_stats(user_id: int, start_ts: int, end_ts: int):
    """One scored participation per day: max(free roll, gamble)."""
    sql = """
        WITH daily AS (
            SELECT user_id, roll_date, MAX(value) AS score
            FROM rolls
            WHERE actor_type IN ('user', 'gamble')
              AND rolled_at >= ? AND rolled_at < ?
            GROUP BY user_id, roll_date
        )
    """
    with db() as con:
        total = con.execute(
            sql + "SELECT COUNT(*), SUM(score), MAX(score) "
                  "FROM daily WHERE user_id=?",
            (start_ts, end_ts, user_id),
        ).fetchone()
        rank = con.execute(
            sql + """
            SELECT COUNT(*) + 1 FROM (
                SELECT user_id, SUM(score) AS overall
                FROM daily GROUP BY user_id
            ) WHERE overall > (
                SELECT SUM(score) FROM daily WHERE user_id=?
            )
            """,
            (start_ts, end_ts, user_id),
        ).fetchone()[0]
    return {
        "rolls": total[0] or 0,
        "score": total[1] or 0,
        "best": total[2] or 0,
        "rank": None if (total[0] or 0) == 0 else rank,
    }


def get_bot_stats():

    with db() as con:

        today_roll = con.execute("""
            SELECT value
            FROM rolls
            WHERE actor_type = 'bot'
            AND roll_date = ?
            LIMIT 1
        """, (
            datetime.now(TZ).date().isoformat(),
        )).fetchone()

        total = con.execute("""
            SELECT
                COUNT(*) AS rolls,
                SUM(value) AS score,
                MAX(value) AS best,
                MIN(value) AS worst,
                AVG(value) AS avg,
                SUM(CASE WHEN value = 100 THEN 1 ELSE 0 END) AS perfects
            FROM rolls
            WHERE actor_type = 'bot'
        """).fetchone()

        first_roll = con.execute("""
            SELECT MIN(rolled_at)
            FROM rolls
            WHERE actor_type = 'bot'
        """).fetchone()[0]

        last10 = con.execute("""
             SELECT AVG(value)
                FROM (
                SELECT value
                FROM rolls
                WHERE actor_type = 'bot'
                ORDER BY rolled_at DESC
                LIMIT 10
            )
        """).fetchone()[0]

    return {
        "rolls": total[0] or 0,
        "score": total[1] or 0,
        "today_roll": today_roll[0] if today_roll else None,
        "best": total[2] or 0,
        "worst": total[3] or 0,
        "avg": float(total[4]) if total[4] else 0.0,
        "perfects": total[5] or 0,
        "first_roll": first_roll,
        "avg10": float(last10) if last10 else 0.0
    }

def get_time_left():
    now = datetime.now(TZ)
    midnight = datetime(
        now.year, now.month, now.day, tzinfo=TZ
    ) + timedelta(days=1)

    remaining = max(
        0, int((midnight - now).total_seconds())
    )

    if remaining < 3600:
        minutes = -(-remaining // 60)
        return f"{minutes}m"

    hours = remaining // 3600
    minutes = -(- (remaining % 3600) // 60)

    if minutes == 60:
        hours += 1
        minutes = 0

    if minutes == 0:
        return f"{hours}h"

    return f"{hours}h {minutes}m"

def get_vote_color(user_id):

    now = int(time.time())

    with db() as con:

        row = con.execute("""
            SELECT color_index
            FROM topgg_votes
            WHERE user_id=?
              AND valid_until>?
        """, (user_id, now)).fetchone()

    if row is None:
        return None

    color_index = row["color_index"]

    if color_index >= len(VOTE_COLORS):
        color_index %= len(VOTE_COLORS)

    return VOTE_COLORS[color_index]

# ---------------- BOT SETUP ----------------

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = commands.Bot(command_prefix="diceman_", intents=intents)
startup_greeting = StartupGreeting(HYPED_GUILD_ID)
roll_reactions = RollReactions(bot, ROLL_CHANNEL_ID, db, today_range, log_error, HYPED_GUILD_ID)

async def fetch_guild_member(guild: discord.Guild, user_id: int):
    member = guild.get_member(user_id)
    if member is not None:
        return member

    try:
        return await guild.fetch_member(user_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None

async def remove_crown_from_user(guild: discord.Guild, role: discord.Role, user_id: int):
    member = await fetch_guild_member(guild, user_id)
    if member is None or role not in member.roles:
        return

    try:
        await member.remove_roles(role, reason="Daily High Roller reset")
    except (discord.Forbidden, discord.HTTPException):
        log_error(f"CROWN REMOVE FAILED user={user_id}")

async def clear_high_roller_role(extra_user_id: int | None = None):
    if not HYPED_GUILD_ID or not HIGH_ROLLER_ROLE_ID:
        return

    guild = bot.get_guild(HYPED_GUILD_ID)
    if guild is None:
        return

    role = guild.get_role(HIGH_ROLLER_ROLE_ID)
    if role is None:
        log_event("CROWN ROLE NOT FOUND")
        return

    with db() as con:
        state = con.execute(
            "SELECT user_id FROM crown_state WHERE guild_id = ?",
            (HYPED_GUILD_ID,)
        ).fetchone()

    # Normally crown_state identifies the holder. Also remove the role from any
    # cached holder and, for a manual reset, the invoking owner. This handles a
    # stale Discord role left behind when moving to a fresh database.
    user_ids = {member.id for member in role.members}

    if state:
        user_ids.add(state["user_id"])

    if extra_user_id:
        user_ids.add(extra_user_id)

    for user_id in user_ids:
        await remove_crown_from_user(guild, role, user_id)

    with db() as con:
        con.execute(
            "DELETE FROM crown_state WHERE guild_id = ?",
            (HYPED_GUILD_ID,)
        )

async def sync_high_roller_role():
    if not HYPED_GUILD_ID or not HIGH_ROLLER_ROLE_ID:
        return

    guild = bot.get_guild(HYPED_GUILD_ID)
    if guild is None:
        return

    role = guild.get_role(HIGH_ROLLER_ROLE_ID)
    if role is None:
        log_event("CROWN ROLE NOT FOUND")
        return

    start, end = today_range()
    today = datetime.now(TZ).date().isoformat()

    with db() as con:
        # Ogre competes for the coin and the daily high, but cannot hold
        # the member-only Lucky Gamer role. An Ogre win leaves no holder.
        champion = eligible_lucky_gamer(con, start, end)

        state = con.execute(
            """
            SELECT user_id, score, roll_date
            FROM crown_state
            WHERE guild_id = ?
            """,
            (HYPED_GUILD_ID,)
        ).fetchone()

    if champion is None:
        # Ogre won (or nobody rolled). Revoke a previous member's role
        # even when crown_state was missing after a reconnect.
        stale_holders = {member.id for member in role.members}
        if state is not None:
            stale_holders.add(state["user_id"])
        for member_id in stale_holders:
            await remove_crown_from_user(guild, role, member_id)
        if state is not None:
            with db() as con:
                con.execute(
                    "DELETE FROM crown_state WHERE guild_id = ?",
                    (HYPED_GUILD_ID,)
                )
        return

    champion_id = champion["user_id"]
    champion_score = champion["value"]

    if (
        state is not None
        and state["roll_date"] == today
        and state["user_id"] == champion_id
        and state["score"] == champion_score
    ):
        return

    if state is not None and state["user_id"] != champion_id:
        await remove_crown_from_user(guild, role, state["user_id"])

    champion_member = await fetch_guild_member(guild, champion_id)
    if champion_member is None:
        log_event(f"CROWN MEMBER NOT FOUND user={champion_id}")
        return

    if role not in champion_member.roles:
        try:
            await champion_member.add_roles(role, reason="Current Daily High Roller")
        except (discord.Forbidden, discord.HTTPException):
            log_error(f"CROWN ADD FAILED user={champion_id}")
            return

    with db() as con:
        con.execute(
            """
            INSERT INTO crown_state (guild_id, user_id, score, roll_date)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id)
            DO UPDATE SET
                user_id = excluded.user_id,
                score = excluded.score,
                roll_date = excluded.roll_date
            """,
            (HYPED_GUILD_ID, champion_id, champion_score, today)
        )

    log_event(f"CROWN HOLDER user={champion_id} score={champion_score}")

class DailyRollView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for item in self.children:
            if getattr(item, "custom_id", None) == "hyped_diceman_daily_roll":
                item.emoji = roll_dice_emoji(datetime.now(TZ).date())

    @discord.ui.button(
        label="Roll",
        emoji=roll_dice_emoji(datetime.now(TZ).date()),
        style=discord.ButtonStyle.primary,
        custom_id="hyped_diceman_daily_roll"
    )
    async def roll_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        log_command(interaction, "daily-roll-button")
        await daily_roll_action(interaction)


def ogre_coin_emoji():
    """Use the fixed server emoji ID, independent of Discord's guild cache."""
    return guild_emoji("ogrecoin")


class GambleConfirmView(discord.ui.View):
    """Private confirmation: never debit a coin until explicitly confirmed."""

    def __init__(self, owner_id):
        super().__init__(timeout=180)
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Ogre say: not your gamble.", ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Gamble 1 coin", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.guild_id != HYPED_GUILD_ID or interaction.channel_id != ROLL_CHANNEL_ID:
            await interaction.response.send_message(
                "Gamble only in daily-roll channel.", ephemeral=True)
            return

        # Acknowledge promptly. A free roll must already exist; the coin
        # check, single extra roll and stake are atomic, with no Discord await.
        await interaction.response.defer(ephemeral=True)
        second = secrets.randbelow(100) + 1
        try:
            result = gamble_once(
                db(), HYPED_GUILD_ID, interaction.user.id, interaction.user.name,
                extra_value=second, roll_writer=insert_roll,
                now=datetime.now(TZ),
            )
        except GambleError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        except sqlite3.Error as exc:
            log_error(f"GAMBLE TRANSACTION FAILED user={interaction.user.id}: {exc!r}")
            await interaction.followup.send(
                "Ogre couldn't save gamble. No coin taken; try again.",
                ephemeral=True,
            )
            return

        # The database is authoritative. Even if Discord can't post, the
        # outcome is final and will not be charged or rolled a second time.
        stake_text = ("Ogre say good roll. Have coin back!" if result["stake_returned"]
                      else "Ha! Ogre keep this one.")
        notice = (
            f"{interaction.user.mention} rolled **{result['extra']}** {roll_dice_markup(datetime.now(TZ).date())}\n"
            f"-# {interaction.user.name} risked a coin to roll again: "
            f"**{result['base']} → {result['extra']}**. {stake_text}"
        )
        try:
            public_msg = await interaction.channel.send(
                notice, allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"GAMBLE PUBLIC POST FAILED user={interaction.user.id}: {exc!r}")
            await interaction.followup.send(
                f"Gamble saved: {result['base']} → {result['extra']}. "
                f"{stake_text} **{result['balance']} coins** remaining. "
                "Ogre couldn't post the result; ask an officer.",
                ephemeral=True,
            )
            # Saved roll still counts even if Discord could not send its
            # public announcement; repair the role without another gamble.
            await roll_reactions.sync()
            await sync_high_roller_role()
            return

        await interaction.followup.send(
            f"**Gamble:** {result['base']} → **{result['extra']}**. "
            f"{stake_text} Today's best is **{result['best']}**. "
            f"**{result['balance']} coins** held.",
            ephemeral=True,
        )
        log_event(
            f"GAMBLE user={interaction.user.id} base={result['base']} "
            f"extra={result['extra']} stake_returned={result['stake_returned']}"
        )
        # A higher gamble is a legitimate new daily high. Refresh icons and
        # the guild role immediately; the original result remains untouched.
        if result["best"] == result["extra"] and result["extra"] > result["base"]:
            await reply_if_tied_for_highest(interaction, result["extra"], public_msg)
        await roll_reactions.sync()
        await sync_high_roller_role()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(
            content="Ogre keep coin safe. No gamble.", view=None,
        )


async def show_gamble_rules(interaction):
    """Red panel button opens rules privately; absent balance costs nothing."""
    if interaction.guild_id != HYPED_GUILD_ID or interaction.channel_id != ROLL_CHANNEL_ID:
        await interaction.response.send_message(
            "Gamble only in daily-roll channel.", ephemeral=True,
        )
        return
    con = db()
    if con.execute("""
        SELECT 1 FROM roll_coin_gambles
        WHERE guild_id=? AND roll_date=? AND user_id=?
    """, (HYPED_GUILD_ID, datetime.now(TZ).date().isoformat(),
          interaction.user.id)).fetchone():
        await interaction.response.send_message(
            "Ogre allow one gamble per day. You already tried yours.",
            ephemeral=True,
        )
        return
    if coin_total(con, HYPED_GUILD_ID, interaction.user.id) < 1:
        await interaction.response.send_message(
            "Ogre need one shiny coin before gamble. Win coin from daily rolls first.",
            ephemeral=True,
        )
        return
    # Do not offer a gambling confirmation until their own first result
    # exists. Let the player see that roll before deciding whether to wager.
    start, end = today_range()
    first_roll = con.execute("""
        SELECT value FROM rolls
        WHERE user_id=? AND actor_type='user'
          AND rolled_at >= ? AND rolled_at < ?
        ORDER BY rolled_at ASC, rowid ASC LIMIT 1
    """, (interaction.user.id, start, end)).fetchone()
    if first_roll is None:
        await interaction.response.send_message(
            "Ogre say roll first. See what number you get, then decide "
            "if shiny coin worth risking. Come back to Gamble after.",
            ephemeral=True,
        )
        return

    rules = "Gamble? Risk your coin and roll again. Roll lower and lose it!"
    await interaction.response.send_message(
        rules, view=GambleConfirmView(interaction.user.id),
        allowed_mentions=discord.AllowedMentions.none(), ephemeral=True,
    )


def daily_ogre_tagline(day=None):
    """One Ogre prompt per UK day; stable across restarts."""
    day = day or datetime.now(TZ).date()
    return ogre_say("daily_prompt", seed=day.isoformat())


def coin_winner_message(day):
    """Ordinary Discord message, not a V2 component or embed."""
    finished = day - timedelta(days=1)
    winner = day_award(db(), HYPED_GUILD_ID, finished.isoformat())
    if not winner:
        return None
    weekday = finished.strftime("%A")
    total = coin_total(db(), HYPED_GUILD_ID, winner["user_id"])
    line = ogre_say(
        "coin_winner_ogre" if winner["user_id"] == 0 else "coin_winner",
        seed=finished.isoformat(),
        name=(f"<@{bot.user.id}>" if winner["user_id"] == 0 and bot.user else
              f"<@{winner['user_id']}>"),
        day=weekday, roll=winner["winning_roll"], coin=ogre_coin_emoji(),
    )
    return (
        "**Coin winner!**\n"
        + line
        + (f"\n**{winner['coins_awarded']} coins awarded** for Sunday's double-coin win."
           if winner['coins_awarded'] == 2 else "")
        + f"\n**{total} {'coin' if total == 1 else 'coins'}** now."
    )



def build_daily_roll_panel(*, preview=False, day=None):
    day = day or datetime.now(TZ).date()
    return DailyRollPanel(
        day=day.isoformat(), winner_text="", tagline=daily_ogre_tagline(day),
        top_five=coin_standings(db(), HYPED_GUILD_ID)[:5],
        coin_emoji=ogre_coin_emoji(), ogre_id=bot.user.id if bot.user else 0,
        on_roll=daily_roll_action, on_gamble=show_gamble_rules,
        on_leaderboard=show_coin_leaderboard,
        on_stats=show_my_stats, preview=preview,
    )


async def announce_coin_winner(channel, day):
    """Only announce a completed day's winner near the actual UK midnight.

    Backfills and normal daytime deploys never generate historical announcements.
    """
    now = datetime.now(TZ)
    if now.date() != day or now.hour != 0 or now.minute >= 10:
        return
    text = coin_winner_message(day)
    if not text:
        return
    con = db()
    con.execute("""CREATE TABLE IF NOT EXISTS roll_coin_announcements (
        guild_id INTEGER NOT NULL, roll_date TEXT NOT NULL,
        message_id INTEGER NOT NULL, PRIMARY KEY(guild_id, roll_date)
    )""")
    finished = (day - timedelta(days=1)).isoformat()
    if con.execute(
        "SELECT 1 FROM roll_coin_announcements WHERE guild_id=? AND roll_date=?",
        (HYPED_GUILD_ID, finished),
    ).fetchone():
        return
    try:
        message = await channel.send(
            text, allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        log_error(f"COIN WINNER ANNOUNCEMENT FAILED date={finished}: {exc!r}")
        return
    con.execute(
        "INSERT OR IGNORE INTO roll_coin_announcements (guild_id, roll_date, message_id) VALUES (?, ?, ?)",
        (HYPED_GUILD_ID, finished, message.id),
    )


async def daily_roll_action(interaction):
    if interaction.guild_id != HYPED_GUILD_ID or interaction.channel_id != ROLL_CHANNEL_ID:
        await interaction.response.send_message(
            f"Use the Roll button in <#{ROLL_CHANNEL_ID}>.", ephemeral=True,
        )
        return
    await perform_roll(interaction)


def _message_contains_ogre_ledger(message):
    """Identify an existing V2 Ledger without matching unrelated bot messages."""
    def walk(component):
        # The daily panel also has a Ledger heading, but no all-time total.
        content = str(getattr(component, "content", ""))
        if content.startswith(("## Ogre' Ledger\n", "## Ogre's Ledger\n")) and "Ogre give out" in content:
            return True
        for field in ("children", "components", "items"):
            for child in (getattr(component, field, None) or ()):
                if walk(child):
                    return True
        return False

    return any(walk(component) for component in message.components)


async def refresh_coin_boards():
    """Refresh the top five and today's existing public leaderboard."""
    for refresh in (refresh_todays_public_ledger, refresh_daily_coin_panel):
        try:
            await refresh()
        except Exception as exc:
            log_error(f"COIN BOARD REFRESH FAILED: {exc!r}")


async def refresh_daily_coin_panel():
    async with DAILY_POST_LOCK:
        today = datetime.now(UK).date()
        record = db().execute(
            "SELECT message_id FROM daily_reset_posts WHERE roll_date=? AND channel_id=?",
            (today.isoformat(), ROLL_CHANNEL_ID),
        ).fetchone()
        if record:
            channel = bot.get_channel(ROLL_CHANNEL_ID) or await bot.fetch_channel(ROLL_CHANNEL_ID)
            message = await channel.fetch_message(record[0])
            if message.author.id == bot.user.id:
                await message.edit(view=build_daily_roll_panel(day=today),
                                   allowed_mentions=discord.AllowedMentions.none())


async def refresh_todays_public_ledger():
    """Edit today's existing public Ledger in place without making a new claim."""
    from datetime import time as datetime_time
    today = datetime.now(UK).date()
    record = db().execute(
        "SELECT 1 FROM roll_public_leaderboards "
        "WHERE guild_id=? AND roll_date=?",
        (HYPED_GUILD_ID, today.isoformat()),
    ).fetchone()
    if not record:
        return

    channel = bot.get_channel(ROLL_CHANNEL_ID)
    if channel is None:
        channel = await bot.fetch_channel(ROLL_CHANNEL_ID)
    day_start = datetime.combine(today, datetime_time.min, UK)
    async for message in channel.history(
        limit=None, after=day_start - timedelta(seconds=1), oldest_first=False
    ):
        if message.author.id != bot.user.id:
            continue
        if not _message_contains_ogre_ledger(message):
            continue
        board = CoinLeaderboard(
            coin_standings(db(), HYPED_GUILD_ID), coin_emoji=ogre_coin_emoji(),
            ogre_id=bot.user.id, guild=message.guild,
        )
        await message.edit(view=board, attachments=board.files,
                           allowed_mentions=discord.AllowedMentions.none())
        log_event(f"PUBLIC LEDGER REFRESHED message={message.id} day={today}")
        return
    log_event(f"PUBLIC LEDGER REFRESH SKIPPED no_message day={today}")


async def show_coin_leaderboard(interaction):
    """One public Ledger per UK day; further views are private, not blocked."""
    if interaction.guild_id != HYPED_GUILD_ID:
        await interaction.response.send_message("Only available in Hyped.", ephemeral=True)
        return
    if interaction.channel_id != ROLL_CHANNEL_ID:
        await interaction.response.send_message("Use /leaderboard in the roll channel.", ephemeral=True)
        return

    # Both the button and /leaderboard call this function. An atomic database
    # claim prevents concurrent requests or bot restarts from posting duplicates.
    today = datetime.now(UK).date().isoformat()
    is_public = False
    try:
        is_public = claim_public_coin_leaderboard(
            db(), HYPED_GUILD_ID, today, interaction.user.id,
        )
        board = CoinLeaderboard(
            coin_standings(db(), HYPED_GUILD_ID), coin_emoji=ogre_coin_emoji(),
            ogre_id=bot.user.id if bot.user else 0, guild=interaction.guild,
        )
        await interaction.response.send_message(
            view=board, files=board.files,
            allowed_mentions=discord.AllowedMentions.none(),
            ephemeral=not is_public,
        )
    except Exception as exc:
        log_error(f"COIN LEDGER FAILED: {exc!r}")
        if is_public:
            try:
                release_public_coin_leaderboard(
                    db(), HYPED_GUILD_ID, today, interaction.user.id,
                )
            except sqlite3.Error as release_error:
                log_error(f"COIN LEDGER CLAIM RELEASE FAILED: {release_error!r}")
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Ogre lost ledger. Found sandwich. Try `/leaderboard` again.",
                ephemeral=True,
            )


async def show_my_stats(interaction):
    await stats.callback(interaction)


async def post_daily_reset_message(*, refresh_existing=False):
    # Both the scheduler and startup can arrive here at midnight.
    async with DAILY_POST_LOCK:
        now = datetime.now(TZ)
        today = now.date().isoformat()
        added = settle_completed_days(db(), HYPED_GUILD_ID, now)
        if added:
            log_event(f"GOLD COINS AWARDED count={added}")

        channel = bot.get_channel(ROLL_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(ROLL_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                log_error(f"DAILY RESET CHANNEL LOOKUP FAILED: {exc!r}")
                return

        existing = db().execute(
            "SELECT channel_id, message_id FROM daily_reset_posts WHERE roll_date=?",
            (today,),
        ).fetchone()
        if existing and existing[0] == channel.id:
            if not refresh_existing:
                await announce_coin_winner(channel, now.date())
                return True
            try:
                posted = await channel.fetch_message(existing[1])
                if posted.author.id != bot.user.id:
                    log_error(f"DAILY RESET STORED MESSAGE WRONG AUTHOR date={today}")
                    return
                # Also upgrades an already-posted legacy embed on first deployment.
                await posted.edit(content=None, embeds=[], attachments=[],
                                  view=build_daily_roll_panel(day=now.date()),
                                  allowed_mentions=discord.AllowedMentions.none())
                # Preserve the midnight winner catch-up when the bot restarts
                # during 00:00-00:10 and refreshes the existing panel.
                await announce_coin_winner(channel, now.date())
                return True
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException) as exc:
                log_error(f"DAILY RESET MESSAGE REFRESH FAILED: {exc!r}")
                return

        try:
            # Recover a message sent just before a crash, before its ID was saved.
            # Match only today's actual reset panel; exclude earlier dates.
            marker = "Hyped Rolls · Daily Reset"
            async for recent in channel.history(limit=100):
                if (recent.author.id == bot.user.id
                    and getattr(recent, "created_at", now).astimezone(TZ).date() == now.date()
                    and any(
                    marker in json.dumps(component.to_dict(), ensure_ascii=False)
                    for component in recent.components
                )):
                    message = recent
                    break
            else:
                message = await channel.send(
                    view=build_daily_roll_panel(day=now.date()),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except (discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"DAILY RESET POST FAILED: {exc!r}")
            return

        db().execute(
            "INSERT OR REPLACE INTO daily_reset_posts "
            "(roll_date, channel_id, message_id) VALUES (?, ?, ?)",
            (today, channel.id, message.id),
        )
        log_event(f"DAILY RESET POST message={message.id}")
        await announce_coin_winner(channel, now.date())
        return True


async def announce_sunday_double_coin():
    """Post one weekly notice during Sunday 10:00–16:00 UK, not a reminder flood.

    The two-coin daily prize applies to all Sunday's rolls, including rolls
    made before 10:00 or after the announcement window.
    """
    now = datetime.now(TZ)
    if now.weekday() != 6 or not 10 <= now.hour < 16:
        return True
    if daily_coin_prize(now.date()) != 2:
        return True
    day = now.date().isoformat()
    con = db()
    if con.execute(
        "SELECT 1 FROM roll_sunday_bonus_notices WHERE guild_id=? AND roll_date=?",
        (HYPED_GUILD_ID, day),
    ).fetchone():
        return True

    channel = bot.get_channel(ROLL_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(ROLL_CHANNEL_ID)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"SUNDAY BONUS CHANNEL LOOKUP FAILED: {exc!r}")
            return False

    marker = "Sunday double coin day!"
    notice = (
        f"**{marker}** {ogre_coin_emoji()}\n"
        "**Ogre give 2 coins** to Sunday's highest roller, not 1. "

    )
    try:
        # Recover any notice sent immediately before a restart; never repost
        # it just because the message ID was not saved.
        async for message in channel.history(limit=150):
            if (message.author.id == bot.user.id
                    and marker in message.content
                    and message.created_at.astimezone(TZ).date() == now.date()):
                con.execute(
                    "INSERT OR IGNORE INTO roll_sunday_bonus_notices "
                    "(guild_id, roll_date, message_id) VALUES (?, ?, ?)",
                    (HYPED_GUILD_ID, day, message.id),
                )
                return True
        message = await channel.send(
            notice, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException) as exc:
        log_error(f"SUNDAY DOUBLE COIN NOTICE FAILED: {exc!r}")
        return False
    con.execute(
        "INSERT OR IGNORE INTO roll_sunday_bonus_notices "
        "(guild_id, roll_date, message_id) VALUES (?, ?, ?)",
        (HYPED_GUILD_ID, day, message.id),
    )
    log_event(f"SUNDAY DOUBLE COINS NOTICE date={day} message={message.id}")
    return True


async def sunday_double_coin_loop():
    """Wake at 10:00 UK Sundays and retry until 16:00 only if needed."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = datetime.now(TZ)
            if now.weekday() == 6 and 10 <= now.hour < 16:
                if not await announce_sunday_double_coin():
                    await asyncio.sleep(120)
                    continue
                now = datetime.now(TZ)

            delta = (6 - now.weekday()) % 7
            next_announcement = (now + timedelta(days=delta)).replace(
                hour=10, minute=0, second=0, microsecond=0,
            )
            if next_announcement <= now:
                next_announcement = (now + timedelta(days=7)).replace(
                    hour=10, minute=0, second=0, microsecond=0,
                )
            await asyncio.sleep(
                max(1, next_announcement.timestamp() - now.timestamp())
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_error(f"SUNDAY DOUBLE COIN SCHEDULER ERROR: {exc!r}")
            await asyncio.sleep(120)


HISTORIC_DICE_REFRESH_STARTED = False


async def refresh_historical_roll_dice():
    """Update Ogre's existing roll posts throughout the roll channel in place."""
    channel = bot.get_channel(ROLL_CHANNEL_ID)
    if channel is None:
        channel = await bot.fetch_channel(ROLL_CHANNEL_ID)
    changed = 0
    # Process the newest rolls first so rate limits cannot delay today's updates.
    async for message in channel.history(limit=None, oldest_first=False):
        if message.author.id != bot.user.id or not message.content:
            continue
        # Touch only Ogre's roll announcements, not member conversations.
        if not re.match(r"^(?:<@!?\d+> rolled |Me rolled |Ogre rolled |Hyped Ogre rolled )", message.content, re.IGNORECASE):
            continue
        # Migrate Ogre's own historical poop reaction in place.
        # Do not touch members' reactions or award new poop to old rolls.
        old_poop = any(str(r.emoji) == "💩" and r.me for r in message.reactions)
        new_poop = any(str(r.emoji) == str(poop_emoji) and r.me
                       for r in message.reactions)
        if old_poop:
            try:
                if not new_poop:
                    await message.add_reaction(poop_emoji)
                await message.remove_reaction("💩", bot.user)
                poop_migrated += 1
            except (discord.Forbidden, discord.HTTPException) as exc:
                log_error(f"HISTORIC POOP MIGRATION FAILED message={message.id}: {exc!r}")
        # Historical posts follow the UK date on which the roll occurred.
        expected = roll_dice_markup(message.created_at.astimezone(TZ).date())
        updated = re.sub(
            r"(?:🎲|<:(?:ogredice|ogreivory|ogredie):\d+>|(?<!<):(?:ogredice|ogreivory|ogredie):)",
            lambda _match: expected, message.content,
        )
        if updated == message.content:
            continue
        try:
            await message.edit(content=updated)
            changed += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"HISTORIC ROLL DICE UPDATE FAILED message={message.id}: {exc!r}")
    log_event(f"HISTORIC ROLL DICE UPDATED count={changed} poop_migrated={poop_migrated}")


async def daily_post_loop():
    """Post the Daily Roll panel at midnight Europe/London."""
    await bot.wait_until_ready()
    log_event(f"DAILY POST LOOP ACTIVE timezone={TZ} channel={ROLL_CHANNEL_ID}")
    startup_refresh = True
    while not bot.is_closed():
        try:
            # Upgrade an existing daily panel in place on deployment so its
            # new Gamble control is available immediately without reposting.
            if not await post_daily_reset_message(refresh_existing=startup_refresh):
                await asyncio.sleep(60)
                continue
            startup_refresh = False
            now = datetime.now(TZ)
            next_post = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            log_event(f"DAILY POST NEXT RUN local={next_post.isoformat()}")
            await asyncio.sleep(max(1, next_post.timestamp() - now.timestamp()))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_error(f"DAILY POST SCHEDULER ERROR: {exc!r}")
            await asyncio.sleep(30)


async def crown_reset_loop():
    """Keep High Roller role cleanup at midnight UK time."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = datetime.now(TZ)
            tomorrow = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=2, microsecond=0
            )
            await asyncio.sleep(max(1, (tomorrow.timestamp() - now.timestamp())))
            try:
                await sync_high_roller_role()
                log_event("CROWN RESET")
            except Exception as exc:
                log_error(f"CROWN RESET ERROR: {exc!r}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_error(f"MIDNIGHT SCHEDULER ERROR: {exc!r}")
            await asyncio.sleep(30)


async def get_flameboard_cast_file():
    timeout = aiohttp.ClientTimeout(total=10)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(FLAMEBOARD_CAST_URL) as response:
            response.raise_for_status()
            image_bytes = await response.read()

    return discord.File(
        io.BytesIO(image_bytes),
        filename="hyped_ogre_flame.png"
    )


def build_flameboard_embed(message: discord.Message, reaction_counts: dict[str, int]):
    content = message.content.strip()

    if len(content) > 3300:
        content = content[:3297] + "..."

    channel_name = getattr(message.channel, "name", "channel")
    source_line = f"#{channel_name}"

    description_parts = []
    if content:
        description_parts.append(content)
    description_parts.append(f"[Jump to message]({message.jump_url})")

    embed = discord.Embed(
        description="\n\n".join(description_parts),
        color=0xD35400,
        timestamp=message.created_at
    )

    embed.set_author(name=message.author.display_name)
    embed.set_thumbnail(url=message.author.display_avatar.url)

    return embed


def flameboard_header(message, reaction_counts):
    """Compact starboard-style reaction summary outside the embed."""
    reactions = " · ".join(
        f"{emoji} **{reaction_counts[emoji]}**"
        for emoji in ("🔥", "😂", "⭐") if reaction_counts.get(emoji, 0) > 0
    )
    return f"{reactions}  <#{message.channel.id}>"

def get_flameboard_video_url(message: discord.Message):
    for attachment in message.attachments:
        content_type = attachment.content_type or ""
        if content_type.startswith("video/"):
            return attachment.url
    return None


async def sync_flameboard_message(channel_id: int, message_id: int):
    async with FLAMEBOARD_SYNC_LOCK:
        await _sync_flameboard_message_locked(channel_id, message_id)


async def _sync_flameboard_message_locked(channel_id: int, message_id: int):
    if not FLAMEBOARD_CHANNEL_ID:
        return

    if channel_id == FLAMEBOARD_CHANNEL_ID:
        return

    source_channel = bot.get_channel(channel_id)

    if source_channel is None:
        try:
            source_channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    try:
        message = await source_channel.fetch_message(message_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return

    reaction_counts = {"🔥": 0, "😂": 0, "⭐": 0}

    for reaction in message.reactions:
        emoji = str(reaction.emoji)
        if emoji in reaction_counts:
            reaction_counts[emoji] = reaction.count

    qualifying_count = sum(reaction_counts.values())

    flameboard_channel = bot.get_channel(FLAMEBOARD_CHANNEL_ID)

    if flameboard_channel is None:
        try:
            flameboard_channel = await bot.fetch_channel(FLAMEBOARD_CHANNEL_ID)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            log_error("FLAMEBOARD CHANNEL NOT FOUND")
            return

    with db() as con:
        existing = con.execute(
            """
            SELECT flameboard_message_id
            FROM flameboard_posts
            WHERE source_message_id = ?
            """,
            (message_id,)
        ).fetchone()

    if qualifying_count >= FLAMEBOARD_THRESHOLD:
        embed = build_flameboard_embed(message, reaction_counts)
        header = flameboard_header(message, reaction_counts)

        if existing:
            try:
                board_message = await flameboard_channel.fetch_message(
                    existing["flameboard_message_id"]
                )
                await board_message.edit(content=header, embed=embed, view=None)
                return
            except discord.NotFound:
                with db() as con:
                    con.execute(
                        "DELETE FROM flameboard_posts WHERE source_message_id = ?",
                        (message_id,)
                    )
            except (discord.Forbidden, discord.HTTPException):
                log_error("FLAMEBOARD UPDATE FAILED")
                return

        try:
            media_attachment = next(
                (
                    attachment
                    for attachment in message.attachments
                    if (attachment.content_type or "").startswith(("image/", "video/"))
                ),
                None
            )

            if media_attachment is not None:
                try:
                    media_file = await media_attachment.to_file()
                    board_message = await flameboard_channel.send(
                        content=header,
                        embed=embed,
                        file=media_file,
                    )
                except (discord.HTTPException, discord.NotFound):
                    board_message = await flameboard_channel.send(
                        content=f"{header}\n{media_attachment.url}",
                        embed=embed
                    )
            else:
                try:
                    cast_file = await get_flameboard_cast_file()
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    log_error(f"FLAMEBOARD CAST IMAGE UNAVAILABLE; posting embed without cast: {exc!r}")
                    board_message = await flameboard_channel.send(content=header, embed=embed)
                else:
                    try:
                        board_message = await flameboard_channel.send(content=header, embed=embed, file=cast_file)
                    except discord.HTTPException as exc:
                        log_error(f"FLAMEBOARD CAST UPLOAD FAILED; retrying embed only: {exc!r}")
                        board_message = await flameboard_channel.send(content=header, embed=embed)

        except (discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"FLAMEBOARD POST FAILED source={message_id}: {exc!r}")
            return

        with db() as con:
            con.execute(
                """
                INSERT OR REPLACE INTO flameboard_posts
                    (source_message_id, source_channel_id, flameboard_message_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (message_id, channel_id, board_message.id, int(time.time()))
            )

        log_event(
            f"FLAMEBOARD POST source={message_id} board={board_message.id} reactions={qualifying_count}"
        )

    elif existing:
        try:
            board_message = await flameboard_channel.fetch_message(
                existing["flameboard_message_id"]
            )
            await board_message.delete()
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException):
            log_error("FLAMEBOARD DELETE FAILED")
            return

        with db() as con:
            con.execute(
                "DELETE FROM flameboard_posts WHERE source_message_id = ?",
                (message_id,)
            )

        log_event(
            f"FLAMEBOARD REMOVED source={message_id} reactions={qualifying_count}"
        )


# ---------------- EVENTS ----------------

@bot.event
async def on_guild_join(guild: discord.Guild):

    if HYPED_GUILD_ID and guild.id != HYPED_GUILD_ID:
        log_event(f"UNAUTHORISED GUILD JOIN guild={guild.id}")
        await guild.leave()
        return

    with db() as con:
        row = con.execute(
            "SELECT onboarding_sent FROM guild_meta WHERE guild_id=?",
            (guild.id,)
        ).fetchone()

        if row and row[0]:
            return

    channel = None
    for ch in guild.text_channels:
        perms = ch.permissions_for(guild.me)
        if perms.view_channel and perms.send_messages:
            channel = ch
            break

    if channel is None:
        return

    try:
        await channel.send(ONBOARDING_TEXT)
        with db() as con:
            con.execute(
                "INSERT OR REPLACE INTO guild_meta (guild_id, onboarding_sent) VALUES (?, 1)",
                (guild.id,)
            )
    except discord.Forbidden:
        pass

    await post_bot_stats()

@bot.event
async def on_guild_remove(guild: discord.Guild):
    with db() as con:
        con.execute("DELETE FROM guild_channels WHERE guild_id = ?", (guild.id,))
        con.execute("DELETE FROM guild_meta WHERE guild_id = ?", (guild.id,))

    await post_bot_stats()

@bot.event
async def on_ready():

    if LOGGER:
        LOGGER.info(
            f"BOT STARTED ({BOT_NAME})"
        )

    global DAILY_ROLL_TASK, CROWN_RESET_TASK, DAILY_POST_TASK, SUNDAY_BONUS_TASK

    ensure_schema()
    ensure_indexes()
    ensure_coin_schema(db())
    settle_completed_days(db(), HYPED_GUILD_ID)

    bot.add_view(DailyRollView())
    bot.add_view(build_daily_roll_panel())
    bot.add_view(ForeverRoleView(HYPED_GUILD_ID, FOREVER_ROLE_ID, log_event))
    bot.add_view(ForeverRoleV2Panel(HYPED_GUILD_ID, FOREVER_ROLE_ID, log_event))

    # Start time-sensitive background tasks immediately. Global Discord command
    # syncing can occasionally take long enough to cross midnight.
    if DAILY_ROLL_TASK is None or DAILY_ROLL_TASK.done():
        DAILY_ROLL_TASK = asyncio.create_task(bot_daily_roll())

    if CROWN_RESET_TASK is None or CROWN_RESET_TASK.done():
        CROWN_RESET_TASK = asyncio.create_task(crown_reset_loop())

    if DAILY_POST_TASK is None or DAILY_POST_TASK.done():
        DAILY_POST_TASK = asyncio.create_task(daily_post_loop())

    if SUNDAY_BONUS_TASK is None or SUNDAY_BONUS_TASK.done():
        SUNDAY_BONUS_TASK = asyncio.create_task(sunday_double_coin_loop())

    await post_botlist_commands()
    await post_bot_stats()

    if HYPED_GUILD_ID and ROLL_CHANNEL_ID:
        with db() as con:
            con.execute(
                """
                INSERT OR IGNORE INTO guild_channels (guild_id, channel_id, set_at)
                VALUES (?, ?, ?)
                """,
                (HYPED_GUILD_ID, ROLL_CHANNEL_ID, int(time.time()))
            )

    print(f"{BOT_NAME} logging in...")

    # -------- Global command sync --------
    try:
        synced = await bot.tree.sync()

        print("Global commands synced.")

        log_event(
            f"COMMANDS SYNCED count={len(synced)}"
        )

    except Exception:
        log_error(
            "GLOBAL COMMAND SYNC FAILED"
        )

    # -------- Hyped guild-local commands --------
    # /classrooms, /postcharacters and other guild-scoped commands are
    # distinct from global commands. Previously they were synced only
    # when ADMIN_MODE happened to be enabled, which could leave new
    # commands unavailable despite a successful global sync.
    if HYPED_GUILD_ID:
        try:
            guild_synced = await bot.tree.sync(
                guild=discord.Object(id=HYPED_GUILD_ID)
            )
            log_event(f"HYPED GUILD COMMANDS SYNCED count={len(guild_synced)}")
        except discord.HTTPException as exc:
            log_error(f"HYPED GUILD COMMAND SYNC FAILED ({type(exc).__name__})")

    # -------- Optional separate admin guild sync --------
    if ADMIN_MODE and ADMIN_GUILD_ID and ADMIN_GUILD_ID != HYPED_GUILD_ID:
        guild_obj = bot.get_guild(ADMIN_GUILD_ID)

        if guild_obj:
            try:
                await bot.tree.sync(guild=guild_obj)
                print("Admin guild commands synced.")
            except discord.Forbidden:
                print("Admin guild sync failed: Missing Access")
            except Exception as e:
                print("Admin guild sync error:", e)
        else:
            print("Admin guild not found in bot.guilds")

    if not ADMIN_MODE:
        print("Admin mode disabled.")

    # -------- Cleanup stale guilds --------
    current_ids = {g.id for g in bot.guilds}

    with db() as con:
        db_guilds = con.execute("""
            SELECT guild_id FROM guild_channels
            UNION
            SELECT guild_id FROM guild_meta
        """).fetchall()

        cleaned = 0

        for (gid,) in db_guilds:
            if gid not in current_ids:
                con.execute("DELETE FROM guild_channels WHERE guild_id = ?", (gid,))
                con.execute("DELETE FROM guild_meta WHERE guild_id = ?", (gid,))
                cleaned += 1

    if cleaned > 0:
        print(f"Cleaned {cleaned} stale guild entries")

    await roll_reactions.sync()
    await sync_high_roller_role()
    # Run once per process, including older days. Do not block the bot startup.
    global HISTORIC_DICE_REFRESH_STARTED
    if not HISTORIC_DICE_REFRESH_STARTED:
        HISTORIC_DICE_REFRESH_STARTED = True
        async def historical_dice_job():
            try:
                await refresh_historical_roll_dice()
            except Exception as exc:
                log_error(f"HISTORIC ROLL DICE FAILED: {exc!r}")
        asyncio.create_task(historical_dice_job())
        async def public_ledger_job():
            guild = bot.get_guild(HYPED_GUILD_ID)
            if guild and ROLL_CHANNEL_ID:
                for attempt in range(3):
                    try:
                        channel = bot.get_channel(ROLL_CHANNEL_ID) or await bot.fetch_channel(ROLL_CHANNEL_ID)
                        if await return_coin(db(), guild, channel, ogre_coin_emoji()):
                            await refresh_coin_boards()
                            return
                        break
                    except (discord.HTTPException, asyncio.TimeoutError) as exc:
                        log_error(f"COIN RETURN DELAYED: {exc!r}")
                        if attempt < 2:
                            await asyncio.sleep(10 * (attempt + 1))
                    except Exception as exc:
                        log_error(f"COIN RETURN FAILED: {exc!r}")
                        break
            try:
                await refresh_todays_public_ledger()
            except Exception as exc:
                log_error(f"PUBLIC LEDGER REFRESH FAILED: {exc!r}")
        asyncio.create_task(public_ledger_job())

    if os.getenv("ENABLE_WEBHOOK") == "true" or os.getenv("HYPED_SYNC_ENABLED") == "true":
        await start_webhook()

    log_event(
        f"BOT READY guilds={len(bot.guilds)}"
    )

    print(f"{BOT_NAME} online & ready.")
    # Posts a single private wake-up line on each bot process start. The
    # guarded sender ignores later on_ready calls caused by gateway reconnects.
    await startup_greeting.announce_once(bot)

# ---------------- DAILY BOT ROLL ----------------

async def bot_daily_roll():
    await bot.wait_until_ready()

    while not bot.is_closed():
        now = datetime.now(TZ)

        with db() as con:
            already_event = con.execute(
                "SELECT kind FROM roll_ogre_events WHERE guild_id=? AND roll_date=?",
                (HYPED_GUILD_ID, now.date().isoformat()),
            ).fetchone()
        if bot_rolled_today() or already_event:
            tomorrow = (now + timedelta(days=1)).replace(hour=5, minute=55, second=0, microsecond=0)
            await asyncio.sleep((tomorrow.timestamp() - now.timestamp()))
            continue

        # A stable, unpredictable-looking time between 06:00 and 22:00 UK.
        # Restarting Fly must NOT restart a fresh 0–16-hour countdown.
        day_key = now.date().isoformat()
        day_hash = hashlib.sha256(f"daily-ogre-roll:{day_key}".encode()).digest()
        seconds_after_six = int.from_bytes(day_hash[:8], "big") % (16 * 60 * 60)
        scheduled = now.replace(hour=6, minute=0, second=0, microsecond=0) + timedelta(
            seconds=seconds_after_six
        )
        if now < scheduled:
            await asyncio.sleep(max(0, scheduled.timestamp() - now.timestamp()))

        # A long wait must never carry yesterday's roll into today.
        if datetime.now(TZ).date() != now.date():
            continue

        # If Fly came online after the scheduled time, roll immediately,
        # including late evening, rather than silently missing this day.
        if bot_rolled_today():
            continue

        # A day off follows an actual Ogre win (including ties decided by
        # earliest roll and members' gamble scores). No score is saved today.
        with db() as con:
            resting = previous_day_ogre_won(con, datetime.now(TZ))
            event_kind = "rest" if resting else (
                "drop" if coin_total(con, HYPED_GUILD_ID, 0) >= 1
                and secrets.randbelow(100) == 0 else None
            )
            if event_kind and not reserve_ogre_event(
                con, HYPED_GUILD_ID, day_key, event_kind
            ):
                continue

        if event_kind:
            with db() as con:
                channels = con.execute(
                    "SELECT guild_id, channel_id FROM guild_channels"
                ).fetchall()
            for guild_id, channel_id in channels:
                channel = bot.get_channel(channel_id)
                if channel is None:
                    try:
                        channel = await bot.fetch_channel(channel_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        continue
                try:
                    if event_kind == "rest":
                        await channel.send(secrets.choice((
                            "Ogre take day off rolling today.",
                            "Ogre can afford to take day off.",
                            "Ogre give someone else a chance.",
                        )))
                    else:
                        message = await channel.send(
                            "*Ogre slips when rolling and a coin falls out of his pouch!*\n"
                            "First to react keeps it."
                        )
                        with db() as con:
                            transferred = register_drop(con, guild_id, day_key, message.id)
                        if not transferred:
                            # Never offer a reaction reward without an Ogre coin.
                            await message.delete()
                            log_error("OGRE COIN DROP ABORTED: no spendable Ogre coin")
                            continue
                        try:
                            await message.add_reaction(ogre_coin_emoji())
                        except (discord.Forbidden, discord.HTTPException) as exc:
                            log_error(f"OGRE DROP REACTION FAILED: {exc!r}")
                except (discord.Forbidden, discord.HTTPException) as exc:
                    log_error(f"OGRE {event_kind.upper()} MESSAGE FAILED: {exc!r}")
            log_event(f"OGRE EVENT kind={event_kind} date={day_key}")
            continue

        value = secrets.randbelow(100) + 1

        if insert_roll(0, BOT_NAME, value, "bot"):
            log_event(
                f"BOT ROLL value={value}"
            )
        else:
            # Never announce a second roll if one is already in the database.
            if bot_rolled_today():
                continue
            log_error(f"BOT ROLL FAILED value={value}")
            await asyncio.sleep(60)
            continue

        with db() as con:
            rows = con.execute(
                "SELECT guild_id, channel_id FROM guild_channels"
            ).fetchall()

        for guild_id, channel_id in rows:

            channel = bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(channel_id)
                except discord.NotFound:
                    continue
                except discord.Forbidden:
                    try:
                        guild = bot.get_guild(guild_id)
                        if guild and guild.owner:
                            await guild.owner.send(
                                f"RollF could not access the configured channel on **{guild.name}**.\n"
                                f"Reason: missing permissions or role conflicts.\n"
                                f"Fix: give {BOT_NAME} explicit permissions in the selected channel "
                                f"(View Channel, Send Messages, Embed Links) and check category denies."
                            )
                    except Exception:
                        pass
                    continue
                except discord.HTTPException:
                    continue

            try:
                if value == 100:
                    await channel.send(f"Me rolled 💯 {roll_dice_markup(datetime.now(TZ).date())}")
                else:
                    await channel.send(f"Me rolled **{value}** {roll_dice_markup(datetime.now(TZ).date())}")
            except discord.Forbidden:
                try:
                    guild = bot.get_guild(guild_id)
                    if guild and guild.owner:
                        await guild.owner.send(
                            f"{BOT_NAME} failed to send its daily roll in **{guild.name}**.\n"
                            f"Please check channel permissions."
                        )
                except Exception:
                    pass

        # Ogre may overtake a human's daily high after that member has
        # already received Lucky Gamer. Reconcile the reaction AND revoke
        # the role immediately if Ogre now leads. Do not touch coin awards.
        await roll_reactions.sync()
        await sync_high_roller_role()

@bot.listen("on_raw_reaction_add")
async def claim_ogre_dropped_coin(payload):
    """The first member reacting to Ogre's original coin reaction wins."""
    if payload.guild_id != HYPED_GUILD_ID or payload.channel_id != ROLL_CHANNEL_ID:
        return
    if str(payload.emoji) != ogre_coin_emoji():
        return
    if bot.user is None or payload.user_id == bot.user.id:
        return
    if getattr(payload.member, "bot", False):
        return
    with db() as con:
        if not is_unclaimed_drop(con, payload.guild_id, payload.message_id):
            return
    try:
        channel = bot.get_channel(payload.channel_id)
        if channel is None:
            channel = await bot.fetch_channel(payload.channel_id)
        message = await channel.fetch_message(payload.message_id)
        # Members must react after Ogre has laid out the coin reaction.
        if not any(str(r.emoji) == str(payload.emoji) and r.me
                   for r in message.reactions):
            return
        member = payload.member or await channel.guild.fetch_member(payload.user_id)
        if member.bot:
            return
        with db() as con:
            won = claim_drop(con, payload.guild_id, payload.message_id,
                             payload.user_id, member.display_name)
        if won:
            await refresh_coin_boards()
            await channel.send(
                f"<@{payload.user_id}> found Ogre's coin. "
                "Finders keepers... for now.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            log_event(f"OGRE DROP CLAIM user={payload.user_id} message={payload.message_id}")
    except (discord.Forbidden, discord.HTTPException) as exc:
        log_error(f"OGRE DROP CLAIM DELIVERY FAILED message={payload.message_id}: {exc!r}")


# ---------------- COMMANDS ----------------

@bot.tree.command(
    name="stats",
    description="View detailed statistics for yourself or another user"
)
async def stats(
    interaction: discord.Interaction,
    user: discord.User | None = None
):
    log_command(interaction, "/stats")

    # Discord interactions must be acknowledged within a few seconds.
    # Defer immediately, then send the completed statistics as a follow-up.
    await interaction.response.defer(ephemeral=True)

    target = user or interaction.user

    is_bot_stats = (
        user is not None
        and user.id == bot.user.id
    )

    if is_bot_stats:
        stats = get_bot_stats()
    else:
        stats = get_user_stats(target.id)

    start, end = today_range()

    week_start = now = datetime.now(TZ)
    week_start = week_start - timedelta(days=week_start.weekday())
    week_start = datetime(week_start.year, week_start.month, week_start.day, tzinfo=TZ)
    week_end = week_start + timedelta(days=7)

    month_start = datetime(now.year, now.month, 1, tzinfo=TZ)
    if now.month == 12:
        month_end = datetime(now.year + 1, 1, 1, tzinfo=TZ)
    else:
        month_end = datetime(now.year, now.month + 1, 1, tzinfo=TZ)

    week_stats = get_period_stats(target.id, int(week_start.timestamp()), int(week_end.timestamp()))
    month_stats = get_period_stats(target.id, int(month_start.timestamp()), int(month_end.timestamp()))
    current_streak, best_streak = calculate_streaks(target.id)

    with db() as con:
        today_row = con.execute(
            """
            SELECT MAX(value)
            FROM rolls
            WHERE user_id = ?
              AND actor_type IN ('user', 'gamble')
              AND rolled_at >= ? AND rolled_at < ?
            """,
            (target.id, start, end)
        ).fetchone()

    today_rank = None

    if today_row:
        with db() as con:
            ranking_today = con.execute("""
                SELECT user_id, value
                FROM rolls
                WHERE actor_type IN ('user', 'gamble')
                  AND rolled_at >= ? AND rolled_at < ?
                ORDER BY value DESC, rolled_at ASC, rowid ASC
            """, (start, end)).fetchall()

        ranked_users = []
        for uid, _ in ranking_today:
            if uid not in ranked_users:
                ranked_users.append(uid)
        for index, uid in enumerate(ranked_users, start=1):
            if uid == target.id:
                today_rank = index
                break

    coins = coin_total(db(), HYPED_GUILD_ID, 0 if is_bot_stats else target.id)

    if stats["rolls"] == 0:
        await interaction.followup.send(
            f"No rolls recorded for this user. Gold coins: **{coins}**.",
            ephemeral=True
        )
        return

    if is_bot_stats:

        embed = discord.Embed(
            title=f"{BOT_NAME} Statistics",
            color=discord.Color.dark_gray()
        )

        embed.set_thumbnail(
            url=bot.user.display_avatar.url
        )

        started = "Unknown"

        if stats["first_roll"]:
            started = datetime.fromtimestamp(
                stats["first_roll"],
                TZ
            ).strftime("%b %d, %Y")

        if stats["today_roll"] is not None:
            today_value = f"Roll: {stats['today_roll']}"
        else:
            today_value = "No roll yet."

        embed.add_field(
            name="Today",
            value=today_value,
            inline=True
        )

        best_text = str(stats["best"])

        if stats["best"] == 100 and stats["perfects"] > 0:
            best_text = f"100 (×{stats['perfects']})"

        embed.add_field(
            name="Best roll",
            value=best_text,
            inline=True
        )

        embed.add_field(
            name="Worst roll",
            value=str(stats["worst"]),
            inline=True
        )

        embed.add_field(
            name="Averages",
            value=(
                f"All-time: {stats['avg']:.1f}\n"
                f"Last 10: {stats['avg10']:.1f}"
            ),
            inline=True
        )

        embed.add_field(
            name="All-time",
            value=(
                f"Rolls: {stats['rolls']:,}\n"
                f"Score: {stats['score']:,}"
            ),
            inline=True
        )

        embed.add_field(
            name="Playing since",
            value=started,
            inline=True
        )

        embed.set_footer(text=ogre_say("stats"))
        await interaction.followup.send(
            embed=embed, ephemeral=True
        )

        return

    embed = discord.Embed(
        title=f"{target.name} Statistics",
        color=discord.Color.dark_gray()
    )

    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="Gold coins", value=str(coins), inline=True)

    if today_row:
        today_value = (
            f"Roll: {today_row[0]}\n"
            f"Rank: #{today_rank}"
        )
    else:
        today_value = (
            "Roll: —\n"
            "Rank: —"
        )

    embed.add_field(
        name="Today",
        value=today_value,
        inline=True
    )

    embed.add_field(
        name="Streaks",
        value=(
            f"Current: {current_streak}d\n"
            f"Best: {best_streak}d"
        ),
        inline=True
    )

    # Row 2
    embed.add_field(
        name="Averages",
        value=(
            f"All-time: {stats['avg']:.1f}\n"
            f"Last 10: {stats['avg10']:.1f}"
        ),
        inline=True
    )

    week_rank = (
        f"#{week_stats['rank']}"
        if week_stats["rank"] is not None
        else "—"
    )

    week_best = (
        str(week_stats["best"])
        if week_stats["rolls"] > 0
        else "—"
    )

    embed.add_field(
        name="This Week",
        value=(
            f"Rolls: {week_stats['rolls']}\n"
            f"Score: {week_stats['score']:,}\n"
            f"Rank: {week_rank}\n"
            f"Best: {week_best}"
        ),
        inline=True
    )

    month_rank = (
        f"#{month_stats['rank']}"
        if month_stats["rank"] is not None
        else "—"
    )

    month_best = (
        str(month_stats["best"])
        if month_stats["rolls"] > 0
        else "—"
    )

    embed.add_field(
        name="This Month",
        value=(
            f"Rolls: {month_stats['rolls']}\n"
            f"Score: {month_stats['score']:,}\n"
            f"Rank: {month_rank}\n"
            f"Best: {month_best}"
        ),
        inline=True
    )

    best_text = str(stats["best"])

    if stats["best"] == 100 and stats["perfects"] > 0:
        best_text = f"100 (×{stats['perfects']})"

    embed.add_field(
        name="All-time",
        value=(
            f"Rolls: {stats['rolls']}\n"
            f"Score: {stats['score']:,}\n"
            f"Rank: #{stats['rank']}\n"
            f"Best: {best_text}"
        ),
        inline=True
    )

    playing_since = "Unknown"

    if stats["first_roll"]:
        playing_since = datetime.fromtimestamp(
            stats["first_roll"],
            TZ
        ).strftime("%b %d, %Y")

    embed.add_field(
        name="Playing Since",
        value=playing_since,
        inline=True
    )

    embed.set_footer(text=ogre_say("stats"))
    await interaction.followup.send(embed=embed, ephemeral=True)

@bot.tree.command(
    name="help",
    description="Help and setup instructions"
)
async def help_cmd(interaction: discord.Interaction):

    log_command(interaction, "/help")

    embed = discord.Embed(
        title=BOT_NAME,
        description=(
            "**Daily Roll**\n"
            f"Use the daily **{roll_dice_markup(datetime.now(TZ).date())} Roll** button or `/roll` once per day. "
            "Rolls reset at midnight UK time. The highest roll earns one gold coin.\n\n"
            "**Commands**\n"
            "• `/roll` — Roll your daily number\n"
            "• `/leaderboard` — View gold coin totals\n"
            "• `/stats` — View detailed statistics\n\n"
            "The current daily leader automatically receives the "
            f"**{roll_dice_markup(datetime.now(TZ).date())} Highest Daily Roller** role. A tied roll does not take the crown."
        ),
        color=discord.Color.dark_grey()
    )

    await interaction.response.send_message(
        embed=embed,
        ephemeral=True
    )

async def reply_if_tied_for_highest(interaction, value, roll_message=None):
    """Only respond when this new roll matches a prior day's leader.

    Read the saved UK-day rolls after insertion. Earliest roll wins ties,
    including Ogre's daily bot roll. A reply never changes any roll scores.
    """
    start, end = today_range()
    with db() as con:
        top = con.execute(
            """SELECT user_id, value FROM rolls
               WHERE actor_type IN ('user', 'gamble', 'bot')
                 AND rolled_at >= ? AND rolled_at < ?
               ORDER BY value DESC, rolled_at ASC, rowid ASC LIMIT 1""",
            (start, end),
        ).fetchone()
    if not top or top[1] != value or top[0] == interaction.user.id:
        return
    leader_id = bot.user.id if top[0] == 0 and bot.user else top[0]
    comment = ogre_say("roll_tie", leader=f"<@{leader_id}>", roll=value)
    try:
        message = roll_message or await interaction.original_response()
        await message.reply(
            comment, mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        log_error(f"ROLL TIE REPLY FAILED: {exc!r}")


async def perform_roll(interaction: discord.Interaction):
    start, end = today_range()

    with db() as con:
        row = con.execute(
            """
            SELECT value
            FROM rolls
            WHERE user_id = ?
              AND actor_type = 'user'
              AND rolled_at >= ? AND rolled_at < ?
            LIMIT 1
            """,
            (interaction.user.id, start, end)
        ).fetchone()

    if row:
        value = row[0]
        time_left = get_time_left()

        await interaction.response.send_message(
            f"{interaction.user.mention}\n"
            f"You already rolled **{value}** today.\n"
            f"Try again in {time_left}. {ogre_say('roll_duplicate')}", ephemeral=True
        )
        return

    value = secrets.randbelow(100) + 1

    now = datetime.now(TZ)

    april_fools = (
        now.month == 4 and
        now.day == 1
    )

    if april_fools:
        steps = 10 + secrets.randbelow(11)
        print("--- APRIL FOOLS ACTIVE ---")
    else:
        steps = secrets.randbelow(6)

    if steps == 0:
        upsert_user(interaction.user.id, interaction.user.name)
        success = insert_roll(interaction.user.id, interaction.user.name, value, "user")

        if not success:
            with db() as con:
                row = con.execute(
                    """
                    SELECT value
                    FROM rolls
                    WHERE user_id = ?
                      AND actor_type = 'user'
                      AND rolled_at >= ? AND rolled_at < ?
                    LIMIT 1
                    """,
                    (interaction.user.id, start, end)
                ).fetchone()

            if row:
                existing_value = row[0]
                time_left = get_time_left()

                await interaction.response.send_message(
                    f"{interaction.user.mention}\n"
                    f"You already rolled **{existing_value}** today.\n"
                    f"Try again in {time_left}. {ogre_say('roll_duplicate')}", ephemeral=True
                )
            return

        if value == 100:
            await interaction.response.send_message(
                f"{interaction.user.mention} rolled 💯 {roll_dice_markup(datetime.now(TZ).date())}"
            )
        else:
            await interaction.response.send_message(
                f"{interaction.user.mention} rolled **{value}** {roll_dice_markup(datetime.now(TZ).date())}"
            )

        await reply_if_tied_for_highest(interaction, value)
        await roll_reactions.sync()
        await sync_high_roller_role()
        return

    await interaction.response.send_message(
        f"{interaction.user.mention} rolling..."
    )
    msg = await interaction.original_response()

    for _ in range(steps):

        if april_fools:                                             # April Fools' Day event
            fake = secrets.randbelow(900_000_000) + 100_000_000     # Displays fake massive roll values on April 1st.
        else:                                                       # Real values are still stored in the database.
            fake = secrets.randbelow(100) + 1

            while fake == value:
                fake = secrets.randbelow(100) + 1

        await msg.edit(
            content=f"{interaction.user.mention} rolling {fake:,}"
        )

        if april_fools:
            await asyncio.sleep(0.2)
        else:
            await asyncio.sleep(0.5)

    upsert_user(interaction.user.id, interaction.user.name)
    success = insert_roll(interaction.user.id, interaction.user.name, value, "user")

    if not success:
        with db() as con:
            row = con.execute(
                """
                SELECT value
                FROM rolls
                WHERE user_id = ?
                  AND actor_type = 'user'
                  AND rolled_at >= ? AND rolled_at < ?
                LIMIT 1
                """,
                (interaction.user.id, start, end)
            ).fetchone()

        if row:
            existing_value = row[0]
            time_left = get_time_left()

            # The animation already posted publicly; remove it and reply privately.
            await msg.delete()
            await interaction.followup.send(
                f"You already rolled **{existing_value}** today.\n"
                f"Try again in {time_left}. {ogre_say('roll_duplicate')}",
                ephemeral=True,
            )
        return

    current_streak, _ = calculate_streaks(interaction.user.id)
    milestones = {10, 25, 50, 100, 250, 500, 1000}

    display_value = value

    if april_fools:
        display_value = (
            value * 10_000_000
            + secrets.randbelow(90_000_000)
        )

    if current_streak in milestones:
        await msg.edit(
            content=(
                f"{interaction.user.mention} rolled **{display_value:,}** {roll_dice_markup(datetime.now(TZ).date())}\n"
                f"🔥 {current_streak}-day streak achieved."
            )
        )
    else:
        if value == 100:
            await msg.edit(
                content=f"{interaction.user.mention} rolled 💯 {roll_dice_markup(datetime.now(TZ).date())}"
            )
        else:
            await msg.edit(
                content=f"{interaction.user.mention} rolled **{display_value:,}** {roll_dice_markup(datetime.now(TZ).date())}"
            )

    await reply_if_tied_for_highest(interaction, value, msg)
    await roll_reactions.sync()
    await sync_high_roller_role()


@bot.tree.command(
    name="roll",
    description="Roll a number between 1 and 100 (once per day)"
)
async def roll(interaction: discord.Interaction):
    log_command(interaction, "/roll")

    if interaction.channel_id != ROLL_CHANNEL_ID:
        await interaction.response.send_message(
            f"Use `/roll` in <#{ROLL_CHANNEL_ID}> {roll_dice_markup(datetime.now(TZ).date())}",
            ephemeral=True
        )
        return

    await perform_roll(interaction)

@bot.tree.command(
    name="leaderboard",
    description="View the Hyped all-time gold coin leaderboard"
)
@app_commands.guild_only()
async def leaderboard(interaction: discord.Interaction):
    log_command(interaction, "/leaderboard")
    await show_coin_leaderboard(interaction)

@bot.tree.command(
    name="setchannel",
    description="Set the channel for daily automatic rolls"
)
@app_commands.checks.has_permissions(manage_guild=True)
async def setchannel(interaction: discord.Interaction, channel: discord.TextChannel):

    log_command(interaction, "/setchannel")

    with db() as con:
        con.execute(
            """INSERT INTO guild_channels (guild_id, channel_id, set_at)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id)
               DO UPDATE SET channel_id=excluded.channel_id, set_at=excluded.set_at""",
            (interaction.guild.id, channel.id, int(time.time()))
        )

    await interaction.response.send_message(
        f"Daily rolls will be posted in {channel.mention}",
        ephemeral=True
    )

# ---------------- ADMIN COMMANDS ----------------

if ADMIN_MODE:

    @bot.tree.command(
        name="previewroll",
        description="Owner-only safe preview of the daily roll panel",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def previewroll_admin(interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        await interaction.response.send_message(
            view=build_daily_roll_panel(preview=True),
            allowed_mentions=discord.AllowedMentions.none(), ephemeral=True,
        )

        log_event(f"DAILY ROLL PREVIEW user={interaction.user.id}")

    @bot.tree.command(
        name="previewcoin",
        description="Privately preview the most recent gold coin winner announcement",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def previewcoin_admin(interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID or interaction.guild_id != HYPED_GUILD_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return
        message = coin_winner_message(datetime.now(TZ).date())
        await interaction.response.send_message(
            message or "No gold coin winner was recorded for yesterday.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        log_event(f"GOLD COIN ANNOUNCEMENT PREVIEW user={interaction.user.id}")

    @bot.tree.command(
        name="postroll",
        description="Owner-only post of the daily roll panel",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def postroll_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        if interaction.guild_id != HYPED_GUILD_ID:
            await interaction.response.send_message("Only available in Hyped.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if interaction.channel_id == ROLL_CHANNEL_ID:
            posted = await post_daily_reset_message(refresh_existing=True)
            await interaction.followup.send(
                "Daily roll panel refreshed." if posted else
                "Coins are saved, but the panel could not be refreshed. Check bot permissions/logs.",
                ephemeral=True,
            )
        else:
            # Test posts never reset crowns, grant coins or consume a player's roll.
            await interaction.channel.send(
                view=build_daily_roll_panel(),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await interaction.followup.send("Panel posted. Rolls remain in the daily-roll channel.",
                                            ephemeral=True)
        log_event(f"MANUAL DAILY PANEL user={interaction.user.id}")

    @bot.tree.command(
        name="awardcoin",
        description="Owner-only recovery of one historical daily coin missing from saved rolls",
        guild=discord.Object(id=ADMIN_GUILD_ID),
    )
    @app_commands.describe(day="Winning UK date, YYYY-MM-DD", user="The day's winner",
                           winning_roll="The winning number (1–100)")
    async def awardcoin_admin(interaction: discord.Interaction, day: str,
                              user: discord.Member, winning_roll: app_commands.Range[int, 1, 100]):
        if interaction.user.id != OWNER_ID or interaction.guild_id != HYPED_GUILD_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return
        if user.bot:
            await interaction.response.send_message("Gold coins are for players only.", ephemeral=True)
            return
        try:
            added = award_missing_day(db(), HYPED_GUILD_ID, day, user.id,
                                      user.name, winning_roll, interaction.user.id)
        except ValueError as exc:
            await interaction.response.send_message(f"Invalid date or roll: {exc}", ephemeral=True)
            return
        award = day_award(db(), HYPED_GUILD_ID, day)
        action = "Awarded 1 gold coin" if added else "That day already has a coin"
        await interaction.response.send_message(
            f"{action}: <@{award['user_id']}> · {day} · roll {award['winning_roll']}. "
            f"Total: {coin_total(db(), HYPED_GUILD_ID, award['user_id'])} gold coins.",
            allowed_mentions=discord.AllowedMentions.none(), ephemeral=True,
        )
        log_event(f"MANUAL COIN day={day} user={user.id} added={added} owner={interaction.user.id}")

    @bot.tree.command(
        name="previewroles",
        description="Owner-only preview of the V2 Forever and leadership panel",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def previewroles_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        if interaction.guild is None or interaction.guild.id != HYPED_GUILD_ID:
            await interaction.response.send_message(
                "Role panel is only available in Hyped.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            view=ForeverRoleV2Panel(
                HYPED_GUILD_ID,
                FOREVER_ROLE_ID,
                log_event,
                preview=True,
            ),
            ephemeral=True,
        )

        log_event(
            f"FOREVER ROLE V2 PREVIEW user={interaction.user.id} "
            f"channel={interaction.channel_id}"
        )

    @bot.tree.command(
        name="postroles",
        description="Owner-only post of the Forever role panel",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def postroles_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        if interaction.guild is None or interaction.guild.id != HYPED_GUILD_ID:
            await interaction.response.send_message(
                "Role panel is only available in Hyped.",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            view=ForeverRoleV2Panel(HYPED_GUILD_ID, FOREVER_ROLE_ID, log_event)
        )

        log_event(f"FOREVER ROLE PANEL POSTED user={interaction.user.id} channel={interaction.channel_id}")

    @bot.tree.command(
        name="refreshroles",
        description="Owner-only refresh of the existing Forever role panel",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def refreshroles_admin(interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return
        if interaction.guild is None or interaction.guild.id != HYPED_GUILD_ID:
            await interaction.response.send_message(
                "Role panel is only available in Hyped.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        # Search newest first. Never repost or edit unrelated messages.
        channel = interaction.channel
        panel_message = None
        async for message in channel.history(limit=1000):
            if message.author.id != bot.user.id:
                continue
            found = False
            for row in message.components:
                for component in getattr(row, "children", ()):
                    if getattr(component, "custom_id", None) == "hyped_ogre_forever_role_v2":
                        found = True
                        break
                if found:
                    break
            if found:
                panel_message = message
                break

        if panel_message is None:
            await interaction.followup.send(
                "Ogre cannot find existing Forever role panel in this channel. Nothing changed.",
                ephemeral=True,
            )
            return

        try:
            await panel_message.edit(
                view=ForeverRoleV2Panel(HYPED_GUILD_ID, FOREVER_ROLE_ID, log_event),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            log_error(f"FOREVER ROLE REFRESH FAILED message={panel_message.id}: {exc!r}")
            await interaction.followup.send(
                "Ogre could not edit the existing panel. Nothing reposted.", ephemeral=True
            )
            return

        log_event(f"FOREVER ROLE REFRESHED message={panel_message.id} user={interaction.user.id}")
        await interaction.followup.send(
            f"Forever role panel refreshed in place: {panel_message.jump_url}",
            ephemeral=True,
        )

    @bot.tree.command(
        name="flamepreview",
        description="Owner-only preview of the Flameboard embed",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def flamepreview_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        channel_name = getattr(interaction.channel, "name", "channel")
        jump_url = (
            interaction.channel.jump_url
            if hasattr(interaction.channel, "jump_url")
            else "https://discord.com"
        )

        embed = discord.Embed(
            description=(
                "This is a preview of how a normal message will look once it "
                f"reaches {FLAMEBOARD_THRESHOLD} qualifying reactions.\n\n"
                f"#{channel_name} • [Jump to message]({jump_url})"
            ),
            color=0xD35400,
            timestamp=datetime.now(TZ)
        )

        embed.set_author(name=interaction.user.display_name)
        embed.set_thumbnail(url=interaction.user.display_avatar.url)

        await interaction.response.defer()

        try:
            cast_file = await get_flameboard_cast_file()
            await interaction.followup.send(
                embed=embed,
                file=cast_file
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, discord.HTTPException) as exc:
            log_error(f"FLAMEBOARD PREVIEW FAILED: {exc}")
            await interaction.followup.send(
                "Flameboard preview failed to load the casting image.",
                ephemeral=True
            )

        log_event(
            f"FLAMEBOARD PREVIEW user={interaction.user.id} channel={interaction.channel_id}"
        )

    @bot.tree.command(
        name="flamepreviewmedia",
        description="Owner-only Flameboard preview using an uploaded image, GIF or video",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def flamepreviewmedia_admin(
        interaction: discord.Interaction,
        media: discord.Attachment
    ):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        content_type = media.content_type or ""

        if not (
            content_type.startswith("image/")
            or content_type.startswith("video/")
        ):
            await interaction.response.send_message(
                "Upload an image, GIF or video file.",
                ephemeral=True
            )
            return

        channel_name = getattr(interaction.channel, "name", "channel")

        embed = discord.Embed(
            description=f"#{channel_name} • Preview",
            color=0xD35400,
            timestamp=datetime.now(TZ)
        )

        embed.set_author(name=interaction.user.display_name)
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.set_image(url=FLAMEBOARD_MEDIA_IMAGE_URL)

        await interaction.response.defer()

        try:
            media_file = await media.to_file()
            await interaction.followup.send(
                embed=embed,
                file=media_file
            )
        except (discord.HTTPException, discord.NotFound):
            await interaction.followup.send(
                content=media.url,
                embed=embed
            )

        log_event(
            f"FLAMEBOARD MEDIA PREVIEW user={interaction.user.id} "
            f"channel={interaction.channel_id} type={content_type}"
        )

    @bot.tree.command(
        name="serveraudit",
        description="Owner-only export of server roles, channels, permissions and emojis",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def serveraudit_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild

        if guild is None or guild.id != HYPED_GUILD_ID:
            await interaction.followup.send(
                "Server audit is only available in Hyped.",
                ephemeral=True
            )
            return

        def enabled_permissions(permissions: discord.Permissions):
            return sorted(
                name
                for name, enabled in permissions
                if enabled
            )

        def serialise_overwrites(channel):
            rows = []

            for target, overwrite in channel.overwrites.items():
                allow, deny = overwrite.pair()

                if isinstance(target, discord.Role):
                    target_type = "role"
                else:
                    target_type = "member"

                rows.append({
                    "target_type": target_type,
                    "target_id": target.id,
                    "target_name": getattr(target, "name", str(target)),
                    "allow_value": allow.value,
                    "deny_value": deny.value,
                    "allow": enabled_permissions(allow),
                    "deny": enabled_permissions(deny),
                })

            return sorted(
                rows,
                key=lambda row: (
                    row["target_type"],
                    row["target_name"].lower()
                )
            )

        roles = []

        for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
            roles.append({
                "id": role.id,
                "name": role.name,
                "position": role.position,
                "colour": str(role.colour),
                "colour_value": role.colour.value,
                "hoist": role.hoist,
                "mentionable": role.mentionable,
                "managed": role.managed,
                "is_default": role.is_default(),
                "permissions_value": role.permissions.value,
                "permissions": enabled_permissions(role.permissions),
            })

        channels = []

        for channel in sorted(guild.channels, key=lambda ch: ch.position):
            row = {
                "id": channel.id,
                "name": channel.name,
                "type": str(channel.type),
                "position": channel.position,
                "category_id": channel.category_id,
                "category_name": (
                    channel.category.name
                    if channel.category is not None
                    else None
                ),
                "permission_overwrites": serialise_overwrites(channel),
            }

            if not isinstance(channel, discord.CategoryChannel):
                row["permissions_synced"] = channel.permissions_synced

            if hasattr(channel, "topic"):
                row["topic"] = channel.topic

            if hasattr(channel, "nsfw"):
                row["nsfw"] = channel.nsfw

            if hasattr(channel, "slowmode_delay"):
                row["slowmode_delay"] = channel.slowmode_delay

            if hasattr(channel, "bitrate"):
                row["bitrate"] = channel.bitrate

            if hasattr(channel, "user_limit"):
                row["user_limit"] = channel.user_limit

            channels.append(row)

        emojis = []

        for emoji in sorted(guild.emojis, key=lambda e: e.name.lower()):
            marker = "a" if emoji.animated else ""
            emojis.append({
                "id": emoji.id,
                "name": emoji.name,
                "animated": emoji.animated,
                "available": emoji.available,
                "markup": f"<{marker}:{emoji.name}:{emoji.id}>",
            })

        audit = {
            "generated_at": datetime.now(TZ).isoformat(),
            "bot": BOT_NAME,
            "guild": {
                "id": guild.id,
                "name": guild.name,
                "member_count": guild.member_count,
                "owner_id": guild.owner_id,
                "verification_level": str(guild.verification_level),
                "default_notifications": str(guild.default_notifications),
                "explicit_content_filter": str(guild.explicit_content_filter),
                "features": list(guild.features),
                "system_channel_id": (
                    guild.system_channel.id
                    if guild.system_channel is not None
                    else None
                ),
                "rules_channel_id": (
                    guild.rules_channel.id
                    if guild.rules_channel is not None
                    else None
                ),
            },
            "notes": [
                "This is a read-only structural export.",
                "No message content is included.",
                "Role member counts are intentionally omitted because the bot does not use the privileged members intent.",
            ],
            "emojis": emojis,
            "roles": roles,
            "channels": channels,
        }

        payload = json.dumps(
            audit,
            indent=2,
            ensure_ascii=False
        ).encode("utf-8")

        audit_file = discord.File(
            io.BytesIO(payload),
            filename=f"hyped-server-audit-{datetime.now(TZ).date().isoformat()}.json"
        )

        await interaction.followup.send(
            "Server structure export attached.",
            file=audit_file,
            ephemeral=True
        )

        log_event(f"SERVER AUDIT EXPORTED user={interaction.user.id}")

    @bot.tree.command(
        name="export",
        description="Owner-only export",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def export_admin(interaction: discord.Interaction):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("No.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        # ========================
        # GUILD DATA
        # ========================
        guild_buffer = io.StringIO()
        guild_writer = csv.writer(guild_buffer)

        guild_writer.writerow(["guild_id", "guild_name", "member_count"])

        for g in bot.guilds:
            guild_writer.writerow([g.id, g.name, g.member_count])

        guild_file = discord.File(
            io.BytesIO(guild_buffer.getvalue().encode()),
            filename="guilds.csv"
        )

        # ========================
        # GLOBAL BOT STATS
        # ========================
        with db() as con:
            total_users, total_rolls = con.execute("""
                SELECT COUNT(DISTINCT user_id), COUNT(*)
                FROM rolls
                WHERE actor_type = 'user'
            """).fetchone()

            total_bot_rolls = con.execute("""
                SELECT COUNT(*)
                FROM rolls
                WHERE actor_type = 'bot'
            """).fetchone()[0]

        stats_buffer = io.StringIO()
        stats_writer = csv.writer(stats_buffer)

        stats_writer.writerow(["metric", "value"])
        stats_writer.writerow(["guilds", len(bot.guilds)])
        stats_writer.writerow(["users", total_users or 0])
        stats_writer.writerow(["user_rolls", total_rolls or 0])
        stats_writer.writerow(["bot_rolls", total_bot_rolls or 0])

        stats_file = discord.File(
            io.BytesIO(stats_buffer.getvalue().encode()),
            filename="bot_stats.csv"
        )

        await interaction.followup.send(
            content="Admin export:",
            files=[guild_file, stats_file],
            ephemeral=True
        )

    @bot.tree.command(
        name="user",
        description="Admin view of a user's roll data",
        guild=discord.Object(id=ADMIN_GUILD_ID)
    )
    async def admin_user(
        interaction: discord.Interaction,
        user: discord.User | None = None,
        user_id: str | None = None
    ):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "No.",
                ephemeral=True
            )
            return

        if user:
            uid = user.id

        elif user_id:
            try:
                uid = int(user_id)
            except ValueError:
                await interaction.response.send_message(
                    "Invalid user ID.",
                    ephemeral=True
                )
                return

        else:
            await interaction.response.send_message(
                "Provide a user or user ID.",
                ephemeral=True
            )
            return

        try:
            fetched_user = await bot.fetch_user(uid)
            username = fetched_user.name
        except Exception:
            username = f"Unknown ({uid})"

        with db() as con:

            rolls = con.execute("""
                SELECT value, rolled_at
                FROM rolls
                WHERE user_id = ?
                  AND actor_type = 'user'
                ORDER BY rolled_at
            """, (uid,)).fetchall()

        if not rolls:
            await interaction.response.send_message(
                "User has no rolls.",
                ephemeral=True
            )
            return

        values = [r[0] for r in rolls]

        total_rolls = len(values)
        best_roll = max(values)
        avg_roll = round(sum(values) / total_rolls, 2)

        current, best = calculate_streaks(uid)

        first_roll = datetime.fromtimestamp(rolls[0][1], TZ).strftime("%Y-%m-%d")
        last_roll = datetime.fromtimestamp(rolls[-1][1], TZ).strftime("%Y-%m-%d")

        await interaction.response.send_message(
            f"User: {username}\n"
            f"Rolls: {total_rolls}\n"
            f"Best roll: {best_roll}\n"
            f"Average: {avg_roll}\n"
            f"Current streak: {current}\n"
            f"Best streak: {best}\n"
            f"First roll: {first_roll}\n"
            f"Last roll: {last_roll}",
            ephemeral=True
        )

# Load independently scoped features before connecting to Discord.
async def load_hyped_extensions():
    await bot.add_cog(FlameboardEvents(bot, HYPED_GUILD_ID, sync_flameboard_message))
    if os.getenv("SIM_CHANNEL_ID"):
        await bot.load_extension("cogs.private_sims")
    await bot.load_extension("cogs.lfg_preview")
    await bot.load_extension("cogs.countdown")
    await bot.load_extension("cogs.suggestions")
    await bot.load_extension("hyped_ogre.features.channelstats")
    await bot.load_extension("hyped_ogre.features.characters.wrapped")
    if os.getenv("FOREVER_PVP_HORDE_HOUSE") == "113":
        await bot.load_extension("hyped_ogre.features.market")
    await bot.load_extension("cogs.streams")
    await bot.load_extension("hyped_ogre.features.forever.news")
    await bot.load_extension("cogs.raid_signup")
    await bot.load_extension("hyped_ogre.features.raids.logs_extension")
    await bot.load_extension("hyped_ogre.features.classrooms.extension")
    await bot.load_extension("hyped_ogre.features.raids.notifications")
    await bot.load_extension("hyped_ogre.features.characters.hub")
    await bot.load_extension("hyped_ogre.features.characters.professions_channel")
    await bot.load_extension("hyped_ogre.features.characters.board_admin")
    await bot.load_extension("hyped_ogre.features.guild_member_sync")
    await bot.load_extension("hyped_ogre.features.guild_rank_sync")
    await bot.load_extension("hyped_ogre.features.polls.extension")
    await bot.load_extension("hyped_ogre.features.plays.extension")

bot.setup_hook = load_hyped_extensions

# ---------------- RUN ----------------
required_config = {
    "DISCORD_TOKEN": TOKEN,
    "HYPED_GUILD_ID": HYPED_GUILD_ID,
    "ROLL_CHANNEL_ID": ROLL_CHANNEL_ID,
    "HIGH_ROLLER_ROLE_ID": HIGH_ROLLER_ROLE_ID,
}

missing_config = [
    name for name, value in required_config.items()
    if not value
]

if missing_config:
    raise RuntimeError(
        "Missing required configuration: " + ", ".join(missing_config)
    )

bot.run(TOKEN)


