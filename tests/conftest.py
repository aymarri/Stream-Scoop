"""A tiny streaming site on localhost, so downloads are tested for real without the internet."""

import functools
import http.server
import os
import shutil
import subprocess
import threading

import pytest

from streamscoop import config

SUBTITLES = """WEBVTT

00:00:00.000 --> 00:00:02.000
Hello {lang}

00:00:02.000 --> 00:00:05.000
Second line
"""
PAGE = """<html><head><meta charset="utf-8"><title>{title}</title></head><body>
<video poster="cover.jpg"><source src="{source}" type="application/x-mpegURL">
<track kind="subtitles" src="en.vtt" srclang="en"><track kind="subtitles" src="fr.vtt" srclang="fr">
</video></body></html>"""
# Pages whose video only shows up once their script runs, so yt-dlp alone finds nothing.
LOAD = """async function load(folder) {
  const name = folder + 'master.m3' + 'u8', lines = (await (await fetch(name)).text()).split('\\n');
  for (const line of lines) if (line && line[0] != '#') await fetch(new URL(line, new URL(name, location)));
}"""
SCRIPTED = {
    "script": "<title>From a script</title><script>setTimeout(load, 500, '')</script>",
    "button": "<title>Press play</title><button class='vjs-big-play-button' onclick=\"load('')\">x</button>",
    "guarded": "<title>Guarded</title><script>load('guarded/')</script>",
    "file": "<title>A file</title><script>document.body.append(Object.assign(document.createElement('video'),"
            "{src: 'whole.m' + 'p4', controls: true}))</script>",
    "player": "<title>Odd player</title><script src='http://127.0.0.1:1/kt_player.js?v=5.1.1'></script>"
              "<script>load('')</script>",
    "agegate": "<title>Hm</title><p>Are you over 18?</p><button onclick=\"load('')\" title='Play'>Yes</button>"
               "<script>load('')</script>",
    "labelled": "<title>Hm</title><meta name='rating' content='RTA-5042-1996-1400-1577-RTA'><script>load('')</script>",
    "login": "<title>Members</title><form><input type='password'></form>",
    "article": "<title>News</title><p>Ministers want sites to check that visitors are adults.</p>",
}
REAL_HOME = {name: os.environ[name] for name in ("HOME", "USERPROFILE") if name in os.environ}
WIDTHS = {144: 256, 240: 426, 360: 640}


def _ffmpeg(folder, *args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, cwd=folder)


def _build(root):
    hls = ["-hls_time", "2", "-hls_playlist_type", "vod", "-hls_segment_filename"]
    master = ["#EXTM3U", '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="en",LANGUAGE="en",DEFAULT=YES,URI="a.m3u8"']
    for height, width in WIDTHS.items():
        _ffmpeg(root, "-f", "lavfi", "-i", f"testsrc=s={width}x{height}:r=10:d=6", "-c:v", "libx264", "-g", "10",
                "-pix_fmt", "yuv420p", *hls, f"v{height}_%d.ts", f"v{height}.m3u8")
        master += [f'#EXT-X-STREAM-INF:BANDWIDTH={height * 1000},RESOLUTION={width}x{height},'
                   f'CODECS="avc1.42e00a,mp4a.40.2",AUDIO="a"', f"v{height}.m3u8"]
    _ffmpeg(root, "-f", "lavfi", "-i", "sine=440:d=6", "-c:a", "aac", "-b:a", "96k", *hls, "a_%d.ts", "a.m3u8")
    _ffmpeg(root, "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", "-frames:v", "1", "cover.jpg")
    (root / "master.m3u8").write_text("\n".join(master) + "\n")
    _ffmpeg(root, "-i", "v144.m3u8", "-i", "a.m3u8", "-c", "copy", "-movflags", "faststart", "whole.mp4")
    for name, body in SCRIPTED.items():
        (root / f"{name}.html").write_text(f"<body><script>{LOAD}</script>{body}</body>", encoding="utf-8")
    for lang in ("en", "fr"):
        (root / f"{lang}.vtt").write_text(SUBTITLES.format(lang=lang))
    for name, title in {"one": "First [Clip]", "two": "مرحبا 日本: what?"}.items():
        (root / f"{name}.html").write_text(PAGE.format(title=title, source="master.m3u8"), encoding="utf-8")
    (root / "slow.html").write_text(PAGE.format(title="Slow", source="slow/master.m3u8"), encoding="utf-8")


class _Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/slow/"):  # segments that never finish arriving
            self.path = self.path.removeprefix("/slow")
            if self.path.endswith(".ts"):
                self.send_response(200)
                self.send_header("Content-Length", "50000000")
                self.end_headers()
                try:
                    while not self.server.stopping.wait(0.05):
                        self.wfile.write(b"\0" * 2048)
                except OSError:
                    pass
                return
        if self.path == "/welcome.html":
            self.send_response(200)
            self.send_header("Set-Cookie", "member=yes; Max-Age=86400; Path=/; HttpOnly")
            self.end_headers()
            self.wfile.write(b"<title>Welcome</title>")
            self.server.logged_in.set()
            return
        if self.path == "/members.html":
            if "member=yes" not in self.headers.get("Cookie", ""):
                self.send_error(403)
                return
            self.path = "/one.html"
        if self.path.startswith("/guarded/"):  # only for requests that come from the site's own page
            if "guarded.html" not in self.headers.get("Referer", ""):
                self.send_error(403)
                return
            self.path = self.path.removeprefix("/guarded")
        super().do_GET()

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    root = tmp_path_factory.mktemp("site")
    _build(root)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(root)))
    server.stopping = threading.Event()
    server.daemon_threads = True
    server.logged_in = _Handler.logged_in = threading.Event()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    (root / "framed.html").write_text(  # localhost and 127.0.0.1 count as different sites
        "<title>Framed</title><script>document.write('<ifr' + 'ame src=\""
        f"{base.replace('127.0.0.1', 'localhost')}/script.html\"></ifr' + 'ame>')</script>")
    items = "".join(f"<item><title>{n}</title><link>{base}/{n}.html</link></item>" for n in ("one", "two"))
    (root / "list.xml").write_text(
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>My List</title>{items}</channel></rss>')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield base
    server.stopping.set()
    server.shutdown()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Keep tests away from the real home folder and any proxy."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("STREAMSCOOP_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    return tmp_path


@pytest.fixture
def cfg(tmp_path):
    return config.defaults() | {"folder": str(tmp_path / "out"), "notify": False}


def streams(path):
    """The kinds of stream in a file, e.g. ['audio', 'subtitle', 'video']."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return sorted(line.strip(",") for line in out.split())


def probe(path, entry):
    return subprocess.run(["ffprobe", "-v", "error", "-show_entries", entry, "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, check=True).stdout.strip()
