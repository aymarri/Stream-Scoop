"""End-to-end downloads against the local site."""

import _thread
import shutil
import threading
import time
from pathlib import Path

import pytest
from conftest import probe, streams

from streamscoop import history, media
from streamscoop.engine import Reporter, run_all
from streamscoop.errors import ScoopError
from streamscoop.jobs import Job, Queue


def go(cfg, *jobs, reporter=None):
    finished = run_all(list(jobs), cfg, reporter or Reporter(), Queue())
    return finished


def job_for(site, cfg, page="one", **choices):
    return Job.from_item(media.look_up(f"{site}/{page}.html", cfg).items[0], **choices)


def the_file(job):
    assert job.status == "done", (job.status, job.error)
    assert len(job.files) == 1, job.files
    return Path(job.files[0])


def test_video_at_chosen_quality_with_subs_and_cover_inside(site, cfg):
    job = job_for(site, cfg, quality="240", subs=["en"])
    go(cfg, job)
    path = the_file(job)
    assert path.suffix == ".mp4" and "240p" in path.name
    assert "426,240" in probe(path, "stream=width,height")
    assert streams(path) == ["audio", "subtitle", "video", "video"]  # the second video is the cover
    assert [p.name for p in Path(cfg["folder"]).iterdir()] == [path.name]  # no leftovers


def test_quality_is_a_ceiling_so_it_works_across_a_playlist(site, cfg):
    job = job_for(site, cfg, quality="300")
    go(cfg, job)
    assert "240p" in the_file(job).name


def test_separate_subtitle_files_match_the_video_name(site, cfg):
    cfg["embed_subs"] = False
    job = job_for(site, cfg, subs=["en", "fr"])
    go(cfg, job)
    video, *subs = sorted(job.files, key=lambda f: f.endswith(".srt"))
    assert [Path(s).name for s in sorted(subs)] == [f"{Path(video).stem}.{code}.srt" for code in ("en", "fr")]


def test_subtitles_only_come_out_as_srt(site, cfg):
    job = job_for(site, cfg, kind="subs", subs=["fr"])
    go(cfg, job)
    path = the_file(job)
    assert path.name.endswith(".fr.srt")
    assert "00:00:00,000 --> 00:00:02,000\nHello fr" in path.read_text()


def test_missing_subtitles_say_what_there_is(site, cfg):
    job = job_for(site, cfg, kind="subs", subs=["de"])
    go(cfg, job)
    assert job.status == "failed" and "there is en, fr" in job.error


@pytest.mark.parametrize("fmt, suffix", [("original", ".m4a"), ("mp3", ".mp3"), ("opus", ".opus"),
                                         ("flac", ".flac"), ("wav", ".wav")])
def test_audio_formats(site, cfg, fmt, suffix):
    job = job_for(site, cfg, kind="audio", audio_format=fmt)
    go(cfg, job)
    path = the_file(job)
    assert path.suffix == suffix and "audio" in streams(path)


def test_thumbnail(site, cfg):
    job = job_for(site, cfg, kind="thumb")
    go(cfg, job)
    assert the_file(job).suffix == ".jpg"


@pytest.mark.parametrize("container", ["mkv", "webm"])
def test_other_containers(site, cfg, container):
    cfg["video_format"] = container
    job = job_for(site, cfg, quality="144", subs=["en"])
    go(cfg, job)
    # The site only has H.264, which WebM can't hold, so that one falls back to MKV.
    assert the_file(job).suffix == ".mkv"


def test_clip_length_and_its_subtitles(site, cfg):
    job = job_for(site, cfg, quality="144", start=1.0, end=3.0, subs=["en"])
    go(cfg, job)
    assert job.status == "done", job.error
    video = next(f for f in job.files if f.endswith(".mp4"))
    subs = next(f for f in job.files if f.endswith(".srt"))
    assert float(probe(video, "format=duration")) == pytest.approx(2, abs=0.3)
    text = Path(subs).read_text()
    assert "00:00:00,000 --> 00:00:01,000\nHello en" in text
    assert "00:00:01,000 --> 00:00:02,000\nSecond line" in text


def test_non_latin_titles_survive(site, cfg):
    job = job_for(site, cfg, page="two", quality="144")
    go(cfg, job)
    assert the_file(job).name.startswith("مرحبا 日本")


@pytest.mark.parametrize("choice", ["mark", "remove"])
def test_sponsorblock_is_harmless_on_other_sites(site, cfg, choice):
    cfg["sponsorblock"] = choice
    job = job_for(site, cfg, quality="144")
    go(cfg, job)
    the_file(job)


@pytest.mark.skipif(not shutil.which("aria2c"), reason="needs aria2c")
def test_aria2c(site, cfg):
    cfg["use_aria2c"] = True
    job = job_for(site, cfg, quality="144", subs=["en"])
    go(cfg, job)
    assert streams(the_file(job))[:2] == ["audio", "subtitle"]


def test_speed_limit(site, cfg):
    cfg["rate_limit"] = "2M"  # crashed every download in v2
    job = job_for(site, cfg, quality="144")
    go(cfg, job)
    the_file(job)


def test_every_download_in_a_playlist(site, cfg):
    found = media.look_up(f"{site}/list.xml", cfg)
    assert found.is_playlist and found.title == "My List" and len(found.items) == 2
    jobs = [Job.from_item(i, quality="144") for i in found.items]
    go(cfg, *jobs)
    assert [j.status for j in jobs] == ["done", "done"], [j.error for j in jobs]


def test_one_bad_link_is_reported_and_stays_queued(site, cfg):
    good, bad = job_for(site, cfg, quality="144"), Job(url=f"{site}/nope.html")
    go(cfg, bad, good)
    assert (good.status, bad.status) == ("done", "failed")
    assert "404" in bad.error
    assert [j.url for j in Queue().load()] == [bad.url]
    assert [e["url"] for e in history.load()] == [good.url]


def test_doing_it_twice_is_a_skip_not_a_fake_success(site, cfg):
    go(cfg, job_for(site, cfg, quality="144"))
    again = job_for(site, cfg, quality="144")
    go(cfg, again)
    assert (again.status, again.note) == ("skipped", "already in the folder")
    assert len(history.load()) == 1


def test_archive_ignores_clips_and_separates_audio(site, cfg):
    cfg["archive"] = True
    clip = job_for(site, cfg, quality="144", start=0.0, end=1.0)
    go(cfg, clip)
    full = job_for(site, cfg, quality="144")
    go(cfg, full)
    song = job_for(site, cfg, kind="audio")
    go(cfg, song)
    again = job_for(site, cfg, quality="240")
    go(cfg, again)
    assert [j.status for j in (clip, full, song, again)] == ["done", "done", "done", "skipped"]


def test_expired_links_are_looked_up_again(site, cfg):
    job = job_for(site, cfg, quality="144")
    for f in job.info["formats"]:
        f["url"] = f"{site}/expired.m3u8"
        f.pop("manifest_url", None)
    go(cfg, job)
    the_file(job)


def test_ctrl_c_stops_quickly_and_the_queue_remembers(site, cfg):
    jobs = [job_for(site, cfg, page="slow", quality=q) for q in ("144", "240")]
    moving = threading.Event()

    class Watch(Reporter):
        def progress(self, job, stage, done=0, total=0, speed=0):
            if done:
                moving.set()

    def press():
        moving.wait(20)
        pressed.append(time.monotonic())
        _thread.interrupt_main()

    pressed = []
    threading.Thread(target=press, daemon=True).start()
    assert go(cfg, *jobs, reporter=Watch()) is False
    assert time.monotonic() - pressed[0] < 3
    assert [j.status for j in jobs] == ["waiting", "waiting"]
    assert {j.id for j in Queue().load()} == {j.id for j in jobs}


def test_missing_ffmpeg_is_explained(cfg, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ScoopError, match="FFmpeg is needed"):
        go(cfg, Job(url="http://x"))


def test_the_cookies_file_is_never_touched(site, cfg, tmp_path):
    cookies = tmp_path / "cookies.txt"
    text = "# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\ta\tb\n"
    cookies.write_text(text)
    cfg["cookies_file"] = str(cookies)
    job = job_for(site, cfg, quality="144")
    go(cfg, job)
    the_file(job)
    assert cookies.read_text() == text
