# Stream Scoop

Paste a link, pick what you want, get the file. A friendly terminal app on top of
[yt-dlp](https://github.com/yt-dlp/yt-dlp), so it works with YouTube, SoundCloud, Twitch and
[about a thousand other sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md).

```
Paste a link, type a search, or pick a letter.
 ❯ https://youtu.be/...

Quality
  1. 2160p  ~412.0 MB
❯ 2. 1080p  ~96.3 MB
  3. 720p  ~51.8 MB
  4. Every format (advanced)
↑↓ move  or type a number  enter OK  q back
```

## Start

| | |
|---|---|
| **Windows** | Double-click `run.bat` |
| **macOS, Linux** | `./run.sh` |
| **As a command** | `pip install .` and then `streamscoop` from anywhere |

You need:

- **Python 3.11+**
- **FFmpeg**: `winget install Gyan.FFmpeg`, `brew install ffmpeg` or `sudo apt install ffmpeg`
- **Deno**, for YouTube: `winget install DenoLand.Deno`, `brew install deno` or [deno.com](https://deno.com).
  Without a JavaScript runtime YouTube hides many qualities. A recent Node or Bun works too.

Not sure? `streamscoop --doctor` checks everything and tells you what is missing.

## What it does

- **Video** in any quality, **audio** (original, MP3, M4A, Opus, FLAC, WAV), **subtitles** as `.srt`, **thumbnails**
- **Playlists and channels**: tick the ones you want, or type `1,3,5-8`
- **Several at once** with live progress. Ctrl+C is safe: *Resume* continues where it stopped
- **Sites yt-dlp doesn't know**: it can open the page in a hidden browser and look for the video (below)
- **Clips**: just `0:30-1:10` of something, with its subtitles lined up to match
- **Search** YouTube, YouTube Music and SoundCloud by typing words instead of a link
- **Convert or trim** files you already have: type or drag a file into the prompt
- **Link files**: give it a `.txt` with one link per line, or a `.json` (below)
- Cover art, chapters and tags inside the file, SponsorBlock, speed limits, proxies, history

## From the command line

```bash
streamscoop LINK                       # your usual quality
streamscoop LINK -q 720 --subs en      # at most 720p, with English subtitles
streamscoop LINK --audio mp3
streamscoop LINK --clip 0:30-1:10
streamscoop PLAYLIST --items 1-5,9
streamscoop -f links.json
streamscoop LINK --scan                # if yt-dlp doesn't know the site, look in a hidden browser
streamscoop --resume                   # finish whatever was interrupted or failed
```

`streamscoop --help` lists the rest. It exits with 1 if anything failed, so it works in scripts.
Using the launchers? `./run.sh LINK --audio mp3` takes the same options.

A `.json` link file can say what to get for each link. `mode` is `video`, `audio`, `subtitles`, `video+subs` or
`thumbnail`:

```json
[
  {"url": "https://youtube.com/watch?v=XXX", "mode": "video", "quality": 1080},
  {"url": "https://youtube.com/watch?v=YYY", "mode": "audio"}
]
```

## Sites yt-dlp doesn't know

When yt-dlp doesn't recognise a site or can't read its player, Stream Scoop offers to scan the page. It opens the page in a hidden window of the
Edge, Chrome, Brave or Chromium you already have, watches which video or audio it plays, and downloads that. Expect it
to take 5 to 25 seconds, and to list an advert now and then.

It uses an empty profile, so the page never sees your logins or cookies. It won't work on pages with a login, a bot
check or DRM, and it doesn't try to get around those protections.

## When something doesn't work

1. **Update yt-dlp**: `streamscoop --update`. Sites change constantly and this fixes most problems.
2. **"Sign in to confirm..."** or private videos need your cookies (🍪). In Settings, open **Read cookies from browser**
   and pick yours. It is tried out right away. See below if it can't be read, or use an exported `cookies.txt`.
   Turn off **Ask to configure cookies** in Settings to suppress setup prompts and cookie-specific advice;
   login/access errors still appear, and you can still configure a browser or file there.
3. **Run `streamscoop --doctor`.**

Settings, history and the queue live in `~/.stream_scoop`. Settings and history from v2 are imported automatically.

### Cookies from Brave, Chrome and Edge

On Windows these browsers lock and encrypt their cookies, so no other program can read them. Closing the browser doesn't
help. Stream Scoop then offers a separate window of the same browser: log in to the site there once, close it, press
Enter, and it works from then on. Your usual browser can stay open. Elsewhere, and with Firefox, the logins you already
have are normally read directly.

That window's profile is kept in `~/.stream_scoop/browsers`. Treat it, and any `cookies.txt`, like a password. Setting
**Read cookies from browser** to `none` deletes it.

## Working on it

```bash
pip install -e ".[dev]"
pytest          # real downloads from a small fake streaming site, no internet needed
ruff check .
```

| File | Job |
|---|---|
| `app.py`, `cli.py` | The interactive app and the command line |
| `ui.py`, `colours.py` | Prompts, the arrow-key picker, the live dashboard |
| `media.py` | What a link contains: videos, qualities, subtitles |
| `cookies.py` | Cookies from your browser, directly or through its own window |
| `browser.py` | Finds and starts Brave, Chrome, Edge or Chromium |
| `scanner.py` | The hidden browser, for sites yt-dlp doesn't know |
| `jobs.py` | A download as data, its yt-dlp options, the saved queue |
| `engine.py` | Runs jobs. The only place that downloads |
| `converter.py` | FFmpeg tools for local files |
| `config.py`, `history.py`, `errors.py`, `system.py`, `paths.py` | Settings, log, error hints, updates, file locations |

The original version, before v2 and this rewrite, is at commit
[`b53f107`](https://github.com/aymarri/Stream-Scoop/tree/b53f107).

## License

[MIT](LICENSE). Only download what you have the right to.
