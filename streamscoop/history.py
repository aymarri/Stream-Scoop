"""What has been downloaded: one log for everything, wherever it was saved."""

import csv
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from streamscoop.paths import state_dir


def history_path() -> Path:
    return state_dir() / "history.jsonl"


def record(job, folder: str) -> None:
    size = sum(Path(f).stat().st_size for f in job.files if Path(f).is_file())
    _append([{
        "when": datetime.now().isoformat(timespec="seconds"),
        "kind": job.kind, "title": job.title, "url": job.url, "folder": folder,
        "files": [Path(f).name for f in job.files], "bytes": size, "seconds": round(job.seconds, 1),
    }])


def _append(entries: list[dict]) -> None:
    with history_path().open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)


def load() -> list[dict]:
    """Oldest first. A damaged line is skipped, not fatal."""
    entries = []
    if history_path().exists():
        for line in history_path().read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                datetime.fromisoformat(entry["when"])
                entries.append(entry)
            except (ValueError, KeyError, TypeError):
                continue
    return entries


def clear() -> None:
    history_path().write_text("", encoding="utf-8")


def import_text_log(folder: str) -> int:
    """Bring in a download_history.txt from v1 or v2, once. Returns how many entries were added."""
    log = Path(folder) / "download_history.txt"
    if history_path().exists() or not log.is_file():
        return 0
    v2 = re.compile(r"\[(?P<when>[\d-]+ [\d:]+)\] (?P<kind>[^|]+) \| (?P<url>\S+) \| (?P<folder>[^|]+)")
    v1 = re.compile(r"(?P<kind>[^|\[]+) \| (?P<url>\S+) \| (?P<folder>[^|]+) \| (?P<when>[\d-]+ [\d:]+)")
    kinds = {"subtitles": "subs", "thumbnail": "thumb", "video+subs": "video"}
    entries = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := v2.match(line) or v1.match(line):
            kind = m["kind"].strip().lower()
            entries.append({"when": m["when"].replace(" ", "T"), "kind": kinds.get(kind, kind),
                            "title": "", "url": m["url"], "folder": m["folder"].strip(),
                            "files": [], "bytes": 0, "seconds": 0})
    _append(entries)
    return len(entries)


def site(url: str) -> str:
    return urlparse(url).netloc.removeprefix("www.").removeprefix("m.") or "unknown"


def summarise(entries: list[dict], today: date | None = None) -> dict:
    today = today or date.today()
    days = Counter(datetime.fromisoformat(e["when"]).date() for e in entries)
    # Not having downloaded anything *yet* today doesn't break a streak.
    day = today if days[today] else today - timedelta(days=1)
    streak = 0
    while days[day]:
        streak += 1
        day -= timedelta(days=1)
    return {
        "total": len(entries),
        "bytes": sum(e.get("bytes") or 0 for e in entries),
        "kinds": Counter(e.get("kind", "?") for e in entries).most_common(),
        "sites": Counter(site(e.get("url", "")) for e in entries).most_common(5),
        "last_30_days": [days[today - timedelta(days=n)] for n in range(29, -1, -1)],
        "streak": streak,
    }


def export_csv(entries: list[dict], path: Path) -> None:
    columns = ["when", "kind", "title", "url", "folder", "files", "bytes", "seconds"]
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # -sig so Excel reads accents
        writer = csv.DictWriter(f, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(e | {"files": "; ".join(e.get("files") or [])} for e in entries)
