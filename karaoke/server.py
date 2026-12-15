"""The room: one queue, one screen, any number of remotes."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse

import segno
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from .lyrics import Lyrics, LyricsError, guess
from .media import Library, Song
from .share import relayed
from .sources import Search, SearchError, valid_id

WEB = Path(__file__).parent / "web"
VOCAL_LEVELS = (0.0, 0.25, 0.5, 0.75, 1.0)
KEY_RANGE = 6


class Room:
    def __init__(self, data: Path, library: Library, remote_url: str) -> None:
        self.file = data / "state.json"
        self.library = library
        self.remote_url = remote_url
        self.queue: list[dict] = []
        self.current: dict | None = None
        self.paused = False
        self.key = 0
        self.vocal = 1.0  # how much of the original voice is left in
        self.comments = False  # bullet comments over the video
        self.position = 0.0
        self.duration = 0.0
        self.clients: dict[WebSocket, str] = {}
        self.downloads = asyncio.Event()
        self.splits = asyncio.Event()
        self.lookups = asyncio.Event()
        self._flush: asyncio.TimerHandle | None = None
        self._sending = asyncio.Lock()
        self._saved = ""
        library.on_change = self.changed
        self._restore()

    # ── persistence ──────────────────────────────────────────────────────────

    def _restore(self) -> None:
        try:
            saved = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            return
        known = lambda e: isinstance(e, dict) and e.get("song") in self.library.songs and e.get("id")  # noqa: E731
        self.queue = [{"id": e["id"], "song": e["song"]} for e in saved.get("queue") or [] if known(e)]
        current = saved.get("current")
        if known(current):
            self.queue.insert(0, {"id": current["id"], "song": current["song"]})
        if saved.get("vocal") in VOCAL_LEVELS:
            self.vocal = saved["vocal"]
        self.comments = saved.get("comments") is True

    def _save(self) -> None:
        text = json.dumps({"current": self.current, "queue": self.queue, "vocal": self.vocal,
                           "comments": self.comments}, ensure_ascii=False)
        if text == self._saved:
            return
        self._saved = text
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(text, "utf-8")
        tmp.replace(self.file)

    # ── broadcasting ─────────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        songs = self.library.songs
        return {
            "type": "state",
            "current": self.current,
            "queue": self.queue,
            "songs": {e["song"]: songs[e["song"]].public() for e in self._entries()},
            "paused": self.paused,
            "key": self.key,
            "vocal": self.vocal,
            "comments": self.comments,
            "position": round(self.position, 2),
            "duration": round(self.duration, 2),
            "displays": sum(role == "display" for role in self.clients.values()),
            "remote": self.remote_url,
        }

    def changed(self) -> None:
        """Queue a state broadcast; bursts of changes collapse into one message."""
        if self._flush is None:
            self._flush = asyncio.get_running_loop().call_later(0.04, self._publish)

    def _publish(self) -> None:
        self._flush = None
        self._save()
        asyncio.ensure_future(self.send(self.snapshot()))

    async def send(self, message: dict, role: str | None = None) -> None:
        text = json.dumps(message, ensure_ascii=False)
        async with self._sending:
            for socket, its_role in list(self.clients.items()):
                if role and its_role != role:
                    continue
                try:
                    await socket.send_text(text)
                except Exception:
                    self.clients.pop(socket, None)

    # ── the queue ────────────────────────────────────────────────────────────

    def _entries(self) -> list[dict]:
        return ([self.current] if self.current else []) + self.queue

    def _song(self, entry: dict | None) -> Song | None:
        return self.library.songs.get(entry["song"]) if entry else None

    def advance(self) -> None:
        """Move on to the next song that can be played."""
        self.current = None
        for index, entry in enumerate(self.queue):
            if self._song(entry).status != "error":
                self.current = self.queue.pop(index)
                break
        song = self._song(self.current)
        self.key = 0
        self.paused = False
        self.position = 0.0
        self.duration = song.duration if song else 0.0
        self.downloads.set()
        self.splits.set()
        self.lookups.set()
        self.changed()

    def start(self) -> None:
        if self.current is None:
            self.advance()

    def _add(self, m: dict) -> None:
        source, id = str(m.get("source", "")), str(m.get("id", ""))
        if not valid_id(source, id):
            return
        try:
            duration = max(0.0, float(m.get("duration") or 0))
        except (TypeError, ValueError):
            duration = 0.0
        song = self.library.remember(
            source, id, str(m.get("title") or "")[:300], str(m.get("uploader") or "")[:120],
            duration, str(m.get("thumb") or "")[:500],
        )
        self.queue.append({"id": secrets.token_hex(4), "song": song.key})
        if self.current is None:
            self.advance()
        else:
            self.downloads.set()
            self.splits.set()
            self.lookups.set()
            self.changed()

    async def handle(self, role: str, m: dict) -> None:
        kind = m.get("type")
        if kind == "add":
            self._add(m)
        elif kind == "remove":
            self.queue = [e for e in self.queue if e["id"] != m.get("id")]
            self.changed()
        elif kind == "move":
            entry = next((e for e in self.queue if e["id"] == m.get("id")), None)
            if entry and isinstance(m.get("to"), int):
                self.queue.remove(entry)
                self.queue.insert(max(0, min(len(self.queue), m["to"])), entry)
                self.downloads.set()
                self.lookups.set()
                self.changed()
        elif kind == "retry":
            song = self.library.songs.get(str(m.get("song")))
            if song and song.status == "error":
                song.status, song.error = "pending", ""
                self.downloads.set()
                self.lookups.set()
                self.start()
                self.changed()
        elif kind == "skip":
            if self.current:
                self.advance()
        elif kind in ("play", "pause"):
            if self.current:
                self.paused = kind == "pause"
                self.changed()
        elif kind == "seek":
            position = _number(m.get("position"))
            if self.current and position is not None:
                self.position = max(0.0, min(position, self.duration or position))
                await self.send({"type": "seek", "position": self.position}, "display")
                await self._tick()
        elif kind == "key":
            value = _number(m.get("value"))
            if value is not None:
                self.key = max(-KEY_RANGE, min(KEY_RANGE, round(value)))
                self.changed()
        elif kind == "vocal":
            value = _number(m.get("value"))
            if value is not None:
                self.vocal = min(VOCAL_LEVELS, key=lambda level: abs(level - value))
                self.changed()
        elif kind == "comments":
            if isinstance(m.get("value"), bool):
                self.comments = m["value"]
                self.changed()
        elif kind == "lyrics":
            # Shown or not, and shifted how far: both belong to the song and are kept with it.
            song = self.library.songs.get(str(m.get("song")))
            show = m.get("show") if isinstance(m.get("show"), bool) else None
            if song and song.lyrics == "ready":
                self.library.set_lyrics(song, show=show, offset=_number(m.get("offset")))
        elif role == "display" and self.current and m.get("id") == self.current["id"]:
            if kind == "tick":
                position, duration = _number(m.get("position")), _number(m.get("duration"))
                if position is not None and duration is not None:
                    self.position, self.duration = position, duration
                    await self._tick()
            elif kind == "ended":
                self.advance()

    async def _tick(self) -> None:
        tick = {"type": "tick", "position": round(self.position, 2), "duration": round(self.duration, 2)}
        await self.send(tick, "remote")

    # ── background work, always in playing order ─────────────────────────────

    def _next(self, wanted) -> Song | None:
        for entry in self._entries():
            song = self._song(entry)
            if song and wanted(song):
                return song
        return None

    async def download_loop(self) -> None:
        while True:
            song = self._next(lambda s: s.status == "pending" or s.comments == "missing")
            if song is None:
                self.downloads.clear()
                await self.downloads.wait()
                continue
            if song.status != "pending":
                await self.library.fetch_comments(song)
                continue
            await self.library.fetch(song)
            if song.status == "error" and self.current and self.current["song"] == song.key:
                # Leave the failed song at the front of the queue and move on.
                self.queue.insert(0, self.current)
                self.advance()
            self.splits.set()
            self.changed()

    async def split_loop(self) -> None:
        while True:
            song = self._next(lambda s: s.status == "ready" and s.stems == "pending")
            if song is None:
                self.splits.clear()
                await self.splits.wait()
                continue
            await self.library.split(song)
            self.lookups.set()

    async def lyric_loop(self) -> None:
        while True:
            song = self._next(lambda s: s.status != "error" and (s.lyrics == "missing" or s.recheck))
            if song is None:
                self.lookups.clear()
                await self.lookups.wait()
                continue
            await self.library.find_lyrics(song)


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value)


async def _guard(loop_factory) -> None:
    """Keep a background loop alive through unexpected errors."""
    while True:
        try:
            await loop_factory()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print(f"  ! {type(error).__name__}: {error}", file=sys.stderr)
            await asyncio.sleep(1)


class Assets(StaticFiles):
    """Interface files, always revalidated so edits show up on reload."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class Media(StaticFiles):
    """The song files. The public link shares the remote, not the recordings."""

    async def get_response(self, path, scope):
        if relayed(Headers(scope=scope)) and Path(path).name != "thumb.jpg":
            return PlainTextResponse("Songs are not shared through this link.", status_code=403)
        return await super().get_response(path, scope)


def create_app(data: Path, remote_url: str, *, max_height: int = 1080,
               cookies_from_browser: str | None = None, stems: bool = True) -> Starlette:
    data.mkdir(parents=True, exist_ok=True)
    finder = Search()
    words = Lyrics()
    library = Library(data / "media", max_height=max_height, cookies_from_browser=cookies_from_browser,
                      stems=stems, comments=finder.bullet_comments, lyrics=words)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        room = app.state.room = Room(data, library, remote_url)
        room.start()
        room.downloads.set()
        room.splits.set()
        room.lookups.set()
        workers = [asyncio.create_task(_guard(loop)) for loop in (room.download_loop, room.split_loop, room.lyric_loop)]
        try:
            yield
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            await finder.close()
            await words.close()

    async def page(request: Request) -> Response:
        display = request.url.path.rstrip("/") == "/display"
        if display and relayed(request.headers):
            return PlainTextResponse("The display opens only on the karaoke machine's own network.", status_code=403)
        return FileResponse(WEB / ("display.html" if display else "remote.html"), headers={"Cache-Control": "no-cache"})

    async def search(request: Request) -> Response:
        source = request.query_params.get("source", "bili")
        try:
            results = await finder(source, request.query_params.get("q", ""))
        except SearchError as error:
            return JSONResponse({"error": str(error)}, status_code=502)
        return JSONResponse({"results": results})

    async def saved(request: Request) -> Response:
        return JSONResponse({"results": [song.public() for song in library.saved()[:300]]})

    async def lyrics(request: Request) -> Response:
        """GET: the lyrics on offer for a song. POST: use one of them, or none."""
        failed = lambda message, status: JSONResponse({"error": message}, status_code=status)  # noqa: E731
        if request.method == "GET":
            song = library.songs.get(request.query_params.get("song", ""))
            if not song:
                return failed("That song is not saved here.", 404)
            text = request.query_params.get("q", "").strip()
            try:
                results = await words.candidates(song.title, song.uploader, song.duration, text)
            except LyricsError as error:
                return failed(f"{error}.", 502)
            return JSONResponse({"query": text or guess(song.title), "results": results})

        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return failed("Not from this page.", 403)
        try:
            choice = await request.json()
        except ValueError:
            choice = None
        song = library.songs.get(str(choice.get("song"))) if isinstance(choice, dict) else None
        if not song:
            return failed("That song is not saved here.", 404)
        if choice.get("source") is None:
            library.clear_lyrics(song)
            return JSONResponse({})
        try:
            await library.pick_lyrics(song, str(choice.get("source")), str(choice.get("id")),
                                      str(choice.get("name") or "")[:200], str(choice.get("artist") or "")[:200])
        except LyricsError as error:
            return failed(f"{error}.", 502)
        return JSONResponse({})

    async def qr(request: Request) -> Response:
        out = io.BytesIO()
        segno.make(remote_url, error="m").save(
            out, kind="svg", border=0, dark="#15132d", light=None, xmldecl=False, omitsize=True
        )
        return Response(out.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})

    async def socket(ws: WebSocket) -> None:
        # Pages from other sites must not be able to drive the queue.
        origin = ws.headers.get("origin")
        if origin and urlparse(origin).netloc != ws.headers.get("host"):
            await ws.close(code=1008)
            return
        room: Room = ws.app.state.room
        # Whoever arrives through the public link is a remote, whatever they ask to be.
        role = "display" if ws.query_params.get("role") == "display" and not relayed(ws.headers) else "remote"
        await ws.accept()
        room.clients[ws] = role
        room.changed()
        try:
            while True:
                message = await ws.receive_json()
                if isinstance(message, dict):
                    await room.handle(role, message)
        except (WebSocketDisconnect, ValueError, RuntimeError):
            pass
        finally:
            room.clients.pop(ws, None)
            room.changed()

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", page),
            Route("/display", page),
            Route("/api/search", search),
            Route("/api/saved", saved),
            Route("/api/lyrics", lyrics, methods=["GET", "POST"]),
            Route("/qr.svg", qr),
            WebSocketRoute("/ws", socket),
            Mount("/media", Media(directory=library.root)),
            Mount("/static", Assets(directory=WEB)),
        ],
    )
