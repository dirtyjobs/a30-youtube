#!/usr/bin/env python3
"""Warm yt-dlp worker for the YouTube A30 app.

yt-dlp's zipapp costs ~7 s to import on the A30 (648 MHz) and the app used to
pay that on every action (search ~15 s, resolve ~17 s, subprocess each time).
This process imports yt_dlp once and answers line-delimited JSON requests:

    {"op": "ping"}                        -> {"ok": 1}
    {"op": "search", "q": "...", "n": 12} -> {"ok": 1, "rows": [{id,title,channel,duration}]}
    {"op": "resolve", "id": "VIDEOID", "h": 480}
                                          -> {"ok": 1, "v": url, "a": url}
                                          -> {"ok": 0, "err": "..."}

One JSON object per line, one response line per request, in order. Exit on
EOF. The caller (youtube_a30.py) starts it when the app opens and falls back
to a one-shot `yt-dlp` subprocess if it is missing or wedged.
"""
import json
import sys


def _fmt_duration(secs):
    try:
        secs = int(secs)
    except (TypeError, ValueError):
        return ""
    if secs <= 0:
        return ""
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def _format_for(height):
    return "bv*[height<=%d][ext=mp4][vcodec^=avc1]+ba[ext=m4a]" % height


class Worker:
    def __init__(self):
        self._ydl = None

    def _yt(self):
        if self._ydl is None:
            p = "/mnt/SDCARD/App/YouTubeA30/yt-dlp"
            if p not in sys.path:
                sys.path.insert(0, p)      # the zipapp imports like a zip
            import yt_dlp
            self._ydl = yt_dlp
        return self._ydl

    def ping(self):
        self._yt()
        return {"ok": 1}

    def search(self, q, n):
        yt = self._yt()
        ydl = yt.YoutubeDL({"quiet": True, "no_warnings": True,
                            "extract_flat": "in_playlist", "skip_download": True})
        info = ydl.extract_info("ytsearch%d:%s" % (n, q), download=False)
        rows = []
        for e in (info.get("entries") or []):
            if not e or not e.get("id"):
                continue
            rows.append({"id": e.get("id"),
                         "title": e.get("title") or e.get("id"),
                         "channel": e.get("channel") or e.get("uploader") or "",
                         "duration": _fmt_duration(e.get("duration"))})
        return {"ok": 1, "rows": rows}

    def resolve(self, vid, h):
        yt = self._yt()
        # The bot check ("Sign in to confirm you're not a bot") hits the
        # default client chain from this IP now and then; trying the JS-less
        # clients explicitly gets URLs back most of the time (~7 s each).
        attempts = [None, "visionos", "visionos,ios"]
        err = "no attempt"
        for client in attempts:
            opts = {"quiet": True, "no_warnings": True,
                    "format": _format_for(h), "skip_download": True}
            if client:
                opts["extractor_args"] = {"youtube": {"player_client": [client]}}
            ydl = yt.YoutubeDL(opts)
            try:
                info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=False)
            except Exception as e:
                err = str(e)[:200]
                continue
            req = info.get("requested_formats") or []
            v = a = None
            for f in req:
                if v is None and (f.get("vcodec") or "none") != "none":
                    v = f.get("url")
                elif a is None and (f.get("acodec") or "none") != "none":
                    a = f.get("url")
            if v and a:
                return {"ok": 1, "v": v, "a": a}
            err = "no requested_formats"
        return {"ok": 0, "err": err}


def main():
    w = Worker()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "ping":
                out = w.ping()
            elif op == "search":
                out = w.search(req.get("q") or "", int(req.get("n") or 12))
            elif op == "resolve":
                out = w.resolve(req.get("id") or "", int(req.get("h") or 480))
            else:
                out = {"ok": 0, "err": "unknown op"}
        except Exception as e:
            out = {"ok": 0, "err": str(e)[:200]}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
