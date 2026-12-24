"""The interactive app: one prompt that takes links, searches, files or menu choices."""

import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

from rich.progress import BarColumn, Progress, TextColumn
from rich.table import Table
from rich.text import Text

from streamscoop import __version__, config, converter, cookies, history, media, scanner, system
from streamscoop.browser import PROGRAMS, find_browser
from streamscoop.colours import get_next_colour
from streamscoop.engine import run_all
from streamscoop.errors import COOKIES_HELP, ScoopError, explain, worth_scanning
from streamscoop.jobs import KINDS, Job, Queue, parse_clip, show_time
from streamscoop.paths import clean_path
from streamscoop.ui import (
    Dashboard,
    Option,
    ask,
    ask_until,
    bad,
    confirm,
    console,
    good,
    heading,
    pick,
    press_enter,
    say,
    show_size,
    warn,
)

# ── Running downloads (shared with the command line) ──────────────


def download(jobs: list[Job], cfg: dict) -> bool:
    """Run jobs with the dashboard and sum up truthfully. True if nothing failed."""
    queue = Queue()
    with Dashboard(len(jobs)) as dashboard:
        completed = run_all(jobs, cfg, dashboard, queue)

    count = Counter(job.status for job in jobs)
    parts = [f"{count[s]} {word}" for s, word in
             (("done", "downloaded"), ("skipped", "skipped"), ("failed", "failed"), ("waiting", "not finished"))
             if count[s]]
    say()
    (good if count["done"] + count["skipped"] == len(jobs) else warn)(", ".join(parts))
    if count["done"]:
        for folder in dict.fromkeys(j.folder or cfg["folder"] for j in jobs if j.status == "done"):
            say(f"  in {folder}", "dim")
    for hint in dict.fromkeys(_explain(j.error, cfg)[1] for j in jobs if j.status == "failed"):
        if hint:
            say(f"  → {hint}", "yellow")
    if not completed:
        say("  Stopped. Resume picks up where you left off.", "yellow")
    elif cfg["notify"]:
        system.notify("Stream Scoop", jobs[0].title if len(jobs) == 1 else ", ".join(parts))
    return completed and not count["failed"]


def _explain(message: str, cfg: dict) -> tuple[str, str]:
    """Hide cookie-specific advice when the user has opted out, without hiding the error."""
    category, hint = explain(message)
    if not cfg["ask_cookies"] and "cookie" in hint.lower():
        hint = ""
    return category, hint


def scan(link: str, cfg: dict) -> list[tuple[str, media.Found]]:
    try:
        with console.status(Text(f"Scanning {link[:70]} in a hidden browser (up to {scanner.PATIENCE} seconds)")):
            return [(link, scanner.look_up(link, cfg))]
    except ScoopError as e:
        bad(f"{link}: {e}", _explain(str(e), cfg)[1])
        return []


def look_up_all(links: list[str], cfg: dict, whole_playlist=None, offer_cookies=False,
                scan_unknown=False) -> list[tuple[str, media.Found]]:
    """Resolve links, reporting the bad ones without giving up on the rest."""
    results, locked, unknown = [], [], []
    for link in links:
        whole = whole_playlist
        if whole is None:
            whole = False
            if media.video_inside_playlist(link):
                whole = pick("That link is a video inside a playlist.",
                             [Option("Just the video", False), Option("The whole playlist", True)])
                if whole is None:
                    continue
        try:
            with console.status(Text(f"Looking up {link[:70]}")):
                results.append((link, media.look_up(link, cfg, whole)))
        except ScoopError as e:
            category, hint = _explain(str(e), cfg)
            if worth_scanning(str(e)):
                unknown.append(link)
                if scan_unknown:
                    continue
                hint = "yt-dlp can't read this page." + ("" if offer_cookies else " Add --scan to try your browser.")
            bad(f"{link}: {e}", hint)
            if category in COOKIES_HELP:
                locked.append(link)
    question = "Look for a video by opening the page in a hidden browser?"
    if unknown and (scan_unknown or (offer_cookies and confirm(question))):
        results += [found for link in unknown for found in scan(link, cfg)]
    if locked and offer_cookies and cfg["ask_cookies"] and confirm("Set up cookies and try again? (🍪)") \
            and set_up_cookies(cfg, locked[0]):
        results += look_up_all(locked, cfg, whole_playlist, offer_cookies)
    return results


# ── Choosing what to get ──────────────────────────────────────────


def _title_line(item: media.Item) -> str:
    return "  ·  ".join(p for p in (item.title, item.uploader, show_time(item.duration) if item.duration else "") if p)


def choose_items(found: media.Found) -> list[media.Item]:
    if not found.is_playlist:
        return found.items
    options = [Option(i.title, i, show_time(i.duration) if i.duration else "") for i in found.items]
    return pick(f"{found.title}  ({len(options)} videos)", options, multi=True) or []


def _pick_quality(job: Job, info: dict | None, cfg: dict) -> Job | None:
    if info and media.video_heights(info):
        heights = media.video_heights(info)
        options = [Option(f"{h}p", str(h), f"~{show_size(size)}" if size else "") for h, size in heights]
        usual = next((str(h) for h, _ in heights if cfg["quality"] != "best" and h <= int(cfg["quality"])), None)
        default = usual or options[0].value
        options.append(Option("Every format (advanced)", "all"))
    else:
        options = [Option("Best available" if q == "best" else f"Up to {q}p", q) for q in config.QUALITIES]
        default = cfg["quality"]
    choice = pick("Quality", options, default)
    if choice == "all":
        choice = pick("Every format", [Option(format_label(f), f["format_id"]) for f in _formats(info)
                                       if media.is_video(f)])
        return choice and replace(job, format_id=choice)
    return choice and replace(job, quality=choice)


def _pick_audio(job: Job, info: dict | None, cfg: dict) -> Job | None:
    hints = {"original": "no conversion, best quality", "mp3": "plays everywhere", "m4a": "good for Apple devices",
             "flac": "big, and no better than the original", "wav": "big, for editing"}
    options = [Option(f.capitalize() if f == "original" else f.upper(), f, hints.get(f, ""))
               for f in config.AUDIO_FORMATS]
    tracks = [f for f in _formats(info) if media.is_audio_only(f)] if info else []
    if len(tracks) > 1:
        options.append(Option("A specific bitrate (advanced)", "all"))
    choice = pick("Audio format", options, cfg["audio_format"])
    if choice == "all":
        choice = pick("Every audio track", [Option(format_label(f), f["format_id"]) for f in tracks])
        return choice and replace(job, format_id=choice, audio_format="original")
    return choice and replace(job, audio_format=choice)


def _pick_subs(job: Job, info: dict | None, cfg: dict) -> Job | None:
    usual = [c.strip() for c in cfg["sub_langs"].split(",")]
    if not info:
        setting = config.BY_KEY["sub_langs"]
        codes = ask_until("Subtitle languages", lambda t: config.parse(setting, t), cfg["sub_langs"])
        return replace(job, subs=codes.split(", "))
    tracks = media.subtitle_languages(info)
    if not tracks:
        raise ScoopError("This video has no subtitles.")
    options = [Option(name or code, code, ", ".join(filter(None, (name and code, auto and "automatic"))))
               for code, name, auto in tracks]
    matches = media.match_subtitles(info, usual)
    choice = pick("Subtitles", options, matches[0] if matches else None)
    return choice and replace(job, subs=[choice])


def choose_what(items: list[media.Item], cfg: dict) -> Job | None:
    """Ask what to get, once, for everything. Returns a template job, or None to go back."""
    info = items[0].info if len(items) == 1 else None
    what = pick("What do you want?", [
        Option("Video", "video"), Option("Audio only", "audio"), Option("Video + subtitles", "video+subs"),
        Option("Subtitles only", "subs"), Option("Thumbnail", "thumb")])
    if not what:
        return None
    job = Job(url="", kind=what.removesuffix("+subs"), folder=cfg["folder"])
    if job.kind == "video":
        job = _pick_quality(job, info, cfg)
    elif job.kind == "audio":
        job = _pick_audio(job, info, cfg)
    if job and what in ("subs", "video+subs"):
        job = _pick_subs(job, info, cfg)
    return job or None


def describe(job: Job, cfg: dict) -> str:
    text = KINDS[job.kind]
    if job.format_id:
        text += f", format {job.format_id}"
    elif job.kind == "video":
        text += ", best quality" if job.quality == "best" else f", {job.quality}p"
    elif job.kind == "audio":
        text += f", {job.audio_format}"
    if job.subs:
        text += f", {'subtitles: ' if job.kind == 'video' else ''}{', '.join(job.subs)}"
    if job.is_clip:
        text += f", from {show_time(job.start or 0)} to {show_time(job.end) if job.end else 'the end'}"
    return f"{text}  →  {job.folder or cfg['folder']}"


def review(job: Job, items: list[media.Item], cfg: dict) -> Job | None:
    """Last look before starting, with the rarer options tucked away here."""
    duration = items[0].duration if len(items) == 1 else None
    while True:
        say()
        say(_title_line(items[0]) if len(items) == 1 else f"{len(items)} items", "bold")
        say(describe(job, cfg), "cyan")
        options = [Option("Start", "start"), Option("Change folder", "folder")]
        if len(items) == 1 and job.kind in ("video", "audio", "subs"):
            options.insert(1, Option("Only get a clip of it", "clip"))
        choice = pick("Ready?", options)
        if choice == "start":
            return job
        if choice == "clip":
            def clip(text):
                return parse_clip(text, duration) if text else (None, None)
            job.start, job.end = ask_until("Start-end, like 0:30-1:10 (blank for all of it)", clip)
        elif choice == "folder":
            job.folder = ask_until("Folder", lambda t: config.parse(config.BY_KEY["folder"], t), job.folder)
        else:
            return None


def start_downloads(items: list[media.Item], cfg: dict) -> None:
    template = choose_what(items, cfg)
    template = template and review(template, items, cfg)
    if not template:
        return
    jobs = [replace(template, url=i.url, title=i.title, media_id=i.media_id, info=i.info, scanned=i.scanned,
                    id=Job(url="").id) for i in items]
    download_and_retry(jobs, cfg)


def download_and_retry(jobs: list[Job], cfg: dict) -> None:
    say()
    while jobs and not download(jobs, cfg):
        failed = [j for j in jobs if j.status == "failed"]
        if not failed:
            return
        if cfg["ask_cookies"] and any(explain(j.error)[0] in COOKIES_HELP for j in failed) \
                and confirm("Set up cookies now? (🍪)"):
            set_up_cookies(cfg, next(j.url for j in failed if explain(j.error)[0] in COOKIES_HELP))
        elif not confirm("Try the failed ones again?", default=False):
            say("They stay under Resume in the menu.", "dim")
            return
        jobs = failed


def set_up_cookies(cfg: dict, url: str = "") -> bool:
    """Choose where cookies come from, and make sure it works. `url` is the page that needs them."""
    how = pick("Where are your cookies?", [
        Option("Read them from my browser", "browser", "uses the logins you already have"),
        Option("Log in in a separate window", "window", "if the first doesn't work"),
        Option("I have a cookies.txt file", "file")])
    if how == "browser":
        browser = pick("Which browser are you logged in with?",
                       [Option(b.capitalize(), b) for b in config.BROWSERS if b != "none"])
        return bool(browser) and read_browser(cfg, browser, url)
    if how == "window":
        installed = [b for b in PROGRAMS if find_browser(b)]
        if len(installed) < 2:  # with none at all, trying explains what is missing
            return log_in_window(cfg, (installed or ["chrome"])[0], url)
        browser = pick("Which browser?", [Option(b.capitalize(), b) for b in installed])
        return bool(browser) and log_in_window(cfg, browser, url)
    if how == "file":
        setting = config.BY_KEY["cookies_file"]
        cfg["cookies_file"] = ask_until("Path (you can drag the file here)", lambda t: config.parse(setting, t))
        config.save(cfg)
        return bool(cfg["cookies_file"])
    return False


def _use_browser(cfg: dict, browser: str, number: int) -> bool:
    cfg["cookies_browser"], cfg["cookies_file"] = browser, ""  # the file would win otherwise
    config.save(cfg)
    good(f"Read {number} cookies from {browser.capitalize()}.")
    return True


def use_no_browser(cfg: dict) -> None:
    """Also forgets any logins in Stream Scoop's own window."""
    if cfg["cookies_browser"] != "none":
        cookies.forget(cfg["cookies_browser"])
    cfg["cookies_browser"] = "none"
    config.save(cfg)


def read_browser(cfg: dict, browser: str, url: str = "") -> bool:
    """Try the browser's own cookies right away, and offer the way around if they can't be read."""
    if sys.platform == "darwin" and browser not in ("firefox", "safari"):
        say("macOS may ask for your password to let it read them.", "dim")
    try:
        with console.status(f"Reading cookies from {browser.capitalize()}"):
            number = cookies.read_directly(browser)
    except ScoopError as e:
        warn(str(e))
        say("Instead, you can log in once in a separate window that Stream Scoop can read.", "dim")
        return confirm("Open that window?") and log_in_window(cfg, browser, url)
    return _use_browser(cfg, browser, number)


def log_in_window(cfg: dict, browser: str, url: str = "") -> bool:
    url = url if url.startswith(("http://", "https://")) else "https://www.youtube.com/"
    try:
        window = cookies.open_window(browser, url, cfg["proxy"])
        try:
            say("A new browser window is opening. It's separate from your usual one, so it starts logged out.")
            say("Log in to the site there. If it asks, choose to stay logged in.")
            ask("When you're done, close that window and press Enter here")
        except BaseException:
            cookies.browsers.close(window.process)
            raise
        with console.status("Getting the cookies"):
            number = cookies.finish_window(window)
    except ScoopError as e:
        bad(str(e), "")
        return False
    return _use_browser(cfg, browser, number)


# ── Screens ───────────────────────────────────────────────────────


def links_screen(links: list[str], cfg: dict) -> None:
    say(f"{len(links)} link{'s' if len(links) > 1 else ''}. Paste more, or press Enter to continue.", "dim")
    while more := ask("Link"):
        found = media.find_links(more)
        links += found
        if not found:
            warn("That isn't a link.")
    items = []
    for _, found in look_up_all(list(dict.fromkeys(links)), cfg, offer_cookies=True):
        items += choose_items(found)
    if items:
        start_downloads(items, cfg)


def link_file_screen(path: Path, cfg: dict) -> None:
    entries = media.read_link_file(path)
    if not entries:
        raise ScoopError(f"No links in {path.name}.")
    say(f"{len(entries)} links in {path.name}")
    if not any(e["mode"] or e["quality"] for e in entries):
        items = [i for _, found in look_up_all([e["url"] for e in entries], cfg) for i in choose_items(found)]
        if items:
            start_downloads(items, cfg)
        return
    jobs = jobs_from_file(entries, cfg)
    if jobs and confirm(f"The file says what to get. Start {len(jobs)} downloads?"):
        download_and_retry(jobs, cfg)


def jobs_from_file(entries: list[dict], cfg: dict) -> list[Job]:
    jobs = []
    for entry in entries:
        mode = entry["mode"] or "video"
        subs = [c.strip() for c in cfg["sub_langs"].split(",")] if "subs" in mode else []
        for _, found in look_up_all([entry["url"]], cfg, whole_playlist=True):
            jobs += [Job.from_item(i, kind=mode.removesuffix("+subs"), quality=entry["quality"] or cfg["quality"],
                                   audio_format=cfg["audio_format"], subs=subs, folder=cfg["folder"])
                     for i in found.items]
    return jobs


def search_screen(words: str, cfg: dict) -> None:
    words = words or ask("Search for")
    site = words and pick(f"Search for \"{words}\" on", [Option(s, s) for s in media.SEARCH_SITES])
    if not site:
        return
    with console.status(f"Searching {site}"):
        results = media.search(words, site, cfg)
    options = [Option(i.title, i, "  ".join(p for p in (i.uploader, show_time(i.duration) if i.duration else "") if p))
               for i in results]
    chosen = pick("Results", options)
    if chosen:
        if not chosen.info:  # results are brief, so get the real qualities
            looked_up = look_up_all([chosen.url], cfg, whole_playlist=False, offer_cookies=True)
            if not looked_up:
                return
            chosen = looked_up[0][1].items[0]
        start_downloads([chosen], cfg)


def resume_screen(cfg: dict) -> None:
    waiting = Queue().load()
    if not waiting:
        say("Nothing is waiting.", "dim")
        return
    chosen = pick("Unfinished downloads", [Option(f"Resume all {len(waiting)}", "all"),
                                           Option("Choose which", "some"), Option("Forget them", "clear")])
    if chosen == "clear":
        Queue().clear()
        good("Forgotten. Partly downloaded .part files are still in the folder.")
    elif chosen == "some":
        waiting = pick("Resume which?", [Option(j.title or j.url, j, j.error) for j in waiting], multi=True) or []
    if chosen in ("all", "some") and waiting:
        download_and_retry(waiting, cfg)


def _run_plan(plan: converter.Plan) -> None:
    with Progress(TextColumn("{task.description}", markup=False), BarColumn(), TextColumn("{task.percentage:>3.0f}%"),
                  console=console, transient=True) as bar:
        task = bar.add_task(plan.output.name, total=1)
        converter.run(plan, lambda fraction: bar.update(task, completed=fraction))
    good(f"Saved {plan.output.name}  ({show_size(plan.output.stat().st_size)})")


def _ask_media(question: str) -> converter.Media | None:
    def check(text):
        if text and not clean_path(text).is_file():
            raise ValueError(f"No file at {clean_path(text)}")
        return text and clean_path(text)
    path = ask_until(question, check)
    return converter.inspect(path) if path else None


def convert_screen(path: Path | None = None) -> None:
    if not (system.has("ffmpeg") and system.has("ffprobe")):
        raise ScoopError(system.ffmpeg_help())
    if path is None:
        text = ask("File or folder (you can drag it here)")
        if not text:
            return
        path = clean_path(text)
    formats = [Option(ext.upper(), ext, "video" if ext in converter.VIDEO else "audio")
               for ext in (*converter.VIDEO, *converter.AUDIO)]
    if path.is_dir():
        known = {f".{e}" for e in (*converter.VIDEO, *converter.AUDIO, "flv", "ts", "m4v", "aac", "ogg", "wma", "wmv")}
        files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in known)
        if not files:
            raise ScoopError(f"No video or audio files in {path}")
        files = pick("Convert which?", [Option(p.name, p, show_size(p.stat().st_size)) for p in files], multi=True)
        ext = files and pick("Convert them to", formats)
        for file in files if ext else []:
            if file.suffix.lower() == f".{ext}":
                say(f"○ {file.name} already is one", "dim")
                continue
            try:
                _run_plan(converter.convert(converter.inspect(file), ext))
            except ScoopError as e:
                bad(f"{file.name}: {e}", "")
        return
    if not path.is_file():
        raise ScoopError(f"Nothing at {path}")
    source = converter.inspect(path)
    say(f"{path.name}  ·  {show_time(source.duration)}  ·  {' + '.join(filter(None, (source.video, source.audio)))}",
        "bold")
    action = pick("Do what?", [
        Option("Convert to another format", "convert"), Option("Extract the audio", "audio"), Option("Trim", "trim"),
        Option("Remove the sound", "mute"), Option("Add or replace the sound", "join"),
        Option("Change the speed", "speed"), Option("Reduce background noise", "denoise")])
    plan = None
    if action in ("convert", "audio"):
        ext = pick("Format", formats if action == "convert" else [f for f in formats if f.hint == "audio"],
                   "mp3" if action == "audio" else None)
        plan = ext and converter.convert(source, ext)
    elif action == "trim":
        start, end = ask_until("Keep, like 0:30-1:10", lambda t: parse_clip(t, source.duration))
        plan = converter.trim(source, start, end)
    elif action == "mute":
        plan = converter.mute(source)
    elif action == "join":
        sound = _ask_media("Audio file")
        plan = sound and converter.join(source, sound)
    elif action == "speed":
        plan = converter.change_speed(source, ask_until("Speed, 0.25 to 4", float, "1.5"))
    elif action == "denoise":
        plan = converter.denoise(source)
    if plan:
        _run_plan(plan)


def history_screen() -> None:
    entries = history.load()
    if not entries:
        say("Nothing downloaded yet.", "dim")
        return
    stats = history.summarise(entries)
    kinds = ", ".join(f"{n} {KINDS.get(k, k).lower()}" for k, n in stats["kinds"])
    size = f", {show_size(stats['bytes'])}" if stats["bytes"] else ""
    say(f"{stats['total']} download{'s' if stats['total'] != 1 else ''}  ({kinds}){size}", "bold")
    say("Top sites: " + ", ".join(f"{s} ({n})" for s, n in stats["sites"]), "dim")
    days, peak = stats["last_30_days"], max(stats["last_30_days"]) or 1
    chart = "".join("▁▂▃▄▅▆▇█"[round(n / peak * 7)] if n else "·" for n in days)
    say(f"Last 30 days: {chart}  streak: {stats['streak']} day{'s' if stats['streak'] != 1 else ''}", "cyan")
    say()
    table = Table(box=None, header_style="dim", padding=(0, 2, 0, 0))
    for column in ("When", "What", "Size"):
        table.add_column(column, no_wrap=True)
    table.add_column("Title", overflow="ellipsis", no_wrap=True)
    for e in reversed(entries[-15:]):
        table.add_row(e["when"][:16].replace("T", " "), KINDS.get(e["kind"], e["kind"]), show_size(e.get("bytes") or 0),
                      Text(e.get("title") or e.get("url", ""), style=get_next_colour()))
    console.print(table)
    say()
    action = pick("History", [Option("Back", None), Option("Export everything to CSV", "csv"),
                              Option("Clear history", "clear")])
    if action == "csv":
        path = Path.home() / "streamscoop-history.csv"
        history.export_csv(entries, path)
        good(f"Saved {path}")
        press_enter()
    elif action == "clear" and confirm(f"Forget all {len(entries)} entries? Your files stay.", default=False):
        history.clear()


def settings_screen(cfg: dict) -> None:
    last = None
    while True:
        def show(s):
            value = cfg[s.key]
            return ("on" if value else "off") if s.kind == "bool" else str(value) or "none"
        key = pick("Settings", [Option(s.label, s.key, show(s)) for s in config.SETTINGS], last)
        if not key:
            return
        last, setting = key, config.BY_KEY[key]
        if setting.kind == "bool":
            cfg[key] = not cfg[key]
        elif key == "cookies_browser":
            choice = pick(setting.label, [Option(c, c) for c in setting.choices], cfg[key])
            if choice == "none":
                use_no_browser(cfg)
            elif choice:
                read_browser(cfg, choice)
        elif setting.kind == "choice":
            cfg[key] = pick(setting.label, [Option(c, c) for c in setting.choices], cfg[key]) or cfg[key]
        else:
            if setting.help:
                say(setting.help, "dim")
            optional = setting.kind in ("text", "rate", "file")
            if optional and cfg[key]:
                say("Type - to clear it.", "dim")

            def convert(text, setting=setting, optional=optional):
                return config.parse(setting, "" if optional and text == "-" else text)
            cfg[key] = ask_until(setting.label, convert, str(cfg[key]))
        config.save(cfg)


def _formats(info: dict | None) -> list[dict]:
    """Worst to best is yt-dlp's order; people want the best first."""
    usable = [f for f in (info or {}).get("formats") or [] if media.is_video(f) or media.is_audio_only(f)]
    return usable[::-1]


def format_label(f: dict) -> str:
    def codec(name):
        return "" if f.get(name) in (None, "none") else f[name].split(".")[0]
    size = show_size(media.size_of(f))
    shape = f"{f['height']}p" if f.get("height") else ("audio" if media.is_audio_only(f) else "?")
    fps = f"{f['fps']:.0f}fps" if f.get("fps") and media.is_video(f) else ""
    rate = f"{f.get('tbr') or f.get('abr') or 0:.0f}k"
    codecs = "+".join(filter(None, (codec("vcodec"), codec("acodec"))))
    return f"{shape:<6} {fps:<6} {f.get('ext') or '':<5} {codecs:<14} {rate:>7} {size:>9}  {f['format_id']}"


def show_formats(link: str, cfg: dict, scan_unknown=False) -> None:
    for _, found in look_up_all([link], cfg, whole_playlist=False, scan_unknown=scan_unknown):
        for item in found.items:
            heading(_title_line(item))
            for f in _formats(item.info):
                say(f"  {format_label(f)}", get_next_colour())
            tracks = media.subtitle_languages(item.info or {})
            manual = [code for code, _, auto in tracks if not auto]
            say(f"  Subtitles: {', '.join(manual) or 'none'}  (+{len(tracks) - len(manual)} automatic)", "dim")


def doctor(cfg: dict) -> bool:
    """Check everything a download depends on."""
    heading("Doctor")
    good(f"Stream Scoop {__version__}, Python {sys.version.split()[0]}")
    newer = system.newer_ytdlp(force=True)
    if newer:
        warn(f"yt-dlp {system.ytdlp_version()} is outdated ({newer} is out). Run: streamscoop --update")
    else:
        good(f"yt-dlp {system.ytdlp_version()}")
    healthy = system.has("ffmpeg") and system.has("ffprobe")
    good("FFmpeg") if healthy else bad(system.ffmpeg_help(), "")
    runtimes = media.js_runtimes()
    good(f"JavaScript runtime: {', '.join(runtimes)}") if runtimes else warn(system.js_help())
    browser = scanner.find_browser()
    say(f"○ Browser for scanning unknown sites: {Path(browser).stem if browser else 'none found (optional)'}", "dim")
    if cfg["cookies_file"] or cfg["cookies_browser"] != "none":
        try:
            media.base_options(cfg)
            good(f"Cookies from {cfg['cookies_file'] or cfg['cookies_browser'].capitalize()}")
        except ScoopError as e:
            healthy = False
            bad(str(e))
    say(f"○ aria2c: {'found' if system.has('aria2c') else 'not installed (optional)'}", "dim")
    try:
        folder = Path(cfg["folder"])
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".scoop-write-test"
        probe.touch()
        probe.unlink()
        good(f"Can write to {folder}")
    except OSError as e:
        healthy = False
        bad(f"Can't write to {cfg['folder']}: {e.strerror}", "Choose another download folder in Settings.")
    return healthy


def update_screen() -> bool:
    with console.status("Updating yt-dlp"):
        worked, message = system.update_ytdlp()
    good(message) if worked else bad(message, "")
    return worked


# ── Home ──────────────────────────────────────────────────────────

BANNER = r"""
  ___ _                       ___
 / __| |_ _ _ ___ __ _ _ __  / __| __ ___  ___ _ __
 \__ \  _| '_/ -_) _` | '  \ \__ \/ _/ _ \/ _ \ '_ \
 |___/\__|_| \___\__,_|_|_|_||___/\__\___/\___/ .__/
                                              |_|"""


def home(cfg: dict, newer: str) -> bool:
    """Draw the menu and handle one choice. Returns False to quit."""
    waiting = len(Queue().load())
    menu = [("s", "Search")]
    if waiting:
        menu.append(("r", f"Resume ({waiting} unfinished)"))
    menu += [("c", "Convert or trim a file"), ("h", "History"), ("o", "Settings")]
    if newer:
        menu.append(("u", f"Update yt-dlp to {newer} (fixes broken sites)"))
    menu.append(("q", "Quit"))

    say()
    for key, label in menu:
        line = Text("  ").append(key, f"bold {get_next_colour()}").append(f"  {label}")
        console.print(line)
    say()
    say("Paste a link, type a search, or pick a letter.", "dim")
    text = ask("")
    choice = text.lower()

    if not text:
        return True
    if choice in ("q", "quit", "exit"):
        return False
    if choice == "s":
        search_screen("", cfg)
    elif choice == "r":
        resume_screen(cfg)
    elif choice == "c":
        convert_screen()
    elif choice == "h":
        history_screen()
    elif choice == "o":
        settings_screen(cfg)
    elif choice == "u":
        update_screen()
    elif links := media.find_links(text):
        links_screen(links, cfg)
    elif clean_path(text).is_file() and clean_path(text).suffix.lower() in (".txt", ".json"):
        link_file_screen(clean_path(text), cfg)
    elif clean_path(text).exists():
        convert_screen(clean_path(text))
    elif len(text) < 3:
        warn(f"There's no '{text}' in the menu.")
    else:
        search_screen(text, cfg)
    return True


def run(cfg: dict, warnings: list[str]) -> int:
    for line in BANNER.strip("\n").splitlines():
        say(line, get_next_colour())
    say(f"  v{__version__}", "dim")
    for message in warnings:
        warn(message)
    if imported := history.import_text_log(cfg["folder"]):
        good(f"Imported {imported} downloads from your old download_history.txt.")
    if not (system.has("ffmpeg") and system.has("ffprobe")):
        bad(system.ffmpeg_help(), "")
    if not media.js_runtimes():
        warn(system.js_help())
    newer = system.newer_ytdlp()
    while True:
        try:
            if not home(cfg, newer):
                break
        except ScoopError as e:
            bad(str(e))
        except KeyboardInterrupt:  # back to the menu from anywhere; twice in a row quits
            say()
            try:
                if confirm("Quit?"):
                    break
            except KeyboardInterrupt:
                break
        except EOFError:
            break
    say("\nBye! 👋", "bright_blue")
    return 0
