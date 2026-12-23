"""Launcher, so `python main.py` keeps working. The app lives in streamscoop/."""

import sys

if sys.version_info < (3, 11):
    sys.exit("Stream Scoop needs Python 3.11 or newer (yt-dlp does too). You have " + sys.version.split()[0])

try:
    from streamscoop.cli import main
except ModuleNotFoundError as e:
    sys.exit(f"Missing package '{e.name}'. Run:  {sys.executable} -m pip install -r requirements.txt")

if __name__ == "__main__":
    sys.exit(main())
