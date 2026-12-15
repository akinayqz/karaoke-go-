"""Timed lyrics for a video, found from its title.

Two sources are asked: LRCLIB, an open lyrics database, and NetEase Cloud
Music, which knows far more Chinese songs and often times every word.

A video's title is rarely just the song's name, so what comes back is checked
against the title rather than trusted: the song's name has to appear in it, and
either the artist or the length has to agree as well.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import httpx

from .sources import USER_AGENT

try:  # YouTube titles are often in traditional characters; the databases mostly are not.
    from opencc import OpenCC

    _simplify = OpenCC("t2s").convert
except ImportError:  # still works, but matches fewer traditional titles
    def _simplify(text: str) -> str:
        return text

SOURCES = ("netease", "lrclib")
NETEASE = "https://music.163.com"
LRCLIB = "https://lrclib.net"
MIN_LINES = 4

QUOTED = re.compile(r"[《〈「『]([^》〉」』]{1,40})[》〉」』]")
BRACKETS = re.compile(r"[【\[（(〔{]([^】\]）)〕}]*)[】\]）)〕}]")
STRAY = re.compile(r"[【】\[\]（）()〔〕{}《》〈〉「」『』]")
# A hyphen inside a Latin name ("Yan-Zi", "Hi-Res") is part of it; any other dash divides.
SEPARATORS = re.compile(r"(?<![A-Za-z0-9])-|-(?![A-Za-z0-9])|[–—―─|｜·•/／:：,，、!！?？#~～+＋&＆*＊\"“”]")
# Words that describe the video, not the song.
NOISE = re.compile(
    r"(?i)official(\s*(music\s*)?video)?|music\s*video|lyrics?(\s*video)?|karaoke(\s*version)?|instrumental"
    r"|(?<![a-z])(mv|hd|hq|ktv|4k\w*|60\s*fps|hi-?res|live)(?![a-z])|\.(mpg|mp4|avi|mkv|flv)\b"
    r"|在?百万(豪装)?录音棚(大声)?听|大声听|官方|完整版|高清|修复版?|无损(音质)?|动态歌词|歌词|字幕"
    r"|卡拉\s*ok|伴奏|纯享版?|现场版?|原key|精准导唱|导唱|音源"
)
# The video already shows its own lyrics.
SUBTITLED = re.compile(r"(?i)karaoke|ktv|卡拉\s*ok|lyrics?|歌[词詞]|字幕|[导導]唱")

STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
INLINE_STAMP = re.compile(r"<\d+:\d+(?:\.\d+)?>")
YRC_LINE = re.compile(r"\[(\d+),(\d+)\](.*)")
YRC_WORD = re.compile(r"\((\d+),(\d+),-?\d+\)")
CREDIT = re.compile(r"\s*[^:：]{1,24}?\s*[:：]\s*\S")
CREDIT_KEY = re.compile(
    r"(?i)\s*(作?词|作?曲|填词|谱曲|编曲|和声\S*|制作人?|监制|出品\S*|发行\S*|策划|企划|统筹|混音\S*|母带\S*|录音\S*"
    r"|吉他|贝斯|鼓|键盘|钢琴|弦乐\S*|原唱|演唱|翻唱|后期|op|sp|isrc|lyrics?( by)?|lyricist|compos\w+( by)?"
    r"|arrang\w+( by)?|produc\w+( by)?|written by|mix\w*( by)?|master\w*( by)?)\s*[:：]"
)
# The same words with no colon, as some files open: "编曲Martin Tang".
CREDIT_WORD = re.compile(r"(?i)\s*(作词|作曲|填词|谱曲|编曲|制作人|监制|混音|录音|和声|原唱|演唱|翻唱|lyrics by|composed by|produced by)")
# And in English, mid-sentence: "Guitar recorded by … at …".
CREDIT_PHRASE = re.compile(r"(?i)\b(recorded|mixed|mastered|produced|arranged|engineered|programmed|published|performed)\s+(by|at)\b|[℗©]")
SIGN_OFF = re.compile(r"(?i)[\W_]*(the\s+)?end[\W_]*|[-—=~*·]{2,}.*[-—=~*·]{2,}")
CJK = re.compile(r"[\u3400-\u9fff]")


class LyricsError(Exception):
    pass


@dataclass
class Query:
    text: str  # free text
    track: str = ""  # the song's name alone, when the title marks it out


@dataclass
class Candidate:
    source: str
    id: str
    name: str
    artist: str
    duration: float
    synced: str = ""  # LRCLIB sends the lyrics along with the search result
    named: bool = False  # the song's name is in the video's title
    credited: bool = False  # so is its artist
    gap: float | None = None  # seconds between its length and the video's

    @property
    def fits(self) -> bool:
        """Close enough to show without having heard the song."""
        return self.order is not None and not self.order[0]

    @property
    def strong(self) -> bool:
        return self.named and self.credited and self.gap is not None and self.gap <= 1.5

    @property
    def order(self) -> tuple | None:
        """Sort key among the candidates worth trying, likeliest first; None for the rest."""
        if not self.named:
            return None
        if self.gap is None:
            return (False, False, 3, self.source != "netease", 0.0) if self.credited else None
        core = plain(_core(self.name))
        slight = len(core) < 2 or (core.isascii() and len(core) < 4)  # too short a name to go on alone
        if not (self.credited and self.gap <= 90) and not (not slight and self.gap <= 2.5):
            return None
        # A length far from the video's (step 4) is another cut of the song: usable only if the voice agrees.
        closeness = next(step for step, limit in enumerate((1.5, 3, 6, 20, 90)) if self.gap <= limit)
        # The right singer counts for more than the right length: covers often run to the same second.
        return (closeness == 4, not self.credited, closeness, self.source != "netease", self.gap)

    def public(self) -> dict:
        return {"source": self.source, "id": self.id, "name": self.name, "artist": self.artist,
                "duration": round(self.duration)}


# ── reading a title ──────────────────────────────────────────────────────────


def plain(text: str) -> str:
    """Simplified, lower case, letters and digits only: the form names are compared in."""
    return re.sub(r"[\W_]+", "", _simplify(text).lower())


def _clean(text: str) -> str:
    return " ".join(STRAY.sub(" ", NOISE.sub(" ", text)).split())


def _core(name: str) -> str:
    """A song's name without "(Live)", "- Remastered" and the like."""
    core = re.split(r"\s[-–—]\s", re.split(r"[(（\[【]", name)[0])[0].strip()
    return core or name


def _aliases(artist: str) -> list[str]:
    """Every name an artist line goes by: "王菲 Faye Wong / 窦唯" gives three."""
    runs = re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9 .'’-]*", _simplify(artist).lower())
    names = [plain(run) for run in runs]
    return [name for name in names if len(name) >= (3 if name.isascii() else 2)]


def subtitled(title: str) -> bool:
    return bool(SUBTITLED.search(title))


def queries(title: str) -> list[Query]:
    """What to ask for, most promising first."""
    text = _simplify(title)
    asked: list[Query] = []
    for match in list(QUOTED.finditer(text))[:2]:
        name = match.group(1).strip()
        # The artist usually stands just before the quoted name.
        before = SEPARATORS.split(BRACKETS.sub("|", QUOTED.sub("|", text[: match.start()])))[-1]
        hint = _clean(before)
        asked.append(Query(f"{name} {hint if len(hint) <= 20 else ''}".strip(), name))

    whole = _clean(SEPARATORS.sub(" ", _clean(text)))[:60]
    if whole and all(query.text != whole for query in asked):
        asked.append(Query(whole))
    if not QUOTED.search(text):
        # "Artist - Song", "Song | Artist": try each part as the name, the last one first.
        parts = [_clean(part) for part in SEPARATORS.split(BRACKETS.sub("|", text))]
        parts = [part for part in parts if len(plain(part)) >= 2 and part != whole]
        asked += [Query(part, part) for part in reversed(parts[:3])]
    return asked[:4]


def guess(title: str) -> str:
    asked = queries(title)
    return asked[0].text if asked else title


def drop_partial(candidates: list[Candidate]) -> None:
    """A name that is only part of a longer one found in the same title is another song: "林妹妹" in "天上掉下个林妹妹"."""
    cores = {plain(_core(candidate.name)) for candidate in candidates if candidate.named}
    for candidate in candidates:
        core = plain(_core(candidate.name))
        if candidate.named and not candidate.credited and any(core != other and core in other for other in cores):
            candidate.named = False


def judge(candidate: Candidate, title: str, uploader: str, duration: float) -> Candidate:
    where = plain(title)
    core = plain(_core(candidate.name))
    candidate.named = bool(core) and core in where
    people = plain(f"{title} {uploader}")
    candidate.credited = any(alias in people for alias in _aliases(candidate.artist))
    candidate.gap = abs(candidate.duration - duration) if duration and candidate.duration else None
    return candidate


# ── reading lyrics ───────────────────────────────────────────────────────────


def parse_lrc(text: str) -> list[tuple]:
    """Line-timed lyrics, as (seconds, text) in time order. Empty lines are kept: they mark silence."""
    rows = []
    for raw in text.splitlines():
        stamps, at = [], 0
        while match := STAMP.match(raw, at):
            minutes, seconds, fraction = match.groups()
            stamps.append(int(minutes) * 60 + int(seconds) + (int(fraction) / 10 ** len(fraction) if fraction else 0))
            at = match.end()
        words = " ".join(INLINE_STAMP.sub("", raw[at:]).split())
        rows += [(stamp, words) for stamp in stamps]
    rows.sort(key=lambda row: row[0])
    return rows


def parse_yrc(text: str) -> list[tuple]:
    """NetEase's word-timed lyrics, as (seconds, text, [[seconds, length, word], …])."""
    rows = []
    for raw in text.splitlines():
        match = YRC_LINE.match(raw.strip())
        if not match:
            continue
        parts = YRC_WORD.split(match.group(3))  # ['', start, length, word, start, length, word, …]
        words = []
        for start, length, word in zip(parts[1::3], parts[2::3], parts[3::3]):
            if word.strip() or not words:
                words.append([int(start) / 1000, int(length) / 1000, word])
            else:
                words[-1][2] += word  # a space on its own belongs to the word before it
        line = "".join(word[2] for word in words).strip()
        if words and line:
            words[0][2] = words[0][2].lstrip()
            words[-1][2] = words[-1][2].rstrip()
            rows.append((int(match.group(1)) / 1000, line, [word for word in words if word[2]]))
    rows.sort(key=lambda row: row[0])
    return rows


def tidy(rows: list[tuple], name: str = "", artist: str = "") -> list[list]:
    """Sung lines only, each with the moment it ends: [start, end, text] or [start, end, text, words]."""
    title, names = plain(_core(name)), _aliases(artist)

    def heading(text: str) -> bool:
        """Nothing but the song's and the singers' names: "凉凉 (& 张碧晨)"."""
        rest = plain(text)
        for known in sorted([title, *names], key=len, reverse=True):
            if known:
                rest = rest.replace(known, "")
        return len(rest) <= 1

    def credit(text: str) -> bool:
        return bool(not plain(text) or CREDIT.match(text) or CREDIT_WORD.match(text) or CREDIT_PHRASE.search(text)
                    or heading(text))

    # NetEase opens with "作词 : …", "作曲 : …", and often closes the same way: anything of that
    # shape before the first sung line or after the last one goes.
    opening, closing = 0, len(rows)
    while opening < closing and (not rows[opening][1] or credit(rows[opening][1])):
        opening += 1
    while closing > opening and (not rows[closing - 1][1] or credit(rows[closing - 1][1])):
        closing -= 1

    lines = []
    seen = -1.0
    for index, row in enumerate(rows):
        start, text = row[0], row[1]
        if not plain(text) or not opening <= index < closing or CREDIT_KEY.match(text) or SIGN_OFF.fullmatch(text):
            continue
        if start == seen:
            continue  # a translation printed at the same moment
        seen = start
        words = row[2] if len(row) > 2 else None
        if words and words[-1][0] + words[-1][1] > start:
            end = words[-1][0] + words[-1][1]
        else:
            # Without word timing a line lasts until the next one, or about as long as it takes to sing.
            words = None
            end = start + min(12.0, max(4.0, 0.6 * len(plain(text)) + 2))
            later = next((r[0] for r in rows[index + 1:] if r[0] > start), None)
            if later is not None:
                end = min(end, later)
        line = [round(start, 2), round(end, 2), text]
        if words:
            line.append([[round(word[0], 2), round(word[1], 2), word[2]] for word in words])
        lines.append(line)
    return lines


def in_script_of(title: str, lines: list[list]) -> list[list]:
    """Lyrics often come in traditional characters. Under a title written in simplified ones they are shown simplified."""
    if not CJK.search(title) or _simplify(title) != title:
        return lines
    return [
        [line[0], line[1], _simplify(line[2]), *([[[at, length, _simplify(word)] for at, length, word in line[3]]] if len(line) > 3 else [])]
        for line in lines
    ]


# ── the two sources ──────────────────────────────────────────────────────────


class Lyrics:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(timeout=10, follow_redirects=True)
        self.netease = {"User-Agent": USER_AGENT, "Referer": f"{NETEASE}/"}
        self.lrclib = {"User-Agent": "karaoke/0.1 (self-hosted)"}

    async def close(self) -> None:
        await self.http.aclose()

    async def _netease(self, text: str) -> list[Candidate]:
        response = await self.http.post(f"{NETEASE}/api/cloudsearch/pc", headers=self.netease,
                                        data={"s": text, "type": 1, "limit": 12})
        result = response.json().get("result")
        songs = result.get("songs") if isinstance(result, dict) else None
        return [
            Candidate("netease", str(song["id"]), song.get("name") or "",
                      " / ".join(artist.get("name") or "" for artist in song.get("ar") or []),
                      (song.get("dt") or 0) / 1000)
            for song in songs or [] if song.get("id")
        ]

    async def _lrclib(self, query: Query) -> list[Candidate]:
        params = {"track_name": query.track} if query.track else {"q": query.text}
        response = await self.http.get(f"{LRCLIB}/api/search", headers=self.lrclib, params=params)
        return [
            Candidate("lrclib", str(item["id"]), item.get("trackName") or "", item.get("artistName") or "",
                      float(item.get("duration") or 0), synced=item["syncedLyrics"])
            for item in response.json() if item.get("id") and item.get("syncedLyrics")
        ]

    async def _ask(self, query: Query) -> tuple[list[Candidate], bool]:
        answers = await asyncio.gather(self._netease(query.text), self._lrclib(query), return_exceptions=True)
        found = [candidate for answer in answers if isinstance(answer, list) for candidate in answer]
        return found, any(isinstance(answer, list) for answer in answers)

    async def _gather(self, title: str, uploader: str, duration: float, text: str = "") -> list[Candidate]:
        """Everything the sources offer for this video, each judged against its title."""
        pool: dict[tuple, Candidate] = {}
        reached = False
        asked = [Query(text)] if text else queries(title)
        followed = bool(text)
        for query in asked:
            found, answered = await self._ask(query)
            reached = reached or answered
            for candidate in found:
                pool.setdefault((candidate.source, candidate.id), judge(candidate, title, uploader, duration))
            if not text and any(candidate.strong for candidate in pool.values()):
                break
            if query is asked[-1] and not followed:
                # One source knew the song under a name the title never marked out: ask both for it by name.
                followed = True
                lead = min((c for c in pool.values() if c.named),
                           key=lambda c: (c.order or (True, True, 9), not c.credited, -len(plain(_core(c.name)))), default=None)
                name = _core(lead.name) if lead else ""
                if name and all(plain(name) != plain(earlier.track) for earlier in asked):
                    asked.append(Query(f"{name} {lead.artist.split(' / ')[0]}".strip(), name))
        if not reached:
            raise LyricsError("The lyric services could not be reached")
        drop_partial(list(pool.values()))
        return list(pool.values())

    async def _lines(self, source: str, id: str, synced: str = "", name: str = "", artist: str = "") -> list[list]:
        if source == "lrclib":
            if not synced:
                response = await self.http.get(f"{LRCLIB}/api/get/{id}", headers=self.lrclib)
                found = response.json()
                synced = (found.get("syncedLyrics") or "") if isinstance(found, dict) else ""
            return tidy(parse_lrc(synced), name, artist)
        response = await self.http.get(f"{NETEASE}/api/song/lyric", headers=self.netease,
                                       params={"id": id, "lv": 1, "kv": 1, "tv": -1, "yv": 1})
        payload = response.json()
        if not isinstance(payload, dict):
            return []
        timed = lambda key: (payload.get(key) or {}).get("lyric") or ""  # noqa: E731
        return tidy(parse_yrc(timed("yrc")), name, artist) or tidy(parse_lrc(timed("lrc")), name, artist)

    # ── what the rest of the program calls ───────────────────────────────────

    async def options(self, title: str, uploader: str, duration: float, limit: int = 4) -> list[dict]:
        """The likeliest lyrics for a video, best first. "sure" ones may be shown as they are;
        the rest are another cut of the song and want checking against the voice."""
        likely = sorted((c for c in await self._gather(title, uploader, duration) if c.order), key=lambda c: c.order)
        found, seen = [], set()
        for candidate in likely[: limit + 4]:
            try:
                lines = await self._lines(candidate.source, candidate.id, candidate.synced, candidate.name, candidate.artist)
            except (httpx.HTTPError, ValueError):
                continue
            same = (len(lines), lines[0][0], lines[-1][0]) if lines else None  # the same file, listed twice
            if len(lines) >= MIN_LINES and same not in seen:
                seen.add(same)
                found.append({"source": candidate.source, "id": candidate.id, "name": candidate.name,
                              "artist": candidate.artist, "sure": candidate.fits,
                              "lines": in_script_of(title, lines)})
            if len(found) == limit:
                break
        return found

    async def candidates(self, title: str, uploader: str, duration: float, text: str = "") -> list[dict]:
        """Everything on offer, likeliest first, for choosing by hand."""
        found = await self._gather(title, uploader, duration, text.strip()[:100])
        worst = (True, True, 9, True, 0.0)
        found.sort(key=lambda c: (c.order or worst, not c.named, c.gap if c.gap is not None else 999))
        listed, texts = [], set()
        for candidate in found:
            if candidate.synced and candidate.synced in texts:
                continue  # LRCLIB often holds the same lyrics several times over
            texts.add(candidate.synced)
            listed.append(candidate.public())
        return listed[:30]

    async def load(self, source: str, id: str, name: str = "", artist: str = "", title: str = "") -> dict:
        """One set of lyrics, chosen by hand for the video with this title."""
        if source not in SOURCES or not id.isdigit():
            raise LyricsError("Unknown lyrics")
        try:
            lines = await self._lines(source, id, name=name, artist=artist)
        except (httpx.HTTPError, ValueError) as error:
            raise LyricsError("Those lyrics could not be fetched") from error
        if len(lines) < MIN_LINES:
            raise LyricsError("Those lyrics have no timing")
        return {"source": source, "id": id, "name": name, "artist": artist, "lines": in_script_of(title, lines)}
