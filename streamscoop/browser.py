"""Find and start the Chromium-based browsers on this machine. Used by the page scanner and for cookies."""

import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

from streamscoop.errors import ScoopError

# In order of preference: (Windows program, macOS app, Linux commands).
PROGRAMS = {
    "chrome": ("Google/Chrome/Application/chrome.exe", "Google Chrome", ("google-chrome", "google-chrome-stable")),
    "edge": ("Microsoft/Edge/Application/msedge.exe", "Microsoft Edge", ("microsoft-edge", "microsoft-edge-stable")),
    "brave": ("BraveSoftware/Brave-Browser/Application/brave.exe", "Brave Browser",
              ("brave-browser", "brave-browser-stable", "brave")),
    "chromium": ("Chromium/Application/chrome.exe", "Chromium", ("chromium", "chromium-browser")),
}
COMMON_FLAGS = [
    "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-background-mode",
    # Without these, macOS and some Linux desktops may ask for the password to your keychain.
    "--use-mock-keychain", "--password-store=basic",
]


def find_browser(name: str = "") -> str:
    """The program of this browser, or of any if no name is given. '' if there is none.
    $STREAMSCOOP_BROWSER overrides the search."""
    if chosen := os.environ.get("STREAMSCOOP_BROWSER"):
        return chosen
    for windows, mac, linux in [PROGRAMS[name]] if name else PROGRAMS.values():
        if sys.platform == "win32":
            roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
            paths = [Path(root, windows) for root in roots if root]
        elif sys.platform == "darwin":
            paths = [Path(root, f"{mac}.app/Contents/MacOS/{mac}")
                     for root in ("/Applications", Path.home() / "Applications")]
        else:
            paths = [Path(found) for found in map(shutil.which, linux) if found]
        if found := next((str(path) for path in paths if path.is_file()), ""):
            return found
    return ""


def proxy_flag(proxy: str) -> list[str]:
    if not proxy:
        return []
    parts = urlparse(proxy if "://" in proxy else f"http://{proxy}")
    if parts.username or parts.password:
        raise ScoopError("The browser can't use a proxy that needs a password.")
    return [f"--proxy-server={parts.scheme.replace('socks5h', 'socks5')}://{parts.netloc}"]


def start(program: str, profile: Path, *args: str) -> subprocess.Popen:
    """Start with its own profile folder. What it says goes to a log in there."""
    try:
        with _log(profile).open("wb") as output:
            return subprocess.Popen([program, f"--user-data-dir={profile}", *COMMON_FLAGS, *args],
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output)
    except OSError as e:
        raise ScoopError(f"Couldn't start {program}: {e.strerror}") from None


def close(process: subprocess.Popen, patience: float = 10) -> None:
    """Ask it to quit, so that it saves everything, and insist only if it doesn't."""
    if process.poll() is None:
        if sys.platform == "win32":  # terminate() would kill it on the spot
            subprocess.run(["taskkill", "/PID", str(process.pid)], capture_output=True)
        else:
            process.terminate()
    try:
        process.wait(patience)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextlib.contextmanager
def hidden(program: str, profile: Path, *args: str) -> Iterator[str]:
    """Run it without a window, and give the address to control it at."""
    process = start(program, profile, "--headless=new", "--remote-debugging-port=0", *args, "about:blank")
    try:
        yield _address(process, _log(profile))
    finally:
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _log(profile: Path) -> Path:
    return profile / "streamscoop.log"


def _address(process: subprocess.Popen, log: Path) -> str:
    """The browser announces it in its log once it is ready."""
    deadline, text = time.monotonic() + 30, ""
    while time.monotonic() < deadline and process.poll() is None:
        text = log.read_text(encoding="utf-8", errors="replace")
        if found := re.search(r"DevTools listening on (ws://\S+)\s", text):
            return found[1]
        time.sleep(0.05)
    said = (log.read_text(encoding="utf-8", errors="replace").strip().splitlines() or ["it gave no reason"])[-1]
    raise ScoopError(f"The hidden {Path(process.args[0]).stem} didn't start: {said[:300]}")
