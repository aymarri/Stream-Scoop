"""The command line and the interactive app, from the outside."""

import json
from pathlib import Path

import pytest

from streamscoop import app, cli, config, cookies, media, ui
from streamscoop.errors import ScoopError
from streamscoop.jobs import Job, Queue


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ui.console, "_width", 200)
    monkeypatch.setattr(app.system, "newer_ytdlp", lambda force=False: "")
    monkeypatch.setattr(app.system, "notify", lambda *a: None)

    def go(*args, folder=True):
        code = cli.main([str(a) for a in args] + (["-o", str(tmp_path / "out")] if folder else []))
        return code, capsys.readouterr().out, sorted(p.name for p in (tmp_path / "out").glob("*"))
    return go


def test_one_link(run, site):
    code, out, files = run(f"{site}/one.html", "-q", "144p", "--subs", "en")
    assert code == 0 and "1 downloaded" in out
    assert files == ["First [Clip] (1) [one-1] 144p.mp4"]


def test_audio_and_playlist_items(run, site):
    code, _, files = run(f"{site}/list.xml", "--audio", "mp3", "--items", "2")
    assert code == 0 and len(files) == 1 and files[0].endswith(".mp3")


def test_failure_shows_in_the_exit_code_and_can_be_resumed(run, site):
    code, out, files = run(f"{site}/nope.html", f"{site}/one.html", "-q", "144")
    assert code == 1 and "404" in out and "Check the link" in out and len(files) == 1
    code, out, _ = run("--resume")
    assert code == 0 and "Nothing is waiting" in out


def test_json_file_decides_per_link(run, site, tmp_path):
    links = tmp_path / "links.json"
    links.write_text(json.dumps([{"url": f"{site}/one.html", "mode": "audio"},
                                 {"url": f"{site}/two.html", "mode": "video", "quality": 144}]))
    code, _, files = run("-f", links)
    assert code == 0 and sorted(Path(f).suffix for f in files) == [".m4a", ".mp4"]


def test_formats(run, site):
    code, out, files = run(f"{site}/one.html", "--formats")
    assert code == 0 and "360p" in out and "Subtitles: en, fr" in out and not files


@pytest.mark.parametrize("args", [["--clip", "9-1"], ["--items", "7"], ["-q", "banana"]])
def test_mistakes_are_explained_without_a_traceback(run, site, args):
    code, out, _ = run(f"{site}/one.html", *args)
    assert code == 1 and "✗" in out and "Traceback" not in out


def test_one_off_options_are_not_saved(run, site):
    run(f"{site}/one.html", "-q", "144")
    assert config.load()[0]["quality"] == "best"


def test_the_whole_app(run, site, monkeypatch, tmp_path):
    """Paste a link, choose 'Video + subtitles', the smallest quality, English, start, quit."""
    config.save(config.defaults() | {"folder": str(tmp_path / "out"), "notify": False})
    typed = iter([f"{site}/one.html", "", "3", "3", "1", "1", "h", "1", "wat", "q"])
    prompts = []

    def ask(question, default=""):
        prompts.append(question)
        return next(typed) or default
    monkeypatch.setattr(ui, "ask", ask)
    monkeypatch.setattr(app, "ask", ask)
    monkeypatch.setattr(app, "search_screen", lambda words, cfg: ui.say(f"searching {words}"))
    code, out, files = run(folder=False)
    assert code == 0
    assert files == ["First [Clip] (1) [one-1] 144p.mp4"]
    assert "1 download  (1 video)" in out and "searching wat" in out and "Bye!" in out
    assert Queue().load() == []


def test_a_login_wall_offers_cookies_and_then_retries(monkeypatch, cfg, capsys):
    seen = []

    def look_up(link, cfg, whole):
        seen.append(cfg["cookies_browser"])
        if cfg["cookies_browser"] == "none":
            raise ScoopError("Sign in to continue")
        return media.Found("t", [media.Item("u", "t")], False)
    picks = iter(["browser", "firefox"])
    monkeypatch.setattr(media, "look_up", look_up)
    monkeypatch.setattr(app, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(app, "pick", lambda *a, **k: next(picks))
    monkeypatch.setattr(cookies, "read_directly", lambda browser: 5)
    assert len(app.look_up_all(["https://a.com/x"], cfg, offer_cookies=True)) == 1
    assert seen == ["none", "firefox"]
    assert config.load()[0]["cookies_browser"] == "firefox"
    assert "Add your cookies in Settings" in capsys.readouterr().out


@pytest.mark.parametrize("error, hidden_hint", [
    ("Sign in to continue", "Add your cookies"),
    ("HTTP Error 403: Forbidden", "try cookies"),
])
def test_cookie_setup_prompt_and_hint_can_be_disabled(monkeypatch, cfg, capsys, error, hidden_hint):
    cfg["ask_cookies"] = False

    def lookup_error(*_):
        raise ScoopError(error)

    monkeypatch.setattr(media, "look_up", lookup_error)
    monkeypatch.setattr(app, "confirm", lambda *a, **k: pytest.fail("unexpected cookie prompt"))
    assert app.look_up_all(["https://a.com/x"], cfg, offer_cookies=True) == []
    assert cfg["cookies_browser"] == "none"
    output = capsys.readouterr().out
    assert error in output
    assert hidden_hint not in output


def test_scanner_cookie_hint_respects_opt_out(monkeypatch, cfg, capsys):
    cfg["ask_cookies"] = False

    def login_wall(*_):
        raise ScoopError("Sign in to continue")

    monkeypatch.setattr(app.scanner, "look_up", login_wall)
    app.scan("https://a.com/x", cfg)
    output = capsys.readouterr().out
    assert "Sign in to continue" in output
    assert "Add your cookies" not in output


@pytest.mark.parametrize("error, hidden_hint, visible_hint", [
    ("Sign in to continue", "Add your cookies", ""),
    ("HTTP Error 403: Forbidden", "try cookies", ""),
    ("HTTP Error 404", "Add your cookies", "Check the link"),
])
def test_download_cookie_hints_respect_opt_out(monkeypatch, cfg, capsys, error, hidden_hint, visible_hint):
    cfg["ask_cookies"] = False

    def fail(jobs, _cfg, report, _queue):
        jobs[0].status, jobs[0].error = "failed", error
        report.finished(jobs[0])
        return False

    monkeypatch.setattr(app, "run_all", fail)
    job = Job(url="https://example.com/video")
    assert not app.download([job], cfg)
    output = capsys.readouterr().out
    assert error in output
    assert hidden_hint not in output
    if visible_hint:
        assert visible_hint in output
