"""Everything that draws on the terminal or reads from it."""

import re
import sys
import threading
from dataclasses import dataclass

import readchar
from rich.console import Console, Group
from rich.live import Live
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.text import Text

from streamscoop.colours import get_next_colour
from streamscoop.engine import Reporter
from streamscoop.errors import explain
from streamscoop.jobs import KINDS, Job, show_time

console = Console(highlight=False)


def say(text: str = "", style: str = "") -> None:
    """Print literally. Titles are full of [brackets], which rich would treat as markup."""
    console.print(Text(text, style=style))


def good(text: str) -> None:
    say(f"✓ {text}", "green")


def warn(text: str) -> None:
    say(f"! {text}", "yellow")


def bad(text: str, hint: str | None = None) -> None:
    say(f"✗ {text}", "red")
    hint = explain(text)[1] if hint is None else hint
    if hint:
        say(f"  → {hint}", "yellow")


def heading(text: str) -> None:
    console.print()
    console.rule(Text(text, style="bold cyan"), style="cyan", align="left")


def show_size(n: float) -> str:
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000


# ── Questions ─────────────────────────────────────────────────────


def ask(question: str, default: str = "") -> str:
    """One line of text. Enter alone gives the default."""
    prompt = Text(question, style="bold")
    if default:
        prompt.append(f" [{default}]", style="dim")
    prompt.append(" ❯ ", style="cyan")
    return console.input(prompt).strip() or default


def ask_until(question: str, convert, default: str = ""):
    """Keep asking until `convert` accepts the answer."""
    while True:
        try:
            return convert(ask(question, default))
        except ValueError as e:
            warn(str(e))


def confirm(question: str, default: bool = True) -> bool:
    while True:
        answer = ask(f"{question} ({'Y/n' if default else 'y/N'})").lower()
        if answer in ("", "y", "yes", "n", "no"):
            return default if not answer else answer.startswith("y")
        warn("Enter y or n.")


def press_enter() -> None:
    ask("\nEnter to go back")


# ── The picker ────────────────────────────────────────────────────


@dataclass
class Option:
    label: str
    value: object
    hint: str = ""


def parse_ranges(text: str, count: int) -> list[int]:
    """'1,3,5-8' as positions counted from 0. Raises ValueError if any part is wrong."""
    chosen = []
    for part in filter(None, re.split(r"[\s,]+", text.strip())):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        first, last = (int(m[1]), int(m[2] or m[1])) if m else (0, 0)
        if not 1 <= first <= last <= count:
            raise ValueError(f"'{part}' doesn't work here. Use numbers from 1 to {count}, like 1,3,5-8.")
        chosen += range(first - 1, last)
    return list(dict.fromkeys(chosen))


def interactive() -> bool:
    return sys.stdin.isatty() and console.is_terminal


def pick(title: str, options: list[Option], default=None, multi: bool = False):
    """Choose with arrow keys, or by typing a number of any length.

    Returns the chosen value, or a list of values if `multi`. None means "go back".
    """
    start = next((i for i, o in enumerate(options) if o.value == default), 0)
    if not interactive():
        return _pick_plainly(title, options, start, multi)

    page = max(5, min(15, console.height - 8))
    cursor, typed, problem = start, "", ""
    ticked = set(range(len(options))) if multi else set()
    colours = [get_next_colour() for _ in options]

    def draw():
        top = cursor // page * page
        rows = [Text(title, style="bold")]
        for i, option in enumerate(options[top:top + page], top):
            here = i == cursor
            row = Text("❯ " if here else "  ", style="bold cyan", no_wrap=True, overflow="ellipsis")
            if multi:
                row.append("● " if i in ticked else "○ ", style="green" if i in ticked else "dim")
            row.append(f"{i + 1:>{len(str(len(options)))}}. ", style="dim")
            row.append(option.label, style=f"bold {colours[i]} reverse" if here else colours[i])
            if option.hint:
                row.append(f"  {option.hint}", style="dim")
            rows.append(row)
        keys = "↑↓ move"
        if len(options) > page:
            keys += f"  ←→ page {top // page + 1}/{(len(options) - 1) // page + 1}"
        keys += "  space tick  a all/none  or type 1,3,5-8" if multi else "  or type a number"
        rows.append(Text(f"{keys}  enter OK  q back", style="dim"))
        if typed:
            rows.append(Text(f"  {typed}", style="bold cyan"))
        if problem:
            rows.append(Text(f"  {problem}", style="yellow"))
        return Group(*rows)

    with Live(draw(), console=console, auto_refresh=False, transient=True) as live:
        while True:
            key, problem = readchar.readkey(), ""
            if key == readchar.key.UP:
                cursor, typed = (cursor - 1) % len(options), ""
            elif key == readchar.key.DOWN:
                cursor, typed = (cursor + 1) % len(options), ""
            elif key == readchar.key.LEFT:
                cursor, typed = max(cursor - page, 0), ""
            elif key == readchar.key.RIGHT:
                cursor, typed = min(cursor + page, len(options) - 1), ""
            elif key in (readchar.key.BACKSPACE, "\x08", "\x7f"):
                typed = typed[:-1]
            elif key in ("q", "Q"):
                return None
            elif multi and key == " ":
                ticked ^= {cursor}
            elif multi and key in ("a", "A"):
                ticked = set() if len(ticked) == len(options) else set(range(len(options)))
            elif key.isdigit() or (multi and key in ",-"):
                typed += key
                if not multi:
                    if not 1 <= int(typed) <= len(options):
                        typed = key if 1 <= int(key) <= len(options) else ""
                    if typed:
                        cursor = int(typed) - 1
            elif key in ("\r", "\n"):
                if not multi:
                    return options[cursor].value
                try:
                    chosen = parse_ranges(typed, len(options)) if typed else sorted(ticked)
                    if chosen:
                        return [options[i].value for i in chosen]
                    problem = "Nothing is ticked."
                except ValueError as e:
                    typed, problem = "", str(e)
            live.update(draw(), refresh=True)


def _pick_plainly(title, options, start, multi):
    """The same choice as a numbered list, for terminals and pipes that can't do arrow keys."""
    say(title, "bold")
    for i, option in enumerate(options, 1):
        say(f"  {i}. {option.label}  {option.hint}".rstrip())
    while True:
        answer = ask("Numbers (like 1,3,5-8), or q" if multi else "Number, or q",
                     "all" if multi else str(start + 1))
        if answer.lower() == "q":
            return None
        if multi and answer == "all":
            return [o.value for o in options]
        try:
            chosen = parse_ranges(answer, len(options))
            if multi and chosen:
                return [options[i].value for i in chosen]
            if len(chosen) == 1:
                return options[chosen[0]].value
            warn("Choose one." if not multi else "Choose at least one.")
        except ValueError as e:
            warn(str(e))


# ── The live dashboard ────────────────────────────────────────────


class Dashboard(Reporter):
    """One line per running download. Finished ones scroll up as a permanent list."""

    def __init__(self, total: int):
        self.total, self.finished_count = total, 0
        self._lock = threading.Lock()
        self._rows: dict[str, int] = {}
        self._bars = Progress(
            SpinnerColumn(),
            TextColumn("{task.fields[title]}", markup=False),
            BarColumn(bar_width=24),
            TextColumn("{task.fields[detail]}", style="dim", markup=False),
            console=console, transient=True,
        )
        self._overall = None

    def __enter__(self):
        self._bars.start()
        if self.total > 1:
            self._overall = self._bars.add_task("", total=self.total, title="All", detail=f"0/{self.total}")
        return self

    def __exit__(self, *_):
        self._bars.stop()

    def started(self, job: Job):
        title = Text(job.title or job.url)
        title.truncate(max(16, min(44, console.width - 66)), overflow="ellipsis", pad=self.total > 1)
        with self._lock:
            self._rows[job.id] = self._bars.add_task("", total=None, title=title.plain, detail="looking it up")

    def progress(self, job, stage, done=0, total=0, speed=0):
        detail = stage
        if done:
            detail += f"  {show_size(done)}" + (f" of {show_size(total)}" if total else "")
        if speed:
            detail += f"  {show_size(speed)}/s"
            if total > done:
                detail += f"  {show_time((total - done) / speed)} left"
        self._bars.update(self._rows[job.id], completed=done, total=total or None, detail=detail)

    def finished(self, job: Job):
        with self._lock:
            row = self._rows.pop(job.id, None)
            if row is not None:
                self._bars.remove_task(row)
            self.finished_count += 1
            if self._overall is not None:
                self._bars.update(self._overall, completed=self.finished_count,
                                  detail=f"{self.finished_count}/{self.total}")
        self._print(job)

    @staticmethod
    def _print(job: Job):
        line = Text()
        title = job.title or job.url
        if job.status == "failed":
            line.append("✗ ", "red").append(title, "bold").append(f"\n  {job.error}", "red")
        elif job.status == "skipped":
            line.append("○ ", "dim").append(title).append(f"  {job.note}", "dim")
        else:
            line.append("✓ ", "green").append(title, get_next_colour())
            line.append(f"  {KINDS[job.kind].lower()}, took {show_time(job.seconds)}", "dim")
            if job.note:
                line.append(f"\n  {job.note}", "yellow")
        console.print(line)
