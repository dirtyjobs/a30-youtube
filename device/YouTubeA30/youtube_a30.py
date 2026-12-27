"""YouTube for the Miyoo A30 (Spruce 4.7.0) - runs inside PyUI via pyuiEntry.

Search terms (PyUI's own on-screen keyboard) -> innertube search list, or
"Search channels..." -> innertube channel search -> channel list -> that
channel's Videos tab (innertube browse, cursor-paged) ->
thumbnail result rows (thumb left, text right, 4 visible, thumbs load in as
you scroll) -> pick a result -> resolve H.264 (height <= quality.txt,
                    default 480p) + m4a URLs -> write
/tmp/yt_play.txt and hand off to play.sh through /tmp/cmd_to_run.sh, then exit
PyUI so the player gets the screen and the sound device.
"""

import json
import os
import queue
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
from display.resize_type import ResizeType
from themes.theme import Theme

PY = "/mnt/SDCARD/spruce/bin/python/bin/python3.10"
APP_DIR = "/mnt/SDCARD/App/YouTubeA30"
YTDLP = APP_DIR + "/yt-dlp"
RECENT_FILE = APP_DIR + "/recent.txt"
RECENT_CH_FILE = APP_DIR + "/recent_channels.txt"
HDR = "\x01"           # prefix of a non-selectable home-list section header
LOG_FILE = APP_DIR + "/youtube-ui.log"
PLAY_FILE = "/tmp/yt_play.txt"
CMD_FILE = "/tmp/cmd_to_run.sh"
PLAY_SCRIPT = APP_DIR + "/play.sh"
THUMB_DIR = APP_DIR + "/thumbs"
CURL = "/mnt/SDCARD/spruce/bin/curl"
YRESOLVE = APP_DIR + "/yresolve.py"
YTWORKER = APP_DIR + "/ytworker.py"
UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36")
WEB_CLIENT = {"clientName": "WEB", "clientVersion": "2.20251229.01.00", "hl": "en", "gl": "US"}
THUMB_URL = "https://i.ytimg.com/vi/%s/mqdefault.jpg"
RESUME_FILE = "/tmp/yt_resume.json"
MARKER = "/tmp/yt_opened"

# h264 only (the A33 has no AV1 decoder), height <= quality.txt (144-480) + m4a audio
QUALITY_FILE = APP_DIR + "/quality.txt"
QUALITIES = [(144, "144p"), (240, "240p"), (360, "360p"), (480, "480p")]
RESULTS = 12
MAX_RECENT = 5
SEARCH_TIMEOUT = 180
RESOLVE_TIMEOUT = 240

# result-row geometry (640x480 panel: 4 rows of thumb+text)
ROW_H = 96
THUMB_W = 160
THUMB_H = 90
THUMB_X = 6
TEXT_X = THUMB_X + THUMB_W + 10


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


def _dim(color, k=0.72):
    """Dimmed version of a text colour: readable secondary text on black."""
    try:
        return (int(color[0] * k), int(color[1] * k), int(color[2] * k))
    except Exception:
        return (176, 170, 148)


def _log(msg):
    try:
        with open(LOG_FILE, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def _env():
    """Minimal environment for yt-dlp/curl: no PyUI LD_LIBRARY_PATH / LD_PRELOAD."""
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
                          env=_env(), cwd=APP_DIR)


def _format_for(height):
    return "bv*[height<=%d][ext=mp4][vcodec^=avc1]+ba[ext=m4a]" % height


def _load_quality():
    """Saved video height from quality.txt (144/240/360/480), default 480."""
    try:
        with open(QUALITY_FILE) as f:
            n = int(f.read().strip())
        if any(n == q for q, _ in QUALITIES):
            return n
    except Exception:
        pass
    return 480


def _save_quality(n):
    try:
        with open(QUALITY_FILE, "w") as f:
            f.write("%d\n" % n)
    except OSError:
        pass


def _quality_label(n):
    for q, label in QUALITIES:
        if q == n:
            return label
    return "%dp" % n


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


def _load_recent_ch():
    try:
        with open(RECENT_CH_FILE) as f:
            return [l.strip() for l in f if l.strip()][:MAX_RECENT]
    except OSError:
        return []


def _save_recent_ch(term):
    terms = [term] + [t for t in _load_recent_ch() if t != term]
    try:
        with open(RECENT_CH_FILE, "w") as f:
            f.write("\n".join(terms[:MAX_RECENT]) + "\n")
    except OSError:
        pass


def _step(rows, i, d):
    """Move selection by d, skipping section headers, wrapping around."""
    n = len(rows)
    if n <= 0:
        return 0
    for _ in range(n):
        i = (i + d) % n
        if not str(rows[i]).startswith(HDR):
            return i
    return 0


class _Thumbs:
    """Background thumbnail downloader (i.ytimg.com mqdefault, cached on the card)."""

    def __init__(self):
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.queued = set()
        self.failed = set()
        try:
            os.makedirs(THUMB_DIR)
        except OSError:
            pass
        t = threading.Thread(target=self._run)
        t.daemon = True
        t.start()

    def path(self, vid):
        return os.path.join(THUMB_DIR, vid + ".jpg")

    def has(self, vid):
        try:
            return os.path.getsize(self.path(vid)) > 500
        except OSError:
            return False

    def want(self, vid):
        if not vid or vid in self.failed:
            return
        if self.has(vid):
            return
        with self.lock:
            if vid in self.queued:
                return
            self.queued.add(vid)
        self.q.put(vid)

    def _run(self):
        while True:
            vid = self.q.get()
            ok = False
            tmp = self.path(vid) + ".part"
            try:
                r = subprocess.run([CURL, "-s", "--max-time", "8", "-o", tmp, THUMB_URL % vid],
                                   capture_output=True, timeout=15, env=_env())
                if r.returncode == 0 and os.path.getsize(tmp) > 500:
                    os.replace(tmp, self.path(vid))
                    ok = True
            except Exception:
                pass
            if not ok:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            with self.lock:
                self.queued.discard(vid)
                if not ok:
                    self.failed.add(vid)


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
        self.rows_visible = max(1, self.usable // ROW_H)

    def text_w(self, text, purpose):
        try:
            return Display.get_text_width_from_glyphs(purpose, text)
        except Exception:
            return len(text) * 10

    def fit(self, text, width, purpose=None):
        purpose = purpose or FontPurpose.LIST
        text = _clean(text)
        try:
            if self.text_w(text, purpose) <= width:
                return text
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.text_w(text[:mid] + "…", purpose) <= width:
                    lo = mid
                else:
                    hi = mid - 1
            return (text[:lo].rstrip() + "…") if lo else "…"
        except Exception:
            return text[:38] + ("…" if len(text) > 38 else "")

    def wrap(self, text, width, purpose=None, max_lines=2):
        purpose = purpose or FontPurpose.LIST
        text = _clean(text)
        if max_lines <= 1:
            return [self.fit(text, width, purpose)]
        words = text.split()
        lines, cur, i = [], "", 0
        while i < len(words):
            t = (cur + " " + words[i]).strip()
            if not cur or self.text_w(t, purpose) <= width:
                cur, i = t, i + 1
            else:
                lines.append(cur)
                cur = ""
                if len(lines) >= max_lines - 1:
                    break
        if len(lines) < max_lines and (cur or i < len(words)):
            rest = (cur + " " + " ".join(words[i:])).strip()
            lines.append(self.fit(rest, width, purpose))
        return lines[:max_lines] or [""]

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
            if str(rows[i]).startswith(HDR):
                Display.render_text(
                    text=self.cut("  " + str(rows[i])[1:], "  "), x=6, y=y,
                    color=_dim(Theme.text_color(FontPurpose.LIST), 0.58),
                    purpose=FontPurpose.LIST,
                    render_mode=RenderMode.TOP_LEFT_ALIGNED)
                y += self.row_h
                continue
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

    def grid_screen(self, title, rows, sel, top_idx, footer="", thumbs=None):
        """Result rows: thumbnail left, title (+channel/duration) right."""
        Display.clear(title)
        y0 = self.top + 2
        last = min(len(rows), top_idx + self.rows_visible)
        tx = TEXT_X
        tw = self.w - tx - 8
        lh_list = Display.get_line_height(FontPurpose.LIST)
        lh_sub = Display.get_line_height(FontPurpose.DESCRIPTIVE_LIST_DESCRIPTION)
        for i in range(top_idx, last):
            item = rows[i]
            y = y0 + (i - top_idx) * ROW_H
            selected = (i == sel)
            tcol = (Theme.text_color_selected(FontPurpose.LIST) if selected
                    else Theme.text_color(FontPurpose.LIST))
            subcol = _dim(Theme.text_color(FontPurpose.LIST), 0.72)
            if selected:
                try:
                    Display.render_box(tcol, 2, y, self.w - 4, 2)
                    Display.render_box(tcol, 2, y + ROW_H - 3, self.w - 4, 2)
                    Display.render_box(tcol, 2, y, 2, ROW_H - 1)
                    Display.render_box(tcol, self.w - 4, y, 2, ROW_H - 1)
                except Exception:
                    pass
            vid = item.get("id")
            if vid:
                drew = 0
                if thumbs is not None and thumbs.has(vid):
                    try:
                        drew, _ = Display.render_image(thumbs.path(vid), THUMB_X, y + 3,
                                                       target_width=THUMB_W,
                                                       target_height=THUMB_H,
                                                       resize_type=ResizeType.ZOOM)
                    except Exception:
                        drew = 0
                if not drew:
                    try:
                        Display.render_box((48, 48, 48), THUMB_X, y + 3, THUMB_W, THUMB_H)
                        Display.render_text(
                            text=self.fit(item.get("title", ""), THUMB_W - 12, FontPurpose.MESSAGE),
                            x=THUMB_X + 6, y=y + 3 + THUMB_H // 2, color=subcol,
                            purpose=FontPurpose.MESSAGE,
                            render_mode=RenderMode.MIDDLE_LEFT_ALIGNED)
                    except Exception:
                        pass
                # Title (+ dimmer channel/viewers line) must fit INSIDE the row:
                # the selection outline's bottom bar is at y + ROW_H - 3, so
                # the block is limited to (ROW_H - 8) px and centred vertically
                # (same layout as the Twitch app's grid).
                sub = " · ".join(x for x in (item.get("channel"), item.get("duration")) if x)
                sub_h = lh_sub if sub else 0
                max_title = max(1, min(2, (ROW_H - 8 - sub_h) // lh_list))
                title_lines = self.wrap(item.get("title", ""), tw, FontPurpose.LIST, max_title)
                block_h = len(title_lines) * lh_list + sub_h
                ty = y + max(2, (ROW_H - block_h) // 2)
                for ln in title_lines:
                    try:
                        Display.render_text(text=ln, x=tx, y=ty, color=tcol,
                                            purpose=FontPurpose.LIST,
                                            render_mode=RenderMode.TOP_LEFT_ALIGNED)
                    except Exception:
                        pass
                    ty += lh_list
                if sub:
                    try:
                        Display.render_text(text=self.fit(sub, tw, FontPurpose.DESCRIPTIVE_LIST_DESCRIPTION),
                                            x=tx, y=ty + 1, color=subcol,
                                            purpose=FontPurpose.DESCRIPTIVE_LIST_DESCRIPTION,
                                            render_mode=RenderMode.TOP_LEFT_ALIGNED)
                    except Exception:
                        pass
            else:
                try:
                    Display.render_text(text=">> More results (page %d)" % item.get("page", 2),
                                        x=self.w // 2, y=y + ROW_H // 2,
                                        color=tcol, purpose=FontPurpose.LIST,
                                        render_mode=RenderMode.MIDDLE_CENTER_ALIGNED)
                except Exception:
                    pass
        if footer:
            Display.render_text(text=footer, x=self.w // 2, y=self.h - self.bottom - 2,
                                color=Theme.text_color(FontPurpose.MESSAGE),
                                purpose=FontPurpose.MESSAGE,
                                render_mode=RenderMode.BOTTOM_CENTER_ALIGNED)
        Display.present()

    def scroll(self, sel, top_idx, visible=None):
        visible = visible or self.visible
        if sel < top_idx:
            top_idx = sel
        elif sel >= top_idx + visible:
            top_idx = sel - visible + 1
        return max(0, top_idx)


def _direct_search(query, count):
    """(id, title, channel, duration) rows from the innertube search endpoint.

    curl works for this one (search is not behind the bot check); ~1.1 s.
    First page only: the response carries ~20 videos, so anything past that
    asks the caller to fall back to yt-dlp's ytsearch.
    """
    payload = json.dumps({"context": {"client": WEB_CLIENT}, "query": query,
                          "params": "EgIQAQ%3D%3D"})
    p = subprocess.run([CURL, "-s", "--max-time", "15", "-X", "POST",
                        "-H", "Content-Type: application/json",
                        "-H", "User-Agent: " + UA_WEB, "-d", payload,
                        "https://www.youtube.com/youtubei/v1/search?prettyPrint=false"],
                       capture_output=True, text=True, timeout=22, env=_env())
    rows = []

    def walk(o):
        if isinstance(o, dict):
            vr = o.get("videoRenderer")
            if isinstance(vr, dict) and vr.get("videoId"):
                runs = (vr.get("title") or {}).get("runs") or []
                by = ((vr.get("ownerText") or {}).get("runs")
                      or (vr.get("longBylineText") or {}).get("runs") or [])
                rows.append({
                    "id": vr["videoId"],
                    "title": "".join(r.get("text", "") for r in runs) or vr["videoId"],
                    "channel": "".join(r.get("text", "") for r in by),
                    "duration": (vr.get("lengthText") or {}).get("simpleText", ""),
                })
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(json.loads(p.stdout or "{}"))
    return rows[:count]


CHANNEL_SEARCH_PARAMS = "EgIQAg%3D%3D"
CHANNEL_VIDEOS_PARAMS = "EgZ2aWRlb3PyBgQKAjoA"


def _innertube(path, body):
    """POST a youtubei request with curl; returns the parsed JSON ({} on junk)."""
    p = subprocess.run([CURL, "-s", "--max-time", "15", "-X", "POST",
                        "-H", "Content-Type: application/json",
                        "-H", "User-Agent: " + UA_WEB, "-d", json.dumps(body),
                        "https://www.youtube.com/youtubei/v1/%s?prettyPrint=false" % path],
                       capture_output=True, text=True, timeout=22, env=_env())
    try:
        return json.loads(p.stdout or "{}")
    except Exception:
        return {}


def _channel_search(query, count=20):
    """Channel rows from the innertube channel-filtered search (~0.5 s)."""
    data = _innertube("search", {"context": {"client": WEB_CLIENT}, "query": query,
                                 "params": CHANNEL_SEARCH_PARAMS})
    out, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            cr = o.get("channelRenderer")
            if isinstance(cr, dict) and cr.get("channelId"):
                cid = cr["channelId"]
                if cid not in seen:
                    seen.add(cid)
                    title = cr.get("title") or {}
                    name = (title.get("simpleText")
                            or "".join(r.get("text", "") for r in (title.get("runs") or [])))
                    subs = (cr.get("videoCountText") or {}).get("simpleText", "")
                    handle = (cr.get("subscriberCountText") or {}).get("simpleText", "")
                    out.append({"id": cid, "name": name or cid, "sub": subs or handle})
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(data)
    return out[:count]


def _lockup_row(lv):
    """One lockupViewModel (the current YouTube video card) -> grid row."""
    md = ((lv.get("metadata") or {}).get("lockupMetadataViewModel")) or {}
    title = (md.get("title") or {}).get("content") or lv.get("contentId", "")
    parts = []
    rows_md = (((md.get("metadata") or {}).get("contentMetadataViewModel")) or {}).get("metadataRows") or []
    for r in rows_md:
        for pt in (r.get("metadataParts") or []):
            t = (pt.get("text") or {}).get("content")
            if t:
                parts.append(t)
    dur = [""]

    def bwalk(x):
        if isinstance(x, dict):
            b = x.get("thumbnailBadgeViewModel")
            if isinstance(b, dict):
                t = (b.get("text") or "").strip()
                if t and ":" in t and any(ch.isdigit() for ch in t):
                    dur[0] = t
            for v in x.values():
                bwalk(v)
        elif isinstance(x, list):
            for y in x:
                bwalk(y)

    bwalk(lv.get("contentImage"))
    return {"id": lv.get("contentId", ""), "title": title,
            "channel": " · ".join(parts[:2]), "duration": dur[0]}


def _channel_videos(cid, token=None):
    """A channel's Videos tab: {"rows": [...], "cursor": next_token_or_None}."""
    if token:
        data = _innertube("browse", {"context": {"client": WEB_CLIENT},
                                     "continuation": token})
    else:
        data = _innertube("browse", {"context": {"client": WEB_CLIENT},
                                     "browseId": cid,
                                     "params": CHANNEL_VIDEOS_PARAMS})
    rows, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            lv = o.get("lockupViewModel")
            if (isinstance(lv, dict) and lv.get("contentId")
                    and lv.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO"):
                vid = lv["contentId"]
                if vid not in seen:
                    seen.add(vid)
                    rows.append(_lockup_row(lv))
                return
            vr = o.get("videoRenderer")
            if isinstance(vr, dict) and vr.get("videoId"):
                vid = vr["videoId"]
                if vid not in seen:
                    seen.add(vid)
                    rows.append({
                        "id": vid,
                        "title": "".join(r.get("text", "")
                                         for r in ((vr.get("title") or {}).get("runs") or [])) or vid,
                        "channel": (vr.get("viewCountText") or {}).get("simpleText", ""),
                        "duration": (vr.get("lengthText") or {}).get("simpleText", ""),
                    })
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(data)
    return {"rows": rows, "cursor": _grid_token(data)}


def _grid_token(data):
    """Continuation token of the videos grid (page 1 browse or continuation)."""
    def tok_of(item):
        cir = (item or {}).get("continuationItemRenderer")
        if not isinstance(cir, dict):
            return None
        return (((cir.get("continuationEndpoint") or {})
                 .get("continuationCommand")) or {}).get("token")

    # continuation response: actions -> appendContinuationItemsAction
    for a in (data.get("onResponseReceivedActions") or []):
        if not isinstance(a, dict):
            continue
        for key in ("appendContinuationItemsAction",
                    "reloadContinuationItemsCommand"):
            act = a.get(key)
            if isinstance(act, dict):
                for item in reversed(act.get("continuationItems") or []):
                    tok = tok_of(item)
                    if tok:
                        return tok
    # first page: tabs -> tabRenderer.content.richGridRenderer.contents
    try:
        tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    except Exception:
        tabs = []
    for t in tabs:
        grid = ((t.get("tabRenderer") or {}).get("content") or {}).get("richGridRenderer")
        if not isinstance(grid, dict):
            continue
        for item in reversed(grid.get("contents") or []):
            tok = tok_of(item)
            if tok:
                return tok
    return None


_worker = None
_worker_lock = threading.Lock()


def _worker_start():
    """Warm yt-dlp worker process (imports yt_dlp once, ~7 s on the A30)."""
    global _worker
    if _worker is not None and _worker.poll() is None:
        return _worker
    try:
        _worker = subprocess.Popen([PY, YTWORKER], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, bufsize=1, env=_env(), cwd=APP_DIR)
        return _worker
    except Exception as e:
        _log("ytworker start failed: %s" % e)
        _worker = None
        return None


def _worker_request(req, timeout=180):
    """One JSON request/response on the warm worker; None if it fails."""
    global _worker
    with _worker_lock:
        p = _worker_start()
        if not p:
            return None
        try:
            p.stdin.write(json.dumps(req) + "\n")
            p.stdin.flush()
            import select
            r, _, _ = select.select([p.stdout], [], [], timeout)
            if not r:
                _log("ytworker timeout (%s)" % req.get("op"))
                p.kill()
                _worker = None
                return None
            line = p.stdout.readline()
            if not line:
                _worker = None
                return None
            return json.loads(line)
        except Exception as e:
            _log("ytworker error: %s" % e)
            try:
                p.kill()
            except Exception:
                pass
            _worker = None
            return None


def _worker_preload():
    """Pay the yt_dlp import while the user is still browsing."""
    threading.Thread(target=_worker_request, args=({"op": "ping"}, 90),
                     daemon=True).start()


def _direct_resolve(vid, cap):
    """(video_url, audio_url) via yresolve.py (innertube player), or None."""
    p = subprocess.run([PY, YRESOLVE, vid, str(cap)], capture_output=True,
                       text=True, timeout=90, env=_env(), cwd=APP_DIR)
    lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip()]
    if p.returncode == 0 and len(lines) >= 2 and lines[0].startswith("http"):
        return lines[0], lines[1]
    return None


def _search(query, count=RESULTS):
    try:
        rows = _direct_search(query, count)
        if len(rows) >= min(count, 12):
            _log("direct search (%d rows)" % len(rows))
            return rows
        _log("direct search short (%d/%d), trying ytworker" % (len(rows), count))
    except Exception as e:
        _log("direct search failed (%s), trying ytworker" % e)
    r = _worker_request({"op": "search", "q": query, "n": count})
    if r and r.get("ok") and r.get("rows") and len(r["rows"]) >= min(count, 12):
        _log("ytworker search (%d rows)" % len(r["rows"]))
        return r["rows"]
    _log("ytworker search unavailable, yt-dlp subprocess fallback")
    p = _ytdlp(["--flat-playlist", "-J", "ytsearch%d:%s" % (count, query)], SEARCH_TIMEOUT)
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


def _search_page(term, page):
    """Rows (page-1)*RESULTS .. page*RESULTS-1 of the ytsearch list."""
    all_rows = _search(term, count=page * RESULTS)
    return all_rows[(page - 1) * RESULTS: page * RESULTS]


def _resolve(vid):
    cap = _load_quality()
    try:
        pair = _direct_resolve(vid, cap)
        if pair:
            _log("resolve direct %s" % vid)
            return pair
        _log("direct resolve returned nothing, trying ytworker")
    except Exception as e:
        _log("direct resolve failed (%s), trying ytworker" % e)
    r = _worker_request({"op": "resolve", "id": vid, "h": cap})
    if r and r.get("ok") and r.get("v") and r.get("a"):
        _log("ytworker resolve %s" % vid)
        return r["v"], r["a"]
    _log("ytworker resolve unavailable, yt-dlp subprocess fallback")
    p = _ytdlp(["-g", "-f", _format_for(cap),
                "https://www.youtube.com/watch?v=" + vid], RESOLVE_TIMEOUT)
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


def _save_resume(term, results, page, sel, top_idx, src="search", cid="",
                 cursor=None):
    """State for coming back to this results grid after playback ends."""
    try:
        with open(RESUME_FILE, "w") as f:
            json.dump({"term": term, "results": results, "page": page,
                       "sel": sel, "top_idx": top_idx, "src": src, "cid": cid,
                       "cursor": cursor, "ts": time.time()}, f)
    except OSError:
        pass


def _take_resume():
    try:
        with open(RESUME_FILE) as f:
            d = json.load(f)
        os.remove(RESUME_FILE)
    except Exception:
        return None
    if not isinstance(d, dict) or not d.get("term") or not d.get("results"):
        return None
    try:
        if time.time() - float(d.get("ts", 0)) > 1800:
            return None
        res = d["results"]
        if not all(isinstance(r, dict) and r.get("id") for r in res):
            return None
        d["page"] = max(1, int(d.get("page", 1)))
        d["sel"] = max(0, min(int(d.get("sel", 0)), len(res) - 1))
        d["top_idx"] = max(0, int(d.get("top_idx", 0)))
        d["src"] = d.get("src") if d.get("src") in ("search", "chan") else "search"
        d["cid"] = d.get("cid") or ""
        d["cursor"] = d.get("cursor") or None
        if d["src"] == "chan" and not d["cid"]:
            return None
    except Exception:
        return None
    return d


def _quality_flow(ui):
    """Pick video quality (144p/240p/360p/480p); saved to quality.txt."""
    heights = [q for q, _ in QUALITIES]
    rows = [label for _, label in QUALITIES]
    cur = _load_quality()
    sel = heights.index(cur) if cur in heights else len(heights) - 1
    top_idx = 0
    while True:
        ui.list_screen("Quality", rows, sel, top_idx, footer="A: set   B: back")
        if not Controller.get_input():
            time.sleep(0.03)
            continue
        inp = Controller.last_input()
        if inp == ControllerInput.B:
            return
        if inp == ControllerInput.DPAD_UP:
            sel = len(rows) - 1 if sel <= 0 else sel - 1
        elif inp == ControllerInput.DPAD_DOWN:
            sel = 0 if sel >= len(rows) - 1 else sel + 1
        elif inp == ControllerInput.A:
            _save_quality(heights[sel])
            _log("quality %s" % rows[sel])
            return
        top_idx = ui.scroll(sel, top_idx)


def _choose_channel(ui, term):
    """Channel list for a search term -> pick. Returns (name, cid) | None."""
    ui.message("YouTube", "Searching channels...", ui.cut(term))
    _log("channel search %r" % term)
    try:
        chans = _busy(ui, "YouTube", "Searching channels", ui.cut(term),
                      lambda: _channel_search(term))
    except Exception as e:
        _log("channel search failed: %s" % e)
        ui.message("YouTube", "Search failed", ui.cut(str(e)))
        time.sleep(2.5)
        return None
    if not chans:
        ui.message("YouTube", "No channels", ui.cut(term))
        time.sleep(2.5)
        return None
    _save_recent_ch(term)
    labels = [c["name"] + (" · " + c["sub"] if c["sub"] else "") for c in chans]
    sel, top_idx = 0, 0
    while True:
        ui.list_screen(ui.cut("Channels: " + term), labels, sel, top_idx,
                       footer="A: videos   B: back")
        if not Controller.get_input():
            time.sleep(0.03)
            continue
        inp = Controller.last_input()
        if inp == ControllerInput.B:
            return None
        if inp == ControllerInput.DPAD_UP:
            sel = len(labels) - 1 if sel <= 0 else sel - 1
        elif inp == ControllerInput.DPAD_DOWN:
            sel = 0 if sel >= len(labels) - 1 else sel + 1
        elif inp == ControllerInput.A:
            return chans[sel]["name"], chans[sel]["id"]
        top_idx = ui.scroll(sel, top_idx)


def _home_rows():
    """Home list: 3 fixed rows, then a dim 'Recent searches:' section (video
    searches) and a dim 'Recent channels:' section (channel searches).
    Returns (rows, v_idx, c_idx); the maps give the term for a recent row."""
    rows = ["Search...", "Search channels...",
            "Quality: " + _quality_label(_load_quality())]
    v_idx, c_idx = {}, {}
    vrec = _load_recent()
    if vrec:
        rows.append(HDR + "Recent searches:")
        for t in vrec:
            v_idx[len(rows)] = t
            rows.append(t)
    crec = _load_recent_ch()
    if crec:
        rows.append(HDR + "Recent channels:")
        for t in crec:
            c_idx[len(rows)] = t
            rows.append(t)
    return rows, v_idx, c_idx


def _choose_search(ui):
    """Home list -> keyboard search, channel search, quality or a recent term.
    Returns ("search", term, rows) | ("chan", channel, cid, rows, cursor) | None."""
    while True:
        rows, v_idx, c_idx = _home_rows()
        sel, top_idx = 0, 0
        what, term = None, None
        while True:
            ui.list_screen("YouTube", rows, sel, top_idx, footer="A: select   B: exit")
            if not Controller.get_input():
                time.sleep(0.03)
                continue
            inp = Controller.last_input()
            if inp == ControllerInput.B:
                return None
            if inp == ControllerInput.DPAD_UP:
                sel = _step(rows, sel, -1)
            elif inp == ControllerInput.DPAD_DOWN:
                sel = _step(rows, sel, 1)
            elif inp == ControllerInput.A:
                if sel == 0:
                    term = OnScreenKeyboard().get_input("Search YouTube", starting_text="")
                    what = "search"
                elif sel == 1:
                    term = OnScreenKeyboard().get_input("Search channels", starting_text="")
                    what = "chan"
                elif sel == 2:
                    _quality_flow(ui)
                    break
                elif sel in v_idx:
                    term, what = v_idx[sel], "search"
                elif sel in c_idx:
                    term, what = c_idx[sel], "chan"
                else:
                    break
                term = (term or "").strip()
                break
            top_idx = ui.scroll(sel, top_idx)
        if what == "chan":
            if not term:
                continue
            picked = _choose_channel(ui, term)
            if not picked:
                continue
            name, cid = picked
            ui.message("YouTube", "Loading videos...", ui.cut(name))
            _log("channel videos %s %r" % (cid, name))
            try:
                res = _busy(ui, "YouTube", "Loading videos", ui.cut(name),
                            lambda: _channel_videos(cid))
            except Exception as e:
                _log("channel videos failed: %s" % e)
                ui.message("YouTube", "Could not load channel", ui.cut(str(e)))
                time.sleep(2.5)
                continue
            ch_rows = (res or {}).get("rows") or []
            if not ch_rows:
                ui.message("YouTube", "No videos", ui.cut(name))
                time.sleep(2.5)
                continue
            return ("chan", name, cid, ch_rows, (res or {}).get("cursor"))
        if what != "search" or not term:
            continue
        _save_recent(term)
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
        return ("search", term, results)


def run(**kwargs):
    _log("open")
    _worker_preload()
    try:
        with open(MARKER, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    ui = _Ui()
    thumbs = _Thumbs()
    resume = _take_resume()
    while True:
        if resume is not None:
            term = resume["term"]
            results = resume["results"]
            page = resume["page"]
            sel = resume["sel"]
            top_idx = resume["top_idx"]
            src = resume.get("src", "search")
            cid = resume.get("cid", "")
            cur = {"cursor": resume.get("cursor")}
            _log("resume %r sel %d page %d (%d rows)" % (term, sel, page, len(results)))
            resume = None
        else:
            picked = _choose_search(ui)
            if picked is None:
                _log("close")
                return
            if picked[0] == "chan":
                src, term, cid, results, cursor = picked
                cur = {"cursor": cursor}
            else:
                src, cid = "search", ""
                _, term, results = picked
                cur = {"cursor": None}
            page, sel, top_idx = 1, 0, 0

        more_ok = True
        if src == "chan":
            heading = ui.cut("Channel: " + term)

            def more_fn(nxt, _cid=cid, _cur=cur):
                res = _channel_videos(_cid, _cur["cursor"])
                _cur["cursor"] = res["cursor"]
                return res["rows"], res["cursor"] is not None
        else:
            heading = ui.cut("Results: " + term)

            def more_fn(nxt, _term=term):
                return _search_page(_term, nxt), True

        # ---- thumbnail rows: results + "More results (page N)" entry
        back_to_search = False
        state = None
        while not back_to_search:
            rows = list(results) + ([{"page": page + 1}] if more_ok else [])
            if sel >= len(rows):
                sel = len(rows) - 1
            top_idx = ui.scroll(sel, top_idx, ui.rows_visible)
            need = []
            last = min(len(rows), top_idx + ui.rows_visible + 2)
            for i in range(top_idx, last):
                vid = rows[i].get("id")
                if vid:
                    need.append(vid)
                    thumbs.want(vid)
            snapshot = (sel, top_idx, page, len(results), more_ok,
                        tuple(thumbs.has(v) for v in need))
            if snapshot != state:
                ui.grid_screen(heading, rows, sel, top_idx,
                               footer="A: play   B: back", thumbs=thumbs)
                state = snapshot
            if not Controller.get_input():
                time.sleep(0.04)
                continue
            inp = Controller.last_input()
            if inp == ControllerInput.B:
                back_to_search = True
                try:
                    Display.clear_image_cache()
                except Exception:
                    pass
            elif inp == ControllerInput.DPAD_UP:
                sel = len(rows) - 1 if sel <= 0 else sel - 1
            elif inp == ControllerInput.DPAD_DOWN:
                sel = 0 if sel >= len(rows) - 1 else sel + 1
            elif inp == ControllerInput.A:
                item = rows[sel]
                if item.get("page"):
                    nxt = item["page"]
                    ui.message("YouTube", "Loading page %d" % nxt, ui.cut(term))
                    _log("page %d of %r" % (nxt, term))
                    try:
                        more, has_more = _busy(ui, "YouTube", "Loading page %d" % nxt,
                                               ui.cut(term), lambda: more_fn(nxt))
                    except Exception as e:
                        _log("page %d failed: %s" % (nxt, e))
                        ui.message("YouTube", "Could not load page", ui.cut(str(e)))
                        time.sleep(2.5)
                        continue
                    if not more:
                        ui.message("YouTube", "No more results", ui.cut(term))
                        time.sleep(2.0)
                        if src == "chan":
                            more_ok = False
                            state = None
                        continue
                    results = results + more
                    page = nxt
                    if not has_more:
                        more_ok = False
                    sel = len(results) - len(more)
                    top_idx = ui.scroll(sel, top_idx, ui.rows_visible)
                    state = None
                    continue
                r = item
                _save_resume(term, results, page, sel, top_idx,
                             src=src, cid=cid, cursor=cur["cursor"])
                ui.message("YouTube", "Starting...", ui.cut(r["title"]))
                _log("resolve %s" % r["id"])
                try:
                    v, a = _busy(ui, "YouTube", "Getting video", ui.cut(r["title"]),
                                 lambda: _resolve(r["id"]))
                except Exception as e:
                    _log("resolve failed: %s" % e)
                    ui.message("YouTube", "Could not get video", ui.cut(str(e)))
                    time.sleep(3)
                    state = None
                    continue
                _hand_off(r["title"], v, a, r["id"])
                ui.message("YouTube", "Opening...", ui.cut(r["title"]))
                time.sleep(0.4)
                _exit_pyui()
