"""The world outside Python: FFmpeg, updates and notifications."""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from importlib.metadata import PackageNotFoundError, version

from streamscoop.paths import state_dir, write_json


def has(program: str) -> bool:
    return shutil.which(program) is not None


def _install_hint(windows: str, mac: str, linux: str) -> str:
    return {"win32": windows, "darwin": mac}.get(sys.platform, linux)


def ffmpeg_help() -> str:
    how = _install_hint("winget install Gyan.FFmpeg", "brew install ffmpeg", "sudo apt install ffmpeg")
    return f"FFmpeg is needed for this and wasn't found. Install it with:  {how}  then reopen your terminal."


def js_help() -> str:
    how = _install_hint("winget install DenoLand.Deno", "brew install deno",
                        "curl -fsSL https://deno.land/install.sh | sh")
    return f"YouTube needs a JavaScript runtime or qualities go missing. Install Deno with:  {how}"


# ── Keeping yt-dlp fresh (sites break old versions within weeks) ──


def ytdlp_version() -> str:
    try:
        return version("yt-dlp")
    except PackageNotFoundError:
        return "0"


def _numbers(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split(".") if p.isdigit())


def newer_ytdlp(force: bool = False) -> str:
    """The newer version on PyPI, or '' if up to date or unknown. Asks PyPI at most once a day."""
    cache = state_dir() / "update-check.json"
    latest = ""
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if not force and time.time() - saved["checked"] < 86400:
            latest = saved["latest"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not latest:
        try:
            with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=4) as response:
                latest = json.load(response)["info"]["version"]
        except (OSError, ValueError, KeyError):
            return ""
        write_json(cache, {"checked": time.time(), "latest": latest})
    return latest if _numbers(latest) > _numbers(ytdlp_version()) else ""


def update_ytdlp() -> tuple[bool, str]:
    """(worked, message)."""
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "yt-dlp[default]"],
        capture_output=True, text=True)
    if result.returncode == 0:
        return True, "yt-dlp is up to date. Restart Stream Scoop to use it."
    last = (result.stderr.strip().splitlines() or ["pip failed"])[-1]
    return False, f"Couldn't update: {last}"


# ── Notifications ─────────────────────────────────────────────────

_WINDOWS_BALLOON = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$n = New-Object System.Windows.Forms.NotifyIcon;"
    "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true;"
    "$n.ShowBalloonTip(5000, $env:SCOOP_TITLE, $env:SCOOP_TEXT, 'Info');"
    "Start-Sleep 6; $n.Dispose()"
)


def notify(title: str, text: str) -> None:
    """Best effort. The text holds video titles written by strangers, so it is only ever
    passed as data (arguments or environment), never pasted into a script."""
    env = None
    if sys.platform == "darwin":
        command = ["osascript", "-e", "on run argv",
                   "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                   "-e", "end run", title, text]
    elif sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", _WINDOWS_BALLOON]
        env = os.environ | {"SCOOP_TITLE": title, "SCOOP_TEXT": text}
    else:
        command = ["notify-send", "--", title, text]
    try:
        subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
