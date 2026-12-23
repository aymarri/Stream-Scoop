"""Convert, trim and fix files you already have, using FFmpeg."""

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from streamscoop.errors import ScoopError

# extension: (video encoder arguments, audio encoder arguments, codecs that can simply be copied)
_X264 = ["-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p"]
_AAC = ["-c:a", "aac", "-b:a", "192k"]
VIDEO = {
    "mp4": ([*_X264, "-movflags", "+faststart"], _AAC, {"h264", "hevc", "av1", "aac", "mp3", "ac3"}),
    "mkv": (_X264, _AAC, {"h264", "hevc", "av1", "vp8", "vp9", "aac", "mp3", "ac3", "opus", "vorbis", "flac"}),
    "mov": (_X264, _AAC, {"h264", "hevc", "aac", "mp3"}),
    "webm": (["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-pix_fmt", "yuv420p"],
             ["-c:a", "libopus", "-b:a", "160k"], {"vp8", "vp9", "av1", "opus", "vorbis"}),
    "avi": (["-c:v", "mpeg4", "-q:v", "3"], ["-c:a", "libmp3lame", "-q:a", "2"], {"mpeg4", "mp3"}),
}
AUDIO = {
    "mp3": (["-c:a", "libmp3lame", "-q:a", "0"], {"mp3"}),
    "m4a": (_AAC, {"aac"}),
    "opus": (["-c:a", "libopus", "-b:a", "160k"], {"opus"}),
    "ogg": (["-c:a", "libvorbis", "-q:a", "6"], {"vorbis"}),
    "flac": (["-c:a", "flac"], {"flac"}),
    "wav": (["-c:a", "pcm_s16le"], {"pcm_s16le"}),
}


@dataclass
class Media:
    path: Path
    duration: float = 0
    video: str = ""  # codec name, or "" if there is none
    audio: str = ""


def inspect(path: Path) -> Media:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError:
        data = {}
    media = Media(path, float(data.get("format", {}).get("duration") or 0))
    for stream in data.get("streams", []):
        kind = stream.get("codec_type")
        cover = stream.get("disposition", {}).get("attached_pic")
        if kind in ("video", "audio") and not cover and not getattr(media, kind):
            setattr(media, kind, stream.get("codec_name", ""))
    if not (media.video or media.audio):
        raise ScoopError(f"{path.name} isn't a video or audio file.")
    return media


@dataclass
class Plan:
    """An FFmpeg command waiting to run."""

    args: list[str]  # everything between "ffmpeg" and the output file
    output: Path
    duration: float


def _new_name(src: Path, suffix: str, ext: str) -> Path:
    """Next to the original, never on top of an existing file."""
    stem = f"{src.stem}{f' {suffix}' if suffix else ''}"
    path, n = src.with_name(f"{stem}.{ext}"), 2
    while path.exists():
        path, n = src.with_name(f"{stem} ({n}).{ext}"), n + 1
    return path


def _codecs(media: Media, ext: str, copy_video=True, copy_audio=True) -> list[str]:
    """Stream mapping and encoders. Compatible streams are copied: instant, and nothing is lost."""
    if ext in AUDIO:
        if not media.audio:
            raise ScoopError(f"{media.path.name} has no sound.")
        encode, compatible = AUDIO[ext]
        copy = copy_audio and media.audio in compatible
        return ["-map", "0:a:0", "-vn", *(["-c:a", "copy"] if copy else encode)]
    if ext not in VIDEO:
        raise ScoopError(f"Can't make .{ext} files. Choose from: {', '.join([*VIDEO, *AUDIO])}.")
    if not media.video:
        raise ScoopError(f"{media.path.name} has no picture, so it can't become a .{ext} video.")
    encode_video, encode_audio, compatible = VIDEO[ext]
    args = ["-map", "0:v:0", *(["-c:v", "copy"] if copy_video and media.video in compatible else encode_video)]
    if media.audio:
        args += ["-map", "0:a:0", *(["-c:a", "copy"] if copy_audio and media.audio in compatible else encode_audio)]
    return args


def _same_ext(media: Media) -> str:
    ext = media.path.suffix.lower().lstrip(".")
    return ext if ext in (VIDEO if media.video else AUDIO) else ("mp4" if media.video else "m4a")


def convert(media: Media, ext: str) -> Plan:
    ext = ext.lower().lstrip(".")
    return Plan(["-i", str(media.path), *_codecs(media, ext)], _new_name(media.path, "", ext), media.duration)


def trim(media: Media, start: float | None, end: float | None) -> Plan:
    """Re-encodes the picture, because copying can only cut at keyframes, often seconds away."""
    start, ext = start or 0, _same_ext(media)
    if media.duration and start >= media.duration:
        raise ScoopError("That starts after the file ends.")
    until = ["-to", str(end)] if end else []
    return Plan(["-ss", str(start), *until, "-i", str(media.path), *_codecs(media, ext, copy_video=False)],
                _new_name(media.path, "trimmed", ext), (end or media.duration) - start)


def mute(media: Media) -> Plan:
    if not media.video:
        raise ScoopError("That file has no picture, so there would be nothing left.")
    ext = media.path.suffix.lstrip(".")
    return Plan(["-i", str(media.path), "-map", "0:v:0", "-c", "copy", "-an"],
                _new_name(media.path, "muted", ext), media.duration)


def join(video: Media, audio: Media) -> Plan:
    if not video.video or not audio.audio:
        raise ScoopError("Pick a file with a picture first, then one with sound.")
    ext = _same_ext(video)
    encode_video, encode_audio, compatible = VIDEO[ext]
    args = ["-i", str(video.path), "-i", str(audio.path), "-map", "0:v:0", "-map", "1:a:0",
            *(["-c:v", "copy"] if video.video in compatible else encode_video),
            *(["-c:a", "copy"] if audio.audio in compatible else encode_audio), "-shortest"]
    return Plan(args, _new_name(video.path, "joined", ext), min(video.duration, audio.duration))


def change_speed(media: Media, speed: float) -> Plan:
    if not 0.25 <= speed <= 4:
        raise ScoopError("Speed has to be between 0.25 and 4.")
    ext, filters, left = _same_ext(media), [], speed
    if media.video:
        filters += ["-filter:v", f"setpts=PTS/{speed}"]
    if media.audio:
        chain = []  # each atempo step only handles 0.5 to 2
        while left > 2 or left < 0.5:
            step = 2.0 if left > 2 else 0.5
            chain.append(f"atempo={step}")
            left /= step
        filters += ["-filter:a", ",".join([*chain, f"atempo={left:.4f}"])]
    return Plan(["-i", str(media.path), *_codecs(media, ext, False, False), *filters],
                _new_name(media.path, f"{speed:g}x", ext), media.duration / speed)


def denoise(media: Media) -> Plan:
    if not media.audio:
        raise ScoopError(f"{media.path.name} has no sound.")
    ext = _same_ext(media)
    return Plan(["-i", str(media.path), *_codecs(media, ext, copy_audio=False), "-af", "afftdn=nf=-25"],
                _new_name(media.path, "denoised", ext), media.duration)


def run(plan: Plan, on_progress=lambda fraction: None) -> Path:
    """Run a plan. The output only appears once it is complete."""
    with tempfile.TemporaryDirectory(prefix=".scoop-", dir=plan.output.parent) as folder, \
            tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as log:
        partial = Path(folder) / plan.output.name
        command = ["ffmpeg", "-nostdin", "-v", "error", "-progress", "pipe:1", *plan.args, str(partial)]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log, stdin=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace")
        try:
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit() and plan.duration:
                    on_progress(min(int(value) / 1e6 / plan.duration, 1))
        except BaseException:
            process.kill()
            process.wait()
            raise
        if process.wait() != 0:
            log.seek(0)
            lines = log.read().strip().splitlines() or ["unknown error"]
            raise ScoopError(f"FFmpeg couldn't do that: {lines[-1]}")
        partial.replace(plan.output)
    return plan.output
