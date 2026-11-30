"""Search Bilibili and YouTube."""

from __future__ import annotations

import asyncio
import html
import re
import uuid
from urllib.parse import urlparse

import httpx
from yt_dlp import YoutubeDL

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Anything outside this range is not a song: clips, compilations, live streams.
MIN_SECONDS = 30
MAX_SECONDS = 20 * 60

IDS = {"bili": re.compile(r"BV[0-9A-Za-z]{10}"), "yt": re.compile(r"[0-9A-Za-z_-]{11}")}
YOUTUBE_LINK = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/)|youtu\.be/)([0-9A-Za-z_-]{11})")
THUMB_HOSTS = (".hdslb.com", ".ytimg.com")
TAGS = re.compile(r"<[^>]+>")
COMMENT = re.compile(r'<d p="([^"]+)">(.*?)</d>', re.S)
MAX_COMMENTS = 3000


class SearchError(Exception):
    pass


def valid_id(source: str, id: str) -> bool:
    return source in IDS and bool(IDS[source].fullmatch(id))


def watch_url(source: str, id: str) -> str:
    if source == "bili":
        return f"https://www.bilibili.com/video/{id}"
    return f"https://www.youtube.com/watch?v={id}"


def safe_thumb(url: str) -> str:
    """Only thumbnails from the two sites' image hosts are ever fetched."""
    try:
        parts = urlparse(url)
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.scheme == "https" and any(host.endswith(h) for h in THUMB_HOSTS):
        return url
    return ""


def _seconds(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    total = 0.0
    for part in str(value or "").split(":"):
        if not part.strip().isdigit():
            return 0.0
        total = total * 60 + int(part)
    return total


def _is_song(duration: float) -> bool:
    return MIN_SECONDS <= duration <= MAX_SECONDS


def _bili_thumb(pic: str) -> str:
    if not pic:
        return ""
    if pic.startswith("//"):
        pic = "https:" + pic
    pic = pic.replace("http://", "https://", 1)
    return safe_thumb(pic.split("@")[0] + "@320w_180h_1c.jpg")


class Search:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"},
            timeout=15,
            follow_redirects=True,
        )
        self.http.cookies.set("buvid3", f"{uuid.uuid4()}infoc", domain=".bilibili.com")

    async def close(self) -> None:
        await self.http.aclose()

    async def __call__(self, source: str, query: str) -> list[dict]:
        query = query.strip()[:200]
        if not query:
            return []
        # A pasted link or id goes straight to that video.
        if match := IDS["bili"].search(query):
            return await self._bili_video(match.group(0))
        if match := YOUTUBE_LINK.search(query):
            return await asyncio.to_thread(_yt_video, match.group(1))
        if source == "bili":
            return await self._bili_search(query)
        if source == "yt":
            return await asyncio.to_thread(_yt_search, query)
        raise SearchError("Unknown source")

    async def _bili_api(self, path: str, params: dict) -> dict:
        for attempt in range(2):
            try:
                response = await self.http.get(f"https://api.bilibili.com{path}", params=params)
                payload = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise SearchError("Bilibili is not reachable") from error
            if payload.get("code") == 0:
                return payload.get("data") or {}
            if attempt == 0:
                # Usually a stale visitor cookie: pick up fresh ones and retry.
                try:
                    await self.http.get("https://www.bilibili.com/")
                except httpx.HTTPError:
                    pass
        raise SearchError(payload.get("message") or "Bilibili search failed")

    async def _bili_search(self, query: str) -> list[dict]:
        data = await self._bili_api(
            "/x/web-interface/search/type",
            {"search_type": "video", "keyword": query, "page": 1, "page_size": 30},
        )
        results = []
        for video in data.get("result") or []:
            duration = _seconds(video.get("duration"))
            if video.get("type") != "video" or not valid_id("bili", video.get("bvid", "")) or not _is_song(duration):
                continue
            results.append({
                "source": "bili",
                "id": video["bvid"],
                "title": html.unescape(TAGS.sub("", video.get("title") or "")).strip(),
                "uploader": video.get("author") or "",
                "duration": duration,
                "thumb": _bili_thumb(video.get("pic") or ""),
            })
        return results

    async def bullet_comments(self, bvid: str) -> list[list]:
        """A video's current pool of bullet comments, as [seconds, colour, text] in time order."""
        data = await self._bili_api("/x/web-interface/view", {"bvid": bvid})
        if not data.get("cid"):
            return []
        try:
            response = await self.http.get(f"https://comment.bilibili.com/{data['cid']}.xml")
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise SearchError("Bilibili comments are not reachable") from error

        comments = []
        for attributes, body in COMMENT.findall(response.text):
            fields = attributes.split(",")
            text = " ".join(html.unescape(body).split())[:80]
            try:
                seconds, mode, colour = float(fields[0]), int(fields[1]), int(fields[3])
            except (IndexError, ValueError):
                continue
            # Modes above 6 are positioned or scripted comments, not plain text.
            if text and mode <= 6:
                comments.append([round(seconds, 2), f"#{colour & 0xFFFFFF:06x}", text])
        comments.sort(key=lambda comment: comment[0])
        return comments[:: -(-len(comments) // MAX_COMMENTS) or 1]

    async def _bili_video(self, bvid: str) -> list[dict]:
        data = await self._bili_api("/x/web-interface/view", {"bvid": bvid})
        if not data.get("bvid"):
            return []
        return [{
            "source": "bili",
            "id": data["bvid"],
            "title": (data.get("title") or "").strip(),
            "uploader": (data.get("owner") or {}).get("name") or "",
            "duration": _seconds(data.get("duration")),
            "thumb": _bili_thumb(data.get("pic") or ""),
        }]


def _yt_item(entry: dict) -> dict:
    return {
        "source": "yt",
        "id": entry["id"],
        "title": (entry.get("title") or "").strip(),
        "uploader": entry.get("channel") or entry.get("uploader") or "",
        "duration": _seconds(entry.get("duration")),
        "thumb": f"https://i.ytimg.com/vi/{entry['id']}/mqdefault.jpg",
    }


def _yt_search(query: str) -> list[dict]:
    options = {"extract_flat": True, "quiet": True, "no_warnings": True, "skip_download": True}
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"ytsearch25:{query}", download=False)
    except Exception as error:
        raise SearchError("YouTube is not reachable") from error
    return [
        _yt_item(entry)
        for entry in (info or {}).get("entries") or []
        if entry and valid_id("yt", entry.get("id") or "") and _is_song(_seconds(entry.get("duration")))
    ]


def _yt_video(id: str) -> list[dict]:
    options = {"extract_flat": True, "quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(watch_url("yt", id), download=False, process=False)
    except Exception as error:
        raise SearchError("YouTube is not reachable") from error
    return [_yt_item(info)] if info and info.get("id") else []
