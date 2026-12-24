"""Cookies from the user's browser, in one of two ways.

1. Straight from its files, through yt-dlp. Fine for Firefox, and for most browsers on macOS and Linux.
2. From a separate browser window that belongs to Stream Scoop, where the user logs in once. On Windows, Brave,
   Chrome and Edge lock their cookie file and encrypt it so that only the browser itself can read it. This doesn't
   break into that: it asks the browser for the cookies of a profile made for the purpose.

The second is used whenever its profile exists.
"""

import contextlib
import http.cookiejar
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yt_dlp.cookies
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect
from yt_dlp.cookies import YoutubeDLCookieJar

from streamscoop import browser as browsers
from streamscoop.errors import ScoopError, clean_message
from streamscoop.paths import state_dir

FRESH = 15 * 60  # seconds to reuse what was read, so that a playlist doesn't read it again for every video
WINDOW_FLAGS = ["--new-window"]

_lock = threading.Lock()
_read: dict[str, tuple[float, str]] = {}  # browser -> (when, cookies.txt text)


def load(browser: str) -> str:
    """This browser's cookies as the text of a cookies.txt. Raises ScoopError if they can't be read."""
    with _lock:
        when, text = _read.get(browser, (0, ""))
        if not text or time.monotonic() - when > FRESH:
            text = _as_text(_from_window(browser) if has_window(browser) else _from_files(browser))
            _read[browser] = time.monotonic(), text
        return text


def read_directly(browser: str) -> int:
    """Read the browser's own files, and if that works use them from now on. Gives the number of cookies."""
    text = _as_text(_from_files(browser))
    with _lock:
        forget(browser)
        _read[browser] = time.monotonic(), text
    return count(text)


def count(text: str) -> int:
    jar = YoutubeDLCookieJar(io.StringIO(text))
    jar.load(ignore_discard=True, ignore_expires=True)
    return len(jar)


def _as_text(jar: YoutubeDLCookieJar) -> str:
    out = io.StringIO()
    jar.save(out, ignore_discard=True, ignore_expires=True)
    return out.getvalue()


# ── Straight from the browser's files ─────────────────────────────


class _Log:
    """yt-dlp only mentions cookies it couldn't decrypt here, and carries on without them."""

    def __init__(self):
        self.text = ""

    def debug(self, message, *_, **__):
        self.text += f"{message}\n"

    info = warning = error = debug


def _from_files(browser: str) -> YoutubeDLCookieJar:
    name, log = browser.capitalize(), _Log()
    try:
        with _profile(browser) as profile:
            jar = yt_dlp.cookies.extract_cookies_from_browser(browser, profile, log)
    except FileNotFoundError:
        raise ScoopError(f"Couldn't find any {name} cookies on this computer.") from None
    except Exception as e:  # noqa: BLE001 - whatever goes wrong in there, the user needs another way
        message = clean_message(e)
        if "DPAPI" in message or "Could not copy" in message:
            message = "on Windows it keeps them locked, so that no other program can read them"
        elif isinstance(e, PermissionError):
            message = "this computer doesn't allow it" + (
                ". Give your terminal Full Disk Access in System Settings" if sys.platform == "darwin" else "")
        raise ScoopError(f"Couldn't read {name}'s cookies: {message}.") from None
    failed = re.search(r"\((\d+) could not be decrypted\)", log.text)
    if failed and int(failed[1]) >= len(jar):
        raise ScoopError(f"Couldn't read {name}'s cookies: the key to decrypt them wasn't available.")
    if not len(jar):
        raise ScoopError(f"{name} has no cookies.")
    return jar


@contextlib.contextmanager
def _profile(browser: str) -> Iterator[str | None]:
    """Where yt-dlp should look, for the cases it doesn't handle itself. None = its usual places."""
    if browser == "firefox":
        database = None
        with contextlib.suppress(AttributeError):  # private names, so an update of yt-dlp may move them
            inside = yt_dlp.cookies
            database = inside._newest(inside._firefox_cookie_dbs(inside._firefox_browser_dirs()))
        recent = database and Path(f"{database}-wal")
        if recent and recent.is_file():
            # While Firefox is open, the newest cookies (such as a login just now) are only in this second file.
            with tempfile.TemporaryDirectory(prefix="streamscoop-", ignore_cleanup_errors=True) as folder:
                copy = Path(folder, "cookies.sqlite")
                shutil.copy(database, copy)
                shutil.copy(recent, f"{copy}-wal")
                with contextlib.closing(sqlite3.connect(copy)) as db:
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                yield folder
            return
    elif browser == "brave" and sys.platform.startswith("linux"):
        usual = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        roots = [folder / "BraveSoftware" / "Brave-Browser" for folder in (
            usual, Path.home() / ".var/app/com.brave.Browser/config", Path.home() / "snap/brave/current/.config")]
        yield next((str(root) for root in roots if root.is_dir()), None)
        return
    yield None


# ── From a window of our own ──────────────────────────────────────


@dataclass
class Window:
    browser: str
    program: str
    process: subprocess.Popen


def _folder(browser: str) -> Path:
    return state_dir() / "browsers" / browser


def _marker(browser: str) -> Path:
    """Names the program the profile belongs to. Only there once the user has finished logging in."""
    return _folder(browser) / "streamscoop-program.txt"


def has_window(browser: str) -> bool:
    return _marker(browser).is_file()


def forget(browser: str) -> None:
    """Drop what was read, and the separate profile with its logins."""
    _read.pop(browser, None)
    _marker(browser).unlink(missing_ok=True)
    shutil.rmtree(_folder(browser), ignore_errors=True)


def open_window(browser: str, url: str, proxy: str = "") -> Window:
    """An ordinary browser window with a profile of its own. Browsers that can't do this borrow another one."""
    program = (browsers.find_browser(browser) if browser in browsers.PROGRAMS else "") or browsers.find_browser()
    if not program:
        raise ScoopError("This needs Brave, Chrome, Edge or Chromium, and none was found.")
    folder = _folder(browser)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    # Nothing controls this window: sites refuse logins in a remote-controlled browser.
    return Window(browser, program, browsers.start(program, folder, *WINDOW_FLAGS, *browsers.proxy_flag(proxy), url))


def finish_window(window: Window) -> int:
    """Close the window, and give the number of cookies in it. Raises ScoopError if they can't be read."""
    browsers.close(window.process)
    _marker(window.browser).write_text(window.program, encoding="utf-8")
    _read.pop(window.browser, None)
    try:
        return count(load(window.browser))
    except ScoopError:
        _marker(window.browser).unlink(missing_ok=True)
        raise


def _from_window(browser: str) -> YoutubeDLCookieJar:
    """Start the browser on that profile without a window, and ask it."""
    program = _marker(browser).read_text(encoding="utf-8")
    try:
        with browsers.hidden(program, _folder(browser)) as address, \
                connect(address, max_size=None, proxy=None, compression=None) as socket:
            found = _ask(socket, "Storage.getCookies")["cookies"]
            with contextlib.suppress(WebSocketException, TimeoutError):
                _ask(socket, "Browser.close")
                socket.recv(timeout=5)  # fails once it is gone, which is the point
    except (WebSocketException, OSError, KeyError) as e:
        raise ScoopError(f"Couldn't get the cookies from {browser.capitalize()} ({type(e).__name__}).") from None
    except ScoopError as e:
        raise ScoopError(f"Couldn't get the cookies from {browser.capitalize()}. {e}") from None
    if not found:
        raise ScoopError(f"There are no cookies in the {browser.capitalize()} window yet.")
    jar = YoutubeDLCookieJar()
    for c in found:
        if c.get("partitionKey"):  # belongs to a site embedded in another, and would replace the real one
            continue
        domain = c["domain"]
        jar.set_cookie(http.cookiejar.Cookie(
            version=0, name=c["name"], value=c["value"], port=None, port_specified=False,
            domain=domain, domain_specified=True, domain_initial_dot=domain.startswith("."),
            path=c["path"], path_specified=True, secure=c["secure"],
            expires=None if c.get("session") else int(c["expires"]), discard=False,
            comment=None, comment_url=None, rest={}))
    return jar


def _ask(socket, method: str) -> dict:
    socket.send(json.dumps({"id": 1, "method": method}))
    deadline = time.monotonic() + 15
    while True:
        message = json.loads(socket.recv(timeout=max(deadline - time.monotonic(), 0)))
        if message.get("id") == 1:
            return message.get("result") or {}
