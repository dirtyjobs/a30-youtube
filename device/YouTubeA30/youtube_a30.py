"""YouTube for the Miyoo A30 (Spruce 4.7.0) - runs inside PyUI via pyuiEntry.

Search terms only (PyUI's own on-screen keyboard) -> yt-dlp ytsearch list ->
pick a result -> resolve h264<=480p + m4a URLs -> write /tmp/yt_play.txt and
hand off to play.sh through /tmp/cmd_to_run.sh, then exit PyUI so the player
gets the screen and the sound device.
"""

import json
import os
import subprocess
import threading
import time

from controller.controller import Controller
from controller.controller_inputs import ControllerInput
from devices.device import Device
from display.display import Display
from display.font_purpose import FontPurpose
from display.on_screen_keyboard import OnScreenKeyboard
from display.render_mode import RenderMode
from themes.theme import Theme

PY = "/mnt/SDCARD/spruce/bin/python/bin/python3.10"
YTDLP = "/mnt/SDCARD/stream/yt-dlp"
APP_DIR = "/mnt/SDCARD/App/YouTubeA30"
RECENT_FILE = APP_DIR + "/recent.txt"
LOG_FILE = "/mnt/SDCARD/stream/youtube-ui.log"
PLAY_FILE = "/tmp/yt_play.txt"
CMD_FILE = "/tmp/cmd_to_run.sh"
PLAY_SCRIPT = APP_DIR + "/play.sh"

# h264 only (the A33 has no AV1 decoder), <=480p video + m4a audio
FORMAT = "bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
RESULTS = 12
MAX_RECENT = 5
SEARCH_TIMEOUT = 120
RESOLVE_TIMEOUT = 240


def _clean(text):
    """Drop glyphs the theme font draws as boxes (emoji, CJK markers)."""
    out = []
    for ch in (text or ""):
        o = ord(ch)
        if o < 128 or 0x00A0 <= o <= 0x024F or 0x2010 <= o <= 0x2027:
            out.append(ch)
        else:
            out.append(" ")
    return " ".join("".join(out).split())


def _log(msg):
    try:
        with open(LOG_FILE, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def _env():
    """Minimal environment for yt-dlp: no PyUI LD_LIBRARY_PATH / LD_PRELOAD."""
    env = {
        "PATH": os.environ.get("PATH", "/mnt/SDCARD/spruce/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "TZ": os.environ.get("TZ", "UTC"),
    }
    cert = os.environ.get("SSL_CERT_FILE")
    if cert:
        env["SSL_CERT_FILE"] = cert
    return env


def _ytdlp(args, timeout):
    return subprocess.run([PY, YTDLP, "--no-warnings"] + args,
                          capture_output=True, text=True, timeout=timeout,
                          env=_env(), cwd="/mnt/SDCARD/stream")


def _fmt_duration(secs):
    try:
        secs = int(secs)
    except (TypeError, ValueError):
        return ""
    if secs <= 0:
        return ""
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def _load_recent():
    try:
        with open(RECENT_FILE) as f:
            return [l.strip() for l in f if l.strip()][:MAX_RECENT]
    except OSError:
        return []


def _save_recent(term):
    terms = [term] + [t for t in _load_recent() if t != term]
    try:
        with open(RECENT_FILE, "w") as f:
            f.write("\n".join(terms[:MAX_RECENT]) + "\n")
    except OSError:
        pass


class _Ui:
    def __init__(self):
        dev = Device.get_device()
        self.w = dev.screen_width()
        self.h = dev.screen_height()
        self.top = Display.get_top_bar_height()
        self.bottom = Display.get_bottom_bar_height()
        self.row_h = Display.get_line_height(FontPurpose.LIST) + 8
        self.usable = self.h - self.top - self.bottom
        self.visible = max(1, self.usable // self.row_h)

    def cut(self, text, prefix=""):
        text = _clean(text)
        avail = self.w - 18
        try:
            if prefix:
                avail -= Display.get_text_width_from_glyphs(FontPurpose.LIST, prefix)
            if Display.get_text_width_from_glyphs(FontPurpose.LIST, text) <= avail:
                return text
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if Display.get_text_width_from_glyphs(FontPurpose.LIST, text[:mid] + "…") <= avail:
                    lo = mid
                else:
                    hi = mid - 1
            return text[:lo].rstrip() + "…"
        except Exception:
            return text[:38] + ("…" if len(text) > 38 else "")

    def message(self, title, line1, line2=""):
        Display.clear(title)
        if line1:
            Display.render_text(text=line1, x=self.w // 2, y=self.h // 2 - 10,
                                color=Theme.text_color(FontPurpose.MESSAGE),
                                purpose=FontPurpose.MESSAGE,
                                render_mode=RenderMode.MIDDLE_CENTER_ALIGNED)
        if line2:
            Display.render_text(text=line2, x=self.w // 2, y=self.h // 2 + 22,
                                color=Theme.text_color(FontPurpose.LIST),
                                purpose=FontPurpose.LIST,
                                render_mode=RenderMode.MIDDLE_CENTER_ALIGNED)
        Display.present()

    def list_screen(self, title, rows, sel, top_idx, footer=""):
        Display.clear(title)
        y = self.top + 4
        last = min(len(rows), top_idx + self.visible)
        for i in range(top_idx, last):
            selected = (i == sel)
            color = (Theme.text_color_selected(FontPurpose.LIST) if selected
                     else Theme.text_color(FontPurpose.LIST))
            prefix = "> " if selected else "  "
            Display.render_text(text=prefix + self.cut(rows[i], prefix),
                                x=6, y=y, color=color, purpose=FontPurpose.LIST,
                                render_mode=RenderMode.TOP_LEFT_ALIGNED)
            y += self.row_h
        if footer:
            Display.render_text(text=footer, x=self.w // 2, y=self.h - self.bottom - 2,
                                color=Theme.text_color(FontPurpose.MESSAGE),
                                purpose=FontPurpose.MESSAGE,
                                render_mode=RenderMode.BOTTOM_CENTER_ALIGNED)
        Display.present()

    def scroll(self, sel, top_idx):
        if sel < top_idx:
            top_idx = sel
        elif sel >= top_idx + self.visible:
            top_idx = sel - self.visible + 1
        return top_idx


def _search(query):
    p = _ytdlp(["--flat-playlist", "-J", "ytsearch%d:%s" % (RESULTS, query)], SEARCH_TIMEOUT)
    data = json.loads(p.stdout or "{}")
    out = []
    for e in data.get("entries") or []:
        if not e or not e.get("id"):
            continue
        out.append({
            "id": e.get("id"),
            "title": e.get("title") or e.get("id"),
            "channel": e.get("channel") or e.get("uploader") or "",
            "duration": _fmt_duration(e.get("duration")),
        })
    return out


def _resolve(vid):
    p = _ytdlp(["-g", "-f", FORMAT, "https://www.youtube.com/watch?v=" + vid], RESOLVE_TIMEOUT)
    lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip()]
    if len(lines) < 2:
        raise RuntimeError("yt-dlp rc=%s %s" % (p.returncode, (p.stderr or "").strip()[-200:]))
    return lines[0], lines[1]


def _hand_off(title, video_url, audio_url, vid):
    with open(PLAY_FILE, "w") as f:
        f.write(video_url + "\n" + audio_url + "\n" + title + "\n" + vid + "\n")
    with open(CMD_FILE, "w") as f:
        f.write("sh %s" % PLAY_SCRIPT)
    _log("handoff %s" % title)


def _exit_pyui():
    try:
        Display.deinit_display()
    except Exception:
        pass
    try:
        os.sync()
    except Exception:
        pass
    os._exit(0)


def _busy(ui, title, line, sub, fn):
    """Run fn() in a worker thread while the screen shows a live timer."""
    box = {}

    def work():
        try:
            box["r"] = fn()
        except Exception as e:
            box["e"] = e

    t = threading.Thread(target=work)
    t.daemon = True
    t.start()
    t0 = time.time()
    while t.is_alive():
        s = int(time.time() - t0)
        ui.message(title, "%s%s  %ds" % (line, "." * (1 + s % 3), s), sub)
        t.join(0.6)
    if "e" in box:
        raise box["e"]
    return box.get("r")


def run(**kwargs):
    _log("open")
    ui = _Ui()
    dev = None
    while True:
        # ---- home: Search... + recent terms
        recent = _load_recent()
        rows = ["Search..."] + recent
        sel, top_idx = 0, 0
        while True:
            ui.list_screen("YouTube", rows, sel, top_idx, footer="A: select   B: exit")
            if not Controller.get_input():
                continue
            inp = Controller.last_input()
            if inp == ControllerInput.B:
                _log("close")
                return
            if inp == ControllerInput.DPAD_UP:
                sel = len(rows) - 1 if sel <= 0 else sel - 1
            elif inp == ControllerInput.DPAD_DOWN:
                sel = 0 if sel >= len(rows) - 1 else sel + 1
            elif inp == ControllerInput.A:
                if sel == 0:
                    term = OnScreenKeyboard().get_input("Search YouTube", starting_text="")
                else:
                    term = rows[sel]
                term = (term or "").strip()
                if not term:
                    break
                _save_recent(term)
                break
            top_idx = ui.scroll(sel, top_idx)
        else:
            continue
        if not term:
            continue

        # ---- search
        ui.message("YouTube", "Searching...", ui.cut(term))
        _log("search %r" % term)
        try:
            results = _busy(ui, "YouTube", "Searching", ui.cut(term), lambda: _search(term))
        except Exception as e:
            _log("search failed: %s" % e)
            ui.message("YouTube", "Search failed", ui.cut(str(e)))
            time.sleep(2.5)
            continue
        if not results:
            ui.message("YouTube", "No results", ui.cut(term))
            time.sleep(2.5)
            continue

        # ---- results list
        labels = [("%s  %s" % (r["title"], ("(%s)" % r["duration"]) if r["duration"] else "")).strip()
                  for r in results]
        sel, top_idx = 0, 0
        back_to_search = False
        while not back_to_search:
            r = results[sel]
            footer = "  ".join(x for x in (r["channel"], r["duration"]) if x) or "A: play   B: back"
            ui.list_screen(ui.cut("Results: " + term), labels, sel, top_idx, footer=footer)
            if not Controller.get_input():
                continue
            inp = Controller.last_input()
            if inp == ControllerInput.B:
                back_to_search = True
            elif inp == ControllerInput.DPAD_UP:
                sel = len(results) - 1 if sel <= 0 else sel - 1
            elif inp == ControllerInput.DPAD_DOWN:
                sel = 0 if sel >= len(results) - 1 else sel + 1
            elif inp == ControllerInput.A:
                r = results[sel]
                ui.message("YouTube", "Starting...", ui.cut(r["title"]))
                _log("resolve %s" % r["id"])
                try:
                    v, a = _busy(ui, "YouTube", "Getting video", ui.cut(r["title"]),
                                 lambda: _resolve(r["id"]))
                except Exception as e:
                    _log("resolve failed: %s" % e)
                    ui.message("YouTube", "Could not get video", ui.cut(str(e)))
                    time.sleep(3)
                    continue
                _hand_off(r["title"], v, a, r["id"])
                ui.message("YouTube", "Opening...", ui.cut(r["title"]))
                time.sleep(0.4)
                _exit_pyui()
            top_idx = ui.scroll(sel, top_idx)
