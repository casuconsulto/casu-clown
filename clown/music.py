"""music read side (tcpbot Music.rb port, oz 2026-12-28).

public la.playa player api only: /now, /library, /playlists.
control (play/pause/queue/...) is acl-50 operator lane on irc
and deliberately not in mu; pond/yt need the pond machine token
and stay out until that credential is provisioned for mu.
formats mirror Music.rb format_now / music_search /
music_playlists / music_pls / music_help.
"""

import json
import os
import re
import time
import urllib.request

API_BASE = os.environ.get(
    "PLAYER_API_BASE", "https://api.casuconsulto.click/player")
TUNES_BASE = "https://tunes.casuconsulto.click"
PLS_URL = API_BASE + "/radio.pls"
STREAM_URL = API_BASE + "/radio.mp3"
LIBRARY_TTL = 600
SEARCH_LIMIT = 25

_library = {"at": 0.0, "tracks": None}


def _http_json(url, timeout=10, opener=None):
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "mu casu-clown / music",
                          "Accept": "application/json"})
        with (opener or urllib.request.urlopen)(
                req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read(1 << 24))
    except Exception:
        return None


def fmt_time(secs):
    s = max(0, round(float(secs or 0)))
    return f"{s // 60}:{s % 60:02d}"


def effective_now(data):
    """stream mode: station session is primary; top-level stale
    must not mask a playing station (Music.rb effective_now)."""
    if not isinstance(data, dict):
        return data
    sessions = data.get("sessions")
    if not isinstance(sessions, list):
        return data
    primary = next(
        (s for s in sessions if isinstance(s, dict)
         and s.get("session_id") == data.get("primary_session_id")),
        None)
    if primary is None:
        primary = next((s for s in sessions
                        if isinstance(s, dict) and not s.get("stale")),
                       None)
    if primary is None or primary.get("stale"):
        return data
    np = primary.get("now_playing")
    if not isinstance(np, dict) or not str(np.get("track_id") or ""):
        return data
    eff = dict(data)
    eff["stream"] = True
    eff["stale"] = False
    eff["is_playing"] = bool(np.get("is_playing"))
    eff["position_known"] = not data.get("stale")
    track = data.get("track")
    if not (isinstance(track, dict)
            and track.get("track_id") == np.get("track_id")):
        eff["track"] = {"track_id": np.get("track_id"),
                        "title": str(np.get("track_id")),
                        "artist": ""}
        eff["position_known"] = False
    return eff


def format_now(raw, with_link):
    if not isinstance(raw, dict):
        return "♪ music: player unreachable"
    data = effective_now(raw)
    track = data.get("track")
    if not (isinstance(track, dict)
            and str(track.get("title") or "").strip()):
        return "♪ music: nothing playing"
    title = str(track["title"]).strip()
    artist = str(track.get("artist") or "").strip()
    if data.get("stale"):
        return "♪ music: nothing playing (player stale)"
    state = "playing" if data.get("is_playing") else "paused"
    line = f"♪ {state}{' (radio)' if data.get('stream') else ''}: {title}"
    if artist:
        line += f" - {artist}"
    if data.get("position_known") is not False \
            and float(data.get("duration") or 0) > 0:
        line += (f" [{fmt_time(data.get('position'))}/"
                 f"{fmt_time(data.get('duration'))}]")
    if int(data.get("queue_total") or 0) > 0:
        line += (f" queue {int(data.get('queue_position') or 0) + 1}"
                 f"/{int(data['queue_total'])}")
    if data.get("shuffle"):
        line += " shuffle"
    rep = str(data.get("repeat") or "")
    if rep and rep != "off":
        line += f" repeat:{rep}"
    if with_link:
        link = str(track.get("short_url")
                   or track.get("listen_url") or "").strip()
        if link:
            if link.startswith("/"):
                link = TUNES_BASE + link
            line += f" | {link}"
    return line


def fetch_now(opener=None):
    return _http_json(API_BASE + "/now", opener=opener)


def library(opener=None):
    if _library["tracks"] is not None \
            and time.time() - _library["at"] < LIBRARY_TTL:
        return _library["tracks"]
    data = _http_json(API_BASE + "/library", timeout=20, opener=opener)
    tracks = data if isinstance(data, list) else None
    if tracks is not None:
        _library["at"] = time.time()
        _library["tracks"] = tracks
    return tracks


def _normalize(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def search_score(track, query):
    q = _normalize(query)
    if not q:
        return 0
    title = _normalize(track.get("title"))
    artist = _normalize(track.get("artist"))
    album = _normalize(track.get("album"))
    if title == q:
        return 100
    if f"{artist} {title}" == q or f"{title} {artist}" == q:
        return 90
    if title.startswith(q):
        return 80
    if q in title:
        return 70
    if q in artist:
        return 60
    if q in album:
        return 40
    words = q.split()
    hay = f"{title} {artist} {album}"
    hits = sum(1 for w in words if w in hay)
    return 10 * hits if hits == len(words) else 0


def rank_search(tracks, query, limit=SEARCH_LIMIT):
    scored = [(search_score(t, query), i, t)
              for i, t in enumerate(tracks)]
    scored = [s for s in scored if s[0] > 0]
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [t for _score, _i, t in scored[:limit]]


def format_track(track):
    title = str(track.get("title") or "").strip()
    artist = str(track.get("artist") or "").strip()
    return f"{title} - {artist}" if artist else title


def search_line(query, opener=None):
    tracks = library(opener=opener)
    if tracks is None:
        return "♪ music: library unreachable"
    results = rank_search(tracks, query)
    if not results:
        return f"♪ music: no matches for '{query}'"
    parts = [f"{i + 1}. {format_track(t)} [{t.get('id')}]"
             for i, t in enumerate(results)]
    # discord cap instead of irc 450/paste: numbered lines, cut
    # with a count rather than truncating mid-track.
    lines = []
    total = 0
    for part in parts:
        if total + len(part) + 1 > 1800:
            lines.append(f"+{len(parts) - len(lines)} more")
            break
        lines.append(part)
        total += len(part) + 1
    return "♪ " + "\n".join(lines)


def playlists_line(opener=None):
    data = _http_json(API_BASE + "/playlists", opener=opener)
    lists = data.get("playlists") if isinstance(data, dict) else None
    if not isinstance(lists, list):
        return "♪ music: playlists unreachable"
    top = sorted(lists, key=lambda p: -int(p.get("track_count") or 0))[:14]
    parts = [f"{p.get('name')} ({p.get('track_count')})" for p in top]
    line = "♪ playlists: " + " · ".join(parts)
    if len(lists) > len(top):
        line += f" · +{len(lists) - len(top)} more (play by name)"
    return line[:1900]


def pls_line():
    return (f"♪ radio (stream mode, follows oz): {PLS_URL} "
            f"| stream: {STREAM_URL}")


def help_line(nick):
    return (f"{nick}: :music.now :music.np :music.search <q> "
            ":music.playlists :music.pls :music.lyrics | control "
            "(acl 50, irc/tacitus lane): play pause next prev queue "
            "playlist volume shuffle repeat seek lyrics.on/off | "
            "pond (acl 10+): :music.pond :music.pond.search <q> "
            ":music.add <string> | :help music")


def lyrics_line():
    # mu has no lyrics engine; status is honestly off here, the
    # synced-lyrics surface lives on irc (acl 50 to enable).
    return "♪ lyrics: off in mu (:music.lyrics.on is irc, acl 50)"
