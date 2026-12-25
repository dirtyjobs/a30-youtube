#!/usr/bin/env python3
"""Guard the A30 gamepad block in ffplay with FFPLAY_NOGAMEPAD (player.py owns the pad)."""
p = "/tmp/ffmpeg-3.2.18/ffplay.c"
s = open(p).read()
old = """    SDL_GameControllerEventState(SDL_ENABLE);
    {
        int nj;"""
new = """    if (getenv("FFPLAY_NOGAMEPAD")) {
        av_log(NULL, AV_LOG_INFO, "A30: gamepad handling disabled by FFPLAY_NOGAMEPAD\\n");
    } else {
    SDL_GameControllerEventState(SDL_ENABLE);
    {
        int nj;"""
assert s.count(old) == 1, "block start not found"
s = s.replace(old, new)
old2 = """        if (!gamepad)
            av_log(NULL, AV_LOG_WARNING, "A30: no game controller found\\n");
    }
"""
new2 = """        if (!gamepad)
            av_log(NULL, AV_LOG_WARNING, "A30: no game controller found\\n");
    }
    }
"""
assert s.count(old2) == 1, "block end not found"
s = s.replace(old2, new2)
open(p, "w").write(s)
print("PATCH_NOGAMEPAD_OK")
