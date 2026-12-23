"""Command line entry point. Without arguments it opens the interactive app."""

import argparse
import sys
from pathlib import Path

from streamscoop import __version__, app, config, media
from streamscoop.errors import ScoopError
from streamscoop.jobs import Job, Queue, parse_clip
from streamscoop.ui import bad, console, parse_ranges, say, warn

EXAMPLES = """examples:
  streamscoop                                  open the app
  streamscoop LINK                             download in your usual quality
  streamscoop LINK -q 720 --subs en            720p with English subtitles
  streamscoop LINK --audio mp3                 just the audio, as MP3
  streamscoop LINK --clip 0:30-1:10            just that part
  streamscoop PLAYLIST --items 1-5,9           some of a playlist
  streamscoop -f links.txt                     everything in a file
  streamscoop lofi hip hop                     search
"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="streamscoop", epilog=EXAMPLES, formatter_class=argparse.RawTextHelpFormatter,
                                description="Paste a link, pick what you want, get the file.")
    p.add_argument("what", nargs="*", metavar="LINK", help="links to download, or words to search for")
    what = p.add_mutually_exclusive_group()
    what.add_argument("-a", "--audio", nargs="?", const="", choices=("", *config.AUDIO_FORMATS), metavar="FORMAT",
                      help=f"audio only ({', '.join(config.AUDIO_FORMATS)})")
    what.add_argument("--subs-only", metavar="LANGS", help="just the subtitles, e.g. en,fr")
    what.add_argument("--thumbnail", action="store_true", help="just the thumbnail")
    p.add_argument("-q", "--quality", help="maximum height, e.g. 1080, or 'best'")
    p.add_argument("-s", "--subs", metavar="LANGS", help="add subtitles to the video, e.g. en,fr")
    p.add_argument("--clip", metavar="START-END", help="only this part, e.g. 0:30-1:10")
    p.add_argument("--items", metavar="LIST", help="which playlist entries, e.g. 1,3,5-8")
    p.add_argument("--playlist", action="store_true", help="for a video inside a playlist, get the whole playlist")
    p.add_argument("--scan", action="store_true", help="on sites yt-dlp doesn't know, look in a hidden browser")
    p.add_argument("-o", "--folder", help="where to save")
    p.add_argument("-f", "--file", type=Path, help="read links from a .txt or .json file")
    p.add_argument("--formats", action="store_true", help="list every available format and stop")
    p.add_argument("--resume", action="store_true", help="finish interrupted and failed downloads")
    p.add_argument("--doctor", action="store_true", help="check that everything needed is installed")
    p.add_argument("--update", action="store_true", help="update yt-dlp, which fixes most broken sites")
    p.add_argument("--version", action="version", version=f"Stream Scoop {__version__}")
    return p


def _setting(cfg: dict, key: str, value):
    """Apply a one-off override, validated exactly like the settings screen."""
    try:
        cfg[key] = config.parse(config.BY_KEY[key], value)
    except ValueError as e:
        raise ScoopError(str(e)) from None


def _jobs(args, cfg: dict) -> tuple[list[Job], bool]:
    """Jobs for these arguments, and whether every link could be looked up."""
    entries = [{"url": u, "mode": None, "quality": None} for word in args.what for u in media.find_links(word)]
    if args.file:
        entries += media.read_link_file(args.file)
    if not entries:
        raise ScoopError("No links given.")
    try:
        clip = parse_clip(args.clip) if args.clip else (None, None)
    except ValueError as e:
        raise ScoopError(str(e)) from None

    kind = "audio" if args.audio is not None else "subs" if args.subs_only else "thumb" if args.thumbnail else None
    langs = args.subs_only or args.subs
    if langs:
        _setting(cfg, "sub_langs", langs)
    jobs, all_found = [], True
    for entry in entries:
        mode = kind or entry["mode"] or "video"
        subs = cfg["sub_langs"].split(", ") if langs or "subs" in mode else []
        results = app.look_up_all([entry["url"]], cfg, whole_playlist=args.playlist, scan_unknown=args.scan)
        all_found = all_found and bool(results)
        for _, found in results:
            items = found.items
            if args.items:
                try:
                    items = [items[i] for i in parse_ranges(args.items, len(items))]
                except ValueError as e:
                    raise ScoopError(str(e)) from None
            jobs += [Job.from_item(
                item, kind=mode.removesuffix("+subs"), subs=subs, folder=cfg["folder"], start=clip[0], end=clip[1],
                quality=cfg["quality"] if args.quality else entry["quality"] or cfg["quality"],
                audio_format=cfg["audio_format"]) for item in items]
    return jobs, all_found


def _run(args) -> int:
    cfg, warnings = config.load()
    searching = args.what and not any(media.find_links(w) for w in args.what)
    if args.update:
        return 0 if app.update_screen() else 1
    if args.folder:
        _setting(cfg, "folder", args.folder)
    if args.quality:
        try:
            cfg["quality"] = config.parse_quality(args.quality)
        except ValueError as e:
            raise ScoopError(str(e)) from None
    if args.audio:
        _setting(cfg, "audio_format", args.audio)
    if args.doctor:
        return 0 if app.doctor(cfg) else 1
    if args.resume:
        jobs = Queue().load()
        if not jobs:
            say("Nothing is waiting.", "dim")
            return 0
        return 0 if app.download(jobs, cfg) else 1
    if not args.what and not args.file:
        return app.run(cfg, warnings)

    for message in warnings:
        warn(message)
    if searching and not args.file:
        app.search_screen(" ".join(args.what), cfg)
        return 0
    if args.formats:
        for word in args.what:
            for link in media.find_links(word):
                app.show_formats(link, cfg, args.scan)
        return 0
    jobs, all_found = _jobs(args, cfg)
    return 0 if jobs and app.download(jobs, cfg) and all_found else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # old Windows consoles default to an encoding without ✓
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        return _run(_parser().parse_args(argv))
    except ScoopError as e:
        bad(str(e))
        return 1
    except (KeyboardInterrupt, EOFError):
        console.show_cursor(True)
        return 130
