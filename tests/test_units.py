"""The logic that needs no network."""

import json
import subprocess
import sys
from datetime import date

import pytest
import readchar

from streamscoop import config, cookies, errors, history, media, system, ui
from streamscoop.colours import get_next_colour
from streamscoop.jobs import Job, Queue, build_options, parse_clip, parse_time

KEY = readchar.key


# ── Times and ranges ──────────────────────────────────────────────


@pytest.mark.parametrize("text, seconds", [("90", 90), ("1:30", 90), ("1:02:03.5", 3723.5), ("", None)])
def test_times(text, seconds):
    assert parse_time(text) == seconds


@pytest.mark.parametrize("text", ["abc", "1:2:3:4", "1:75", "-5", "1e3", "nan"])
def test_bad_times_are_refused_not_guessed(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_clips():
    assert parse_clip("0:30-1:10") == (30, 70)
    assert parse_clip("-1:10") == (None, 70)
    assert parse_clip("0:30-") == (30, None)
    for nonsense in ("-", "50-20", "10", "1-2-3"):
        with pytest.raises(ValueError):
            parse_clip(nonsense)
    with pytest.raises(ValueError, match="after the video ends"):
        parse_clip("100-", duration=60)


def test_ranges():
    assert ui.parse_ranges("1,3,5-7,3", 10) == [0, 2, 4, 5, 6]
    for nonsense in ("0", "11", "5-2", "x", "1-"):
        with pytest.raises(ValueError):
            ui.parse_ranges(nonsense, 10)


# ── Links ─────────────────────────────────────────────────────────


def test_links_are_found_in_messy_text():
    assert media.find_links('see <https://a.com/x> and youtu.be/abc, "http://b.org"') == [
        "https://a.com/x", "https://youtu.be/abc", "http://b.org"]
    assert media.find_links("lofi hip hop radio 24/7") == []


def test_video_inside_playlist():
    assert media.video_inside_playlist("https://www.youtube.com/watch?v=a&list=b")
    assert not media.video_inside_playlist("https://www.youtube.com/playlist?list=b")


def test_link_files(tmp_path):
    txt = tmp_path / "links.txt"
    txt.write_text("# a comment\nhttps://a.com/1\n\nhttps://a.com/2\n", encoding="utf-8")
    assert [e["url"] for e in media.read_link_file(txt)] == ["https://a.com/1", "https://a.com/2"]

    v2 = tmp_path / "queue.json"  # the shape v2 saved its queues in
    v2.write_text(json.dumps({"mode": "audio", "items": [
        {"url": "https://a.com/1"}, {"url": "https://a.com/2", "mode": "video+subs", "quality": 1080}]}))
    assert media.read_link_file(v2) == [
        {"url": "https://a.com/1", "mode": "audio", "quality": None},
        {"url": "https://a.com/2", "mode": "video+subs", "quality": "1080"}]

    v2.write_text('[{"url": "https://a.com", "mode": "vidoe"}]')
    with pytest.raises(errors.ScoopError, match="Unknown mode 'vidoe'"):
        media.read_link_file(v2)


# ── What a video offers ───────────────────────────────────────────

INFO = {
    "duration": 100,
    "formats": [
        {"format_id": "sb", "ext": "mhtml", "vcodec": "none", "acodec": "none", "height": 90},
        {"format_id": "a", "vcodec": "none", "acodec": "opus", "filesize": 1000},
        {"format_id": "v1", "vcodec": "vp9", "acodec": "none", "height": 1080, "filesize": 5000},
        {"format_id": "v2", "vcodec": "avc1", "acodec": "none", "height": 1080, "tbr": 1},
        {"format_id": "p", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 3000},
        {"format_id": "odd", "vcodec": None, "acodec": None, "height": None},
    ],
    "subtitles": {"en-GB": [{"ext": "vtt", "name": "English (UK)"}], "live_chat": [{"ext": "json"}]},
    "automatic_captions": {"en": [{"ext": "json3"}], "ar": [{"ext": "vtt"}], "ja-orig": [{"ext": "vtt"}]},
}


def test_heights_include_the_audio_size():
    assert media.video_heights(INFO) == [(1080, 13500), (360, 3000)]


def test_subtitles_are_listed_once_per_language_with_the_useful_ones_first():
    assert [(c, auto) for c, _, auto in media.subtitle_languages(INFO)] == [
        ("en-GB", False), ("ja-orig", True), ("ar", True), ("en", True)]


def test_real_subtitles_beat_automatic_ones():
    assert media.match_subtitles(INFO, ["en", "ja", "de"]) == ["en-GB", "ja-orig"]


# ── Options ───────────────────────────────────────────────────────


def test_every_setting_does_something(cfg, tmp_path, monkeypatch):
    """v2 had settings that nothing ever read. Changing any of these has to change the download."""
    cookies_file = tmp_path / "c.txt"
    cookies_file.write_text("")
    monkeypatch.setattr(cookies, "load", lambda browser: "# Netscape HTTP Cookie File\n")
    changed = {
        "folder": "/elsewhere", "filename": "%(id)s", "video_format": "mkv", "audio_language": "de",
        "embed_subs": False, "embed_thumbnail": False, "embed_metadata": False, "sponsorblock": "remove",
        "fragments": 9, "rate_limit": "2M", "pause": 5, "proxy": "http://p", "cookies_file": str(cookies_file),
        "cookies_browser": "firefox", "archive": True,
    }
    # These choose jobs or run around them, and are covered by the app and download tests.
    elsewhere = {"quality", "audio_format", "sub_langs", "parallel", "use_aria2c", "notify", "ask_cookies"}
    assert changed.keys() | elsewhere == config.defaults().keys()

    def options(c):
        return {k: v for k, v in build_options(Job(url="u", subs=["en"]), c, ["en"]).items() if k != "logger"}

    cfg["folder"] = "/here"
    for key, value in changed.items():
        assert options(cfg) != options(cfg | {key: value}), key


def test_speed_limit_is_a_number(cfg):
    assert build_options(Job(url="u"), cfg | {"rate_limit": "2M"})["ratelimit"] == 2 * 1024 * 1024


def test_exact_format_with_odd_characters(cfg):
    name = build_options(Job(url="u", format_id="50%-x"), cfg)["outtmpl"]["default"]
    assert "50%%-x" in name


# ── Settings ──────────────────────────────────────────────────────


@pytest.mark.parametrize("key, bad", [("parallel", "0"), ("parallel", None), ("rate_limit", "fast"),
                                      ("quality", "999"), ("filename", "%(title"), ("sub_langs", ""),
                                      ("cookies_file", "/nope"), ("notify", "maybe")])
def test_bad_settings_are_refused(key, bad):
    with pytest.raises(ValueError):
        config.parse(config.BY_KEY[key], bad)


def test_defaults_are_valid():
    for setting in config.SETTINGS:
        assert config.parse(setting, setting.default) == setting.default


def test_a_bad_value_on_disk_only_loses_that_value():
    config.config_path().write_text('{"parallel": 0, "quality": "720", "unknown": 1}')
    cfg, warnings = config.load()
    assert (cfg["parallel"], cfg["quality"]) == (3, "720")
    assert len(warnings) == 1


def test_a_corrupt_file_is_survivable():
    config.config_path().write_text("{oops")
    assert config.load()[0] == config.defaults()


def test_v2_settings_come_along(home):
    archive = home / "old-archive.txt"
    archive.write_text("youtube abc\n")
    (home / ".stream_scoop_config.json").write_text(json.dumps({
        "default_path": str(home / "vids"), "preferred_quality": "1080p", "rate_limit": None,
        "sponsorblock_remove": True, "preferred_lang": "en", "archive_mode": True, "archive_file": str(archive)}))
    cfg, _ = config.load()
    assert (cfg["folder"], cfg["quality"], cfg["sponsorblock"], cfg["archive"], cfg["audio_language"]) == (
        str(home / "vids"), "1080", "remove", True, "")
    assert (home / "state" / "archive.txt").read_text() == "youtube abc\n"
    assert config.load() == (cfg, [])  # only once


# ── Queue and history ─────────────────────────────────────────────


def test_queue_keeps_only_unfinished_jobs():
    a, b = Job(url="a", quality="720", start=1.0), Job(url="b")
    Queue().update([a, b])
    b.status = "done"
    Queue().update([b])
    assert Queue().load() == [a]


def test_a_corrupt_queue_is_survivable():
    Queue().path.write_text('[{"nope": 1}]')
    assert Queue().load() == []


def test_history_summary():
    entries = [{"when": f"2026-01-{d:02}T10:00:00", "kind": "video", "url": "https://www.a.com/x", "bytes": 10}
               for d in (1, 8, 9)]
    stats = history.summarise(entries, today=date(2026, 1, 10))
    assert (stats["total"], stats["bytes"], stats["streak"]) == (3, 30, 2)  # nothing yet today is fine
    assert stats["sites"] == [("a.com", 3)]
    assert stats["last_30_days"][-3:] == [1, 1, 0]


def test_old_text_logs_from_both_versions_are_imported(tmp_path):
    (tmp_path / "download_history.txt").write_text(
        "Video | https://a.com/1 | C:\\Stuff | 2025-03-02 10:00:00 | Duration: 5s\n\n"
        "[2026-04-09 11:00:00] Subtitles | https://a.com/2 | /home/x | 3s\n")
    assert history.import_text_log(str(tmp_path)) == 2
    assert [(e["kind"], e["when"][:10]) for e in history.load()] == [("video", "2025-03-02"), ("subs", "2026-04-09")]
    assert history.import_text_log(str(tmp_path)) == 0


# ── Errors ────────────────────────────────────────────────────────


@pytest.mark.parametrize("message, category", [
    ("ERROR: [generic] x: Unable to download webpage: HTTP Error 404: Not Found (caused by <HTTPError>)", "missing"),
    ("Unable to download webpage: [Errno -2] Name or service not known", "network"),
    ("Sign in to confirm you’re not a bot", "bot"),
    ("This video is available to this channel's members only. Join to get access", "login"),
    ("unable to download video data: HTTP Error 403: Forbidden", "blocked"),
    ("Couldn't read Brave's cookies: on Windows it keeps them locked, so that no other program can read them.",
     "cookies"),
    ("HTTP Error 429: Too Many Requests", "rate"),
])
def test_hints_name_the_real_cause(message, category):
    assert errors.explain(message)[0] == category


def test_messages_lose_the_boilerplate():
    raw = "\x1b[0;31mERROR:\x1b[0m [x] y: Broken; please report this issue on  https://github.com/yt-dlp"
    assert errors.clean_message(raw) == "[x] y: Broken"
    bot = "ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies for..."
    assert errors.clean_message(bot) == "[youtube] x: Sign in to confirm you’re not a bot"


# ── System ────────────────────────────────────────────────────────


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_a_hostile_title_is_never_run_as_code(platform, monkeypatch):
    """In v2 a video titled like this ran a shell command on macOS."""
    title, calls = '"&(do shell script "id")&"', []
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    system.notify("Stream Scoop", title)
    args, kw = calls[0]
    if platform == "win32":
        assert not any(title in a for a in args) and kw["env"]["SCOOP_TEXT"] == title
    else:
        assert args[-1] == title and not any(title in a for a in args[:-1])


def test_update_check(monkeypatch):
    path = system.state_dir() / "update-check.json"
    monkeypatch.setattr(system, "ytdlp_version", lambda: "2026.01.02")
    for latest, expected in (("2026.1.2", ""), ("2026.1.10", "2026.1.10"), ("2025.12.30", "")):
        path.write_text(json.dumps({"checked": 9e12, "latest": latest}))
        assert system.newer_ytdlp() == expected


# ── The picker ────────────────────────────────────────────────────


@pytest.fixture
def press(monkeypatch):
    def play(*keys, count=25, **kwargs):
        feed = iter(keys)
        monkeypatch.setattr(ui, "interactive", lambda: True)
        monkeypatch.setattr(readchar, "readkey", lambda: next(feed))
        return ui.pick("t", [ui.Option(f"[{n}]", n) for n in range(1, count + 1)], **kwargs)
    return play


def test_picker_single(press):
    assert press(KEY.DOWN, KEY.DOWN, "\r") == 3
    assert press(KEY.UP, "\r") == 25  # wraps
    assert press("2", "1", "\r") == 21  # v1 could only reach 1 to 9
    assert press("9", "9", "\r") == 9
    assert press("0", "\r") == 1
    assert press("\r", default=7) == 7
    assert press("q") is None


def test_picker_multi(press):
    assert press("\r", count=3, multi=True) == [1, 2, 3]
    assert press(" ", "\r", count=3, multi=True) == [2, 3]
    assert press("a", "\r", KEY.DOWN, " ", "\r", count=3, multi=True) == [2]  # empty isn't accepted
    assert press(*"2-4,9", "\r", multi=True) == [2, 3, 4, 9]
    assert press(*"77", "\r", *"5", "\r", multi=True) == [5]


def test_picker_without_a_terminal(monkeypatch):
    answers = iter(["99", "2"])
    monkeypatch.setattr(ui, "interactive", lambda: False)
    monkeypatch.setattr(ui, "ask", lambda *a: next(answers))
    assert ui.pick("t", [ui.Option("a", "a"), ui.Option("b", "b")]) == "b"


def test_colours_never_repeat():
    colours = [get_next_colour() for _ in range(200)]
    assert all(a != b for a, b in zip(colours, colours[1:], strict=False))
