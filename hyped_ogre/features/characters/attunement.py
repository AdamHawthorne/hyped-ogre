"""Horde Onyxia attunement: track only required, completed quests."""
import json

REQUIRED = frozenset((4903, 4941, 4974, 6566, 6567, 6568, 6569, 6570,
                      6582, 6583, 6584, 6585, 6601, 6602))
FINAL = 6602


def parse(payload):
    """Return None for unknown or malformed responses; [] means verified zero."""
    if not isinstance(payload, dict):
        return None
    entries = payload.get("quests", payload.get("completed_quests"))
    if not isinstance(entries, list):
        return None
    ids = set()
    for entry in entries:
        if isinstance(entry, dict):
            quest = entry.get("quest", entry)
            ident = quest.get("id") if isinstance(quest, dict) else None
        else:
            ident = entry
        if type(ident) is not int or ident <= 0:
            return None
        if ident in REQUIRED:
            ids.add(ident)
    return sorted(ids)


def decode(raw):
    if raw is None:
        return None
    try:
        return parse({"quests": json.loads(raw)})
    except (TypeError, ValueError):
        return None


def encode(ids):
    return None if ids is None else json.dumps(ids)


def merge(previous, current):
    if previous is None and current is None:
        return None
    return sorted(set(previous or ()) | set(current or ()))


def counts_as_attuned(ids):
    """Count characters with only the final hand-in left as ready on the board."""
    done = REQUIRED.intersection(ids or ())
    return FINAL in done or len(done) >= len(REQUIRED) - 1


def display(ids, guild=None):
    if ids is None:
        return ""
    done = REQUIRED.intersection(ids)
    if counts_as_attuned(done):
        emoji = next((e for e in getattr(guild, "emojis", ()) if e.name == "check"), None)
        return str(emoji) if emoji is not None else f"{len(REQUIRED) if FINAL in done else len(done)}/{len(REQUIRED)}"
    return f"{len(done)}/{len(REQUIRED)}"
