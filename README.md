# YouTube for the Miyoo A30 (Spruce 4.7.0)

Native Spruce YouTube app in progress: PyUI-native front end (d-pad search with
PyUI's on-screen keyboard, `yt-dlp ytsearch` results list) + armhf ffplay built
from FFmpeg 3.2.18 for Spruce's Mali SDL2.

Status: scaffolding — device is currently off; ffplay build running on the
build host.

Planned pieces:
- PyUI-native app (`pyuiEntry`) using PyUI's OSK + list menus
- yt-dlp (python zipapp) on the A30's Python 3.10
- static armhf ffplay (SDL2 video + ALSA audio)
- No Google login; search via yt-dlp ytsearch; caps at 480p H.264/AAC

Related: https://github.com/dirtyjobs/moonlight-a30 (the armhf build toolchain
and device packaging this project reuses).
