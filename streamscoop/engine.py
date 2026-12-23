"""The one and only download path. No printing here: progress goes to a reporter."""

import copy
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadCancelled

from streamscoop import history, scanner
from streamscoop.errors import ScoopError, clean_message
from streamscoop.jobs import Job, Queue, build_options
from streamscoop.media import _flatten, extract, match_subtitles, subtitle_languages
from streamscoop.system import ffmpeg_help, has


class Reporter:
    """What the engine tells the outside world. The dashboard overrides these."""

    def started(self, job: Job): ...
    def progress(self, job: Job, stage: str, done: float = 0, total: float = 0, speed: float = 0): ...
    def finished(self, job: Job): ...


def _fetch(job: Job, cfg: dict) -> dict:
    """Full details for exactly this job, even if its page holds several videos."""
    if job.scanned:
        entries = [item.info for item in scanner.look_up(job.url, cfg).items]
    else:
        entries = _flatten(extract(job.url, cfg))
    same = [e for e in entries if str(e.get("id")) == job.media_id]
    if not (same or len(entries) == 1):
        raise ScoopError("That video is no longer on the page.")
    entry = (same or entries)[0]
    if not entry.get("formats") and entry.get("url") and entry["url"] != job.url:
        return extract(entry["url"], cfg)
    return entry


def _pick_subs(job: Job, info: dict) -> list[str]:
    if not job.subs:
        return []
    found = match_subtitles(info, job.subs)
    if not found:
        have = [code for code, _, auto in subtitle_languages(info) if not auto]
        message = f"No {', '.join(job.subs)} subtitles" + (f" (there is {', '.join(have[:8])})" if have else "")
        if job.kind == "subs":
            raise ScoopError(message + ".")
        job.note = message
    return found


def _download(job: Job, cfg: dict, info: dict, report: Reporter, cancel: threading.Event) -> None:
    if info.get("live_status") == "is_live" or info.get("is_live"):
        raise ScoopError("This is live now, so it has no end to download to.")

    options = build_options(job, cfg, _pick_subs(job, info), aria2c=cfg["use_aria2c"] and has("aria2c"))
    log = options["logger"]
    streams: list[str] = []

    def on_progress(d):
        if cancel.is_set():
            raise DownloadCancelled("cancelled")
        name = d.get("tmpfilename") or d.get("filename") or ""
        if d["status"] == "downloading":
            if name not in streams:
                streams.append(name)
            stage = "downloading" if len(streams) == 1 else "downloading audio"
            report.progress(job, stage, d.get("downloaded_bytes") or 0,
                            d.get("total_bytes") or d.get("total_bytes_estimate") or 0, d.get("speed") or 0)

    def on_processing(d):
        if cancel.is_set():
            raise DownloadCancelled("cancelled")
        if d["status"] == "started":
            stage = {"Merger": "joining video and audio", "ExtractAudio": "converting audio"}
            report.progress(job, stage.get(d["postprocessor"], "finishing up"))

    options["progress_hooks"] = [on_progress]
    options["postprocessor_hooks"] = [on_processing]
    report.progress(job, "clipping" if job.is_clip else "starting")

    with yt_dlp.YoutubeDL(options) as ydl:
        if ydl.in_download_archive(info):
            job.status, job.note = "skipped", "downloaded before"
            return
        # Reusing the info we already have saves a whole extra round of requests per video.
        result = ydl.process_ie_result(ydl.sanitize_info(copy.deepcopy(info), True), download=True)

    job.files = _output_files(job, result)
    if job.is_clip:
        for path in job.files:
            if path.endswith(".srt"):
                _trim_subtitles(Path(path), job.start or 0, job.end)
    if not job.files:
        raise ScoopError("The site offered no thumbnail." if job.kind == "thumb" else "Nothing was saved.")
    if log.said("has already been downloaded"):
        job.status, job.note = "skipped", "already in the folder"
    else:
        job.status = "done"


def _output_files(job: Job, result: dict) -> list[str]:
    paths = [d.get("filepath") for d in result.get("requested_downloads") or []]
    for info in [result, *(result.get("requested_downloads") or [])]:
        paths += [s.get("filepath") for s in (info.get("requested_subtitles") or {}).values()]
        if job.kind == "thumb":
            paths += [t.get("filepath") for t in info.get("thumbnails") or []]
    return [p for p in dict.fromkeys(paths) if p and Path(p).is_file()]


def _trim_subtitles(path: Path, start: float, end: float | None) -> None:
    """yt-dlp cuts the video for a clip but not its subtitles, so line them up here."""

    def seconds(stamp):
        h, m, s = stamp.replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    def stamp(value):
        ms = round(value * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    kept = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8").strip()):
        times = re.search(r"([\d:,.]+) --> ([\d:,.]+)", block)
        if not times:
            continue
        begin, stop = seconds(times[1]) - start, seconds(times[2]) - start
        if stop > 0 and (end is None or begin < end - start):
            stop = stop if end is None else min(stop, end - start)
            text = block[times.end():].strip()
            kept.append(f"{len(kept) + 1}\n{stamp(max(begin, 0))} --> {stamp(stop)}\n{text}\n")
    path.write_text("\n".join(kept), encoding="utf-8")


def run_job(job: Job, cfg: dict, report: Reporter, cancel: threading.Event) -> None:
    """Download one job. Never raises: the outcome is in job.status and job.error."""
    if cancel.is_set():
        return
    began = time.monotonic()
    job.status, job.error, job.note = "running", "", ""
    report.started(job)
    cached, job.info = job.info, None
    try:
        for info in ([cached] if cached else []) + [None]:
            try:
                _download(job, cfg, info or _fetch(job, cfg), report, cancel)
                break
            except yt_dlp.utils.DownloadError:
                if not info or cancel.is_set():
                    raise  # otherwise the cached links may have expired: look it up again
    except DownloadCancelled:
        job.status = "waiting"
    except Exception as e:  # noqa: BLE001 - one bad link must never take the others down
        job.status, job.error = "failed", clean_message(e)
    if cancel.is_set() and job.status == "failed":
        job.status, job.error = "waiting", ""  # Ctrl+C also kills FFmpeg, which isn't a real failure
    job.seconds = time.monotonic() - began


def run_all(jobs: list[Job], cfg: dict, report: Reporter, queue: Queue) -> bool:
    """Download everything, several at a time. Returns False if the user pressed Ctrl+C."""
    if not (has("ffmpeg") and has("ffprobe")):
        raise ScoopError(ffmpeg_help())
    for folder in {job.folder or cfg["folder"] for job in jobs}:
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise ScoopError(f"Can't create {folder}: {e.strerror}") from None

    for job in jobs:
        job.status = "waiting"
    queue.update(jobs)
    cancel = threading.Event()
    pool = ThreadPoolExecutor(max_workers=cfg["parallel"])
    pending = {pool.submit(run_job, job, cfg, report, cancel): job for job in jobs}

    def collect(timeout):
        for future in wait(pending, timeout=timeout, return_when="FIRST_COMPLETED").done:
            job = pending.pop(future)
            if future.cancelled() or job.status == "waiting":
                continue
            if job.status == "done":
                history.record(job, job.folder or cfg["folder"])
            queue.update([job])
            report.finished(job)

    try:
        while pending:
            collect(0.2)  # short waits, because Windows can't interrupt a long one with Ctrl+C
        return True
    except KeyboardInterrupt:
        cancel.set()
        pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + 10
        while pending and time.monotonic() < deadline:
            collect(0.2)
        return False
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
