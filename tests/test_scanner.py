"""The page scanner, with a real browser on the fake site."""

import os
import threading

import pytest
from conftest import REAL_HOME, streams

from streamscoop import app, cli, config, engine, media, scanner, ui
from streamscoop.errors import ScoopError, worth_scanning
from streamscoop.jobs import Job, Queue


@pytest.fixture
def browser(monkeypatch):
    for name, folder in REAL_HOME.items():  # browsers misbehave without a proper home folder
        monkeypatch.setenv(name, folder)
    config.save(config.defaults() | {"notify": False})
    if not scanner.find_browser():
        assert not os.environ.get("CI"), "CI should have a browser, or this feature goes untested"
        pytest.skip("needs a Chromium-based browser")


@pytest.mark.parametrize("page, title", [
    ("script", "From a script"), ("button", "Press play"), ("framed", "Framed"), ("guarded", "Guarded"),
    ("file", "A file")])
def test_finds_what_yt_dlp_alone_misses(browser, site, cfg, page, title):
    url = f"{site}/{page}.html"
    with pytest.raises(ScoopError, match="Unsupported URL"):
        media.look_up(url, cfg)
    found = scanner.look_up(url, cfg)
    assert [i.title for i in found.items] == [title]  # the master playlist only, not each quality again
    item = found.items[0]
    assert item.url == url and item.scanned
    if page != "file":  # a plain file says nothing about itself until it is downloaded
        assert round(item.duration) == 6
        assert [h for h, _ in media.video_heights(item.info)] == [360, 240, 144]


def test_a_player_yt_dlp_cannot_read_is_scanned_too(browser, site, cfg):
    url = f"{site}/player.html"
    with pytest.raises(ScoopError, match=r"^\[generic\] .*Unable to extract flashvars"):
        media.look_up(url, cfg)
    [(_, found)] = app.look_up_all([url], cfg, scan_unknown=True)
    assert [i.title for i in found.items] == ["Odd player"]


@pytest.mark.parametrize("message, scan", [
    ("Unsupported URL: https://a.com/x", True), ("[generic] Unable to extract flashvars", True),
    ("[youtube] abc: Unable to extract player", False), ("[generic] Unable to download webpage: HTTP Error 403", False),
    ("[generic] x: This video is DRM protected", False)])
def test_when_a_scan_is_offered(message, scan):
    assert worth_scanning(message) is scan


def test_download_and_a_later_resume(browser, site, cfg):
    """The guarded page also proves that the Referer reaches every piece of the download."""
    item = scanner.look_up(f"{site}/guarded.html", cfg).items[0]
    job = Job.from_item(item, quality="144", folder=cfg["folder"])
    Queue().update([job])
    resumed = Queue().load()[0]
    assert resumed.scanned and not resumed.info
    for each in (job, resumed):
        engine.run_job(each, cfg, engine.Reporter(), threading.Event())
    assert job.status == "done", job.error
    assert streams(job.files[0]) == ["audio", "video"]
    assert (resumed.status, resumed.files) == ("skipped", job.files), resumed.error


@pytest.mark.parametrize("page, reason", [
    ("agegate", "age check"), ("labelled", "age check"), ("login", "login"), ("article", "no video or audio"),
    ("missing", "404")])
def test_stops_where_it_should(browser, site, cfg, monkeypatch, page, reason):
    monkeypatch.setattr(scanner, "PATIENCE", 5)
    with pytest.raises(ScoopError, match=reason):
        scanner.look_up(f"{site}/{page}.html", cfg)


def test_command_line(browser, site, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ui.console, "_width", 200)
    args = [f"{site}/script.html", "-q", "144", "-o", str(tmp_path / "out")]
    assert cli.main(args) == 1 and "--scan" in capsys.readouterr().out
    assert cli.main([*args, "--scan"]) == 0
    assert [p.suffix for p in (tmp_path / "out").iterdir()] == [".mp4"]


@pytest.mark.parametrize("text", [
    "You must be 18 or older to enter", "Please verify your age", "I am over 18", "I'm 18 or older - Enter",
    "Age verification required", "Enter your date of birth"])
def test_age_checks(text):
    assert "age check" in scanner.refusal(200, {"text": text})


@pytest.mark.parametrize("text", [
    "The 18 best goals of the season", "New age verification laws explained", "He was 18 when he joined"])
def test_not_age_checks(text):
    assert scanner.refusal(200, {"text": text}) == ""


def test_bot_checks_and_errors():
    assert "bots" in scanner.refusal(403, {"title": "Just a moment..."})
    assert "login" in scanner.refusal(401, {})
    assert "error 403" in scanner.refusal(403, {"text": "Forbidden"})


def test_what_counts_as_a_stream():
    assert scanner.is_stream("https://a.com/x.m3u8?t=1", "text/plain", "XHR")
    assert scanner.is_stream("https://a.com/x", "application/dash+xml", "Fetch")
    assert scanner.is_stream("https://a.com/x.mp4", "video/mp4", "Media")
    assert not scanner.is_stream("https://a.com/1.ts", "video/mp2t", "Fetch")
    assert not scanner.is_stream("https://a.com/x.mp4", "video/mp4", "Fetch")
    assert not scanner.is_stream("blob:https://a.com/1", "video/mp4", "Media")


def test_proxy(monkeypatch):
    assert scanner._proxy_flag("socks5h://127.0.0.1:1080") == ["--proxy-server=socks5://127.0.0.1:1080"]
    assert scanner._proxy_flag("") == []
    with pytest.raises(ScoopError, match="password"):
        scanner._proxy_flag("http://me:secret@proxy:80")


def test_no_browser(monkeypatch, cfg):
    monkeypatch.setattr(scanner, "find_browser", lambda: "")
    with pytest.raises(ScoopError, match="Edge, Chrome"):
        scanner.look_up("https://a.com/x", cfg)


def test_embedded_players_yt_dlp_knows():
    assert scanner._known_player("https://player.vimeo.com/video/76979871")
    assert scanner._known_player("https://www.youtube.com/embed/aqz-KE-bpKQ")
    assert not scanner._known_player("https://ads.example.com/frame.html")


@pytest.mark.parametrize("answer", [True, False])
def test_the_app_asks_before_scanning(monkeypatch, cfg, answer):
    def unknown(link, *_):
        raise ScoopError(f"Unsupported URL: {link}")
    found = media.Found("t", [media.Item("u", "t", scanned=True)], False)
    monkeypatch.setattr(media, "look_up", unknown)
    monkeypatch.setattr(scanner, "look_up", lambda link, cfg: found)
    monkeypatch.setattr(app, "confirm", lambda question: answer)
    assert app.look_up_all(["https://a.com/x"], cfg, offer_cookies=True) == ([("https://a.com/x", found)] * answer)
