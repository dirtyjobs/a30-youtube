# HANDOFF — a30-youtube

_Last updated 2026-12-31. Working app on the device (v1.20): Apps menu →
YouTube → home list (`Search...`, `Search channels...`, `Quality: ...`, then the
`Recent searches:` / `Recent channels:` sections) → innertube video search or
channel search → thumbnail result rows (4 visible: 160×90 thumb left, one-line
title + 18 px dim `channel · duration` line right; thumbs load in the
background and cache in App/YouTubeA30/thumbs/; last row `>> More results
(page N)`) → video plays full screen with sound. Controls, all confirmed
working: A pause/resume, B back to the results grid, D-pad L/R seek ±10 s
(buffering frame while restarting), top volume rockers (Spruce's watchdog →
`Soft Volume Master`). The volume OSD bar was removed again (freeze per press
was not welcome). User-verified: thumbnails, channel search, the grid rows and
the recent sections._

## What this is

A native Spruce YouTube app for the **Miyoo A30 on Spruce 4.7.0**: PyUI-native
front end (`pyuiEntry`, PyUI's on-screen keyboard; innertube search / channel
search via Spruce's curl, `yt-dlp` as fallback) + armhf
**ytcedar** (Cedar VE hardware H.264 decode, FFmpeg 3.2 demux, Spruce SDL2 +
ALSA; `ytcedar/`), H.264/AAC at 144p-480p (home Quality row, default 480p).

Spruce is open source: `github.com/spruceUI/spruceOS` (default branch
`Development`). Its `RetroArch/platform/a30.button.mapping.nightmare.txt`
documents the A30 input stack — read it before touching buttons.

Related repo: https://github.com/dirtyjobs/moonlight-a30 (same container, libs,
packaging patterns).

## Working flow

1. Apps menu → **YouTube** (`/mnt/SDCARD/App/YouTubeA30/`, `pyuiEntry:
   youtube_a30:run`; PyUI unloads it on return).
2. Home: `Search...`, `Search channels...`, `Quality: ...`, then the dim
   sections `Recent searches:` (last 5 video search terms, `recent.txt`) and
   `Recent channels:` (last 5 channel search terms, `recent_channels.txt`);
   headings carry the `\x01` HDR prefix and `_step()` skips them. OSK
   via `OnScreenKeyboard().get_input("Search YouTube")` / `"Search channels"`. The Quality row opens
   a picker (144p / 240p / 360p / 480p) saved to `quality.txt`; player.py reads
   the same file on re-resolve.
3. Video search: innertube `search` via Spruce's curl (~1 s, ~20 rows);
   `Search channels...` → 20 channels (`search` with the channel filter) → A
   → that channel's Videos tab (`browse`, 30 per page with a continuation
   cursor). Fallbacks: warm `ytworker.py` → one-shot
   `yt-dlp --flat-playlist -J "ytsearch12:<terms>"` (~15-17 s).
4. Results grid → pick → `yresolve.py` (innertube `player`, ~1.5 s) else
   `ytworker.py` (~7 s) else `yt-dlp -g -f
   "bv*[height<=N][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"` (N = quality.txt,
   default 480) → two URLs to `/tmp/yt_play.txt` →
   `sh /mnt/SDCARD/App/YouTubeA30/play.sh`. `/tmp/cmd_to_run.sh` →
   `Display.deinit_display(); os.sync(); os._exit(0)`.
5. `principal.sh` runs `play.sh` → `exec player.py` (the controller, see below).
   When the player ends (B, or the stream ending) it starts `resume_ui.py`
   detached and exits; PyUI restarts on the Apps menu with YouTube still
   selected, `resume_ui.py` waits for MainUI, then for the first frame painted
   to `/dev/fb0` (it is blank while PyUI starts), and presses A on
   `/dev/input/event3` (key 57) 0.35 s later — retried every ~1 s until
   `/tmp/yt_opened` appears — and `youtube_a30.run()` finds `/tmp/yt_resume.json` (written when
   the user pressed A on a result) and opens the same grid again (search term,
   results+page, scroll, selection; thumbnails from the cache). Without the
   resume file a normal launch still starts at the home list. Verified by
   simulation: fabricated `/tmp/yt_resume.json`, killed MainUI, ran
   `resume_ui.py` → log "resume 'snes' sel 2 page 1 (12 rows)" and the grid
   on the panel (screenshot).

## player.py (the playback controller)

**Decoder (since v1.4):** the audio/video child is `bin/ytcedar` (sources in
`ytcedar/`, lifted from Zandengoff's MiniFin-a30 port, GPL-2.0-or-later):
Cedar VE hardware H.264 decode through `/dev/cedar_dev` (CedarX libvdecoder/
libVE/libvideoengine/libawh264 in `lib/`), NEON NV21→BGRA + 90° CCW rotation
straight into the `/dev/fb0` page (`display_present_nv21`, since 2026-12-27;
before that: CPU compose + tile rotation), AAC via libavcodec 3.2 + swresample
→ SDL2 ALSA queue (~100 ms);
no pad handling (player.py still owns the pad: SIGSTOP pause, SIGTERM =
graceful stop for seek/quit restarts). It reads the same MPEG-TS pipe from
Spruce's ffmpeg that ffplay used. `bin/ffplay` (the FFmpeg 3.2.18 build) is no
longer referenced by player.py (the binary may still sit on the card as a
reference fallback). Measured on the same 854×480 video: ffplay software
≈162% CPU of one core (video only) vs ytcedar ≈64% (video+audio, v1 decode).
ytcedar's stderr lands in `ytcedar.log` (log prefix `minifin-player ...`).
Cedar note: YouTube H.264 has no AUD NALs, so `cedar_send` submits each packet
directly instead of splitting on AUD.
Threading (since v1.5): reader thread demuxes stdin into bounded video/audio
packet queues; the audio thread decodes AAC -> swresample -> SDL queue on its
own; the main thread feeds Cedar and presents against the audio clock (drops
frames when >300 ms late; wall-clock fallback without audio). v1 (single loop)
starved audio during video waits — sound was intermittent and underran
constantly. Measured after threading: 2 startup underruns then none; ~87% CPU
on the user's current video (854x480), 64% on the earlier test clip.
`resume_ui.py` readiness: polls /dev/fb0 for the first painted frame after
MainUI appears instead of a fixed 8 s sleep — measured "app opened on try 1,
2.9 s after MainUI" (was ~8 s wait + retry).

`play.sh` just execs `/mnt/SDCARD/App/YouTubeA30/player.py`. It owns the pad
(`/dev/input/event4`) and runs `ffmpeg` (Spruce static build, gnutls) muxing the
two URLs to MPEG-TS on a pipe → `ytcedar` reads that TS on stdin; the 90° CCW
rotation + fit to 640×360 happen inside ytcedar/display_a30 (there is no `-vf`
filter any more).

- **A / START** = pause/resume (SIGSTOP/SIGCONT of ytcedar; ffmpeg blocks on the
  full pipe).
- **B / SELECT** = end playback (-> resume_ui brings the grid back).
- **D-pad left/right** = seek −10 / +10 s. A pipe cannot be seeked, so the
  pipeline is restarted with `-ss <pos>` on both inputs; position is tracked
  from wall clock minus paused time. Retries once, falls back to the old
  position, logs rcs.
- **Buffering**: `show_buffering()` writes `buffering.raw` (480x640 RGBA,
  pre-rendered "Buffering...", fb orientation) to `/dev/fb0` before every
  (re)start so the gap is not black.
- `long_task.sh start/end youtube` holds off Spruce's idle shutdown.
- Logs (all in `App/YouTubeA30/`): `youtube.log` (player + resume events incl.
  `pad A -> pause`, `pad key N (ignored)`, `play from Xs`, `audio /dev/snd/...`
  at +8 s, `ytcedar ended rc=`), `ytmux.log` (ffmpeg stderr), `ytcedar.log`
  (ytcedar stderr), `youtube-ui.log` (app events).

### A30 button codes (measured on 4.7.0)

Spruce's closed-source `joypad` daemon reads `/dev/input/event3` (gpio-keys) and
feeds the virtual `MIYOO Pad1` (`/dev/input/event4`, Xbox-360 ids) with **A and
B swapped into Xbox names**:

| physical (event3) | Pad1 (event4) |
|---|---|
| A (57) | **305** (BTN_B) |
| B (29) | **304** (BTN_A) |
| X (42) / Y (56) | 308 / 307 |
| L1 (15) / R1 (14) | 310 / 311 |
| START (28) / SELECT (97) | 315 / 314 |
| D-pad (103-106) | ABS_HAT0Y / ABS_HAT0X |
| volume rockers (114/115) | **no Pad1 event** — only Spruce's buttons_watchdog |

PyUI in contrast reads event3 directly with its own naming (57=A, 29=B).

## Volume

- Spruce stores level 0-20 in `/mnt/SDCARD/Saves/a30-system.json .vol` and sets
  ALSA `amixer set 'Soft Volume Master' <raw>` (`A30.sh`). `pcm.!default` in
  `/etc/asound.conf` = asym → `PlaybackSpeaker` (hooks) → `Playback` (plug →
  softvol `Soft Volume Master` (-51..0 dB) → PlaybackDmix → hw:sndcodec). The
  softvol plugin re-reads the control on every write, so live changes work.
- **Gotcha that cost a night:** `/mnt/SDCARD/stream/libs` contained a bundled
  `libasound.so.2` (2017 build from the moonlight-a30 lib bundle). SDL
  dlopens `libasound.so.2` by soname, and LD_LIBRARY_PATH put that copy in
  front of the device's `/usr/lib/libasound.so.2`, so ffplay's audio never
  went through the softvol plugin: the mixer moved (log + level bar changed)
  but the sound stayed at max. Renamed to `libasound.so.2.bundled` — system
  alsa-lib is now used and the rockers work. Diagnostic: `aplay -D default`
  and `ffplay -nodisp` tones at 255/128/0 through the handoff trick, listening.
- `stream/libs` still holds the full 2021 lib bundle ffplay needs (libSDL2-2.0,
  libX11, x264...). `stream/libs2` is a copy without libasound (test only).
- Rockers are handled **only** by `spruce/scripts/buttons_watchdog.sh` (the
  player must not touch volume; an earlier version that also stepped the mixer
  on pad X/Y made the two fight and drive it to 0 = mute).
- One press = 1 level = ~5% raw ≈ 0.8 dB — barely audible for one or two taps;
  hold the rocker and it repeats (0.3 s). Holding DOWN from 90% mutes in ~6 s
  and the first ~8 steps up from mute are near-silent.
- History: level was found at 0 (muted) more than once — check `.vol` and
  `amixer sget 'Soft Volume Master'` before blaming the player.
- **a30-system.json can become 0 bytes under rapid rocker hammering.** Every
  key release runs `jq ".vol=N" $SYSTEM_JSON > $SYSTEM_JSON.tmp && mv` (A30.sh
  `save_volume_to_config_file`, fixed tmp name, no locking). Overlapping writes
  can leave invalid JSON; jq on invalid input prints nothing and still exits 0,
  so the mv installs a 0-byte file, after which `get_volume_level` returns empty
  and volume up/down silently do nothing (`[ -lt 20 ]` errors). Seen live after
  the user spammed the rockers (~6 presses/s). When that file is empty and PyUI
  starts it writes a default: `vol 0, wifi 0` — restore `vol` and set `wifi` to
  1 or Spruce may turn the network off. Fix from here: load JSON with python,
  set vol/wifi, os.replace. Verified: after restore, injected 115 → vol 13 /
  mixer 166, 114 → 12 / 153.
  Normal tapping and holding (0.3 s repeat) are fine.
- **Mitigation in our code (player.py `_VolGuard`):** started in `run()`, a
  daemon thread checks `a30-system.json` every 0.4 s, keeps the last good
  content in `App/YouTubeA30/a30-system.good.json`, and when the file is
  empty/unparseable (or lacks `.vol`) writes it back via a unique tmp +
  `os.replace`; logs `a30-system.json empty/invalid -> restored (repairs=N)`.
  Tested on device: emptying the file while the guard runs → restored within
  1.6 s with vol 13 / wifi 1 intact. Only active during playback (player
  process), not in the PyUI menu.

## Gotchas

- **Rotation**: fb is 480x640 portrait; ytcedar's display_a30 does the 90° CCW
  rotation itself (log: `90 CCW`). User view = `transpose=1` of a raw `fbgrab`.
- **h264 only**: plain `bv*[height<=480][ext=mp4]` picks AV1 (itag 397), which
  ytcedar/Cedar cannot decode (old ffplay 3.2 FPE-crashed on it too). Keep
  `[vcodec^=avc1]`.
- **ytcedar has no https** (no TLS in the FFmpeg 3.2 libs it links; same as
  ffplay was); Spruce's ffmpeg does the fetching.
- **Never put `/mnt/SDCARD/stream/libs` on `LD_LIBRARY_PATH` for yt-dlp**: it
  shadows `libresolv.so.2` / `libnss_files.so.2` → `[Errno -5] No address
  associated with hostname`. Only set it on the ytcedar command line; player.py
  strips LD_* for yt-dlp/ffmpeg.
- **yt-dlp 2026.10.21** is pinned (last release with `requires_python >=3.10`;
  the A30 has 3.10). No JS runtime needed for the visionos formats used; bellard
  quickjs 2025-04-26 builds but its EJS solver fails (`TypeError: not a
  function`, 191 s) — `bin/qjs` is that abandoned experiment.
- **googlevideo 403s**: 2026-12-26: a 3-hour video's URL returned 403 to
  ffmpeg on the device while the same video worked from Box (unresolved).
  2026-12-27 update: the recurring case is client-dependent — URLs minted
  through the **IOS** client answer a *bounded* range (`Range: bytes=0-1023`
  → 206) but 403 ffmpeg's open-ended `Range: bytes=0-` (and sometimes carry
  `rwd=1`); VISIONOS-client URLs usually play but now and then 403 the same
  way. Since 2026-12-27 `yresolve.py` is VISIONOS-only and probes both URLs
  with an open-ended `Range: bytes=0-` before accepting a pair (logs
  `yresolve: VISIONOS URLs refused (403), next attempt`, up to 12 attempts
  then 6 after the watch-page refresh; the yt-dlp worker is the fallback);
  `player.py` still re-resolves once on a failed start (`start failed,
  re-resolving`). Also: when ffmpeg fails to open, ytcedar gets an empty pipe and dies
  with SIGFPE (`ytcedar_rc=-8 ffmpeg_rc=8`) — the player retries the start,
  so it is harmless, just noisy.
- **ffplay 3.2 has no joystick support**; patched (gamepad pause/quit/seek/vol)
  — historical: the app runs ytcedar now and player.py owns the pad; the
  `FFPLAY_NOGAMEPAD=1` guard from that patch is no longer set.
- **Pause via SIGSTOP**: `Popen.poll()` must not be taken as "exited" for a
  stopped child (it is not, without WUNTRACED).
- **Never `sendevent` with args** on this device (stdin-driven helper); write
  `struct input_event` (`llHHi`, 16 bytes) to `/dev/input/eventN` from python
  (`inject3.py` for event3 = full UI, `inject4.py` for event4 = pad only).
- **Driving the UI over SSH**: the user prefers to press buttons himself; when
  automation is needed, read the screen (fbgrab → transpose) before each action
  — the idle clock screen eats the first A press, and blind navigation lands in
  random apps. `kbdtype.py` types on the OSK (layout with ⇪/↑ at col 0).
- Killing a `ffmpeg | ytcedar` subshell leaves orphans — kill PIDs.
- `/tmp` is writable and survives PyUI exit (yt_play.txt, cmd_to_run.sh).
- Device SSH: `root@<A30-ip>` password only; helper
  `~/.hermes/profiles/homelab/cache/scratch/ssh_pw.py <pw> <ip> root '<cmd>'`
  (`SSH_DEADLINE` extends the 60 s cap). Push files via HTTP :8005 serving
  `~/.hermes/profiles/homelab/cache/scratch/a30ship` + device curl; pull with
  base64 (`a30shot.sh` grabs+transposes; shrink big PNGs first).
  SSH may be off after a reboot — avoid rebooting unattended.

## Files

- Device app (self-contained, 17 MB): `/mnt/SDCARD/App/YouTubeA30/`
  - `config.json`, `icon.png`, `youtube_a30.py` — the PyUI app (`pyuiEntry`)
  - `player.py`, `play.sh`, `resume_ui.py` — playback controller + return-to-grid
    helper (STREAM constant = APP_DIR; logs youtube.log / ytmux.log /
    ytcedar.log / youtube-ui.log live here too)
  - `yresolve.py` — direct resolve via the innertube `player` call (urllib;
    no yt-dlp import)
  - `ytworker.py` — warm yt-dlp worker process (JSON lines: ping/search/resolve)
  - `bin/ytcedar` — Cedar VE player (11.3 MB; sources in `ytcedar/`)
  - `lib/` — 15 shared libs: libX11, libXau, libXdmcp, libXext, libXv, libbsd,
    libgcc_s, libsndio, libxcb, libxcb-shape, libxcb-xfixes (the FFmpeg-3.2
    deps carried over from ffplay) + libvdecoder, libVE, libvideoengine,
    libawh264 (CedarX). SDL2/z/png come from `spruce/a30/sdl2`, alsa from the
    system. This device also still has the unused `bin/ffplay`.
  - `yt-dlp` (2026.10.21), `buffering.raw`, `recent.txt` + `recent_channels.txt` (user data),
    `quality.txt` (created by the Quality row: 144/240/360/480, default 480)
- `/mnt/SDCARD/stream/` is **MoonlightA30's directory** (its `launch.sh` uses
  `$DIR/bin/moonlight`, `$DIR/libs` 36 MB bundle, keys, rotate.txt,
  moonlight-apps.json) — do NOT delete. The bundled `libasound.so.2` in its
  `libs/` was renamed `.bundled` for the volume fix; verified moonlight 2.7.1
  still loads and prints usage with the system libasound (only the harmless
  "no version information available" warning).
- Releases: latest is `dist/YouTubeA30-Spruce470-v1.20.zip` (GitHub release
  v1.20: new `bin/ytcedar` — reopens the Cedar decoder on a mid-stream
  picture-size change (Twitch's 256x144 ad slate), time-based silent-stall
  watchdog) — zip root has `App/YouTubeA30/…` + README.md; extract to SD root on
  another A30 (Spruce 4.7.0), reboot. v1.0–v1.3 shipped ffplay; v1.4 shipped
  ytcedar v1 (stuttered — superseded); v1.5+ has the threaded ytcedar. v1.8
  was the first with the two 2026-12-26 ytcedar fixes; v1.9/1.10 shorten the
  stall detect to 0.8 s and add the silent-stall (no frames) watchdog; v1.11
  adds the home-list Quality picker (144p-480p); v1.12 docs; v1.13 NEON draw
  path (`display_present_nv21`) + restart at position on ytcedar exit 4;
  v1.14 direct search/resolve (`yresolve.py`, warm `ytworker.py`); v1.15
  channel search + Twitch-style grid rows; v1.16 `Recent searches:` /
  `Recent channels:` sections; v1.17 new `bin/ytcedar` (valid picture
  rectangle — no green/smeared right edge at 144p/240p); v1.18 docs only;
  v1.19 `yresolve.py` VISIONOS-only + open-ended Range URL probe (no more
  IOS-client 403 bounces); v1.20 new `bin/ytcedar` (SPS reopen on a mid-stream
  picture-size change, time-based stall watchdog). Install from v1.5 or later.
- Build host Cybertron: container `mlbuild` (`podman exec mlbuild …`).
  ytcedar: source `~/build/moonlight-a30/src/ytcedar/` (build command in
  `ytcedar/README.md`), out `~/build/moonlight-a30/out/bin/ytcedar`, built
  against the static FFmpeg 3.2.18 libs at `/tmp/ffmpeg-3.2.18` in the
  container. Old ffplay: source `/tmp/ffmpeg-3.2.18`, patches
  `~/build/moonlight-a30/src/patch_ffjoy*.py`, out `…/out/bin/ffplay` (sha256
  7614b33aa4f3…).

## ytcedar fixes (2026-12-26)

Found while hacking a Twitch app (`dirtyjobs/a30-twitch`) on the same player.
Both bugs were in ytcedar's shared code and fixed here:

- **640x480 SIGBUS (commit 3343e1a).** `display_a30.c`'s `stage` buffer was
  `calloc`'d (8-byte aligned on armhf) but FFmpeg 3.2's NEON NV21->BGRA
  converter stores rows with `vst4.8 ... [r2:0x80]` (16-byte alignment hint),
  so a 640x480 H.264 video could trap `BUS_ADRALN` in `ff_nv21_to_bgra_neon`
  on the first frame (852x480 videos passed by allocator luck). Fix:
  `posix_memalign(..., 32, ...)` for `stage`.
- **Cedar input stall (commit 504f69c).** When the H.264 stream's SPS changes
  mid-TS (Twitch ad-break slate), Cedar VE can stop consuming packets for
  good: `cedar_send` returns -1 ("input buffer full") forever while audio
  plays on. ytcedar now exits 4 after 200 consecutive send failures (or 0.8 s
  once 10 failures have accumulated; packets arrive at frame rate, so 200
  alone was ~7 s), log `ytcedar: video stalled, requesting restart`, instead
  of looping; the per-packet "stream buffer full" log is gone. A second,
  silent variant keeps ACCEPTING packets with no pictures until the 8 MB VE
  input buffer fills (~43 s measured); a watchdog now also exits 4 when 60
  packets arrive without a decoded frame (~2 s, pause-safe, log `no video
  frames for 60 packets`). YouTube has no mid-stream discontinuities, so the
  YouTube app just ends playback on rc=4.

At the time the rebuilt binary was sha256
`96bca74d06db94d6710dd52905c95f80aaf3cd796302deddbd0cda5076824ccb` (later
rebuilds superseded it — `bin/ytcedar` was sha256 `8f0e09e2…` until
2026-12-31, now `bde7acc1…`, see the 2026-12-31 section below; it sits in both
`App/YouTubeA30/bin/ytcedar` and `App/TwitchA30/bin/ytcedar`).

## 2026-12-27: NEON draw path; restart on stall; prof switch

- Profiling (`YTCEDAR_PROF=1`, thread CPU) at 480p in: old `cedar_convert`
  took 28 ms/frame — sws_scale NV21→BGRA 18.8, ConvertPixelFormat 2.9,
  compose 1.1, scalar tile blit 4.9 — against a 33 ms 30 fps budget, and only
  **38 of 100** decoded frames were presented (5/100 at 1080p in). Late frames
  also paid the full conversion. That was the real cause of the ~64–87% CPU.
- New `display_present_nv21()` (display_a30.c): NEON NV21→BGRA, nearest scale
  to the video rect, 90° CCW rotation folded into the store order, direct into
  the fb page in 64-row bands; letterbox painted once per geometry change.
  Replaces sws + stage + compose + blit; `cedar_discard()` skips late frames
  entirely; conv_buf reused (no per-frame malloc).
- Result (same clip, freq-normalized to 1344 MHz): **22.6 → 9.9 ms CPU per
  frame**, **38/100 → 100/100 frames presented** (at the real ~648 MHz too).
  Build needs `-mfpu=neon -mfloat-abi=hard` (see ytcedar/README.md).
- `player.py`: a ytcedar exit 4 during playback now restarts at the current
  position instead of ending the video (bounded 6 restarts, budget resets
  after 30 s clean) — previously "YouTube has no mid-stream discontinuities,
  so the YouTube app just ends playback on rc=4" was the behaviour.
  Verified end-to-end: `decoder stall: restarting at 9s (2)` → resumed.
- `prof.c`/`prof.h` added to the build (dormant unless `YTCEDAR_PROF=1`).
- Backup of the previous binary on the device: `/mnt/SDCARD/.bench/ytcedar.old`.

## 2026-12-27: direct YouTube resolve/search (released as v1.14)

- **Search** (`youtube_a30.py` `_search` → `_direct_search`): POST
  `youtubei/v1/search` (WEB client, Chrome UA) through Spruce's curl, walk
  `videoRenderer` for id/title/channel/duration. Measured **~1.1 s** vs
  **14.6 s** for `yt-dlp --flat-playlist -J ytsearch12:...`; three calls in a
  row all returned 21 rows. Response holds ~20 results → page 2
  (`count > 20`) falls back to yt-dlp.
- **Resolve** (`_resolve` → `_direct_resolve` → `yresolve.py <vid> <cap>`):
  innertube `player` with the VISIONOS/IOS clients (the same JS-less client
  yt-dlp uses here), picking H.264/mp4 ≤ cap + m4a. ~1.4–3 s when it goes
  through. `player.py resolve_urls` uses it too before the yt-dlp re-resolve.
- **Bot check is real and probabilistic** (measured on the device):
  - a fresh player call without a session is refused 100% ("Sign in to
    confirm you're not a bot") — a session from `sw.js_data` (0.3 s, 3 KB)
    or the 1.3 MB watch page is required;
  - with one session, retrying the call (first VISIONOS, then IOS, same
    cookies) succeeded 6/6 trials in 0.4–2.2 s (1–5 attempts); a fresh
    session per attempt succeeded 0/24;
  - curl's TLS stack never got through (0/20) — urllib/OpenSSL does, hence
    the separate `yresolve.py` (Python + urllib, no yt-dlp import);
  - after heavy probing from this IP even yt-dlp's default client chain hit
    "Sign in to confirm you're not a bot" (forcing
    `youtube:player_client=visionos` got URLs in 20 s), so the fallback must
    stay yt-dlp and be retried by the re-resolve path.
- **Warm yt-dlp worker** (`ytworker.py`): the zipapp imports straight from
  its path (`sys.path.insert(0, ".../yt-dlp")`, 7.1 s) so a long-lived
  process imports yt_dlp once when the app opens (`_worker_preload()` in
  `run()`), then answers JSON lines: ping 7.2 s (the import), search 8.8 s,
  resolve 7.0-7.7 s (client retries: default → `visionos` → `visionos,ios`
  on the bot check). `_search`/`_resolve` use direct → worker → one-shot
  yt-dlp subprocess. Integration test through the real `youtube_a30` module
  (PyUI imports stubbed): `_search` 0.97 s, `_resolve` 1.57 s (direct),
  next `_resolve` 5.5 s (worker).
- Device state: `yresolve.py`, `ytworker.py`, patched
  `youtube_a30.py`/`player.py` installed in /mnt/SDCARD/App/YouTubeA30
  (v1.13 backups in /mnt/SDCARD/.bench/yt_*.v113). Released as v1.14.

## 2026-12-27: channel search + Twitch-style grid rows

- Home rows: `Search...`, `Search channels...`, `Quality: ...` + recents;
  since v1.16 two sections: `Recent searches:` (recent.txt) and
  `Recent channels:` (recent_channels.txt, saved when a channel search
  succeeds), both max 5 newest-first, headers skipped by `_step`.
- Channel search = innertube `search` with `params: EgIQAg==` (channel
  filter) via curl, 0.5-0.7 s, 20 channels (`_channel_search`): channelRenderer
  channelId + title; `videoCountText` = "15.8M subscribers",
  `subscriberCountText` = "@LofiGirl" (fields as returned, subs first).
  Channel list = plain list_screen rows `Name · 15.8M subscribers`.
- A on a channel -> `_channel_videos(cid, token)` = innertube `browse`
  (`browseId` + `params: EgZ2aWRlb3PyBgQKAjoA` Videos tab) or `continuation`
  token. Videos are `lockupViewModel` cards now (VideoRenderer is gone from
  this surface; kept as fallback): contentId, contentType
  LOCKUP_CONTENT_TYPE_VIDEO, lockupMetadataViewModel.title.content,
  metadataParts "781K views" / "12 days ago", duration from
  thumbnailBadgeViewModel.text ("1:05:48"). Row sub = `views · age · dur`.
- Cursor: `_grid_token(data)` = last continuationItemRenderer token inside
  `richGridRenderer.contents` (page 1) or
  `onResponseReceivedActions.appendContinuationItemsAction.continuationItems`
  (later); a token picked from elsewhere in the tree returned an empty page.
  Probe: Lofi Girl 30/page, 0.46-0.80 s per page, 4 pages + 8 (cursor None).
- Grid row layout now matches the Twitch app (v1.10 fix): block = 1-line
  24 px title + 18 px DESCRIPTIVE_LIST_DESCRIPTION sub line, limited to
  ROW_H-8 and centred; sub/placeholder colour `_dim(LIST, 0.72)`.
- Resume json gained `src` ("search"/"chan"), `cid`, `cursor`; old files
  default to search, a chan resume without cid is rejected. `run()`'s grid
  loop calls `more_fn(nxt) -> (rows, has_more)`; channel mode pages with the
  cursor and hides the More row when the cursor is gone.
- Note: the local ~/Projects/a30-youtube on Box is NOT a git repo; commits are
  made in cybertron:~/a30repo-sync2 (sync the tree over, then commit/push
  there).

## 2026-12-27: valid picture rectangle (green right edge fix)

- Bug: 160p on Twitch (284x160) showed a smeared right edge, YouTube 240p
  (426x240) a solid green line on the right. Cause: the VE returns padded
  pictures — probe: `cedar: picture 288x160` for 284x160, `448x256` for
  426x240, `864x480` for 852/854x480, `640x384` for 640x360 — with the real
  size in `nRightOffset`/`nBottomOffset`; the padding is green `[0,136,0]`
  (dumped NV21 frames of tw_160/yt_240), and the display used the padded
  width. Height was already clamped (`sh = d->height`), which is why only the
  right edge showed.
- Fix: `cedar_convert` still converts the padded picture (`out.nWidth/nHeight
  = padded`, stride = align16(padded w)) but presents `w = nRightOffset`,
  `h = nBottomOffset` to `display_present_nv21`. Logs
  `cedar: picture 284x160 padded 288x160 stride 288 (crop l0 r284 t0 b160)`
  once per geometry.
- Verified on device with the bench clips; 480p CPU 8.8 ms/frame @1344 vs
  9.2 before. New binary md5 bf052c3f… / sha256 8f0e09e2… installed to both
  apps' bin/ytcedar (old kept as /mnt/SDCARD/.bench/ytcedar.prev).

## Open

- Buffering frame only shown while restarting; no progress bar.
- Volume OSD: REMOVED 2026-12-25 (user request). The player no longer reads
  event3 / paints a bar / freezes ffplay on rocker presses — rockers go only
  through Spruce's watchdog again, silently. The old code froze ffplay ~0.8 s
  per press (SIGSTOP while drawing rows 36..603, cols 396..444 = user bottom
  strip; user_col = 639 - fb_row).
  Rocker steps stay Spruce's (1 level = 5% = ~0.8 dB); hold repeats at 0.3 s.
  Verified single-tap UP works: level 12 -> 13 (mixer 153 -> 166).
  CAUTION rapid tapping (~4+/s) repeatedly corrupted /mnt/SDCARD/Saves/a30-system.json
  (save_volume_to_config_file race, see Volume) and then volume behaves
  erratically: levels jumping to 0 / ignoring presses / 0-spam in spruce.log;
  repair by rewriting the json (python, vol + wifi) and amixer set.
- One video (N3yVt7nzQKg) keeps producing 403-ish URLs on the app's first
  resolve; player re-resolve fixes it (log: `start failed, re-resolving`).
- Long-video 403 (see Gotchas).
- Idle shutdown during long playback: long_task.sh is used; untested for 40+ min.
- Package as a release: DONE (GitHub releases up to v1.17); repo public since
  2026-12-25.
- Upstream: report the a30-system.json clobbering race to spruceOS.
- Memory bank `homelab/miyoo-a30.md` needs refreshing (edit on Box + sync.sh).

## Repo facts

- Public repo `github.com/dirtyjobs/a30-youtube`; commit identity
  `dirtyjobs <dirtyjobs@users.noreply.github.com>` (per-commit, set on Cybertron,
  `gh` auth lives there).

## 2026-12-31: mid-stream SPS change → decoder reopen; time-based watchdog (v1.20)

Triggered by Twitch on the A30 (a30-twitch): the 360p30 rendition's ad slate
(256x144, Main@L1.2, `pic_order_cnt_type=0`, 4 refs, B-slices) is spliced
inline into the channel TS, mid-segment, with its own SPS. ytcedar opened the
VE decoder at the session's first geometry and never re-inited, so the VE went
silent at the splice (`no video frames for 60 packets`, rc=4).

- `ytcedar/ytcedar.c`: minimal H.264 SPS geometry parser (`sps_size` /
  `au_sps_size`, Main/High without scaling lists). When an AU's SPS reports a
  different picture size than the open decoder, close and reopen the cedar
  decoder at the new size, `display_set_video()`, re-anchor the clock — log
  `ytcedar: video 480x360 -> 256x144, reopening decoder`.
- Silent-stall watchdog: `pkts_since_pic >= 60` **and** 4 s wall time since
  the last picture. The packet count alone false-tripped when the VE lagged a
  burst of fed packets (seen on good content with local files and HLS bursts).
  The stall line now carries `cedar_state()` (`valid/empty/total/sdata/
  sframe/last_r`, from `video_cedar.c`).
- New binary sha256 `bde7acc1a699dca06a25f7eeebf39c484d078fab6ec612bb66553a63849deded`
  (installed in `App/YouTubeA30/bin/ytcedar` + `App/TwitchA30/bin/ytcedar`).
  Device tests: 480x360→256x144 clip 3/3 rc=0 with the reopen, slate-only clip
  2/2 rc=0, 100 s live pipe clean; Twitch 12 s 480x360 capture 3/3.
- Build: cybertron container `mlbuild`, `/src/ytcedar`, now scripted as
  `~/build/moonlight-a30/build_ytcedar.sh` (source of truth: Box
  `~/Projects/a30-youtube/ytcedar`, synced to `~/a30repo-sync2` for commits).
