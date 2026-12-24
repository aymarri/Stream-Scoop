"""Look things up: what a link contains, and which qualities and subtitles it offers."""

import functools
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlparse

import yt_dlp
from yt_dlp.globals import supported_js_runtimes

from streamscoop import cookies
from streamscoop.config import parse_quality
from streamscoop.errors import ScoopError, clean_message

SEARCH_SITES = {
    "YouTube": "ytsearch{n}:{q}",
    "YouTube Music": "https://music.youtube.com/search?q={url_q}#songs",
    "SoundCloud": "scsearch{n}:{q}",
}


@dataclass
class Item:
    """One downloadable thing. `info` is yt-dlp's full result when we already have it."""

    url: str
    title: str
    media_id: str = ""
    duration: float | None = None
    uploader: str = ""
    info: dict | None = field(default=None, repr=False)
    scanned: bool = False  # found by the page scanner, because yt-dlp doesn't know the site


@dataclass
class Found:
    title: str
    items: list[Item]
    is_playlist: bool


class QuietLogger:
    """Collects yt-dlp's chatter instead of letting it scribble over the screen."""

    def __init__(self):
        self.lines: list[str] = []

    def debug(self, message):
        self.lines.append(message)

    info = warning = error = debug

    def said(self, text: str) -> bool:
        return any(text in line for line in self.lines)


@functools.cache
def _usable_runtimes() -> tuple[str, ...]:
    """Installed, and new enough for yt-dlp (it rejects Node before 22, for example)."""
    found = []
    for name, runtime in supported_js_runtimes.value.items():
        info = runtime().info
        if info and info.supported:
            found.append(name)
    return tuple(found)


def js_runtimes() -> dict:
    """JavaScript runtimes on this machine. YouTube needs one; yt-dlp only looks for deno by default."""
    return {name: {} for name in _usable_runtimes()}


def base_options(cfg: dict) -> dict:
    """yt-dlp options shared by lookups and downloads."""
    options = {
        "quiet": True,
        "noprogress": True,
        "logger": QuietLogger(),
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 5,
        "js_runtimes": js_runtimes() or {"deno": {}},
    }
    if cfg["proxy"]:
        options["proxy"] = cfg["proxy"]
    if cfg["cookies_file"]:
        try:
            text = Path(cfg["cookies_file"]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise ScoopError(f"Can't read the cookies file: {e}") from None
        # A stream, not the path: yt-dlp writes cookies back when it closes, and parallel
        # downloads would otherwise overwrite the user's file under each other.
        options["cookiefile"] = io.StringIO(text)
    elif cfg["cookies_browser"] != "none":
        options["cookiefile"] = io.StringIO(cookies.load(cfg["cookies_browser"]))
    return options


def extract(url: str, cfg: dict, whole_playlist: bool = False, limit: int | None = None,
            headers: dict | None = None) -> dict:
    options = base_options(cfg) | {
        "extract_flat": "in_playlist",
        "noplaylist": not whole_playlist,
        # Many sites only report subtitles when asked for them.
        "writesubtitles": True,
        "writeautomaticsub": True,
    }
    if limit:
        options["playlistend"] = limit
    if headers:  # yt-dlp notes them on every format, so the download sends them too
        options["http_headers"] = headers
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            info = ydl.sanitize_info(info)
    except yt_dlp.utils.YoutubeDLError as e:
        raise ScoopError(clean_message(e)) from None
    if not info:
        raise ScoopError("Nothing found at that link.")
    return info


def _flatten(info: dict) -> list[dict]:
    """Every entry, including those nested in tabs (a channel is a playlist of playlists)."""
    if "entries" not in info:
        return [info]
    return [leaf for entry in info["entries"] or [] if entry for leaf in _flatten(entry)]


def _to_item(entry: dict) -> Item:
    url = entry.get("webpage_url") or entry.get("original_url") or entry.get("url") or ""
    return Item(
        url=url,
        title=entry.get("title") or url or "Untitled",
        media_id=str(entry.get("id") or ""),
        duration=entry.get("duration"),
        uploader=entry.get("uploader") or entry.get("channel") or "",
        info=entry if entry.get("formats") else None,
    )


def look_up(url: str, cfg: dict, whole_playlist: bool = False, limit: int | None = None) -> Found:
    info = extract(url, cfg, whole_playlist, limit)
    items, seen = [], set()
    for entry in _flatten(info):
        item = _to_item(entry)
        key = (item.url, item.media_id)
        if item.url and key not in seen:
            seen.add(key)
            items.append(item)
    if not items:
        raise ScoopError("There is nothing to download at that link.")
    return Found(info.get("title") or url, items, "entries" in info and len(items) > 1)


def search(words: str, site: str, cfg: dict, limit: int = 15) -> list[Item]:
    query = SEARCH_SITES[site].format(n=limit, q=words, url_q=quote_plus(words))
    return look_up(query, cfg, whole_playlist=True, limit=limit).items


def video_inside_playlist(url: str) -> bool:
    """True for links like watch?v=X&list=Y, which could mean either one."""
    query = parse_qs(urlparse(url).query)
    return "list" in query and "v" in query


def find_links(text: str) -> list[str]:
    """Every link in some pasted text, in order. Bare ones like youtu.be/abc count too."""
    links = []
    for word in text.split():
        word = word.strip("<>\"',;")
        if re.match(r"https?://\S", word, re.I):
            links.append(word)
        elif re.match(r"(?:[\w-]+\.)+[a-z]{2,}/\S+$", word, re.I) and not Path(word).exists():
            links.append(f"https://{word}")
    return links


_OLD_MODES = {"subtitles": "subs", "video+subs": "video+subs", "video": "video", "audio": "audio",
              "thumbnail": "thumb"}


def read_link_file(path: Path) -> list[dict]:
    """Links from a .txt (one per line, # for comments) or .json file, as {url, mode, quality}."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() != ".json":
            lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
            return [{"url": u, "mode": None, "quality": None} for line in lines for u in find_links(line)]
        data = json.loads(text)
    except (OSError, ValueError) as e:
        raise ScoopError(f"Can't read {path.name}: {e}") from None
    if isinstance(data, dict):  # a queue saved by v2
        data = [{"mode": data.get("mode")} | i for i in data.get("items", []) if isinstance(i, dict)]
    if not isinstance(data, list):
        raise ScoopError(f"{path.name} should contain a list of links.")
    found = []
    for entry in data:
        entry = {"url": entry} if isinstance(entry, str) else entry
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            continue
        mode, quality = entry.get("mode"), entry.get("quality")
        if mode and mode not in _OLD_MODES:
            raise ScoopError(f"Unknown mode '{mode}' in {path.name}. Use one of: {', '.join(_OLD_MODES)}.")
        try:
            quality = parse_quality(quality) if quality else None
        except ValueError as e:
            raise ScoopError(f"{path.name}: {e}") from None
        found.append({"url": entry["url"], "mode": _OLD_MODES.get(mode), "quality": quality})
    return found


# ── What a single video offers ────────────────────────────────────


def is_video(f: dict) -> bool:
    return f.get("vcodec") != "none" and f.get("ext") != "mhtml" and bool(f.get("height") or f.get("vcodec"))


def is_audio_only(f: dict) -> bool:
    return f.get("vcodec") == "none" and f.get("acodec") != "none"


def size_of(f: dict, duration: float | None = None) -> int:
    """Bytes, estimated from the bitrate when the site doesn't say. 0 if unknown."""
    known = f.get("filesize") or f.get("filesize_approx")
    if known:
        return int(known)
    return int((f.get("tbr") or 0) * 125 * (duration or 0))


def video_heights(info: dict) -> list[tuple[int, int]]:
    """(height, approximate bytes including audio), tallest first."""
    duration = info.get("duration")
    formats = info.get("formats") or []
    audio = max((size_of(f, duration) for f in formats if is_audio_only(f)), default=0)
    best: dict[int, int] = {}
    for f in formats:
        if is_video(f) and f.get("height"):
            size = size_of(f, duration)
            if size and f.get("acodec") == "none":
                size += audio
            best[f["height"]] = max(best.get(f["height"], 0), size)
    return sorted(best.items(), reverse=True)


def subtitle_languages(info: dict) -> list[tuple[str, str, bool]]:
    """(code, name, is_automatic). Real subtitles first, then the spoken language, then translations."""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    automatic = info.get("automatic_captions") or {}

    def name(formats):
        return next((f["name"] for f in formats or [] if f.get("name")), "")

    found = [(code, name(fmts), False) for code, fmts in sorted(manual.items())]
    auto = [(code, name(fmts), True) for code, fmts in sorted(automatic.items()) if code not in manual]
    return found + sorted(auto, key=lambda s: not s[0].endswith("-orig"))


def match_subtitles(info: dict, wanted: list[str]) -> list[str]:
    """Best available track per wanted language: exact before regional, human-made before automatic."""
    manual = [code for code, _, auto in subtitle_languages(info) if not auto]
    automatic = [code for code, _, auto in subtitle_languages(info) if auto]
    chosen = []
    for want in wanted:
        for pool in (manual, automatic):
            hits = [c for c in pool if c.lower() == want.lower()]
            hits += [c for c in pool if c.lower() == f"{want}-orig".lower()]
            hits += [c for c in pool if c.lower().startswith(f"{want}-".lower())]
            if hits:
                if hits[0] not in chosen:
                    chosen.append(hits[0])
                break
    return chosen
