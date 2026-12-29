"""Public YouTube channels only. No user credentials or search.list calls."""
import asyncio
import logging
import re
from urllib.parse import unquote, urlsplit

import aiohttp

CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")


def channel_filter(text):
    raw = text.strip().rstrip("/")
    if CHANNEL.fullmatch(raw):
        return {"id": raw}
    if not raw.startswith("@"):
        try:
            url = urlsplit(raw if "://" in raw else "https://" + raw)
        except ValueError:
            return None
        if url.scheme not in ("http", "https") or url.netloc.lower() not in (
                "youtube.com", "www.youtube.com", "m.youtube.com"):
            return None
        raw = re.sub(r"/(live|streams|videos|featured)$", "", unquote(url.path).strip("/"))
        if raw.startswith("channel/") and CHANNEL.fullmatch(raw[8:]):
            return {"id": raw[8:]}
    if re.fullmatch(r"@[\w.\-·]{1,50}", raw):
        return {"forHandle": raw}
    return None


async def items(session, resource, **params):
    async with session.get("https://www.googleapis.com/youtube/v3/" + resource,
                           params=params, allow_redirects=False) as response:
        response.raise_for_status()
        rows = (await response.json())["items"]
        if not isinstance(rows, list):
            raise ValueError("Invalid YouTube response")
        return rows


def image(snippet, size):
    thumbs = snippet.get("thumbnails", {})
    return (thumbs.get(size) or thumbs.get("default") or {}).get("url")


def client(key):
    return aiohttp.ClientSession(headers={"X-Goog-Api-Key": key},
                                 timeout=aiohttp.ClientTimeout(total=12))


async def resolve(key, query):
    async with client(key) as session:
        rows = await items(session, "channels", part="snippet,contentDetails", **query)
    if not rows:
        return None
    row = rows[0]
    if not CHANNEL.fullmatch(row["id"]):
        raise ValueError("Bad channel ID")
    snippet = row["snippet"]
    return ("yt:" + row["id"], snippet["title"][:64], image(snippet, "default"),
            row["contentDetails"]["relatedPlaylists"]["uploads"])


async def current(session, name, label, avatar, uploads, previous):
    recent = await items(session, "playlistItems", part="contentDetails",
                         playlistId=uploads, maxResults=49)
    ids = [row["contentDetails"]["videoId"] for row in recent]
    if previous and previous not in ids:
        ids.append(previous)
    if not ids:
        return None
    videos = await items(session, "videos", part="snippet,status,liveStreamingDetails",
                         id=",".join(ids))
    for video in videos:
        snippet = video["snippet"]
        if (snippet["channelId"] == name[3:] and snippet["liveBroadcastContent"] == "live"
                and video["status"]["privacyStatus"] == "public"
                and not video.get("liveStreamingDetails", {}).get("actualEndTime")
                and VIDEO.fullmatch(video["id"])):
            return dict(video_id=video["id"], title=snippet["title"], label=label,
                        profile_image_url=avatar, thumbnail_url=image(snippet, "high"))
    return None


async def poll(key, channels):
    # Missing key in the result means unknown. Only a successful check can end a notice.
    result = {}
    async with client(key) as session:
        async def check(row):
            try:
                result[row[0]] = await current(session, *row)
            except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError,
                    AttributeError, ValueError) as exc:
                logging.warning("YouTube lookup failed for %s (%s, HTTP %s)", row[0],
                                type(exc).__name__, getattr(exc, "status", "-"))
        await asyncio.gather(*(check(row) for row in channels))
    return result
