"""now playing (§5 faithful): silence when idle/stale/unreachable."""

import json
import os
import urllib.request

NP_URL = os.environ.get(
    "NP_URL", "https://api.casuconsulto.click/player/now")


def np_line(link=False, url=None, opener=None):
    try:
        req = urllib.request.Request(url or NP_URL)
        with (opener or urllib.request.urlopen)(req, timeout=3) as resp:
            if resp.status != 200:
                return ""
            st = json.loads(resp.read(1 << 20))
    except Exception:
        return ""
    track = st.get("track") or {}
    if not st.get("ok") or not st.get("is_playing") or st.get("stale") \
            or not track.get("title"):
        return ""
    line = "♪ NP: " + track["title"]
    if track.get("artist"):
        line += " - " + track["artist"]
    if link:
        u = track.get("short_url") or track.get("listen_url") or ""
        if u.startswith("/"):
            u = "https://tunes.casuconsulto.click" + u
        if u:
            line += " · " + u
    return line
