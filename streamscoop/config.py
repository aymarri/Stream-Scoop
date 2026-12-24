"""Settings: one table that defines, validates, stores and documents every option."""

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import parse_bytes

from streamscoop.paths import clean_path, state_dir, write_json

QUALITIES = ("best", "2160", "1440", "1080", "720", "480", "360")
AUDIO_FORMATS = ("original", "mp3", "m4a", "opus", "flac", "wav")
BROWSERS = ("none", "firefox", "chrome", "edge", "brave", "chromium", "opera", "safari", "vivaldi")


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    default: object
    kind: str = "text"  # text | bool | int | choice | folder | file | rate | langs | template
    choices: tuple = ()
    low: int = 0
    high: int = 0
    help: str = ""


SETTINGS = [
    Setting("folder", "Download folder", str(Path.home() / "Downloads" / "StreamScoop"), "folder"),
    Setting("filename", "File name", "%(title).150B [%(id)s]", "template",
            help="yt-dlp template. The extension, quality and clip range are added for you."),
    Setting("quality", "Usual video quality", "best", "choice", QUALITIES),
    Setting("video_format", "Video container", "mp4", "choice", ("mp4", "mkv", "webm")),
    Setting("audio_format", "Usual audio format", "original", "choice", AUDIO_FORMATS),
    Setting("audio_language", "Audio language", "", "text",
            help="For videos with dubs, e.g. en. Blank = the original language."),
    Setting("sub_langs", "Subtitle languages", "en", "langs", help="Comma separated, e.g. en, fr"),
    Setting("embed_subs", "Put subtitles inside the video", True, "bool",
            help="Off = separate .srt files next to the video."),
    Setting("embed_thumbnail", "Embed cover art", True, "bool"),
    Setting("embed_metadata", "Embed title, artist and chapters", True, "bool"),
    Setting("sponsorblock", "Sponsor segments (YouTube)", "keep", "choice", ("keep", "mark", "remove")),
    Setting("parallel", "Downloads at once", 3, "int", low=1, high=10),
    Setting("fragments", "Connections per download", 4, "int", low=1, high=16),
    Setting("rate_limit", "Speed limit per download", "", "rate", help="e.g. 2M or 500K. Blank = no limit."),
    Setting("pause", "Seconds to wait before each download", 0, "int", low=0, high=600,
            help="Helps when a site rate-limits you on big playlists."),
    Setting("use_aria2c", "Use aria2c if installed", False, "bool",
            help="Not always faster, and shows less progress."),
    Setting("proxy", "Proxy", "", "text", help="e.g. socks5://127.0.0.1:1080"),
    Setting("cookies_file", "Cookies file", "", "file", help="An exported cookies.txt. It is never modified."),
    Setting("cookies_browser", "Read cookies from browser", "none", "choice", BROWSERS,
            help="Tried out as soon as you pick one."),
    Setting("ask_cookies", "Ask to configure cookies", True, "bool",
            help="Off = no cookie setup prompts or cookie-specific advice."),
    Setting("archive", "Skip things already downloaded", False, "bool"),
    Setting("notify", "Desktop notification when done", True, "bool"),
]
BY_KEY = {s.key: s for s in SETTINGS}


def defaults() -> dict:
    return {s.key: s.default for s in SETTINGS}


def parse(setting: Setting, raw) -> object:
    """Validate a typed or stored value. Raises ValueError with a message fit for the user."""
    kind = setting.kind
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in ("y", "yes", "true", "on", "1"):
            return True
        if text in ("n", "no", "false", "off", "0"):
            return False
        raise ValueError("Enter yes or no.")
    if kind == "int":
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError("Enter a whole number.") from None
        if not setting.low <= value <= setting.high:
            raise ValueError(f"Enter a number from {setting.low} to {setting.high}.")
        return value

    text = "" if raw is None else str(raw).strip()
    if kind == "choice":
        text = text.lower()
        if text not in setting.choices:
            raise ValueError(f"Choose one of: {', '.join(setting.choices)}.")
    elif kind == "rate" and text:
        text = text.upper().removesuffix("/S")
        if not parse_bytes(text):
            raise ValueError("Enter a speed like 2M or 500K.")
    elif kind == "langs":
        codes = [c for c in re.split(r"[\s,]+", text) if c]
        if not codes or not all(re.fullmatch(r"[A-Za-z]{2,3}(-[\w-]+)?", c) for c in codes):
            raise ValueError("Enter language codes like en, fr.")
        text = ", ".join(codes)
    elif kind == "template":
        problem = YoutubeDL.validate_outtmpl(text)
        if not text or problem:
            raise ValueError(f"Not a valid template{f': {problem}' if problem else '.'}")
    elif kind == "folder":
        if not text:
            raise ValueError("Enter a folder.")
        path = clean_path(text)
        if path.exists() and not path.is_dir():
            raise ValueError(f"{path} is not a folder.")
        text = str(path)
    elif kind == "file" and text:
        path = clean_path(text)
        if not path.is_file():
            raise ValueError(f"No file at {path}")
        text = str(path)
    return text


def parse_quality(raw) -> str:
    """'best' or any maximum height, like 1080 or 144p. The settings screen only offers the usual ones."""
    text = str(raw).strip().lower().removesuffix("p")
    if text != "best" and not (text.isdecimal() and int(text)):
        raise ValueError(f"'{raw}' isn't a quality. Use a height like 1080, or best.")
    return text


def config_path() -> Path:
    return state_dir() / "config.json"


def load() -> tuple[dict, list[str]]:
    """The settings plus any warnings. Bad values fall back to defaults instead of breaking later."""
    path, cfg, warnings = config_path(), defaults(), []
    legacy = Path.home() / ".stream_scoop_config.json"
    try:
        if path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
        elif legacy.exists():
            stored = from_v2(json.loads(legacy.read_text(encoding="utf-8")))
            warnings.append("Brought your settings over from v2.")
        else:
            return cfg, warnings
        if not isinstance(stored, dict):
            raise ValueError
    except (OSError, ValueError):
        return cfg, ["Your settings file is unreadable, so defaults are in use."]

    for key, value in stored.items():
        if key in BY_KEY:
            try:
                cfg[key] = parse(BY_KEY[key], value)
            except ValueError as e:
                warnings.append(f"Ignored bad setting '{BY_KEY[key].label}': {e}")
    if not path.exists():
        save(cfg)
    return cfg, warnings


def save(cfg: dict) -> None:
    write_json(config_path(), {s.key: cfg[s.key] for s in SETTINGS})


def from_v2(old: dict) -> dict:
    """Translate a v2 settings file, and copy its archive of finished downloads."""
    names = {
        "default_path": "folder", "merge_format": "video_format", "rate_limit": "rate_limit",
        "concurrent_fragments": "fragments", "max_concurrent_downloads": "parallel",
        "sleep_interval": "pause", "proxy": "proxy", "embed_thumbnail": "embed_thumbnail",
        "embed_metadata": "embed_metadata", "embed_subs": "embed_subs",
        "notify_on_complete": "notify", "archive_mode": "archive",
    }
    new = {names[k]: v for k, v in old.items() if k in names and v is not None}
    if old.get("preferred_quality"):
        new["quality"] = str(old["preferred_quality"]).lower().removesuffix("p")
    if old.get("output_naming") not in (None, "%(title)s"):
        new["filename"] = f"{old['output_naming']} [%(id)s]"
    if old.get("sponsorblock_remove"):
        new["sponsorblock"] = "remove"
    elif old.get("sponsorblock_mark"):
        new["sponsorblock"] = "mark"
    archive = Path(old.get("archive_file") or "")
    if archive.is_file() and not (state_dir() / "archive.txt").exists():
        shutil.copy(archive, state_dir() / "archive.txt")
    return new
