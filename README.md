# YouTube for the Miyoo A30 (Spruce 4.7.0)

Native Spruce YouTube app: PyUI front end (on-screen keyboard search,
`yt-dlp ytsearch` results) + armhf **ffplay** (FFmpeg 3.2.18 for Spruce's Mali
SDL2 / ALSA). Search terms only, no Google login, caps at 480p H.264/AAC.

Status: working on the device (2026-12-25) — launch from the Apps menu, search,
pick a result, video plays full screen with sound; B returns to the menu.

Pieces:
- `device/YouTubeA30/` — the Spruce app (`config.json`, `youtube_a30.py`,
  `play.sh`, `icon.png`). Runs inside PyUI (`pyuiEntry`) and hands the chosen
  video to `play.sh` through `/tmp/cmd_to_run.sh`.
- `patches/ffplay-gamepad.py` — adds gamepad control (A pause, B quit, X/Y
  volume, D-pad/L1/R1 seek) to FFmpeg 3.2.18's ffplay; needed because the A30
  has no keyboard and stock ffplay ignores joysticks.
- `/mnt/SDCARD/stream/bin/ffplay` — patched FFmpeg 3.2.18 ffplay.
- `/mnt/SDCARD/stream/yt-dlp` — yt-dlp **2026.10.21** (last release supporting
  the device's Python 3.10).
- Spruce's own static `ffmpeg` muxes the resolved video + audio URLs to
  MPEG-TS on stdout; ffplay renders it from stdin with the rotation filter.

See `HANDOFF.md` for the design, verified behaviour and the gotchas.

Related: https://github.com/dirtyjobs/moonlight-a30 (the armhf build toolchain
and device packaging this project reuses).
