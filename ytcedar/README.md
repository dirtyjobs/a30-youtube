# ytcedar — Cedar VE playback engine for the YouTube A30 app

`ytcedar` reads one MPEG-TS (H.264 + AAC) from stdin — the same pipe
Spruce's `ffmpeg` has always fed to ffplay — and decodes H.264 on the
Allwinner **Cedar VE** (`/dev/cedar_dev` via CedarX `libvdecoder`, `libVE`,
`libvideoengine`, `libawh264`), drawing straight to `/dev/fb0` with the A30's
90° rotation, with AAC decoded by libavcodec and played through SDL2/ALSA.
`player.py` still owns the pad (pause = SIGSTOP, seek = restart with a new
`-ss`, quit = SIGTERM), so nothing else in the app changes.

## Provenance / licence

Taken from **Zandengoff's [MiniFin-a30](https://github.com/Zandengoff/MiniFin-a30) repo**
(their `player/` dir), GPL-2.0-or-later — thanks for working out the A30 pieces:

- `video_cedar.c`, `video_cedar.h` — Cedar decoder wrapper (one change here:
  `cedar_send` submits each packet directly, because the YouTube H.264 streams
  carry no AUD NALs to split access units on)
- `display_a30.c`, `display.h`, `font.h`, `osd.h` — CPU compositor + 90° CCW
  rotation to the 480×640 framebuffer
- `audio_a30.c`, `audio.h` — SDL2/ALSA queue output
- `log.c`, `log.h`
- `cedar/include/` — Allwinner CedarX headers; the `.so` libraries are
  Allwinner vendor binaries (shipped in the release zip, `App/YouTubeA30/lib/`)

Ours: `ytcedar.c` — a reader thread demuxing stdin (libavformat 3.2, the same
FFmpeg the old ffplay build used) into bounded video/audio packet queues, an
audio thread (AAC via libavcodec 3.2 → swresample → SDL queue, so sound never
waits on video) and a main thread that feeds Cedar and presents frames against
the audio clock; graceful SIGTERM. (v1 was a single loop — it starved audio
during video waits and stuttered; the threads landed in v1.5.)

## Build

Built in the `mlbuild` container (armv7l gcc 6.3) against the static FFmpeg
3.2.18 libs from the old ffplay build and SDL2 headers:

```sh
gcc -O2 -mfpu=neon -mfloat-abi=hard -D_GNU_SOURCE -I. -Icedar/include \
    -I/tmp/ffmpeg-3.2.18 -I/usr/include/SDL2 \
    ytcedar.c video_cedar.c display_a30.c audio_a30.c log.c prof.c \
    /tmp/ffmpeg-3.2.18/libavformat/libavformat.a \
    /tmp/ffmpeg-3.2.18/libavcodec/libavcodec.a \
    /tmp/ffmpeg-3.2.18/libavutil/libavutil.a \
    /tmp/ffmpeg-3.2.18/libswscale/libswscale.a \
    /tmp/ffmpeg-3.2.18/libswresample/libswresample.a \
    -Lcedar/lib -lvdecoder -lVE -lvideoengine -lawh264 \
    -lSDL2 -lm -lpthread -ldl -lz -o ytcedar
```

Needs at runtime: the `lib/` dir on LD_LIBRARY_PATH (Cedar `.so` + X/xcb libs),
`spruce/a30/sdl2` for SDL2, `/dev/cedar_dev` (root).

`-mfpu=neon -mfloat-abi=hard` matters: Debian gcc 6.3 armhf defaults to
VFPv3-D16 without NEON, and the draw path is `__ARM_NEON`-gated — without the
flag it silently compiles the scalar fallback.

## Draw path (since 2026-12-27)

`display_present_nv21()` converts the VE's NV21 picture straight into the
framebuffer page: one NEON NV21→BGRA kernel (BT.601 limited range; 1.164·(Y−16)
applied as (Y−16) + 42/256·(Y−16) because 298·(Y−16) overflows int16),
nearest-neighbour scaling to the video rect from precomputed column/row maps,
90° CCW rotation folded into the store order (64-row bands, one 32-byte chunk
per fb row per band), letterbox painted only when the geometry changes, one
pan ioctl. It replaces the sws_scale → BGRA stage → compose → scalar
tile-rotate chain. Late frames are dropped with `cedar_discard()` without any
conversion, and the MB32→NV21 buffer is reused across frames.

The VE pads pictures to 16x16 macroblocks and puts the real size in
`nRightOffset`/`nBottomOffset` (284x160 arrives as a 288x160 picture, 426x240
as 448x256); the padding is green garbage, not edge replication. `cedar_convert`
converts the padded picture (that is what the MB32 buffer holds, stride =
padded width) but hands `display_present_nv21` only the valid rectangle, so
scaled rows/columns never read the padding. `cedar: picture WxH padded PWxPH`
is logged once per geometry.

`YTCEDAR_PROF=1` prints a per-100-frame breakdown to stderr
(`PROF live recv=.. presented=.. ms/recv: convert=(cvtfmt= ..) ...`, thread
CPU clock), which is how the numbers below were taken.

## Mid-stream SPS change + watchdog (2026-12-31)

Twitch splices its 256x144 ad slate (Main@L1.2, `pic_order_cnt_type=0`, 4
refs, B-slices) inline into the channel TS, mid-segment, with its own SPS.
`ytcedar.c` now parses each AU's SPS (`sps_size`/`au_sps_size`, minimal Main
/ High without scaling lists) and, when the picture size differs from the open
decoder, closes and reopens the Cedar decoder at the new size and calls
`display_set_video()` — log line `ytcedar: video 480x360 -> 256x144, reopening
decoder`. `cedar_state()` (video_cedar.c) returns a one-line decoder snapshot
(`valid/empty/total/sdata/sframe/last_r`) used in the stall diagnostics.

The silent-stall watchdog is now time-based: `pkts_since_pic >= 60` **and**
4 s wall-clock since the last picture (packet count alone fired whenever the
VE lagged a burst of fed packets). Build script on cybertron:
`~/build/moonlight-a30/build_ytcedar.sh`; installed binary sha256
`bde7acc1a699dca06a25f7eeebf39c484d078fab6ec612bb66553a63849deded`.

## Measured on the A30 (one core = 100%, frequency-normalized to 1344 MHz)

| path (854×480@30 in → 640×360) | CPU per frame | frames presented |
|---|---|---|
| ytcedar old draw path (sws + compose + blit) | 22.6 ms | 38/100 |
| ytcedar new draw path (`display_present_nv21`) | 9.9 ms | 100/100 |
| ffplay 3.2 software decode (video only, `-an`) | ~162% of a core | — |

Old breakdown at 480p (thread CPU, 648 MHz): sws_scale 18.8 ms,
ConvertPixelFormat 2.9, compose 1.1, blit 4.9. Remaining largest item at
1080p input: ConvertPixelFormat (17 ms at 648 MHz). The device governor is
`conservative` (~648 MHz under load, 1344 max) and its sysfs knobs are not
writable, so the comparison normalizes by measured average frequency.
