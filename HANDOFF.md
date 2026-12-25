# HANDOFF — a30-youtube

_Last updated 2026-12-25. Device was off at hand-off time._

## What this is

A native Spruce YouTube app for the **Miyoo A30 on Spruce 4.7.0**: PyUI-native front end
(d-pad search with PyUI's on-screen keyboard, `yt-dlp ytsearch` results list) + armhf
**ffplay** built for Spruce's Mali SDL2. Targets 480p H.264/AAC max (software decode; the
A33 software-decodes 640x480@30 at ~65% of one core, proven by the moonlight work).

Prior art considered and rejected in favour of building our own: **PocketStream**
(https://github.com/IC-0n417/PocketStream, MIT, Go armv7) is a YouTube client for the
Miyoo Mini Plus on **OnionOS** — different board/GUI, explicitly doesn't support the A30;
it would need a port. There is also an FFplay port for the Miyoo Mini family
(Producdevity/MiyooMini-Ports) — the player half only. Nothing YouTube-related exists for
the A30 yet.

Related repo / toolchain: https://github.com/dirtyjobs/moonlight-a30 (public) — same
container, libs and device packaging patterns.

## Current state (2026-12-25)

Done:
- Repo created (private): `github.com/dirtyjobs/a30-youtube`.
- **ffplay built** on Cybertron in the armhf stretch container from FFmpeg 3.2.18:
  - binary: `cybertron:~/build/moonlight-a30/out/bin/ffplay` (11.7 MB, static ffmpeg
    libs, dynamic SDL2/ALSA; needs GLIBC ≤ 2.17 only so fine on the device's 2.23).
  - build script: `cybertron:~/build/moonlight-a30/src/ffplay_build.sh`
    (`/src/ffplay_build.sh` in container `mlbuild`); logs `/tmp/ffconf.log`,
    `/tmp/ffmake.log` in the container.
  - 3 extra runtime libs copied into `~/build/moonlight-a30/out/libs/`:
    `libXv.so.1`, `libxcb-shape.so.0`, `libxcb-xfixes.so.0` (everything else ffplay
    needs is already in the moonlight libs bundle).
- Container `mlbuild` is running on Cybertron (stretch, `/src` = `~/build/moonlight-a30/src`,
  `/out` = `.../out`).

Not yet done (nothing is on the device yet):
- ffplay + the 3 new libs not shipped to the A30.
- **yt-dlp not installed** on the device.
- No app code written yet.
- No playback test, no ytsearch test.

## Design decisions (settled with the user)

- **Search, not URLs**: the user types search terms on the A30; no URL pasting. Use
  PyUI's own on-screen keyboard (`App/PyUI/main-ui/display/on_screen_keyboard.py`,
  `OnScreenKeyboard().get_input(title_text, starting_text="")` — d-pad QWERTY, returns
  text).
- **PyUI-native app**: `pyuiEntry` Python app running inside PyUI's process (like
  Cheevos) so it gets Display/Controller/Theme/OSK for free. PyUI docs on device:
  `/mnt/SDCARD/App/PyUI/docs/apps_in_pyui_readme.txt`; source `/mnt/SDCARD/App/PyUI/main-ui/`.
- **Results**: `yt-dlp "ytsearch12:<terms>" --flat-playlist -J` → titles/channels/durations/id;
  optional thumbnails `https://i.ytimg.com/vi/<id>/mqdefault.jpg`.
- **Playback**: ffplay with Spruce's SDL2 (`/mnt/SDCARD/spruce/a30/sdl2`) + `stream/libs`
  bundle, ALSA audio (real ALSA works when launched from the Apps menu — PyUI exits first).
- **Open design question — how the PyUI-native app hands off to ffplay**: an app running
  inside PyUI cannot draw a fullscreen video while PyUI keeps painting the framebuffer
  (flicker seen during moonlight testing). The normal Spruce flow is: PyUI writes
  `/tmp/cmd_to_run.sh` and exits → `principal.sh` runs it → PyUI restarts afterwards.
  Need to find the supported way for a pyuiEntry app to trigger that (look at how
  Cheevos / other in-PyUI apps launch outside apps, or have the PyUI app write the
  selected video id to a file and provide a `launch` script in config.json that plays
  it). Check `App/PyUI/main-ui/apps/native_app.py`, `script_app.py`, and the launch
  command PyUI writes into `/tmp/cmd_to_run.sh`.

## Device / environment facts

- A30: `root@192.168.0.180` (dropbear, password-only, user has the password), Spruce
  4.7.0, glibc 2.23 armhf, kernel 3.4.39, 512 MB RAM, 480×640 portrait panel,
  RTL8188FU 2.4 GHz Wi-Fi. Details: memorybanks `homelab/miyoo-a30.md`.
- **Device power quirk**: with the charger plugged in it sits on red LED and ignores
  power button — unplug then hold POWER. Device idle-powers-off quickly in menus.
- Device time is fine; it syncs via NTP at boot when Wi-Fi is up.
- Spruce environment: rootfs read-only squashfs; `/mnt/SDCARD` writable; SSH
  password-only (no authorized_keys possible); no `python3` in PATH under SSH →
  use `/mnt/SDCARD/spruce/bin/python/bin/python3.10` (has pip; `SSL_CERT_FILE`
  is set by Spruce). No `nohup`, `timeout`, `pkill`, `python3` applets/binaries
  in PATH over SSH — use `ps | grep` + `kill`, and the full python path.
- `/mnt/SDCARD/stream/` already holds the moonlight bundle: `bin/moonlight`,
  `libs/` (128 .so now incl. the 3 new ones), `keys/`, `alsa-null.conf`,
  `app.txt`, `rotate.txt`. Reuse its `libs/` for ffplay.
- Spruce app layout: `/mnt/SDCARD/App/<Name>/config.json` + `launch.sh` (+ icon.png);
  app runs after PyUI exits; log to a file on the card for debugging since
  stdout is `/dev/null` in `principal.sh`.
- SSH helper used from Box: `~/.hermes/profiles/homelab/cache/scratch/ssh_pw.py`
  (pty password helper; `SSH_PTY=1` for a remote pty so stdout is line-buffered).
- HTTP transfer trick to the device: serve a dir on Box with
  `python3 -m http.server 8005 --bind 0.0.0.0`, fetch on the A30 with
  `/mnt/SDCARD/spruce/bin/curl -o <file> http://<box>:8005/<file>`.

## Next steps

1. When the A30 is on (Wi-Fi + SSH):
   - Ship `ffplay` + the 3 new libs to `/mnt/SDCARD/stream/` (tar over the HTTP
     server, or `scp`-style via FTP/HTTP; remember FAT32 has no symlinks — use
     plain files, the out/libs copies are already dereferenced).
   - Smoke test: `cd /mnt/SDCARD/stream/bin && LD_LIBRARY_PATH=/mnt/SDCARD/spruce/a30/sdl2:/mnt/SDCARD/stream/libs ./ffplay -version`.
     Then a real playback test (need a small mp4 — could download one with yt-dlp
     on Box and push it, or generate with ffmpeg; note ffplay fullscreen flags:
     `-autoexit`, `-x 640 -y 480`; rotation like moonlight's rotate 90 may be needed:
     check whether ffplay/SDL2 rotates via DISPLAY_ROTATION or needs `-vf transpose`
     / a window-rotation trick — the A30 panel is portrait 480×640; moonlight patch
     handled rotation itself).
2. yt-dlp: download the universal zipapp (`yt-dlp` release, Python ≥3.9 compatible) to
   `/mnt/SDCARD/stream/yt-dlp`, test with the device's python 3.10:
   `--version`, `--dump-single-json "ytsearch3:retro gaming" --flat-playlist`,
   and stream URL extraction (watch for the JS-runtime requirement of recent yt-dlp;
   may need `--extractor-args` or a bundled JS runtime — test early).
3. Read PyUI's in-process app API on the device and write the app:
   - `App/YouTubeA30/config.json` (`"pyuiEntry": "<module>:run"`, label, icon, description,
     devices:["MIYOO_A30"]) and the Python module in the app dir.
   - Menu: search (OSK) / recent searches / queue; results list with title/channel/duration.
   - Pick → hand off to ffplay (see open design question above) at ≤480p H.264/AAC.
4. Package as a release in this repo (like moonlight-a30): zip with `stream/ffplay`? or
   expect moonlight bundle; README with Spruce 4.7.0 requirement.

## Repo facts

- Private repo: `github.com/dirtyjobs/a30-youtube` (make public when ready).
- Git identity used for commits: `dirtyjobs <dirtyjobs@users.noreply.github.com>`
  (set per-commit, no global config on Cybertron); remote is SSH, `gh` auth lives on Cybertron.
- Memory-bank sync: edit only on Box, `~/scripts/memorybanks/sync.sh`.
