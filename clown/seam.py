"""loopback hmac seam mu serves for tacitus/gitlog (spec §7.1, phase 5).

127.0.0.1 only, no caddy route, no public surface. signature covers
timestamp.nonce.method.path.body (same scheme as casu-discord-admin
auth.go), 300s window, nonce replay cache, shared secret in mode-600
env both sides (MU_CLOWN_SEAM_SECRET here, CLOWN_SEAM_SECRET in
casu-discord-admin). unset secret = seam off, fail closed.

endpoints (all hmac, all json):
  GET  /clown/healthz   heartbeat + counts + ai rooms + throttle
  POST /clown/flavor    {kind, ctx} -> {phrase}
  POST /clown/flavor/add {kind, text, by} -> {inserted}
  POST /clown/event     {kind: excuse|success, source, summary,
                         channel_id?, ctx?, exempt?, join?}
                        -> {emit, phrase, reason} rate-capped §7.2;
                        caller posts factual line + phrase, never
                        phrase alone.
  GET  /clown/url?mode=rand|find|list&q=&limit=
  GET  /clown/throttle  POST /clown/throttle {target,param,value}
                        POST /clown/throttle/reset {target}
  POST /clown/ai-room   {channel_id, state: on|off|absurd|kill,
                         absurdity?, by}
  POST /clown/purge     {user_id, what} | {what: seed}
  POST /clown/art-hide  {name, hide, by}
  GET  /clown/karma?user_id=
  GET  /clown/toys      registry summary (toys, verbs, hashes, refused)
  POST /clown/toys/register {toy,version,manifest_hash,base_url}
                        liveness/drift report only, cannot mint verbs
  POST /clown/toys/reload   re-read toys.d, last-known-good on refusal
"""

import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SEAM_PORT = int(os.environ.get("MU_CLOWN_SEAM_PORT", "8025"))


def sign(secret, ts, nonce, method, path, body):
    mac = hmac.new(secret.encode(), digestmod=hashlib.sha256)
    mac.update(f"{ts}.{nonce}.{method}.{path}.".encode())
    mac.update(body)
    return mac.hexdigest()


class Seam:
    def __init__(self, store, secret, intent_ok=lambda: True,
                 guild_id="", toys=None):
        self.store = store
        self.secret = secret
        self.intent_ok = intent_ok
        self.guild_id = str(guild_id or "")
        # clown.router.ToyService (discovery/health, lane C);
        # injected because registry imports this module for sign()
        self.toys = toys
        self._nonces = {}
        self._lock = threading.Lock()
        self.started = time.time()

    def verify(self, headers, method, path, body, now=None):
        ts = headers.get("x-casu-timestamp", "")
        nonce = headers.get("x-casu-nonce", "")
        sig = headers.get("x-casu-signature", "")
        if not ts or not nonce or not sig or len(nonce) > 128:
            return False
        try:
            ts_int = int(ts)
        except ValueError:
            return False
        now = int(time.time()) if now is None else now
        if ts_int < now - 300 or ts_int > now + 300:
            return False
        want = sign(self.secret, ts, nonce, method, path, body)
        if not hmac.compare_digest(want, sig):
            return False
        with self._lock:
            self._nonces = {n: e for n, e in self._nonces.items()
                            if e >= now}
            if nonce in self._nonces:
                return False  # replay
            self._nonces[nonce] = now + 600
        return True

    # -- routing (pure-ish: method, path, query, payload -> status, dict)
    def handle(self, method, raw_path, payload):
        parsed = urlparse(raw_path)
        path, query = parsed.path, parse_qs(parsed.query)
        store = self.store
        if method == "GET" and path == "/clown/healthz":
            return 200, {
                "ok": True, "service": "mu-clown-seam",
                "intent_ok": bool(self.intent_ok()),
                "guild_gate": bool(self.guild_id),
                "uptime_s": int(time.time() - self.started),
                "counts": store.health_counts(),
                "markov": store.markov_stats(),
                "ai": store.ai_rooms_all(),
                "throttle": store.throttle_all(),
                # additive (lane C): existing fields unchanged
                "toys": self.toys.counts() if self.toys else
                        {"registered": 0, "verbs": 0, "refused": 0,
                         "states": {}},
            }
        if method == "GET" and path == "/clown/toys":
            if self.toys is None:
                return 503, {"error": "toy registry unavailable"}
            return 200, self.toys.summary()
        if method == "POST" and path == "/clown/toys/register":
            if self.toys is None:
                return 503, {"error": "toy registry unavailable"}
            return self.toys.register(payload)
        if method == "POST" and path == "/clown/toys/reload":
            if self.toys is None:
                return 503, {"error": "toy registry unavailable"}
            return self.toys.reload()
        if method == "POST" and path == "/clown/flavor":
            kind = payload.get("kind")
            if kind not in ("excuse", "success"):
                return 400, {"error": "kind must be excuse|success"}
            return 200, {"phrase": store.flavor_draw(
                kind, payload.get("ctx") or {})}
        if method == "POST" and path == "/clown/flavor/add":
            kind, text = payload.get("kind"), (payload.get("text") or "")
            if kind not in ("excuse", "success") or not text.strip():
                return 400, {"error": "kind + text required"}
            if len(text) > 280:
                return 400, {"error": "280-char cap"}
            inserted = store.flavor_add(kind, text.strip(),
                                        added_by=payload.get("by"))
            return 200, {"inserted": inserted}
        if method == "POST" and path == "/clown/event":
            kind = payload.get("kind")
            if kind not in ("excuse", "success"):
                return 400, {"error": "kind must be excuse|success"}
            channel_id = str(payload.get("channel_id") or "")
            allowed, reason = store.event_phrase_allowed(
                channel_id, exempt=bool(payload.get("exempt")),
                join=bool(payload.get("join")))
            if not allowed:
                store.log_event(
                    "flavor-event-suppressed",
                    f"{kind} src={payload.get('source')} "
                    f"c={channel_id} reason={reason}")
                return 200, {"emit": False, "reason": reason}
            phrase = store.flavor_draw(kind, payload.get("ctx") or {})
            store.log_event(
                "flavor-event",
                f"{kind} src={payload.get('source')} c={channel_id} "
                f"summary={str(payload.get('summary') or '')[:120]}")
            return 200, {"emit": True, "phrase": phrase,
                         "reason": reason}
        if method == "GET" and path == "/clown/url":
            mode = (query.get("mode") or ["rand"])[0]
            q = (query.get("q") or [""])[0]
            try:
                limit = max(1, min(100, int(
                    (query.get("limit") or ["5"])[0])))
            except ValueError:
                limit = 5
            if mode == "rand":
                row = store.url_random()
                return 200, {"rows": [row] if row else [],
                             "total": store.url_count()}
            if mode == "find":
                rows, total = store.url_find(q, limit=limit)
                return 200, {"rows": rows, "total": total}
            if mode == "list":
                rows, total = store.url_list(limit=limit)
                return 200, {"rows": rows, "total": total}
            return 400, {"error": "mode must be rand|find|list"}
        if method == "GET" and path == "/clown/throttle":
            return 200, {"throttle": store.throttle_all()}
        if method == "POST" and path == "/clown/throttle":
            target = str(payload.get("target") or "").strip().lower()
            param = str(payload.get("param") or "").strip().lower()
            if not target or param not in (
                    "enabled", "group_size", "line_delay",
                    "group_delay", "cooldown_s"):
                return 400, {"error": "target + known param required"}
            return 200, {"throttle": store.throttle_set(
                target, param, payload.get("value"))}
        if method == "POST" and path == "/clown/throttle/reset":
            target = str(payload.get("target") or "").strip().lower()
            if not target:
                return 400, {"error": "target required"}
            return 200, {"removed": store.throttle_reset(target),
                         "throttle": store.throttle_all()}
        if method == "POST" and path == "/clown/ai-room":
            state = payload.get("state")
            by = payload.get("by")
            if state == "kill":
                return 200, {"ai": store.ai_kill(by=by)}
            channel_id = str(payload.get("channel_id") or "")
            if not channel_id:
                return 400, {"error": "channel_id required"}
            if state == "on":
                return 200, {"ai": store.ai_room_set(
                    channel_id, enabled=True, by=by)}
            if state == "off":
                return 200, {"ai": store.ai_room_set(
                    channel_id, enabled=False, by=by)}
            if state == "absurd":
                return 200, {"ai": store.ai_room_set(
                    channel_id,
                    absurdity=payload.get("absurdity", 2), by=by)}
            return 400, {"error": "state must be on|off|absurd|kill"}
        if method == "POST" and path == "/clown/purge":
            what = payload.get("what") or "all"
            if what == "seed":
                return 200, {"counts": store.purge_seed()}
            user_id = str(payload.get("user_id") or "")
            if not user_id or what not in (
                    "urls", "karma", "optout", "all"):
                return 400, {"error": "user_id + what required"}
            return 200, {"counts": store.purge_user(user_id, what)}
        if method == "POST" and path == "/clown/art-hide":
            name = str(payload.get("name") or "").strip()
            if not name:
                return 400, {"error": "name required"}
            changed = store.art_hide_set(
                name, bool(payload.get("hide")), by=payload.get("by"))
            return 200, {"changed": changed,
                         "hidden": sorted(store.art_hidden_names())}
        if method == "GET" and path == "/clown/cooldown":
            return 200, {"overrides": store.cooldown_overrides_all(),
                         "backstop": {"hourly": 600,
                                      "concurrent_heavy": 3}}
        if method == "POST" and path == "/clown/cooldown":
            scope = payload.get("scope")
            subject = str(payload.get("subject") or "")
            verb = str(payload.get("verb") or "").strip().lower()
            try:
                seconds = float(payload.get("seconds"))
            except (TypeError, ValueError):
                seconds = -1
            if scope not in ("user", "channel") or not subject.isdigit() \
                    or seconds < 0 or seconds > 86400:
                return 400, {"error": "scope user|channel, numeric "
                             "subject, seconds 0-86400 required"}
            return 200, {"overrides": store.cooldown_override_set(
                scope, subject, verb, seconds, by=payload.get("by"))}
        if method == "POST" and path == "/clown/cooldown/reset":
            scope = payload.get("scope")
            subject = str(payload.get("subject") or "")
            if scope not in ("user", "channel") or not subject.isdigit():
                return 400, {"error": "scope user|channel + numeric "
                             "subject required"}
            verb = payload.get("verb")
            return 200, {"removed": store.cooldown_override_reset(
                scope, subject,
                None if verb is None else str(verb).strip().lower()),
                "overrides": store.cooldown_overrides_all()}
        if method == "GET" and path == "/clown/karma":
            user_id = (query.get("user_id") or [""])[0]
            if not user_id:
                return 400, {"error": "user_id required"}
            return 200, store.karma_score(user_id)
        return 404, {"error": "unknown seam endpoint"}

    def serve(self, port=SEAM_PORT):
        seam = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _run(self, method):
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(min(length, 1 << 20)) \
                    if length else b""
                path = urlparse(self.path).path
                if not seam.verify(self.headers, method, path, body):
                    return self._json(401, {"error": "bad signature"})
                payload = {}
                if body:
                    try:
                        payload = json.loads(body)
                    except ValueError:
                        return self._json(400, {"error": "bad json"})
                try:
                    status, out = seam.handle(method, self.path, payload)
                except Exception as exc:  # never leak a stack to caller
                    status, out = 500, {"error": f"seam error: {exc}"}
                self._json(status, out)

            def _json(self, status, out):
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._run("GET")

            def do_POST(self):
                self._run("POST")

        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True, name="clown-seam")
        thread.start()
        return server


def maybe_start(store, intent_ok, guild_id, log=None, toys=None):
    """start seam iff secret configured; fail closed otherwise."""
    secret = os.environ.get("MU_CLOWN_SEAM_SECRET", "")
    if not secret:
        if log:
            log.info("clown seam off (MU_CLOWN_SEAM_SECRET unset)")
        return None
    seam = Seam(store, secret, intent_ok=intent_ok, guild_id=guild_id,
                toys=toys)
    server = seam.serve()
    if log:
        log.info("clown seam on 127.0.0.1:%d (hmac, loopback)", SEAM_PORT)
    return server
