import subprocess
import threading
from pathlib import Path

import pytest
from conftest import probe, streams

from streamscoop import converter
from streamscoop.errors import ScoopError


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("clips") / "my clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=128x96:r=10:d=4", "-f", "lavfi",
                    "-i", "sine=d=4", "-pix_fmt", "yuv420p", "-g", "100", str(path)], check=True)
    return converter.inspect(path)


def duration(path):
    return float(probe(path, "format=duration"))


@pytest.mark.parametrize("ext", [*converter.VIDEO, *converter.AUDIO])
def test_every_format_works(clip, ext):  # WebM always failed in v2
    if ext == "mp4":
        pytest.skip("the source is one")
    out = converter.run(converter.convert(clip, ext))
    assert out.suffix == f".{ext}"
    assert streams(out) == (["audio", "video"] if ext in converter.VIDEO else ["audio"])


def test_compatible_streams_are_copied_not_re_encoded(clip):
    assert converter.convert(clip, "mkv").args.count("copy") == 2


def test_nothing_is_ever_overwritten(clip):
    first, second = (converter.run(converter.mute(clip)) for _ in range(2))
    assert first != second and streams(first) == ["video"]


def test_trim_is_accurate_between_keyframes(clip):
    out = converter.run(converter.trim(clip, 1.0, 2.5))
    assert duration(out) == pytest.approx(1.5, abs=0.15)


def test_speed_also_works_without_sound(clip):
    assert duration(converter.run(converter.change_speed(clip, 4))) == pytest.approx(1, abs=0.3)
    silent = converter.inspect(converter.run(converter.mute(clip)))
    assert duration(converter.run(converter.change_speed(silent, 0.5))) == pytest.approx(8, abs=0.3)


def test_join_and_denoise(clip):
    song = converter.inspect(converter.run(converter.convert(clip, "opus")))
    silent = converter.inspect(converter.run(converter.mute(clip)))
    assert streams(converter.run(converter.join(silent, song))) == ["audio", "video"]
    assert streams(converter.run(converter.denoise(song))) == ["audio"]


def test_progress_and_no_leftovers_after_cancelling(clip):
    seen = []
    converter.run(converter.trim(clip, 0, 3), seen.append)
    assert seen and seen == sorted(seen) and seen[-1] == pytest.approx(1, abs=0.1)

    def stop(_):
        raise KeyboardInterrupt
    plan = converter.convert(clip, "webm")
    with pytest.raises(KeyboardInterrupt):
        converter.run(plan, stop)
    assert not plan.output.exists() and not list(clip.path.parent.glob(".scoop-*"))
    assert threading.active_count() < 10


def test_helpful_refusals(clip, tmp_path):
    song = converter.inspect(converter.run(converter.convert(clip, "mp3")))
    for impossible in (lambda: converter.convert(song, "mp4"), lambda: converter.mute(song),
                       lambda: converter.convert(clip, "exe"), lambda: converter.change_speed(clip, 9),
                       lambda: converter.trim(clip, 50, None)):
        with pytest.raises(ScoopError):
            impossible()
    text = Path(tmp_path / "notes.txt")
    text.write_text("hi")
    with pytest.raises(ScoopError, match="isn't a video or audio file"):
        converter.inspect(text)
