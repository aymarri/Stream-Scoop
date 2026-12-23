"""The backup for sites yt-dlp doesn't know: open the page in a hidden browser and note what it plays.

It uses the Edge or Chrome already installed, with a fresh empty profile: no logins, cookies or history. It looks
like the automated browser it is, and stops at age checks, logins and bot checks instead of working around them.
"""

import base64
import contextlib
import functools
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import yt_dlp
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from streamscoop.errors import ScoopError
from streamscoop.media import Found, Item, _flatten, extract

PATIENCE = 25  # seconds to wait for a video to show up
QUIET = 3  # seconds without anything new before we believe that's all
MOST = 12  # a page with more streams than this is mostly previews and adverts


# ── The browser ───────────────────────────────────────────────────


def find_browser() -> str:
    """An installed Chromium-based browser, or ''. $STREAMSCOOP_BROWSER overrides the search."""
    if chosen := os.environ.get("STREAMSCOOP_BROWSER"):
        return chosen
    if sys.platform == "win32":
        roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        programs = ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe",
                    "BraveSoftware/Brave-Browser/Application/brave.exe")
        paths = [Path(root, program) for program in programs for root in roots if root]
    elif sys.platform == "darwin":
        names = ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")
        paths = [Path(root, f"{n}.app/Contents/MacOS/{n}") for n in names
                 for root in ("/Applications", Path.home() / "Applications")]
    else:
        names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                 "microsoft-edge-stable", "brave-browser")
        return next((path for path in map(shutil.which, names) if path), "")
    return next((str(path) for path in paths if path.is_file()), "")


def browser_help() -> str:
    return "Scanning a page needs Edge, Chrome, Brave or Chromium, and none was found."


def _proxy_flag(proxy: str) -> list[str]:
    if not proxy:
        return []
    parts = urlparse(proxy if "://" in proxy else f"http://{proxy}")
    if parts.username or parts.password:
        raise ScoopError("Scanning can't use a proxy that needs a password.")
    return [f"--proxy-server={parts.scheme.replace('socks5h', 'socks5')}://{parts.netloc}"]


@contextlib.contextmanager
def _browser(cfg: dict) -> Iterator[str]:
    """Start a hidden browser with an empty profile, and give the address to control it at."""
    program = find_browser()
    if not program:
        raise ScoopError(browser_help())
    with tempfile.TemporaryDirectory(prefix="streamscoop-", ignore_cleanup_errors=True) as profile:
        command = [program, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
                   "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
                   "--mute-audio", "--block-new-web-contents", "--autoplay-policy=no-user-gesture-required",
                   *_proxy_flag(cfg["proxy"]), "about:blank"]
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        except OSError as e:
            raise ScoopError(f"Couldn't start {program}: {e.strerror}") from None
        try:
            yield _address(process, Path(profile, "DevToolsActivePort"))
        finally:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _address(process: subprocess.Popen, port_file: Path) -> str:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and process.poll() is None:
        with contextlib.suppress(OSError):
            lines = port_file.read_text().split()
            if len(lines) == 2:
                return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        time.sleep(0.05)
    raise ScoopError("The browser didn't start, so the page couldn't be scanned.")


# ── What the page loads ───────────────────────────────────────────


@dataclass
class Stream:
    url: str
    frame: str
    referer: str = ""
    children: set[str] = field(default_factory=set)  # for a master playlist: the playlists it lists


def kind_of(url: str, mime: str, resource: str) -> str:
    """'manifest', 'file' or ''. The pieces a stream is cut into are not interesting on their own."""
    path, mime = urlparse(url).path.lower(), mime.lower()
    if not url.startswith(("http://", "https://")):
        return ""
    if "mpegurl" in mime or "dash+xml" in mime or path.endswith((".m3u8", ".mpd")):
        return "manifest"
    if resource == "Media" and not path.endswith((".ts", ".m4s")) and mime != "video/mp2t":
        return "file"
    return ""


def playlist_children(url: str, text: str) -> set[str]:
    """The playlists inside an HLS master playlist. Empty for any other file."""
    if "#EXT-X-STREAM-INF" not in text:
        return set()
    lines = [line.strip() for line in text.splitlines()]
    links = [line for line in lines if line and not line.startswith("#")]
    links += [m[1] for line in lines if (m := re.search(r'^#EXT-X-(?:MEDIA|I-FRAME).*URI="([^"]+)"', line))]
    return {urljoin(url, link) for link in links}


# Said to the visitor, so that an article about age checks doesn't count as one.
_AGE_CHECK = re.compile(
    r"\b(i am|i'm|i’m|are you|you are|you must be|you're|you’re|must be) (at least |over |aged? )*(18|21|eighteen)\b"
    r"|\b(verify|confirm) (your|my|that you are) (age|over|at least)|\bage[- ]verification (is )?required"
    r"|\benter your (date of birth|birth ?date|age)\b|\b18\+ only\b|\badults only\b", re.I)
_BOT_CHECK = re.compile(r"just a moment|attention required|are you (a )?(human|robot)|verify you are human"
                        r"|not a (ro)?bot|unusual traffic", re.I)

_LOOK = """(() => ({
  title: document.querySelector('meta[property="og:title"]')?.content || document.title,
  rating: [...document.querySelectorAll('meta[name="rating" i]')].map(m => m.content).join(' '),
  text: (document.body?.innerText || '').slice(0, 100000),
  password: [...document.querySelectorAll('input[type=password]')].some(e => e.checkVisibility()),
}))()"""

# Only ever a player's own play button. Nothing here may press "Enter", "I agree" or "I'm over 18".
_PLAY = """(() => {
  for (const v of document.querySelectorAll('video, audio')) { v.muted = true; v.play().catch(() => {}); }
  if ([...document.querySelectorAll('video, audio')].some(v => !v.paused)) return;
  document.querySelector('.vjs-big-play-button, .jw-icon-display, .plyr__control--overlaid, .mejs__overlay-play,'
    + '.fp-play, button[aria-label^="play" i], button[title^="play" i]')?.click();
})()"""


def refusal(status: int, look: dict) -> str:
    """Why this page is off limits, or ''."""
    text = f"{look.get('title') or ''}\n{look.get('text') or ''}"
    if _BOT_CHECK.search(look.get("title") or "") or (len(text) < 3000 and _BOT_CHECK.search(text)):
        return "This page checks for bots, so it can't be scanned."
    if re.search(r"rta-5042|adult|mature|restricted", look.get("rating") or "", re.I) or _AGE_CHECK.search(text):
        return "This page has an age check, so it can't be scanned."
    if status in (401, 407):
        return "This page needs a login, so it can't be scanned."
    if status >= 400:
        return f"The page can't be scanned: the site answered with error {status}."
    return ""


class _Page:
    """One tab, driven over the browser's debugging connection."""

    def __init__(self, socket):
        self.socket, self.ids = socket, itertools.count(1)
        self.replies: dict[int, dict] = {}
        self.sessions: dict[str, str] = {}  # session -> type; players often live in frames with their own session
        self.main = ""
        self.status = 0
        self.frames: dict[str, str] = {}  # frame -> address
        self.referers: dict[str, str] = {}  # request -> Referer
        self.streams: dict[str, Stream] = {}
        self.bodies: dict[str, tuple[str, str]] = {}  # manifest request -> (session, address)
        self.changed = time.monotonic()

    def send(self, method: str, session: str = "", **params) -> int:
        number = next(self.ids)
        message = {"id": number, "method": method, "params": params}
        self.socket.send(json.dumps(message | ({"sessionId": session} if session else {})))
        return number

    def ask(self, method: str, session: str = "", **params) -> dict:
        """Send and wait for the answer. {} if it fails, since frames come and go at any moment."""
        number, deadline = self.send(method, session, **params), time.monotonic() + 5
        while number not in self.replies and time.monotonic() < deadline:
            self.listen(0.2)
        return self.replies.pop(number, {}).get("result") or {}

    def run(self, script: str, session: str):
        answer = self.ask("Runtime.evaluate", session, expression=script, returnByValue=True)
        return (answer.get("result") or {}).get("value")

    def listen(self, seconds: float) -> None:
        """Handle at most one message."""
        try:
            message = json.loads(self.socket.recv(timeout=seconds))
        except TimeoutError:
            return
        if "id" in message:
            self.replies[message["id"]] = message
        elif handler := getattr(self, "_on_" + message["method"].replace(".", "_"), None):
            handler(message["params"], message.get("sessionId", ""))

    def watch(self, session: str) -> None:
        self.send("Network.enable", session)
        self.send("Target.setAutoAttach", session, autoAttach=True, waitForDebuggerOnStart=True, flatten=True)
        self.send("Runtime.runIfWaitingForDebugger", session)

    def _on_Target_attachedToTarget(self, event, _):
        self.sessions[event["sessionId"]] = event["targetInfo"]["type"]
        self.watch(event["sessionId"])

    def _on_Target_detachedFromTarget(self, event, _):
        self.sessions.pop(event["sessionId"], None)

    def _on_Network_requestWillBeSent(self, event, _):
        headers = {k.lower(): v for k, v in event["request"]["headers"].items()}
        self.referers[event["requestId"]] = headers.get("referer", "")

    def _on_Network_responseReceived(self, event, session):
        response, frame = event["response"], event.get("frameId", "")
        url = response["url"]
        if event["type"] == "Document":
            self.frames[frame] = url
            if frame != self.main and _known_player(url):
                self.changed = time.monotonic()
            if frame == self.main:
                self.status = response["status"]
            return
        kind = kind_of(url, response.get("mimeType") or "", event["type"])
        if not kind or response["status"] >= 400 or url in self.streams:
            return
        self.streams[url] = Stream(url, frame, self.referers.get(event["requestId"]) or self.frames.get(frame, ""))
        self.changed = time.monotonic()
        if kind == "manifest":
            self.bodies[event["requestId"]] = session, url

    def _on_Network_loadingFinished(self, event, _):
        if event["requestId"] in self.bodies:
            session, url = self.bodies.pop(event["requestId"])
            body = self.ask("Network.getResponseBody", session, requestId=event["requestId"])
            text = body.get("body") or ""
            if body.get("base64Encoded"):
                text = base64.b64decode(text).decode("utf-8", "replace")
            self.streams[url].children = playlist_children(url, text)

    def look(self) -> dict:
        """The page's words and labels, embedded frames included. Raises if it's off limits."""
        looks = [self.run(_LOOK, s) or {} for s, kind in list(self.sessions.items()) if kind in ("page", "iframe")]
        for number, look in enumerate(looks):
            if reason := refusal(self.status if number == 0 else 0, look):
                raise ScoopError(reason)
        return looks[0] if looks else {}

    def play(self) -> None:
        for session, kind in list(self.sessions.items()):
            if kind in ("page", "iframe"):
                self.send("Runtime.evaluate", session, expression=_PLAY)


@functools.lru_cache
def _known_player(url: str) -> bool:
    """Whether yt-dlp has real support for this address, such as an embedded Vimeo or YouTube player."""
    return url.startswith("http") and any(
        ie.suitable(url) for ie in yt_dlp.extractor.gen_extractor_classes() if ie.IE_NAME != "generic")


def watch_page(url: str, cfg: dict) -> tuple[str, list[Stream]]:
    """(title, what the page plays). Raises ScoopError if the page is off limits or won't load."""
    try:
        with _browser(cfg) as address, connect(address, max_size=None, proxy=None, compression=None) as socket:
            page = _Page(socket)
            page.main = page.ask("Target.createTarget", url="about:blank").get("targetId", "")
            session = page.ask("Target.attachToTarget", targetId=page.main, flatten=True).get("sessionId", "")
            page.sessions.setdefault(session, "page")
            loaded = page.send("Page.navigate", session, url=url)
            deadline, look = time.monotonic() + PATIENCE, {}
            next_look = time.monotonic() + 1
            page.changed = deadline  # nothing has settled before something was found
            while time.monotonic() < deadline:
                page.listen(0.2)
                if problem := (page.replies.pop(loaded, {}).get("result") or {}).get("errorText"):
                    raise ScoopError(f"The page didn't load ({problem.removeprefix('net::')}).")
                if page.status and time.monotonic() > next_look:
                    look = page.look()  # always before playing, so an age check stops everything
                    page.play()
                    next_look = time.monotonic() + 2
                if (page.streams or _embeds(page)) and time.monotonic() - page.changed > QUIET:
                    break
            look = page.look()
            embeds = _embeds(page)
            inside = {child for s in page.streams.values() for child in s.children}
            streams = [Stream(address, frame, url) for frame, address in embeds.items()]
            streams += [s for s in page.streams.values() if s.url not in inside and s.frame not in embeds]
    except (WebSocketException, OSError) as e:
        raise ScoopError(f"The browser stopped while scanning ({type(e).__name__}).") from None
    if not streams and look.get("password"):
        raise ScoopError("This page needs a login, so it can't be scanned.")
    return look.get("title") or "", streams


def _embeds(page: _Page) -> dict[str, str]:
    return {frame: url for frame, url in page.frames.items() if frame != page.main and _known_player(url)}


# ── Results ───────────────────────────────────────────────────────


def _headers(stream: Stream, page_url: str) -> dict:
    """Many players only serve requests that come from their own page."""
    return {"Referer": stream.referer or page_url}


def look_up(url: str, cfg: dict) -> Found:
    """Everything playable on a page. The items remember the page, not the stream, whose address soon expires."""
    title, streams = watch_page(url, cfg)
    title = title.strip() or urlparse(url).netloc
    items, problem = [], None
    for stream in streams[:MOST]:
        try:
            entries = _flatten(extract(stream.url, cfg, headers=_headers(stream, url)))
        except ScoopError as e:
            problem = e  # an advert or a tracker, unless it's all there was
            continue
        for info in entries:
            if not info.get("formats"):
                continue
            if info.get("extractor_key") == "Generic":
                # Its own name would be "master" or "index", the same for every video on the site.
                where = f"{url} {urlparse(stream.url)._replace(query='', fragment='').geturl()}"
                info["id"] = info["display_id"] = hashlib.sha256(where.encode()).hexdigest()[:10]
                info["title"] = info["fulltitle"] = title
            info["webpage_url"] = info["original_url"] = url
            items.append(Item(url, info["title"], str(info["id"]), info.get("duration"), info.get("uploader") or "",
                              info, scanned=True))
    for number, item in enumerate(items[1:], 2):
        if item.title == title:
            item.title = item.info["title"] = item.info["fulltitle"] = f"{title} ({number})"
    if not items:
        raise problem or ScoopError("Scanned the page, but no video or audio played on it.")
    return Found(title, items, len(items) > 1)
