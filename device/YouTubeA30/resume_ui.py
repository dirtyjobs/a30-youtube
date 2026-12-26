#!/usr/bin/env python3
"""Presses A on PyUI's Apps menu as soon as the menu is actually on screen.

Started detached by player.py when playback ends (or fails): PyUI restarts on
the Apps menu with YouTube still the selected entry; a single A opens it and
youtube_a30.run() picks up /tmp/yt_resume.json to show the last results grid
again (thumbnails come straight from the cache). Stops as soon as the app
writes /tmp/yt_opened (done at the top of run()).

Readiness: the framebuffer is blanked before PyUI starts, so the first frame
PyUI paints (non-black /dev/fb0) means the menu is about to come up — press A
shortly after that instead of waiting a fixed time, and retry quickly if the
press lands while PyUI is still loading."""

import os
import struct
import time

EV3 = "/dev/input/event3"
KEY_A = 57
MARKER = "/tmp/yt_opened"
FB = "/dev/fb0"
LOG = "/mnt/SDCARD/App/YouTubeA30/youtube.log"


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write("%s resume: %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


def mainui_running():
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open("/proc/%s/cmdline" % p, "rb") as f:
                    if b"MainUI" in f.read():
                        return True
            except OSError:
                pass
    return False


def fb_drawn():
    """True once anything is painted on the framebuffer (PyUI's first frame)."""
    try:
        fd = os.open(FB, os.O_RDONLY)
        try:
            data = os.pread(fd, 480 * 160 * 4, 480 * 200 * 4)
        finally:
            os.close(fd)
        return any(data)
    except OSError:
        return False


def press_a():
    down = struct.pack("llHHi", 0, 0, 1, KEY_A, 1)
    sync = struct.pack("llHHi", 0, 0, 0, 0, 0)
    up = struct.pack("llHHi", 0, 0, 1, KEY_A, 0)
    fd = os.open(EV3, os.O_WRONLY)
    try:
        os.write(fd, down)
        os.write(fd, sync)
        time.sleep(0.08)
        os.write(fd, up)
        os.write(fd, sync)
    finally:
        os.close(fd)


def main():
    try:
        os.remove(MARKER)
    except OSError:
        pass
    t0 = time.monotonic()
    # wait until PyUI's process is back
    while time.monotonic() - t0 < 40:
        if mainui_running():
            break
        time.sleep(0.15)
    else:
        log("no MainUI appeared")
        return
    t_proc = time.monotonic()
    # wait for the first painted frame (PyUI draws over a blanked framebuffer)
    while time.monotonic() - t_proc < 25:
        if fb_drawn():
            break
        time.sleep(0.12)
    time.sleep(0.35)
    for i in range(12):
        if os.path.exists(MARKER):
            log("app opened on try %d, %.1fs after MainUI" % (i + 1, time.monotonic() - t_proc))
            return
        press_a()
        for _ in range(10):
            time.sleep(0.1)
            if os.path.exists(MARKER):
                log("app opened on try %d, %.1fs after MainUI" % (i + 1, time.monotonic() - t_proc))
                return
    log("app did not open after 12 tries")


if __name__ == "__main__":
    main()
