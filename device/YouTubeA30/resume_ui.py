#!/usr/bin/env python3
"""Presses A on PyUI's Apps menu once the menu is back up.

Started detached by player.py when playback ends (or fails): PyUI restarts on
the Apps menu with YouTube still the selected entry; a single A opens it and
youtube_a30.run() picks up /tmp/yt_resume.json to show the last results grid
again (thumbnails come straight from the cache). Stops as soon as the app
writes /tmp/yt_opened (done at the top of run())."""

import os
import struct
import time

EV3 = "/dev/input/event3"
KEY_A = 57
MARKER = "/tmp/yt_opened"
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
    t0 = time.time()
    # wait until PyUI's process is back
    while time.time() - t0 < 40:
        if mainui_running():
            break
        time.sleep(0.3)
    else:
        log("no MainUI appeared")
        return
    time.sleep(8.0)          # let PyUI finish loading and draw the Apps menu
    for i in range(6):
        if os.path.exists(MARKER):
            log("app opened on try %d" % (i + 1))
            return
        press_a()
        time.sleep(2.6)
    log("app did not open after 6 tries")


if __name__ == "__main__":
    main()
