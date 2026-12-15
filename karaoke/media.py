"""The song cache: fetch a video once, split its vocals once, replay from disk."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

import httpx
from yt_dlp import YoutubeDL

from .align import choose, voice
from .lyrics import Lyrics, subtitled
from .sources import USER_AGENT, safe_thumb, valid_id, watch_url

CONNECTIONS = 8
CHUNK = 1 << 20
STEMS_SCRIPT = Path(__file__).with_name("stems.py")


class _Quiet:
    """yt-dlp logger: failures are reported once, by us."""

    def debug(self, message: str) -> None: ...
    def info(self, message: str) -> None: ...
    def warning(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...


@dataclass
class Song:
    source: str
    id: str
    title: str = ""
    uploader: str = ""
    duration: float = 0.0
    thumb: str = ""
    added: float = 0.0
    status: str = "pending"  # pending | downloading | ready | error
    progress: float = 0.0
    error: str = ""
    stems: str = "none"  # none | pending | splitting | ready | error
    stems_progress: float = 0.0
    comments: str = "none"  # bullet comments: none | missing | ready | empty
    lyrics: str = "none"  # timed lyrics: none | missing | ready | empty
    lyrics_info: dict = field(default_factory=dict)  # which lyrics, whether shown, how far shifted
    recheck: bool = False  # lyrics were chosen before the vocals could be heard
    has_thumb: bool = False

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"

    def public(self) -> dict:
        return {
            "key": self.key,
            "source": self.source,
            "id": self.id,
            "title": self.title,
            "uploader": self.uploader,
            "duration": self.duration,
            "thumb": f"/media/{self.source}/{self.id}/thumb.jpg" if self.has_thumb else self.thumb,
            "status": self.status,
            "progress": round(self.progress, 2),
            "error": self.error,
            "stems": self.stems,
            "stemsProgress": round(self.stems_progress, 2),
            "comments": self.comments == "ready",
            "lyrics": {"state": self.lyrics, **self.lyrics_info},
        }


class Library:
    def __init__(self, root: Path, *, max_height: int = 1080, cookies_from_browser: str | None = None,
                 stems: bool = True, comments: Callable[[str], Awaitable[list]] | None = None,
                 lyrics: Lyrics | None = None) -> None:
        self.root = root
        self.comment_source = comments
        self.lyric_source = lyrics
        self.max_height = max_height
        self.cookies_from_browser = cookies_from_browser
        self.can_split = stems and importlib.util.find_spec("demucs") is not None
        self.songs: dict[str, Song] = {}
        self.on_change: Callable[[], None] = lambda: None
        self.root.mkdir(parents=True, exist_ok=True)
        self._scan()

    # ── catalogue ────────────────────────────────────────────────────────────

    def folder(self, song: Song) -> Path:
        return self.root / song.source / song.id

    def _scan(self) -> None:
        for meta in self.root.glob("*/*/meta.json"):
            try:
                data = json.loads(meta.read_text("utf-8"))
                song = Song(
                    source=data["source"], id=data["id"], title=data.get("title", ""),
                    uploader=data.get("uploader", ""), duration=float(data.get("duration") or 0),
                    thumb=data.get("thumb", ""), added=float(data.get("added") or 0),
                )
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if valid_id(song.source, song.id) and meta.parent == self.folder(song):
                self._refresh(song)
                self.songs[song.key] = song

    def _refresh(self, song: Song) -> None:
        folder = self.folder(song)
        ready = (folder / "video.mp4").exists() and (folder / "audio.m4a").exists()
        split = ready and (folder / "instrumental.m4a").exists() and (folder / "vocals.m4a").exists()
        song.status, song.progress, song.error = ("ready", 1.0, "") if ready else ("pending", 0.0, "")
        song.stems = "ready" if split else "pending" if ready and self.can_split else "none"
        song.has_thumb = (folder / "thumb.jpg").exists()
        saved = folder / "comments.json"
        if song.source != "bili" or not ready or not self.comment_source:
            song.comments = "none"
        elif not saved.exists():
            song.comments = "missing"
        else:
            song.comments = "ready" if saved.stat().st_size > 2 else "empty"
        self._read_lyrics(song)

    def _write_meta(self, song: Song) -> None:
        folder = self.folder(song)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / ".meta.tmp"
        tmp.write_text(json.dumps({
            "source": song.source, "id": song.id, "title": song.title, "uploader": song.uploader,
            "duration": song.duration, "thumb": song.thumb, "added": song.added,
        }, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(folder / "meta.json")

    def remember(self, source: str, id: str, title: str, uploader: str, duration: float, thumb: str) -> Song:
        key = f"{source}:{id}"
        song = self.songs.get(key)
        if song is None:
            song = Song(source=source, id=id, title=title or id, uploader=uploader, duration=duration,
                        thumb=safe_thumb(thumb), added=time.time())
            self._write_meta(song)
            self._refresh(song)
            self.songs[key] = song
        elif song.status == "error":
            song.status, song.error = "pending", ""
        return song

    def saved(self) -> list[Song]:
        songs = [song for song in self.songs.values() if song.status == "ready"]
        return sorted(songs, key=lambda song: song.added, reverse=True)

    # ── fetching ─────────────────────────────────────────────────────────────

    async def fetch(self, song: Song) -> None:
        folder = self.folder(song)
        folder.mkdir(parents=True, exist_ok=True)
        song.status, song.progress, song.error = "downloading", 0.0, ""
        self.on_change()
        try:
            await self._fetch_thumb(song, folder)
            if not (song.source == "bili" and await self._fetch_parallel(song, folder)):
                loop = asyncio.get_running_loop()
                report = lambda value: loop.call_soon_threadsafe(self._progress, song, value)  # noqa: E731
                await asyncio.to_thread(self._fetch_native, song, folder, report)
            await self._finalise(song, folder)
        except Exception as error:
            song.status, song.error = "error", _brief(error)
            print(f"  ! {song.title or song.key}: {song.error}", file=sys.stderr)
        else:
            self._refresh(song)
        self.on_change()

    def _progress(self, song: Song, value: float) -> None:
        value = min(0.97, value * 0.97)
        if value - song.progress >= 0.01:
            song.progress = value
            self.on_change()

    def _options(self, folder: Path) -> dict:
        h = self.max_height
        options = {
            "format": f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b",
            # H.264 + AAC play everywhere, so prefer them over newer codecs.
            "format_sort": ["vcodec:h264", "res", "acodec:aac"],
            "merge_output_format": "mp4",
            "outtmpl": str(folder / "video.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "logger": _Quiet(),
            "retries": 3,
            "js_runtimes": {"deno": {}, "node": {}},
            "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        }
        if self.cookies_from_browser:
            options["cookiesfrombrowser"] = (self.cookies_from_browser,)
        return options

    def _fetch_native(self, song: Song, folder: Path, report: Callable[[float], None]) -> None:
        """yt-dlp's own downloader. Video arrives first, then the much smaller audio."""
        files: dict[str, float] = {}

        def hook(update: dict) -> None:
            status = update.get("status")
            if status not in ("downloading", "finished"):
                return
            total = update.get("total_bytes") or update.get("total_bytes_estimate") or 0
            done = update.get("downloaded_bytes") or 0
            files[update.get("filename") or ""] = 1.0 if status == "finished" else (done / total if total else 0.0)
            parts = list(files.values())
            report(parts[0] * 0.9 + (parts[1] * 0.1 if len(parts) > 1 else 0.0))

        with YoutubeDL({**self._options(folder), "progress_hooks": [hook]}) as ydl:
            ydl.extract_info(watch_url(song.source, song.id), download=True)

    def _resolve(self, song: Song, folder: Path) -> dict:
        with YoutubeDL(self._options(folder)) as ydl:
            return ydl.extract_info(watch_url(song.source, song.id), download=False)

    async def _fetch_parallel(self, song: Song, folder: Path) -> bool:
        """Bilibili throttles each connection, so pull the files over several at once.

        Returns False when the video is not offered as plain separate files, in
        which case yt-dlp's own downloader takes over.
        """
        info = await asyncio.to_thread(self._resolve, song, folder)
        formats = info.get("requested_formats") or []
        video = next((f for f in formats if f.get("vcodec") not in (None, "none")), None)
        audio = next((f for f in formats if f.get("acodec") not in (None, "none") and f is not video), None)
        if len(formats) != 2 or not video or not audio or any(f.get("protocol") != "https" for f in formats):
            return False

        parts = [folder / f".part-{f['format_id']}" for f in (video, audio)]
        try:
            limits = httpx.Limits(max_connections=CONNECTIONS)
            async with httpx.AsyncClient(timeout=30, limits=limits, follow_redirects=True) as client:
                sizes = [await _size(client, f) for f in (video, audio)]
                total, done = sum(sizes), 0

                def advance(count: int) -> None:
                    nonlocal done
                    done += count
                    self._progress(song, done / total)

                for f, size, part in zip((video, audio), sizes, parts):
                    await _ranged(client, f, part, size, advance)

            tmp = folder / ".video.tmp.mp4"
            await _run("ffmpeg", "-v", "error", "-y", "-i", str(parts[0]), "-i", str(parts[1]),
                       "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart",
                       "-f", "mp4", str(tmp))
            tmp.replace(folder / "video.mp4")
            return True
        except (httpx.HTTPError, ExceptionGroup, KeyError, ValueError, RuntimeError) as error:
            print(f"  ! parallel fetch failed, falling back: {_brief(error)}", file=sys.stderr)
            song.progress = 0.0
            return False
        finally:
            for part in parts:
                part.unlink(missing_ok=True)

    async def _fetch_thumb(self, song: Song, folder: Path) -> None:
        url = safe_thumb(song.thumb)
        if song.has_thumb or not url:
            return
        try:
            async with httpx.AsyncClient(timeout=10, headers={"User-Agent": USER_AGENT}) as client:
                response = await client.get(url)
        except httpx.HTTPError:
            return
        is_image = response.headers.get("content-type", "").startswith("image/")
        if response.status_code == 200 and is_image and len(response.content) < 2_000_000:
            (folder / "thumb.jpg").write_bytes(response.content)
            song.has_thumb = True

    async def _finalise(self, song: Song, folder: Path) -> None:
        """Pull the soundtrack out next to the video; the display decodes it on its own."""
        video = folder / "video.mp4"
        if not video.exists():
            raise RuntimeError("Nothing was downloaded")
        codec = (await _run("ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", str(video))).strip()
        if not codec:
            raise RuntimeError("This video has no sound")
        encode = ["-c:a", "copy"] if codec == "aac" else ["-c:a", "aac", "-b:a", "192k"]
        tmp = folder / ".audio.tmp.m4a"
        await _run("ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", "-map", "0:a:0", *encode,
                   "-movflags", "+faststart", "-f", "mp4", str(tmp))
        tmp.replace(folder / "audio.m4a")
        try:
            song.duration = float(await _run("ffprobe", "-v", "error", "-show_entries", "format=duration",
                                             "-of", "csv=p=0", str(folder / "audio.m4a")))
        except ValueError:
            pass
        self._write_meta(song)

    # ── bullet comments ──────────────────────────────────────────────────────

    async def fetch_comments(self, song: Song) -> None:
        """Save the video's bullet comments next to it. Tried once per run."""
        try:
            comments = await self.comment_source(song.id)
        except Exception as error:
            song.comments = "none"
            print(f"  ! no bullet comments for {song.title or song.key}: {_brief(error)}", file=sys.stderr)
            return
        folder = self.folder(song)
        tmp = folder / ".comments.tmp"
        tmp.write_text(json.dumps(comments, ensure_ascii=False, separators=(",", ":")), "utf-8")
        tmp.replace(folder / "comments.json")
        song.comments = "ready" if comments else "empty"
        self.on_change()

    # ── lyrics ───────────────────────────────────────────────────────────────

    def _saved_lyrics(self, song: Song) -> dict | None:
        try:
            saved = json.loads((self.folder(song) / "lyrics.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return saved if isinstance(saved, dict) else None

    def _read_lyrics(self, song: Song) -> None:
        saved = self._saved_lyrics(song)
        song.lyrics_info, song.recheck = {}, False
        if saved is None:
            song.lyrics = "missing" if self.lyric_source else "none"
            return
        song.lyrics = "ready" if saved.get("lines") else "empty"
        if song.lyrics == "ready":
            song.lyrics_info = {
                "key": f"{saved.get('source')}:{saved.get('id')}",
                "name": str(saved.get("name") or ""), "artist": str(saved.get("artist") or ""),
                "show": saved.get("show") is not False, "offset": float(saved.get("offset") or 0),
            }
        song.recheck = bool(self.lyric_source and saved.get("by") != "hand" and not saved.get("checked")
                            and (self.folder(song) / "vocals.m4a").exists())

    def _write_lyrics(self, song: Song, lyrics: dict) -> None:
        folder = self.folder(song)
        tmp = folder / ".lyrics.tmp"
        tmp.write_text(json.dumps(lyrics, ensure_ascii=False, separators=(",", ":")), "utf-8")
        tmp.replace(folder / "lyrics.json")
        self._read_lyrics(song)
        self.on_change()

    async def _voice(self, song: Song):
        """The song's vocal track as a loudness curve, when there is one that can be gone by."""
        vocals = self.folder(song) / "vocals.m4a"
        return await asyncio.to_thread(voice, vocals) if vocals.exists() else None

    async def find_lyrics(self, song: Song) -> None:
        """Look the lyrics up and, where the vocals can be heard, choose and place them by the voice.

        Tried once per run, and again once the vocals have been split off.
        """
        song.recheck = False
        try:
            await self._find_lyrics(song)
        except Exception as error:
            if song.lyrics == "missing":
                song.lyrics = "none"
                self.on_change()
            print(f"  ! no lyrics for {song.title or song.key}: {_brief(error)}", file=sys.stderr)

    async def _find_lyrics(self, song: Song) -> None:
        options = await self.lyric_source.options(song.title, song.uploader, song.duration)
        checked = (self.folder(song) / "vocals.m4a").exists()  # else looked at again once they are split off
        heard = await self._voice(song) if checked else None
        before = self._saved_lyrics(song) or {}
        if before.get("by") == "hand":
            return  # chosen by hand in the meantime
        if heard is None:
            chosen, offset = next((option for option in options if option["sure"]), None), 0.0
        else:
            chosen, offset = await asyncio.to_thread(choose, heard, options)
        self._write_lyrics(song, {
            **({key: chosen[key] for key in ("source", "id", "name", "artist")} if chosen else {}),
            "by": "auto", "checked": checked,
            "show": before["show"] if isinstance(before.get("show"), bool) else not subtitled(song.title),
            "offset": offset, "lines": chosen["lines"] if chosen else [],
        })

    async def pick_lyrics(self, song: Song, source: str, id: str, name: str, artist: str) -> None:
        """Use the lyrics someone chose. Raises LyricsError when they cannot be had."""
        lyrics = await self.lyric_source.load(source, id, name, artist, song.title)
        heard = await self._voice(song)
        offset = (await asyncio.to_thread(choose, heard, [lyrics]))[1] if heard is not None else 0.0
        self._write_lyrics(song, {**lyrics, "by": "hand", "checked": True, "show": True, "offset": offset})

    def clear_lyrics(self, song: Song) -> None:
        self._write_lyrics(song, {"by": "hand", "checked": True, "lines": []})

    def set_lyrics(self, song: Song, show: bool | None = None, offset: float | None = None) -> None:
        saved = self._saved_lyrics(song)
        if not saved or not saved.get("lines"):
            return
        if show is not None:
            saved["show"] = show
        if offset is not None:
            saved["offset"] = round(max(-600.0, min(600.0, offset)), 2)
            saved["by"] = "hand"  # timing set by hand is not second-guessed
        self._write_lyrics(song, saved)

    # ── vocal separation ─────────────────────────────────────────────────────

    async def split(self, song: Song) -> None:
        folder = self.folder(song)
        song.stems, song.stems_progress = "splitting", 0.0
        self.on_change()
        log = folder / "stems.log"
        code = -1
        with open(log, "wb") as errors:
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(STEMS_SCRIPT), str(folder / "audio.m4a"), str(folder),
                stdout=asyncio.subprocess.PIPE, stderr=errors,
            )
            try:
                async for line in process.stdout:
                    try:
                        value = float(json.loads(line)["progress"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if value - song.stems_progress >= 0.01:
                        song.stems_progress = value
                        self.on_change()
                code = await process.wait()
            finally:
                if process.returncode is None:
                    process.kill()
        done = code == 0 and (folder / "instrumental.m4a").exists() and (folder / "vocals.m4a").exists()
        song.stems = "ready" if done else "error"
        if done:
            log.unlink(missing_ok=True)
            self._read_lyrics(song)  # lyrics chosen blind can now be set against the voice
        else:
            print(f"  ! could not split vocals for {song.title or song.key} (see {log})", file=sys.stderr)
        self.on_change()


async def _size(client: httpx.AsyncClient, fmt: dict) -> int:
    response = await client.get(fmt["url"], headers={**(fmt.get("http_headers") or {}), "Range": "bytes=0-0"})
    if response.status_code != 206:
        raise ValueError("Server does not support ranged downloads")
    return int(response.headers["content-range"].rsplit("/", 1)[1])


async def _ranged(client: httpx.AsyncClient, fmt: dict, dest: Path, size: int,
                  advance: Callable[[int], None]) -> None:
    headers = fmt.get("http_headers") or {}
    chunks = [(start, min(start + CHUNK, size) - 1) for start in range(0, size, CHUNK)]
    chunks.reverse()
    fd = os.open(dest, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o644)

    async def worker() -> None:
        while chunks:
            start, end = chunks.pop()
            for attempt in range(4):
                got = 0
                try:
                    request = {**headers, "Range": f"bytes={start}-{end}"}
                    async with client.stream("GET", fmt["url"], headers=request) as response:
                        if response.status_code != 206:
                            raise httpx.HTTPError("Ranged download refused")
                        async for data in response.aiter_bytes():
                            os.pwrite(fd, data, start + got)
                            got += len(data)
                            advance(len(data))
                    if got != end - start + 1:
                        raise httpx.HTTPError("Incomplete response")
                    break
                except httpx.HTTPError:
                    advance(-got)
                    if attempt == 3:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))

    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(CONNECTIONS):
                group.create_task(worker())
    finally:
        os.close(fd)


async def _run(*command: str) -> str:
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await process.communicate()
    if process.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"{command[0]} failed")
    return out.decode("utf-8", "replace")


def _brief(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    text = str(error).replace("ERROR: ", "").split("; please report")[0].strip() or type(error).__name__
    return text.splitlines()[0][:200]
