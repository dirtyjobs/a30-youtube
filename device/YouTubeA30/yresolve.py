#!/usr/bin/env python3
"""Fast YouTube resolve for the Miyoo A30 app (no yt-dlp).

    yresolve.py <videoId> <maxHeight>

Prints two lines: the video URL and the audio URL (H.264/mp4 + m4a, video no
taller than maxHeight), or exits 3 when YouTube still wants a login / bot
check after retries, so the caller can fall back to yt-dlp.

Why this shape (measured on the device):
  * yt-dlp costs ~17 s per resolve there (6 s of Python/yt-dlp import alone).
  * The innertube `player` endpoint answers in ~0.35 s, but only for a
    session (cookies + visitorData) taken from a tiny page fetch; a fresh
    request without one is refused 100% of the time ("Sign in to confirm
    you're not a bot"). sw.js_data (3 KB) is enough; the big watch page is
    the fallback when the check trips anyway. Retrying the same call 1-4
    times with that session usually gets through.
  * The VISIONOS client is the same one yt-dlp uses here: it needs no JS
    signature decipher, so its format URLs are directly playable.
  * curl cannot be used for the player call: its TLS fingerprint is refused
    every time (urllib/OpenSSL passes). Search still works via curl.
"""
import http.cookiejar
import json
import re
import sys
import urllib.request

UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36")
UA_VIS = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/26.0 Safari/605.1.15")
UA_IOS = "com.google.ios.youtube/20.11.6 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"
VIS_CLIENT = {
    "clientName": "VISIONOS", "clientVersion": "1.02",
    "deviceMake": "Apple", "deviceModel": "RealityDevice17,1",
    "userAgent": UA_VIS, "osName": "visionOS", "osVersion": "26.5.23O471",
    "hl": "en", "timeZone": "UTC", "utcOffsetMinutes": 0,
}
IOS_CLIENT = {
    "clientName": "IOS", "clientVersion": "20.11.6",
    "deviceMake": "Apple", "deviceModel": "iPhone16,2",
    "osName": "iPhone", "osVersion": "18.3.2.22D82",
    "hl": "en", "timeZone": "UTC", "utcOffsetMinutes": 0,
}
# Only the VISIONOS client. The IOS client still answers the player call when
# the bot check trips VISIONOS, but googlevideo refuses its formats to a
# plain HTTP client: no Range / open-ended "Range: bytes=0-" -> 403, only a
# bounded range gets 206, and ffmpeg always sends "Range: bytes=0-". So an
# IOS URL plays back as "403, app bounces to the menu"; retry VISIONOS with a
# fresh session instead (the app's yt-dlp worker is the fallback).
CLIENTS = [("VISIONOS", VIS_CLIENT, UA_VIS, "101", "1.02")]
PLAYER_URL = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"


def _session():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [("User-Agent", UA_WEB), ("Accept-Language", "en-us,en;q=0.5")]
    return op


def _visitor(op, vid):
    """Session + visitorData from the light sw.js_data page."""
    try:
        body = op.open("https://www.youtube.com/sw.js_data", timeout=20).read().decode("utf-8", "replace")
        m = re.search(r'"([Cg][A-Za-z0-9_\-]{40,})"', body)
        if m:
            return m.group(1)
    except Exception:
        pass
    return _visitor_page(op, vid)


def _visitor_page(op, vid):
    """Fallback: the watch page carries cookies + visitorData (1.3 MB)."""
    try:
        body = op.open("https://www.youtube.com/watch?v=%s&bpctr=9999999999&has_verified=1" % vid,
                       timeout=30).read().decode("utf-8", "replace")
        m = re.search(r'"visitorData":"([^"]+)"', body)
        return m.group(1) if m else None
    except Exception:
        return None


def _player(op, vid, visitor, client):
    _, cl, ua, cname, cver = client
    body = {
        "context": {"client": cl},
        "videoId": vid,
        "playbackContext": {"contentPlaybackContext": {
            "html5Preference": "HTML5_PREF_WANTS", "signatureTimestamp": 20802001}},
        "contentCheckOk": True, "racyCheckOk": True,
    }
    hdrs = {"Content-Type": "application/json", "User-Agent": ua,
            "Accept-Language": "en-us,en;q=0.5",
            "X-Youtube-Client-Name": cname, "X-Youtube-Client-Version": cver,
            "Origin": "https://www.youtube.com"}
    if visitor:
        hdrs["X-Goog-Visitor-Id"] = visitor
    req = urllib.request.Request(PLAYER_URL, data=json.dumps(body).encode(), headers=hdrs)
    try:
        return json.loads(op.open(req, timeout=25).read().decode("utf-8", "replace"))
    except Exception:
        return None


def _pick(formats, cap):
    """(video_url, audio_url) for the best H.264 mp4 <= cap + best m4a."""
    vid = None
    aud = None
    for f in formats:
        url = f.get("url")
        mime = f.get("mimeType") or ""
        if not url:
            continue
        br = f.get("bitrate") or 0
        if mime.startswith("video/mp4") and "avc1" in mime:
            h = f.get("height") or 0
            if h and h <= cap and (vid is None or (h, br) > (vid[0], vid[1])):
                vid = (h, br, url)
        elif mime.startswith("audio/mp4"):
            if aud is None or br > aud[0]:
                aud = (br, url)
    if not vid or not aud:
        return None
    return vid[2], aud[1]


def _playable(op, url, ua):
    """Probe exactly what ffmpeg will send: an open-ended "Range: bytes=0-"
    (googlevideo answers 403 to that for formats it will not serve, e.g. the
    IOS client's, while a bounded range would hide the problem)."""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": ua, "Range": "bytes=0-"})
        r = op.open(req, timeout=10)
        r.read(64)
        code = getattr(r, "status", None) or r.getcode()
        r.close()
        return code in (200, 206)
    except Exception:
        return False


def _attempts(op, vid, visitor, cap, n):
    """Rotate the clients over the same session; first usable pair wins.
    A pair only counts when a Range probe says googlevideo will serve it."""
    for i in range(n):
        client = CLIENTS[i % len(CLIENTS)]
        d = _player(op, vid, visitor, client)
        if not d:
            continue
        st = (d.get("playabilityStatus") or {}).get("status")
        if st == "OK":
            fmts = (d.get("streamingData") or {}).get("adaptiveFormats") or []
            pair = _pick(fmts, cap)
            if pair:
                if _playable(op, pair[0], client[2]) and _playable(op, pair[1], client[2]):
                    return pair
                print("yresolve: %s URLs refused (403), next attempt" % client[0],
                      file=sys.stderr)
        elif st not in ("LOGIN_REQUIRED", "CONTENT_CHECK_REQUIRED", None):
            return None        # unplayable / removed: yt-dlp can explain it
    return None


def resolve(vid, cap):
    op = _session()
    visitor = _visitor(op, vid)
    pair = _attempts(op, vid, visitor, cap, 12)
    if pair:
        return pair
    # the check tripped on every try: refresh the session from the watch page
    visitor = _visitor_page(op, vid)
    return _attempts(op, vid, visitor, cap, 6)


def main():
    if len(sys.argv) < 3:
        print("usage: yresolve.py <videoId> <maxHeight>", file=sys.stderr)
        return 2
    vid = sys.argv[1]
    try:
        cap = int(sys.argv[2])
    except ValueError:
        cap = 480
    if not re.match(r"^[A-Za-z0-9_\-]{11}$", vid or ""):
        return 2
    pair = resolve(vid, cap)
    if not pair:
        return 3
    sys.stdout.write(pair[0] + "\n" + pair[1] + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
