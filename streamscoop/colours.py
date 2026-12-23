"""The random-but-never-twice-in-a-row colour picker, straight from v1."""

import random

DISTINCT_COLOURS = ["red", "green", "yellow", "blue", "magenta", "cyan"]

_last_used = None


def get_next_colour() -> str:
    """A random colour (as a rich style name) that differs from the previous one."""
    global _last_used
    _last_used = random.choice([c for c in DISTINCT_COLOURS if c != _last_used])
    return _last_used
