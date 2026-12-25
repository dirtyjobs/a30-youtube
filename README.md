# YouTube for the Miyoo A30 (Spruce 4.7.0)

Native Spruce YouTube app: PyUI front end (on-screen keyboard search,
`yt-dlp ytsearch` results) + armhf **ffplay** (FFmpeg 3.2.18 on Spruce's
SDL2 / ALSA). Search terms only, no Google login, caps at 480p H.264/AAC.

**Status: working** (verified on hardware 2026-12-25): launch YouTube from the
Apps menu, search, pick a result, the video plays full screen with sound, and
everything is controlled from the pad.

| Button | Action |
|---|---|
| A / START | pause / resume |
| B / SELECT | exit |
| D-pad ← / → | seek −10 s / +10 s (screen shows `Buffering…` while it reopens) |
| Volume rockers | Spruce's `Soft Volume Master`; a level bar is drawn across the bottom for a moment |

## Install

Requires **Spruce 4.7.0 on a Miyoo A30**. No file editing, no SSH.

1. Download `YouTubeA30-Spruce470-v1.0.zip` from the Releases page.
2. Extract it onto the root of the SD card → `/mnt/SDCARD/App/YouTubeA30/…`.
3. Reboot (or leave and re-enter PyUI). **YouTube** is in the Apps menu.

The app is self-contained (~17 MB):

```
App/YouTubeA30/
  config.json  icon.png        PyUI app entry (pyuiEntry: youtube_a30:run)
  youtube_a30.py               search / results / handoff inside PyUI
  player.py  play.sh           playback controller (runs after PyUI exits)
  bin/ffplay                   patched FFmpeg 3.2.18 ffplay (armhf)
  lib/                         the 11 shared libs ffplay needs
  yt-dlp                       2026.10.21 (last release for Python 3.10)
  buffering.raw                "Buffering…" frame
```

It uses Spruce's own `spruce/bin/ffmpeg`, `spruce/bin/python/bin/python3.10`,
SDL2 (`spruce/a30/sdl2`), `spruce/scripts/long_task.sh` and ALSA
(`Soft Volume Master`).

## How it works

- PyUI app resolves `ytsearch12:<terms>` with yt-dlp (`--flat-playlist -J`).
- Results are shown as 4 rows of thumbnail + title (thumb 160×90 from
  `i.ytimg.com/.../mqdefault.jpg`, title up to 2 lines, channel · duration under
  it). Thumbnails download in the background as you scroll (placeholders first)
  and are cached in `App/YouTubeA30/thumbs/<id>.jpg`. The last row of the list
  is `>> More results (page N)` — it re-queries `ytsearch(N*12)` and appends
  the next 12 entries.
- Picking a result resolves `bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]`
  to two URLs, writes them to `/tmp/yt_play.txt` and asks Spruce for a handoff
  through `/tmp/cmd_to_run.sh`.
- `player.py` runs Spruce's static `ffmpeg` to mux both URLs into MPEG-TS on a
  pipe → `bin/ffplay` renders it (rotate + scale to the 480×640 panel),
  `FFPLAY_NOGAMEPAD=1` so the controller belongs to `player.py` (it needs to
  restart ffmpeg for seeks).
- If the first stream URLs fail to open, the player re-resolves them once and
  retries.
- Leaving a video (B, or the stream ending) returns to the same results grid:
  the player starts `resume_ui.py` detached, which presses A once PyUI's Apps
  menu is back (YouTube is still the selected app) and `youtube_a30.run()`
  reopens the grid saved in `/tmp/yt_resume.json` — same search, page, scroll
  and selection, thumbnails straight from the cache.
- While a video plays, the player also guards Spruce's `a30-system.json`
  (volume/Wi-Fi settings): Spruce's own volume save can leave that file empty
  when the rockers are tapped very fast; the player keeps a last-good copy and
  restores it within half a second (log: `a30-system.json empty/invalid ->
  restored`).

## Repo layout

- `device/YouTubeA30/` — the app sources (`youtube_a30.py`, `player.py`, `play.sh`, assets)
- `patches/` — ffplay patches (gamepad support, `FFPLAY_NOGAMEPAD`) and device test helpers
- `dist/` — release zip
- `HANDOFF.md` — design notes, verified behaviour, gotchas (start here)

## Credits

Related: https://github.com/dirtyjobs/moonlight-a30 (armhf build toolchain and
lib bundle reused for ffplay). Spruce is open source at
https://github.com/spruceUI/spruceOS.
