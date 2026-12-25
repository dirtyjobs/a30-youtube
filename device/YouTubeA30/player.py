#!/usr/bin/env python3
"""Playback controller for the YouTube app on the Miyoo A30.

Reads /tmp/yt_play.txt (line 1 video URL, line 2 audio URL, line 3 title),
runs Spruce's ffmpeg to mux the two streams into MPEG-TS on a pipe and our
ffplay to render it, and owns the gamepad (/dev/input/event4):

    A / START     pause / resume  (SIGSTOP / SIGCONT of ffplay)
    B / SELECT    quit
    D-pad L / R   seek -10 s / +10 s  (ffmpeg is restarted at the new offset,
                  because a pipe cannot be seeked)

Volume is left to Spruce: the volume rockers on top of the unit drive
Spruce's buttons_watchdog, which sets ALSA 'Soft Volume Master' (the softvol
control in /etc/asound.conf that every PCM plays through) and stores the level
in a30-system.json .vol.  Doing volume here too only fought that.
"""
import os
import select
import signal
import struct
import subprocess
import sys
import time

STREAM = "/mnt/SDCARD/App/YouTubeA30"
FFMPEG = "/mnt/SDCARD/spruce/bin/ffmpeg"
FFPLAY = STREAM + "/bin/ffplay"
PLAY_FILE = "/tmp/yt_play.txt"
BUFFER_RAW = STREAM + "/buffering.raw"
LONG_TASK = "/mnt/SDCARD/spruce/scripts/long_task.sh"
LOG = STREAM + "/youtube.log"
MUX_LOG = STREAM + "/ytmux.log"
FF_LOG = STREAM + "/ffplay.log"
PAD = "/dev/input/event4"
VF = ("transpose=2,scale=480:640:force_original_aspect_ratio=decrease,"
      "pad=480:640:(ow-iw)/2:(oh-ih)/2")
LIB_PATH = "/mnt/SDCARD/spruce/a30/sdl2:" + STREAM + "/lib"

EV_KEY, EV_ABS = 1, 3
PY = "/mnt/SDCARD/spruce/bin/python/bin/python3.10"
YTDLP = STREAM + "/yt-dlp"
YDL_FORMAT = "bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"


def yt_env():
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "TZ", "SSL_CERT_FILE")}
    env.setdefault("HOME", "/tmp")
    return env


def resolve_urls(vid):
    """Fresh googlevideo URLs for a video id (used when the first pair 403s)."""
    try:
        p = subprocess.run([PY, YTDLP, "-g", "-f", YDL_FORMAT, "--no-warnings",
                            "https://www.youtube.com/watch?v=" + vid],
                           capture_output=True, text=True, timeout=240,
                           env=yt_env(), cwd=STREAM)
    except Exception as e:
        log("re-resolve failed: %s" % e)
        return None, None
    lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip()]
    if len(lines) < 2:
        return None, None
    return lines[0], lines[1]
# Spruce's joypad daemon (4.7.0, measured) maps the physical buttons onto
# Xbox-style codes with A and B swapped: physical B -> 304 (BTN_A) and
# physical A -> 305 (BTN_B).  So pause is 305 and quit is 304.
BTN_PHYS_A, BTN_PHYS_B, BTN_START, BTN_SELECT = 305, 304, 315, 314
ABS_HAT0X = 16
SEEK_STEP = 10.0


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


def show_buffering():
    """Paint 'Buffering...' on the panel while ffmpeg reopens the stream."""
    try:
        with open(BUFFER_RAW, "rb") as f:
            data = f.read()
        with open("/dev/fb0", "wb") as fb:
            fb.write(data)
    except Exception as e:
        log("buffer screen failed: %s" % e)


# ---- volume OSD (rockers are handled by Spruce's buttons_watchdog; we just
# mirror the level on screen by freezing the video for a moment and painting a
# bar over the framebuffer, like PyUI's own volume bar).
FB = "/dev/fb0"
FB_W, FB_H = 480, 640
FB_BYTES = FB_W * FB_H * 4
MIXER = "Soft Volume Master"
EV3 = "/dev/input/event3"
VOLUP, VOLDOWN = 115, 114
OSD_X0, OSD_X1 = 396, 444
OSD_Y0, OSD_Y1 = 36, 604
BAR_X0, BAR_X1 = 402, 438


def volume_pct():
    try:
        out = subprocess.run(["/usr/bin/amixer", "sget", MIXER],
                             capture_output=True, text=True, timeout=4).stdout
    except Exception:
        return -1
    pct = -1
    for line in out.splitlines():
        if "Front Left" in line or "Front Right" in line:
            i = line.find("[")
            j = line.find("%]", i)
            if i >= 0 and j > i:
                try:
                    v = int(line[i + 1:j])
                except ValueError:
                    continue
                pct = v if pct < 0 else max(pct, v)
    return pct


def draw_volume_osd(pct):
    """Bar in user coords: bottom strip, filled left->right.
    fb memory is 480 wide x 640 tall (rows x cols); user_col = 639 - row."""
    try:
        with open(FB, "r+b") as fb:
            img = bytearray(fb.read(FB_BYTES))
            if len(img) != FB_BYTES:
                return
            gray = struct.pack("<I", 0xFF303030) * (OSD_X1 - OSD_X0)
            for r in range(OSD_Y0, OSD_Y1):
                off = (r * FB_W + OSD_X0) * 4
                img[off:off + len(gray)] = gray
            if pct > 0:
                fill = int((OSD_Y1 - OSD_Y0 - 16) * min(pct, 100) / 100.0)
                if fill > 0:
                    bar = struct.pack("<I", 0xFFFFFFFF) * (BAR_X1 - BAR_X0)
                    for r in range(OSD_Y1 - 8 - fill, OSD_Y1 - 8):
                        off = (r * FB_W + BAR_X0) * 4
                        img[off:off + len(bar)] = bar
            fb.seek(0)
            fb.write(img)
    except Exception as e:
        log("osd failed: %s" % e)


def drain_rocker(fd):
    """True if the fd had a volume rocker press (key down or auto-repeat)."""
    found = False
    evsize = struct.calcsize("llHHi")
    while True:
        try:
            raw = os.read(fd, evsize * 32)
        except (BlockingIOError, OSError):
            break
        if not raw:
            break
        for i in range(0, len(raw) - evsize + 1, evsize):
            _, _, etype, code, value = struct.unpack("llHHi", raw[i:i + evsize])
            if etype == EV_KEY and code in (VOLUP, VOLDOWN) and value in (1, 2):
                found = True
    return found


def show_volume_osd(player, ev3):
    """Freeze the picture, draw the bar, resume when the key goes quiet."""
    if ev3 is None or not player.alive() or player.paused:
        return
    pid = player.ffplay.pid
    try:
        os.kill(pid, signal.SIGSTOP)
    except OSError:
        return
    try:
        time.sleep(0.24)
        draw_volume_osd(volume_pct())
        hold_until = time.monotonic() + 0.8
        while time.monotonic() < hold_until:
            r, _, _ = select.select([ev3], [], [], 0.2)
            if r and drain_rocker(ev3):
                time.sleep(0.12)
                draw_volume_osd(volume_pct())
                hold_until = time.monotonic() + 0.8
    finally:
        try:
            os.kill(pid, signal.SIGCONT)
        except OSError:
            pass


class Player:
    def __init__(self, vurl, aurl):
        self.vurl, self.aurl = vurl, aurl
        self.ffmpeg = None
        self.ffplay = None
        self.muxlog = None
        self.plog = None
        self.base = 0.0
        self.t0 = None
        self.paused = False
        self.paused_at = 0.0
        self.paused_total = 0.0
        self.audio_logged = False

    def elapsed(self):
        if self.t0 is None:
            return 0.0
        end = self.paused_at if self.paused else time.monotonic()
        return max(0.0, end - self.t0 - self.paused_total)

    def position(self):
        return self.base + self.elapsed()

    def start(self, pos):
        pos = max(0.0, pos)
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "warning"]
        if pos > 0.5:
            cmd += ["-ss", "%.3f" % pos]
        cmd += ["-i", self.vurl]
        if pos > 0.5:
            cmd += ["-ss", "%.3f" % pos]
        cmd += ["-i", self.aurl, "-map", "0:v", "-map", "1:a",
                "-c", "copy", "-f", "mpegts", "-"]
        env = os.environ.copy()
        env.pop("LD_LIBRARY_PATH", None)
        env.pop("LD_PRELOAD", None)
        self.muxlog = open(MUX_LOG, "w")
        self.ffmpeg = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                       stderr=self.muxlog, env=env, cwd=STREAM)
        env2 = os.environ.copy()
        env2["LD_LIBRARY_PATH"] = LIB_PATH
        env2["FFPLAY_NOGAMEPAD"] = "1"
        self.plog = open(FF_LOG, "a")
        self.ffplay = subprocess.Popen(
            [FFPLAY, "-fs", "-loglevel", "error", "-vf", VF, "-"],
            stdin=self.ffmpeg.stdout, stdout=subprocess.DEVNULL,
            stderr=self.plog, env=env2, cwd=STREAM)
        self.ffmpeg.stdout.close()       # ffmpeg sees SIGPIPE if ffplay exits
        self.base = pos
        self.t0 = time.monotonic()
        self.paused = False
        self.paused_at = 0.0
        self.paused_total = 0.0
        self.audio_logged = False
        log("play from %.0fs (ffplay %d, ffmpeg %d)" % (pos, self.ffplay.pid, self.ffmpeg.pid))

    def alive(self):
        return self.ffplay is not None and self.ffplay.poll() is None

    def returncodes(self):
        fp = self.ffplay.poll() if self.ffplay else None
        fm = self.ffmpeg.poll() if self.ffmpeg else None
        return fp, fm

    def wait_alive(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if not self.alive():
                return False
            time.sleep(0.1)
        return True

    def stop(self):
        for p in (self.ffplay, self.ffmpeg):
            if p and p.poll() is None:
                try:
                    p.send_signal(signal.SIGCONT)
                except OSError:
                    pass
        for p in (self.ffplay, self.ffmpeg):
            if p and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        for p in (self.ffplay, self.ffmpeg):
            if p:
                try:
                    p.wait(timeout=3)
                except Exception:
                    try:
                        p.kill()
                    except OSError:
                        pass
        for f in (self.muxlog, self.plog):
            try:
                if f:
                    f.close()
            except OSError:
                pass
        self.ffplay = self.ffmpeg = None

    def toggle_pause(self):
        if not self.alive():
            return
        now = time.monotonic()
        if self.paused:
            self.paused_total += now - self.paused_at
            self.paused = False
            self.ffplay.send_signal(signal.SIGCONT)
            log("resume at %.0fs" % self.position())
        else:
            self.paused = True
            self.paused_at = now
            self.ffplay.send_signal(signal.SIGSTOP)
            log("pause at %.0fs" % self.position())

    def seek(self, delta):
        old = self.position()
        target = max(0.0, old + delta)
        log("seek %+d -> %.0fs" % (delta, target))
        if self.start_checked(target):
            return
        log("seek target failed, back to %.0fs" % old)
        if not self.start_checked(old):
            log("could not recover playback")

    def start_checked(self, pos):
        self.stop()
        show_buffering()
        self.start(pos)
        if self.wait_alive(3.5):
            return True
        fp, fm = self.returncodes()
        log("start at %.0fs died ffplay_rc=%s ffmpeg_rc=%s, retry" % (pos, fp, fm))
        show_buffering()
        time.sleep(0.6)
        self.start(pos)
        if self.wait_alive(3.5):
            return True
        fp, fm = self.returncodes()
        log("start retry died ffplay_rc=%s ffmpeg_rc=%s" % (fp, fm))
        return False

    def log_audio(self):
        try:
            fd_dir = "/proc/%d/fd" % self.ffplay.pid
            links = [os.readlink(os.path.join(fd_dir, f)) for f in os.listdir(fd_dir)]
            snd = sorted({x for x in links if "snd" in x})
            log("audio %s" % (", ".join(snd) if snd else "NOT OPEN"))
        except Exception as e:
            log("audio check failed: %s" % e)


def run():
    lines = [l.strip() for l in open(PLAY_FILE).read().splitlines()]
    if len(lines) < 2 or not lines[0] or not lines[1]:
        log("no urls in " + PLAY_FILE)
        time.sleep(3)
        return 1
    vurl, aurl = lines[0], lines[1]
    vid = lines[3] if len(lines) > 3 else ""
    try:
        subprocess.run(["sh", LONG_TASK, "start", "youtube"], timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

    player = Player(vurl, aurl)
    started = player.start_checked(0.0)
    if not started and vid:
        log("start failed, re-resolving %s" % vid)
        show_buffering()
        v2, a2 = resolve_urls(vid)
        if v2 and a2:
            player.vurl, player.aurl = v2, a2
            log("fresh urls, retrying")
            started = player.start_checked(0.0)
        else:
            log("re-resolve failed")
    if not started:
        log("could not start playback")
        player.stop()
        try:
            subprocess.run(["sh", LONG_TASK, "end", "youtube"], timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return 1
    pad = open(PAD, "rb", buffering=0)
    try:
        ev3 = os.open(EV3, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        ev3 = None
    evsize = struct.calcsize("llHHi")

    def on_term(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGHUP, on_term)

    quit_now = False
    try:
        while not quit_now:
            if not player.alive():
                fp, fm = player.returncodes()
                log("ffplay ended rc=%s ffmpeg_rc=%s" % (fp, fm))
                break
            if not player.audio_logged and player.t0 and time.monotonic() - player.t0 > 8.0:
                player.log_audio()
                player.audio_logged = True
            wfds = [pad] + ([ev3] if ev3 is not None else [])
            r, _, _ = select.select(wfds, [], [], 0.25)
            if not r:
                continue
            if ev3 is not None and ev3 in r:
                if drain_rocker(ev3):
                    show_volume_osd(player, ev3)
                r = [f for f in r if f != ev3]
                if not r:
                    continue
            raw = pad.read(evsize)
            if not raw or len(raw) < evsize:
                continue
            _, _, etype, code, value = struct.unpack("llHHi", raw)
            if etype == EV_KEY and value == 1:
                if code in (BTN_PHYS_A, BTN_START):
                    log("pad A -> %s" % ("resume" if player.paused else "pause"))
                    player.toggle_pause()
                elif code in (BTN_PHYS_B, BTN_SELECT):
                    log("quit by B")
                    quit_now = True
                else:
                    log("pad key %d (ignored)" % code)
            elif etype == EV_ABS and code == ABS_HAT0X:
                if value == 1:
                    player.seek(SEEK_STEP)
                elif value == -1:
                    player.seek(-SEEK_STEP)
    finally:
        player.stop()
        try:
            pad.close()
        except Exception:
            pass
        try:
            subprocess.run(["sh", LONG_TASK, "end", "youtube"], timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        log("player exit")
    return 0


if __name__ == "__main__":
    sys.exit(run())
