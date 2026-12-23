"""Where Stream Scoop keeps its own files, and how it writes them safely."""

import json
import os
from pathlib import Path


def state_dir() -> Path:
    """~/.stream_scoop, or $STREAMSCOOP_HOME if set."""
    folder = Path(os.environ.get("STREAMSCOOP_HOME") or Path.home() / ".stream_scoop")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def write_json(path: Path, data) -> None:
    """Write via a temp file, so a crash mid-write can never corrupt the original."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def clean_path(raw: str) -> Path:
    """Turn typed or drag-and-dropped text into a path."""
    text = raw.strip().strip("\"'").strip()
    return Path(os.path.expandvars(os.path.expanduser(text)))
