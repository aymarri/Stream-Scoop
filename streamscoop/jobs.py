"""A Job is one thing to download. This module turns jobs into yt-dlp options and remembers them."""

import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from yt_dlp.utils import download_range_func, parse_bytes

from streamscoop.media import Item, base_options
from streamscoop.paths import state_dir, write_json

KINDS = {"video": "Video", "audio": "Audio", "subs": "Subtitles", "thumb": "Thumbnail"}


@dataclass
class Job:
    url: str
    title: str = ""
    kind: str = "video"
    quality: str = "best"  # "best", or a maximum height such as "1080"
    format_id: str = ""  # an exact yt-dlp format, which overrides quality
    audio_format: str = "original"
    subs: list[str] = field(default_factory=list)
    start: float | None = None
    end: float | None = None
    folder: str = ""
    media_id: str = ""
    scanned: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "waiting"  # waiting | running | done | skipped | failed
    error: str = ""
    note: str = ""
    files: list[str] = field(default_factory=list)
    seconds: float = 0
    info: dict | None = field(default=None, repr=False)

    @classmethod
    def from_item(cls, item: Item, **choices) -> "Job":
        return cls(url=item.url, title=item.title, media_id=item.media_id, info=item.info,
                   scanned=item.scanned, **choices)

    @property
    def is_clip(self) -> bool:
        return self.start is not None or self.end is not None


# ── Times ─────────────────────────────────────────────────────────


def parse_time(text: str) -> float | None:
    """'90', '1:30' or '1:02:03.5' in seconds. Blank is None. Anything else is a ValueError."""
    text = text.strip()
    if not text:
        return None
    if not re.fullmatch(r"(?:(?:\d+:)?[0-5]?\d:[0-5]?\d|\d+)(?:\.\d+)?", text):
        raise ValueError(f"'{text}' isn't a time. Use 90, 1:30 or 1:02:03.")
    seconds = 0.0
    for part in text.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def parse_clip(text: str, duration: float | None = None) -> tuple[float | None, float | None]:
    """'0:30-1:10', '0:30-' or '-1:10'. Raises ValueError if it makes no sense."""
    if text.count("-") != 1:
        raise ValueError("Use start-end, like 0:30-1:10. Either side can be blank.")
    start, end = (parse_time(t) for t in text.split("-"))
    if start is None and end is None:
        raise ValueError("Give a start, an end, or both.")
    if end is not None and end <= (start or 0):
        raise ValueError("The end has to be after the start.")
    if duration and start and start >= duration:
        raise ValueError("That starts after the video ends.")
    return start, end


def show_time(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    minutes, s = divmod(int(seconds), 60)
    hours, m = divmod(minutes, 60)
    return f"{hours}:{m:02}:{s:02}" if hours else f"{m}:{s:02}"


# ── Job to yt-dlp options ─────────────────────────────────────────


def _format(job: Job, cfg: dict) -> tuple[str, list[str]]:
    """The format selector, and the order in which to prefer what it matches."""
    language = cfg["audio_language"]
    if job.kind == "audio":
        if job.format_id:
            return job.format_id, []
        # Taking a matching codec avoids a pointless lossy-to-lossy conversion.
        codec = {"m4a": "mp4a", "opus": "opus"}.get(job.audio_format)
        choices = [f"ba[language^={language}]"] if language else []
        choices += [f"ba[acodec^={codec}]"] if codec else []
        return "/".join([*choices, "ba", "b"]), []
    if job.format_id:
        return f"{job.format_id}+ba/{job.format_id}", []

    selector = "bv*+ba/b"
    if language:
        selector = f"bv*+ba[language^={language}]/{selector}"
    # "lang" first keeps the original audio ahead of dubs. "res:720" means at most 720p.
    sort = ["lang", "res" if job.quality == "best" else f"res:{job.quality}", "fps"]
    sort += {"mp4": ["vcodec:h264", "acodec:aac"], "webm": ["vcodec:vp9", "acodec:opus"]}.get(cfg["video_format"], [])
    return selector, sort


def _file_name(job: Job, cfg: dict) -> str:
    """Deterministic, so an interrupted download resumes and nothing overwrites anything else."""
    name = cfg["filename"]
    if job.kind == "video":
        name += "%(height& {}p|)s"
    if job.format_id:
        name += f" f{job.format_id}".replace("%", "%%")
    if job.is_clip:
        name += f" ({show_time(job.start or 0)}-{show_time(job.end) if job.end else 'end'})".replace(":", ".")
    return name + ".%(ext)s"


def archive_file(kind: str) -> Path:
    """Audio is tracked separately, so having the video doesn't block getting the song."""
    return state_dir() / ("archive-audio.txt" if kind == "audio" else "archive.txt")


def build_options(job: Job, cfg: dict, subs: list[str] | None = None, aria2c: bool = False) -> dict:
    """Everything yt-dlp needs for this job. `subs` are track codes known to exist."""
    subs = subs or []
    container = cfg["video_format"]
    options = base_options(cfg) | {
        "paths": {"home": job.folder or cfg["folder"]},
        "outtmpl": {"default": _file_name(job, cfg)},
        "windowsfilenames": True,
        "concurrent_fragment_downloads": cfg["fragments"],
    }
    after: list[dict] = []

    if subs:
        embed = job.kind == "video" and cfg["embed_subs"] and not job.is_clip
        kind = "vtt" if embed and container == "webm" else "srt"
        options |= {"writesubtitles": True, "writeautomaticsub": True, "subtitleslangs": subs,
                    # Never json3: it is YouTube's internal format and FFmpeg can't convert it.
                    "subtitlesformat": f"{kind}/vtt/ttml/srv3/best"}
        after.append({"key": "FFmpegSubtitlesConvertor", "format": kind, "when": "before_dl"})

    if job.kind in ("subs", "thumb"):
        options["skip_download"] = True
        if job.kind == "thumb":
            options["writethumbnail"] = True
            after.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
        return options | {"postprocessors": after}

    options["format"], options["format_sort"] = _format(job, cfg)
    if cfg["rate_limit"]:
        options["ratelimit"] = parse_bytes(cfg["rate_limit"])
    if cfg["pause"]:
        options["sleep_interval"] = cfg["pause"]
    if cfg["archive"] and not job.is_clip:  # a clip isn't the whole thing
        options["download_archive"] = str(archive_file(job.kind))
    if aria2c:
        options["external_downloader"] = {"default": "aria2c"}
    if job.is_clip:
        options["download_ranges"] = download_range_func(None, [(job.start or 0, job.end or float("inf"))])
        options["force_keyframes_at_cuts"] = True
        options["external_downloader_args"] = {"ffmpeg": ["-loglevel", "error", "-nostdin"]}

    # The order below matters and follows yt-dlp's own.
    sponsor = cfg["sponsorblock"]
    sponsor_kinds = ["sponsor", "selfpromo", "interaction"]
    if sponsor != "keep":
        after.append({"key": "SponsorBlock", "categories": sponsor_kinds, "when": "after_filter"})
    cover = cfg["embed_thumbnail"] and not (job.kind == "video" and container == "webm") \
        and not (job.kind == "audio" and job.audio_format == "wav")
    if cover:
        options["writethumbnail"] = True
        after.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})

    if job.kind == "audio":
        codec = "best" if job.audio_format == "original" else job.audio_format
        after.append({"key": "FFmpegExtractAudio", "preferredcodec": codec, "preferredquality": "0"})
    else:
        # WebM can't hold everything, so fall back to MKV instead of failing.
        options["merge_output_format"] = "webm/mkv" if container == "webm" else container
        if subs and embed:
            after.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})
    if sponsor != "keep":
        after.append({"key": "ModifyChapters", "force_keyframes": False,
                      "remove_sponsor_segments": sponsor_kinds if sponsor == "remove" else []})
    if cfg["embed_metadata"]:
        after.append({"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": True})
    if cover:
        after.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
    return options | {"postprocessors": after}


# ── The queue: whatever hasn't finished, saved to disk ────────────

_SAVED = [f.name for f in fields(Job) if f.name not in ("info", "files", "note", "seconds")]


class Queue:
    """Survives Ctrl+C, crashes and reboots. A job leaves only when it is done."""

    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "queue.json"
        self._lock = threading.Lock()

    def load(self) -> list[Job]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [Job(**{k: v for k, v in d.items() if k in _SAVED}) for d in data]
        except (OSError, ValueError, TypeError, AttributeError):
            return []

    def _save(self, jobs: list[Job]) -> None:
        write_json(self.path, [{k: v for k, v in asdict(j).items() if k in _SAVED}
                               for j in jobs])

    def update(self, jobs: list[Job]) -> None:
        """Add or refresh unfinished jobs, and drop finished ones."""
        with self._lock:
            merged = {j.id: j for j in self.load()} | {j.id: j for j in jobs}
            self._save([j for j in merged.values() if j.status not in ("done", "skipped")])

    def clear(self) -> None:
        with self._lock:
            self._save([])
