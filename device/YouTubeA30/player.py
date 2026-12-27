#!/usr/bin/env python3
"""Playback controller for the YouTube app on the Miyoo A30.

Reads /tmp/yt_play.txt (line 1 video URL, line 2 audio URL, line 3 title),
runs Spruce's ffmpeg to mux the two streams into MPEG-TS on a pipe and feeds
bin/ytcedar (Cedar VE hardware decode, see ytcedar/) to render it, and owns
the gamepad (/dev/input/event4):

    A / START     pause / resume  (SIGSTOP / SIGCONT of ytcedar)
    B / SELECT    end playback (the paused/ended stream counts as finished)
    D-pad L / R   seek -10 s / +10 s  (ffmpeg + ytcedar are restarted at the
                  new offset, because a pipe cannot be seeked)

Volume is left to Spruce: the volume rockers on top of the unit drive
Spruce's buttons_watchdog, which sets ALSA 'Soft Volume Master' (the softvol
control in /etc/asound.conf that every PCM plays through) and stores the level
in a30-system.json .vol.  Doing volume here too only fought that.
"""
import json
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time

STREAM = "/mnt/SDCARD/App/YouTubeA30"
FFMPEG = "/mnt/SDCARD/spruce/bin/ffmpeg"
DECODER = STREAM + "/bin/ytcedar"  # Cedar VE decode + fb0/ALSA (lifted from MiniFin-a30, see ytcedar/)
PLAY_FILE = "/tmp/yt_play.txt"
BUFFER_RAW = STREAM + "/buffering.raw"
LONG_TASK = "/mnt/SDCARD/spruce/scripts/long_task.sh"
LOG = STREAM + "/youtube.log"
MUX_LOG = STREAM + "/ytmux.log"
DEC_LOG = STREAM + "/ytcedar.log"
PAD = "/dev/input/event4"
LIB_PATH = "/mnt/SDCARD/spruce/a30/sdl2:" + STREAM + "/lib"

EV_KEY, EV_ABS = 1, 3
SYS_JSON = "/mnt/SDCARD/Saves/a30-system.json"
GOOD_JSON = STREAM + "/a30-system.good.json"
RESUMER = STREAM + "/resume_ui.py"
PY = "/mnt/SDCARD/spruce/bin/python/bin/python3.10"
YTDLP = STREAM + "/yt-dlp"
QUALITY_FILE = STREAM + "/quality.txt"


def _quality_height():
    """Saved video height from quality.txt (144/240/360/480), default 480."""
    try:
        with open(QUALITY_FILE) as f:
            n = int(f.read().strip())
        if n in (144, 240, 360, 480, 720):
            return n
    except Exception:
        pass
    return 480


def _format():
    return "bv*[height<=%d][ext=mp4][vcodec^=avc1]+ba[ext=m4a]" % _quality_height()


def yt_env():
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "TZ", "SSL_CERT_FILE")}
    env.setdefault("HOME", "/tmp")
    return env


YRESOLVE = STREAM + "/yresolve.py"


def resolve_urls(vid):
    """Fresh googlevideo URLs for a video id (used when the first pair 403s)."""
    try:
        p = subprocess.run([PY, YRESOLVE, vid, str(_quality_height())],
                           capture_output=True, text=True, timeout=90,
                           env=yt_env(), cwd=STREAM)
        lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip()]
        if p.returncode == 0 and len(lines) >= 2 and lines[0].startswith("http"):
            log("re-resolve direct")
            return lines[0], lines[1]
        log("re-resolve direct rc=%s, yt-dlp fallback" % p.returncode)
    except Exception as e:
        log("re-resolve direct failed: %s" % e)
    try:
        p = subprocess.run([PY, YTDLP, "-g", "-f", _format(), "--no-warnings",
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


def _auto_resume():
    """Ending playback should land back in the results list, not the Apps menu.

    PyUI has to be out of the way while ytcedar owns the screen and the sound
    card, so playback is a handoff and PyUI restarts afterwards. A detached
    helper (resume_ui.py) waits for the menu and presses A on the Apps entry
    (YouTube is the selected app after a handoff); youtube_a30.run() then finds
    /tmp/yt_resume.json and opens the saved results grid at the same row.
    """
    try:
        subprocess.Popen([PY, RESUMER], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception as e:
        log("resume helper failed to start: %s" % e)


def show_buffering():
    """Paint 'Buffering...' on the panel while ffmpeg reopens the stream."""
    try:
        with open(BUFFER_RAW, "rb") as f:
            data = f.read()
        with open("/dev/fb0", "wb") as fb:
            fb.write(data)
    except Exception as e:
        log("buffer screen failed: %s" % e)


class _VolGuard(threading.Thread):
    """Keeps Spruce's a30-system.json valid.

    Spruce's volume save (`jq ".vol=N" $SYSTEM_JSON > $SYSTEM_JSON.tmp && mv`)
    uses one fixed tmp name and no lock; rapid rocker presses can overlap the
    writes, leave invalid JSON, and a jq on invalid input prints nothing but
    still exits 0 — so the mv installs a 0-byte file. Then `get_volume_level`
    returns nothing and the rockers silently do nothing. This thread keeps the
    last good content (also in a30-system.good.json) and puts it back within
    ~0.4 s whenever the file goes empty or unparseable.
    """

    def __init__(self):
        threading.Thread.__init__(self)
        self.daemon = True
        self.last_good = None
        self.repairs = 0
        self.last_repair = 0.0
        try:
            with open(GOOD_JSON) as f:
                s = f.read()
            if self._valid(s):
                self.last_good = s.strip()
        except OSError:
            pass

    @staticmethod
    def _valid(s):
        try:
            d = json.loads(s)
            return isinstance(d, dict) and "vol" in d
        except Exception:
            return False

    def run(self):
        while True:
            time.sleep(0.4)
            try:
                with open(SYS_JSON) as f:
                    cur = f.read()
            except OSError:
                cur = ""
            if self._valid(cur):
                if cur.strip() != self.last_good:
                    self.last_good = cur.strip()
                    try:
                        with open(GOOD_JSON, "w") as f:
                            f.write(self.last_good)
                    except OSError:
                        pass
                continue
            if not self.last_good:
                continue
            try:
                tmp = SYS_JSON + ".guard%d" % os.getpid()
                with open(tmp, "w") as f:
                    f.write(self.last_good)
                os.replace(tmp, SYS_JSON)
                self.repairs += 1
                now = time.monotonic()
                if now - self.last_repair > 5.0:
                    self.last_repair = now
                    log("a30-system.json empty/invalid -> restored (repairs=%d)" % self.repairs)
            except OSError as e:
                log("guard write failed: %s" % e)


class Player:
    def __init__(self, vurl, aurl):
        self.vurl, self.aurl = vurl, aurl
        self.ffmpeg = None
        self.dec = None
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
        self.plog = open(DEC_LOG, "a")
        self.dec = subprocess.Popen(
            [DECODER],
            stdin=self.ffmpeg.stdout, stdout=subprocess.DEVNULL,
            stderr=self.plog, env=env2, cwd=STREAM)
        self.ffmpeg.stdout.close()       # ffmpeg sees SIGPIPE if ytcedar exits
        self.base = pos
        self.t0 = time.monotonic()
        self.paused = False
        self.paused_at = 0.0
        self.paused_total = 0.0
        self.audio_logged = False
        log("play from %.0fs (ytcedar %d, ffmpeg %d)" % (pos, self.dec.pid, self.ffmpeg.pid))

    def alive(self):
        return self.dec is not None and self.dec.poll() is None

    def returncodes(self):
        fp = self.dec.poll() if self.dec else None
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
        for p in (self.dec, self.ffmpeg):
            if p and p.poll() is None:
                try:
                    p.send_signal(signal.SIGCONT)
                except OSError:
                    pass
        for p in (self.dec, self.ffmpeg):
            if p and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        for p in (self.dec, self.ffmpeg):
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
        self.dec = self.ffmpeg = None

    def toggle_pause(self):
        if not self.alive():
            return
        now = time.monotonic()
        if self.paused:
            self.paused_total += now - self.paused_at
            self.paused = False
            self.dec.send_signal(signal.SIGCONT)
            log("resume at %.0fs" % self.position())
        else:
            self.paused = True
            self.paused_at = now
            self.dec.send_signal(signal.SIGSTOP)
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
        log("start at %.0fs died ytcedar_rc=%s ffmpeg_rc=%s, retry" % (pos, fp, fm))
        show_buffering()
        time.sleep(0.6)
        self.start(pos)
        if self.wait_alive(3.5):
            return True
        fp, fm = self.returncodes()
        log("start retry died ytcedar_rc=%s ffmpeg_rc=%s" % (fp, fm))
        return False

    def log_audio(self):
        try:
            fd_dir = "/proc/%d/fd" % self.dec.pid
            links = [os.readlink(os.path.join(fd_dir, f)) for f in os.listdir(fd_dir)]
            snd = sorted({x for x in links if "snd" in x})
            log("audio %s" % (", ".join(snd) if snd else "NOT OPEN"))
        except Exception as e:
            log("audio check failed: %s" % e)


def run():
    try:
        _VolGuard().start()
    except Exception as e:
        log("vol guard not started: %s" % e)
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
        _auto_resume()
        return 1
    pad = open(PAD, "rb", buffering=0)
    evsize = struct.calcsize("llHHi")

    def on_term(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGHUP, on_term)

    quit_now = False
    restarts = 0
    try:
        while not quit_now:
            if not player.alive():
                fp, fm = player.returncodes()
                log("ytcedar ended rc=%s ffmpeg_rc=%s" % (fp, fm))
                # rc 4 = Cedar VE stall ("no video frames"): the driver
                # sometimes stops emitting pictures. Restart the pipeline at
                # the current position instead of dropping back to the menu;
                # bounded, and the budget resets after 30 s of clean playback.
                if fp == 4 and not quit_now and restarts < 6:
                    restarts += 1
                    pos = player.position()
                    log("decoder stall: restarting at %.0fs (%d)" % (pos, restarts))
                    if player.start_checked(pos):
                        continue
                break
            if restarts and player.t0 and time.monotonic() - player.t0 > 30.0:
                restarts = 0
            if not player.audio_logged and player.t0 and time.monotonic() - player.t0 > 8.0:
                player.log_audio()
                player.audio_logged = True
            r, _, _ = select.select([pad], [], [], 0.25)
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
        _auto_resume()
        log("player exit")
    return 0


if __name__ == "__main__":
    sys.exit(run())
