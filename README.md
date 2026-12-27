# YouTube for the Miyoo A30 (Spruce 4.7.0)

Native Spruce YouTube app: PyUI front end (on-screen keyboard video search
and channel search over YouTube's innertube API, `yt-dlp` as the fallback;
thumbnail result grids) + **Cedar VE hardware H.264 decoding** on the A30's
Allwinner video engine (`ytcedar`, lifted from
[Zandengoff's MiniFin-a30 repo](https://github.com/Zandengoff/MiniFin-a30),
SDL2/ALSA audio, direct `/dev/fb0` rotation). Search only, no Google login,
H.264/AAC at 144p-480p (home Quality row, default 480p).

**Status: working** (verified on hardware): launch YouTube from the Apps menu,
search, browse thumbnail rows, pick a result — the video plays full screen with
sound and the pad controls everything.

| Where | Button | Action |
|---|---|---|
| Video | A / START | pause / resume |
| Video | B / SELECT | back to the results grid (same search, page, scroll, selected row) |
| Video | D-pad ← / → | seek −10 s / +10 s (shows `Buffering…` while it reopens) |
| Video | Volume rockers | Spruce's `Soft Volume Master` (1 step = 5%; hold repeats) |
| Results | A | play the selected video / load the next page on the page row |
| Results | B | back to the search screen |
| Home | A on `Search…` | type a search term → results grid (`channel · duration` line under each title, `>> More results (page N)` at the end) |
| Home | A on `Search channels…` | type a channel name → channel list (name · subscribers) → A → that channel's Videos grid (A plays) |
| Home | A on `Quality: …` | quality picker: 144p / 240p / 360p / 480p (saved in `quality.txt`, default 480p) |
| Home | A on a recent row | re-runs that search (video term from `Recent searches:`, channel term from `Recent channels:`) |
| Home | B | leave the app |

## Install

Requires **Spruce 4.7.0 on a Miyoo A30**. No file editing, no SSH.

1. Download the latest zip from
   [Releases](https://github.com/dirtyjobs/a30-youtube/releases/latest)
   (`YouTubeA30-Spruce470-v1.19.zip`).
2. Extract it onto the root of the SD card → `/mnt/SDCARD/App/YouTubeA30/…`.
3. Reboot (or leave and re-enter PyUI). **YouTube** is in the Apps menu.

The app is self-contained (~17 MB):

```
App/YouTubeA30/
  config.json  icon.png        PyUI app entry (pyuiEntry: youtube_a30:run)
  youtube_a30.py               search / thumbnail grid / handoff inside PyUI
  player.py  play.sh           playback controller (runs after PyUI exits)
  resume_ui.py                 brings the app back to the results grid after a video
  yresolve.py                  direct resolve via the innertube player call (no yt-dlp start-up)
  ytworker.py                  warm yt-dlp worker (search/resolve fallback)
  bin/ytcedar                  Cedar VE player (hardware H.264 decode, fb0 + ALSA)
  lib/                         shared libs: X/xcb, CedarX (libvdecoder, libVE,
                               libvideoengine, libawh264)
  yt-dlp                       2026.10.21 (last release for Python 3.10)
  buffering.raw                "Buffering…" frame
```

It uses Spruce's own `spruce/bin/ffmpeg`, `spruce/bin/python/bin/python3.10`,
SDL2 (`spruce/a30/sdl2`), `spruce/scripts/long_task.sh` and ALSA
(`Soft Volume Master`). At runtime it also creates `thumbs/` (thumbnail cache),
`recent.txt` / `recent_channels.txt` (recent search terms), `quality.txt`,
`a30-system.good.json` and some `*.log` files inside the same folder.

## How it works

- Search does not wait on yt-dlp any more: the innertube search endpoint via
  Spruce's curl answers in ~1 s (page 1, ~20 results); a warm `ytworker.py`
  process (imports yt-dlp once when the app opens; ~9 s per search, ~7 s per
  resolve) is the next fallback, and the one-shot `yt-dlp` subprocess (~15 s
  search / ~17 s resolve) the last one. `>> More results (page N)` re-asks
  with a larger count (`ytsearch(N*12)` in the fallbacks; the innertube
  endpoint itself only carries ~20 rows).
- Results are 4 rows of thumbnail + text (thumb 160×90 from
  `i.ytimg.com/.../mqdefault.jpg`, title on one line, a smaller dim
  `channel · duration` line under it, the whole block fitted inside the row
  and centred — the same layout the Twitch app's grid uses, so the selection
  outline never crosses the text). Thumbnails download in the background as
  you scroll (placeholders first) and are cached in
  `App/YouTubeA30/thumbs/<id>.jpg`. The last row is `>> More results
  (page N)` — for a video search it re-asks with a larger count and appends
  the next 12 entries; for a channel it asks YouTube's continuation cursor
  for the next 30 and hides the row when the cursor runs out.
- Home list: `Search...`, `Search channels...`, `Quality: ...`, then two dim
  headed sections — `Recent searches:` (video terms, `recent.txt`) and
  `Recent channels:` (channel terms, `recent_channels.txt`), 5 each, newest
  first; the cursor skips the headings.
- `Search channels…` (home row 1): innertube search with the channel filter
  (`params: EgIQAg==`, ~0.5-0.7 s) → up to 20 channels (`channelRenderer`:
  name + subscriber count) → A on one opens its Videos tab via innertube
  browse (`browseId` + `params: EgZ2aWRlb3PyBgQKAjoA`, ~1 s, 30 videos) — the
  same thumbnail grid (`lockupViewModel` cards: title, `views · age`,
  duration), with paging through YouTube's continuation cursor (~0.5-0.8 s
  per 30). The grid state (channel id + cursor) is saved for the resume
  after playback like a search.
- Picking a result saves the grid state (`/tmp/yt_resume.json`) and resolves
  `bv*[height<=N][ext=mp4][vcodec^=avc1]+ba[ext=m4a]` (N from `quality.txt`,
  144–480, default 480) to two URLs, written to `/tmp/yt_play.txt`, and asks
  Spruce for a handoff through `/tmp/cmd_to_run.sh`. Resolve order: `yresolve.py`
  (innertube `player`, ~1.5 s when YouTube's bot check lets it through) →
  `ytworker.py` (~7 s) → `yt-dlp` subprocess. YouTube's check is flaky
  ("Sign in to confirm you're not a bot"): the direct path needs a session
  from `sw.js_data` and retries the VISIONOS client (the IOS client is not
  used: googlevideo 403s its URLs to ffmpeg's `Range: bytes=0-`), the worker
  retries with the `visionos` client, and both fall through to yt-dlp. A
  resulting URL is probed with the same open-ended Range before it is
  accepted; `player.py` also re-resolves once on a failed start (see HANDOFF
  Gotchas).
- The decoder pads frames to macroblocks; `ytcedar` presents only the valid
  rectangle (`nRightOffset`/`nBottomOffset`), so 144p/240p (and 160p on Twitch)
  no longer show the green padding column on the right.
- `player.py` runs Spruce's static `ffmpeg` to mux both URLs into MPEG-TS on a
  pipe → `bin/ytcedar` demuxes it, decodes H.264 on the Cedar VE, scales/rotates
  onto `/dev/fb0` and plays AAC through SDL2/ALSA. `player.py` owns the pad
  (pause = SIGSTOP, seek = restart ffmpeg/ytcedar at the new offset, quit =
  SIGTERM). If the first stream URLs fail to open, it re-resolves once and
  retries. If ytcedar exits 4 (Cedar VE stall — the decoder stops producing
  pictures), the player restarts the pipeline at the current position instead
  of dropping back to the menu (bounded, budget resets after 30 s clean).
  Draw-path cost at 854×480@30: 22.6 ms/frame of one core with the old
  sws+compose+blit path (38 of 100 frames presented) → 9.9 ms/frame with the
  2026-12-27 `display_present_nv21` NEON path (100/100 presented; frequency-
  normalized to 1344 MHz); the old software ffplay path was ~162%.
- When playback ends (B, or the stream ending), the player starts `resume_ui.py`
  detached: PyUI restarts on the Apps menu with YouTube still selected, the
  helper presses A once PyUI has painted its first frame, and
  `youtube_a30.run()` reopens the
  saved grid — same search, page, scroll and selected row, thumbnails straight
  from the cache.
- While a video plays, a small guard thread keeps Spruce's `a30-system.json`
  valid (volume/Wi-Fi settings): Spruce's own volume save can leave that file
  empty when the rockers are tapped very fast; the guard restores its last good
  copy within half a second (log: `a30-system.json empty/invalid -> restored`).

## Repo layout

- `device/YouTubeA30/` — the app sources (`youtube_a30.py`, `player.py`,
  `resume_ui.py`, `yresolve.py`, `ytworker.py`, `play.sh`, assets)
- `ytcedar/` — the Cedar VE player sources + provenance/build notes
  (`ytcedar/README.md`)
- `patches/` — historical ffplay patches (the old CPU decoder, no longer used)
  and device test helpers
- `HANDOFF.md` — design notes, verified behaviour, gotchas (start here)
- Release zips (with the `bin/ytcedar`, `lib/`, `yt-dlp` binaries) live on the
  Releases page, not in the git tree.

## Credits

- Cedar VE decode, `/dev/fb0` display and SDL audio backends are lifted from
  **Zandengoff's [MiniFin-a30 repo](https://github.com/Zandengoff/MiniFin-a30)**
  (GPL-2.0-or-later) — see `ytcedar/README.md` for the exact provenance and the
  Allwinner CedarX vendor libraries.
- Related: https://github.com/dirtyjobs/moonlight-a30 (armhf build container
  reused for the player builds). Spruce is open source at
  https://github.com/spruceUI/spruceOS.
