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
gcc -O2 -D_GNU_SOURCE -I. -Icedar/include -I/tmp/ffmpeg-3.2.18 -I/usr/include/SDL2 \
    ytcedar.c video_cedar.c display_a30.c audio_a30.c log.c \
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

## Measured on the A30 (same 854×480 video, one core = 100%)

| player | CPU |
|---|---|
| ffplay 3.2 software decode (video only, `-an`) | ~162% |
| ytcedar (Cedar decode + audio + fb0 rotate), 854×480 test clip | ~64% |
| ytcedar, 854×480 (another video, threaded build) | ~87% |
