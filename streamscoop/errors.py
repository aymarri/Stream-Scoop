"""Turn yt-dlp's error messages into something a person can act on."""

import re


class ScoopError(Exception):
    """A problem whose message is already fit to show the user."""


# First match wins, so specific causes come before vague ones like "connection".
_HINTS = [
    ("bot", ("not a bot",),
     "The site wants proof you're human. Turn off any VPN, or add your cookies in Settings."),
    ("login", ("sign in", "log in", "login", "logged-in", "members-only", "members only",
               "private video", "use --cookies"),
     "Needs an account. Add your cookies in Settings (a file, or read them from your browser)."),
    ("cookies", ("cookie",),
     "Pick your browser again under 'Read cookies from browser' in Settings: if it can't be read, you can log in "
     "in a separate window instead. An exported cookies.txt works too."),
    ("drm", ("drm",), "This is DRM-protected, so it can't be downloaded."),
    ("rate", ("429", "too many requests", "rate-limit", "rate limit"),
     "The site is rate-limiting you. Wait a while, or set a pause between downloads in Settings."),
    ("missing", ("404", "410", "video unavailable", "has been removed", "no longer available", "does not exist"),
     "Nothing there any more. Check the link."),
    ("region", ("your country", "geo restrict", "geo-restrict", "your location"),
     "Blocked in your region. A proxy (Settings) may help."),
    ("blocked", ("403", "forbidden"),
     "The site refused. This is usually an outdated yt-dlp: run `streamscoop --update`, then try cookies."),
    ("live", ("live event", "premieres in", "live now"), "Try again once the stream has finished."),
    ("unsupported", ("unsupported url", "is not a valid url", "unsupported url scheme"),
     "yt-dlp doesn't know this site or link."),
    ("format", ("requested format is not available", "no video formats"),
     "That quality isn't offered here. Pick another, or run `streamscoop --update`."),
    ("disk", ("no space left", "permission denied", "read-only file"),
     "Can't write to the download folder. Check free space and permissions."),
    ("ffmpeg", ("ffmpeg", "ffprobe", "postprocessing", "conversion failed"),
     "FFmpeg couldn't process the file. Run `streamscoop --doctor` to check it."),
    ("network", ("timed out", "timeout", "connection", "resolve", "network", "ssl", "unable to download"),
     "Couldn't reach the site. Check your internet connection or proxy."),
]


def clean_message(error) -> str:
    """Strip colours, prefixes and the 'please report this' boilerplate."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error)).strip()
    text = re.sub(r"^(ERROR:\s*)+", "", text)
    text = re.split(r"; please report this|\s*\(caused by|\. Confirm you are on the latest|\. Use --", text)[0]
    return text.split("\n")[0].strip() or type(error).__name__


COOKIES_HELP = ("bot", "login", "cookies")  # the categories that adding cookies may solve


def worth_scanning(message: str) -> bool:
    """yt-dlp doesn't know the site, or its catch-all "generic" reader got the page but couldn't make sense of it.
    Not for sites it really supports (updating fixes those), nor for errors like 403 that a scan would hit too."""
    if "unsupported url:" in message.lower():
        return True
    return message.startswith("[generic]") and explain(message)[0] in ("", "format")


def explain(message: str) -> tuple[str, str]:
    """(category, hint) for a message. Both are empty when there is nothing useful to add."""
    lower = message.lower()
    for category, needles, hint in _HINTS:
        if any(n in lower for n in needles):
            return category, hint
    return "", ""
