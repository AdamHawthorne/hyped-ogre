"""Season one starts at midnight UK time on the first progression raid date."""
from datetime import datetime
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
START = datetime(2026, 12, 9, tzinfo=UK)


def in_season(value):
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UK)
    return when >= START
