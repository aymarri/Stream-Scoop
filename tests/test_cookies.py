"""Cookies from a browser: read from its files where that works, and from a window of our own where it doesn't."""

import os
import sqlite3
import sys
import time

import pytest
import yt_dlp.cookies
from conftest import REAL_HOME, _Handler
from yt_dlp.aes import aes_cbc_encrypt_bytes
from yt_dlp.utils import DownloadError

from streamscoop import app, browser, config, cookies, media
from streamscoop.errors import ScoopError

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="simulates a Linux profile")


@pytest.fixture(autouse=True)
def nothing_read_yet(monkeypatch):
    monkeypatch.setattr(cookies, "_read", {})
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    for name in ("XDG_CURRENT_DESKTOP", "DESKTOP_SESSION", "GNOME_DESKTOP_SESSION_ID", "KDE_FULL_SESSION"):
        monkeypatch.delenv(name, raising=False)


def brave_profile(root, version=b"v10"):
    """What Brave leaves on a Linux disk, with one encrypted cookie."""
    folder = root / "BraveSoftware" / "Brave-Browser" / "Default"
    folder.mkdir(parents=True)
    key = yt_dlp.cookies.LinuxChromeCookieDecryptor.derive_key(b"peanuts")
    value = version + aes_cbc_encrypt_bytes(b"\0" * 32 + b"secret", key, b" " * 16)
    with sqlite3.connect(folder / "Cookies") as db:
        db.execute("CREATE TABLE meta (key, value)")
        db.execute("INSERT INTO meta VALUES ('version', '24')")
        db.execute("CREATE TABLE cookies (host_key, name, value, encrypted_value, path, expires_utc, is_secure)")
        db.execute("INSERT INTO cookies VALUES ('.a.com', 'sid', '', ?, '/', 13500000000000000, 1)", (value,))
    db.close()


@linux_only
@pytest.mark.parametrize("place", [".config", ".var/app/com.brave.Browser/config", "snap/brave/current/.config"])
def test_brave_on_linux(home, cfg, place):
    brave_profile(home / place)
    assert cookies.read_directly("brave") == 1
    assert "\tsid\tsecret" in cookies.load("brave")
    jar = yt_dlp.YoutubeDL(media.base_options(cfg | {"cookies_browser": "brave"})).cookiejar
    assert jar.get_cookie_header("https://a.com/") == "sid=secret"


@linux_only
def test_cookies_that_cannot_be_decrypted_are_not_ignored(home):
    """yt-dlp only logs this and goes on without any cookies."""
    brave_profile(home / ".config", version=b"v11")
    with pytest.raises(ScoopError, match="the key to decrypt them wasn't available"):
        cookies.load("brave")


@pytest.mark.parametrize("error, reason", [
    (DownloadError("Failed to decrypt with DPAPI. See  https://github.com/..."), "keeps them locked"),
    (DownloadError("Could not copy Chrome cookie database. See ..."), "keeps them locked"),
    (FileNotFoundError("could not find brave cookies database"), "Couldn't find any Brave cookies"),
])
def test_the_real_reason_is_given(monkeypatch, cfg, error, reason):
    def extract(*_):
        raise error
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", extract)
    with pytest.raises(ScoopError, match=reason):
        media.look_up("https://a.com/x", cfg | {"cookies_browser": "brave"})


@linux_only
def test_a_login_made_while_firefox_is_open(home):
    folder = home / ".mozilla" / "firefox" / "x.default"
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / "cookies.sqlite")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA user_version=17")
    db.execute("CREATE TABLE moz_cookies (host, name, value, path, expiry, isSecure, originAttributes)")
    db.execute("INSERT INTO moz_cookies VALUES ('.a.com', 'new', 'login', '/', 9000000000000, 1, '')")
    db.commit()  # and still open, so it is only in the -wal file
    assert "\tnew\tlogin" in cookies.load("firefox")
    db.close()


def test_logging_in_with_a_window(site, cfg, monkeypatch, capsys):
    """All of it, with a real browser: Brave's files can't be read, so log in, and get the members' video."""
    for name, folder in REAL_HOME.items():
        monkeypatch.setenv(name, folder)
    if not browser.find_browser():
        assert not os.environ.get("CI"), "CI should have a browser, or this feature goes untested"
        pytest.skip("needs a Chromium-based browser")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        monkeypatch.setattr(cookies, "WINDOW_FLAGS", ["--headless=new"])

    def locked(*_):
        raise DownloadError("Failed to decrypt with DPAPI")

    def user(question):
        assert _Handler.logged_in.wait(40), "the window didn't open the page"
        time.sleep(1)
        return ""
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", locked)
    monkeypatch.setattr(app, "confirm", lambda question: True)
    monkeypatch.setattr(app, "ask", user)

    with pytest.raises(ScoopError, match="403"):
        media.look_up(f"{site}/members.html", cfg)
    assert app.read_browser(cfg, "brave", f"{site}/welcome.html"), capsys.readouterr().out
    assert config.load()[0]["cookies_browser"] == "brave"
    cookies._read.clear()  # as after a restart
    assert media.look_up(f"{site}/members.html", cfg).items
    assert app.doctor(cfg) and "Cookies from Brave" in capsys.readouterr().out

    app.use_no_browser(cfg)
    assert not cookies.has_window("brave") and not cookies._folder("brave").exists()


def test_giving_up_keeps_the_old_choice(monkeypatch, cfg):
    def fail(browser):
        raise ScoopError("no")
    monkeypatch.setattr(cookies, "read_directly", fail)
    monkeypatch.setattr(app, "confirm", lambda question: False)
    assert app.read_browser(cfg, "brave") is False
    assert cfg["cookies_browser"] == "none"


def test_a_browser_replaces_a_cookies_file(monkeypatch, cfg):
    """The file wins when both are set, so picking a browser used to do nothing."""
    cfg["cookies_file"] = "old.txt"
    monkeypatch.setattr(cookies, "read_directly", lambda browser: 3)
    assert app.read_browser(cfg, "brave")
    assert (cfg["cookies_file"], cfg["cookies_browser"]) == ("", "brave")


def test_each_browser_is_found_by_name(monkeypatch, tmp_path):
    monkeypatch.delenv("STREAMSCOOP_BROWSER", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    brave = tmp_path / "BraveSoftware/Brave-Browser/Application/brave.exe"
    brave.parent.mkdir(parents=True)
    brave.touch()
    assert browser.find_browser("brave") == browser.find_browser() == str(brave)
    assert browser.find_browser("chrome") == ""
