"""loopback hmac seam mu serves for tacitus/gitlog + toys.

127.0.0.1 only, no caddy route, no public surface. signature covers
timestamp.nonce.method.path.body (same scheme as casu-discord-admin
auth.go), 300s window, nonce replay cache, secrets in mode-600 env
both sides. unset secret = that principal is off, fail closed; the
seam itself starts when any principal is configured.

auth split (PLATFORM-SPEC.md §6): secrets are per-relationship,
never shared across them.
  operator  MU_CLOWN_SEAM_SECRET (tacitus/gitlog) authorizes the
            operator endpoints only.
  toy       MU_TOY_<TOY>_SECRET authorizes only that toy's
            register/post/jobs endpoints.
a toy secret on an operator endpoint is a 401, and vice versa —
a compromised toy cannot purge users or set cooldowns, and
tacitus cannot impersonate a toy. enqueue
(POST /clown/toys/<toy>/jobs) is router-internal: no secret
authorizes it over http at all; bot.py enqueues in-process.

operator endpoints (all hmac, all json):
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
  POST /clown/toys/reload   re-read toys.d, last-known-good on refusal

toy endpoints (that toy's secret only):
  POST /clown/toys/register {toy,version,manifest_hash,base_url}
                        liveness/drift report only, cannot mint verbs;
                        the toy named in the payload must be the toy
                        whose secret signed it
  POST /clown/toys/bacalima/jobs       enqueue — internal only, 401
                        over http for every secret (see above)
  GET  /clown/toys/bacalima/jobs/next  claim (ttl, duplicate no-op)
  POST /clown/toys/bacalima/jobs/ack   {message_id} -> drop
  POST /clown/toys/bacalima/post       {content, reply_to_message_id}
                        or {audio_base64, duration_secs}; relay as
                        mu, channel-locked, 30/hour
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SEAM_PORT = int(os.environ.get("MU_CLOWN_SEAM_PORT", "8025"))
# voice-variant post carries up to 2mb audio base64 (~2.7mb json);
# the old 1mb cap would truncate it into a signature failure
MAX_BODY_BYTES = 4 << 20

_TOY_SECRET_ENV = re.compile(r"^MU_TOY_([A-Z][A-Z0-9_]*)_SECRET$")
_TOY_PATH = re.compile(
    r"^/clown/toys/([a-z][a-z0-9-]*)/(post|jobs|jobs/next|jobs/ack)$")


def toy_secrets_from_environ(environ=None):
    """{toy_id: secret} from MU_TOY_<TOY>_SECRET env vars.
    toy ids are [a-z][a-z0-9-]*; env spells '-' as '_'
    (MU_TOY_CLOWN_CORE_SECRET -> clown-core). empty = unset."""
    env = os.environ if environ is None else environ
    secrets = {}
    for name, value in env.items():
        match = _TOY_SECRET_ENV.match(name)
        if match and value:
            secrets[match.group(1).lower().replace("_", "-")] = value
    return secrets


def sign(secret, ts, nonce, method, path, body):
    mac = hmac.new(secret.encode(), digestmod=hashlib.sha256)
    mac.update(f"{ts}.{nonce}.{method}.{path}.".encode())
    mac.update(body)
    return mac.hexdigest()


class Seam:
    def __init__(self, store, secret, intent_ok=lambda: True,
                 guild_id="", toys=None, toy_secrets=None,
                 bacalima=None):
        self.store = store
        # operator secret; "" = operator principal off, fail closed
        self.secret = secret or ""
        self.intent_ok = intent_ok
        self.guild_id = str(guild_id or "")
        # clown.router.ToyService (discovery/health, lane C);
        # injected because registry imports this module for sign()
        self.toys = toys
        # {toy_id: secret}; None = read MU_TOY_*_SECRET from env.
        # tests pass an explicit dict ({} = no toy principals).
        self.toy_secrets = toy_secrets_from_environ() \
            if toy_secrets is None else dict(toy_secrets)
        # clown.toys.bacalima.BacalimaRelay (queue + post relay),
        # injected by discord_surface with bot.py's poster callback;
        # None = bacalima endpoints 503, fail closed
        self.bacalima = bacalima
        self._nonces = {}
        self._lock = threading.Lock()
        self.started = time.time()

    def verify(self, headers, method, path, body, now=None,
               secret=None):
        """hmac check against one principal's secret (operator by
        default). an unset secret verifies nothing, ever."""
        secret = self.secret if secret is None else secret
        if not secret:
            return False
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
        want = sign(secret, ts, nonce, method, path, body)
        if not hmac.compare_digest(want, sig):
            return False
        with self._lock:
            self._nonces = {n: e for n, e in self._nonces.items()
                            if e >= now}
            if nonce in self._nonces:
                return False  # replay
            self._nonces[nonce] = now + 600
        return True

    def authorize(self, headers, method, path, payload, body):
        """which principal signed this request, or None (-> 401).

        the auth split (§6) lives here and nowhere else: operator
        endpoints take only the operator secret; register takes
        only the secret of the toy named in the payload; a toy's
        post/jobs endpoints take only that toy's secret; enqueue
        takes no secret at all (router-internal, in-process).
        cross-presentation is a 401 in both directions because the
        other principal's secret is never even tried."""
        if method == "POST" and path == "/clown/toys/register":
            toy_id = str((payload or {}).get("toy") or "")
            secret = self.toy_secrets.get(toy_id, "")
            if self.verify(headers, method, path, body,
                           secret=secret):
                return f"toy:{toy_id}"
            return None
        match = _TOY_PATH.match(path)
        if match:
            toy_id, action = match.groups()
            if action == "jobs":
                return None  # enqueue is internal-only, not http
            secret = self.toy_secrets.get(toy_id, "")
            if self.verify(headers, method, path, body,
                           secret=secret):
                return f"toy:{toy_id}"
            return None
        if self.verify(headers, method, path, body):
            return "operator"
        return None

    # -- routing (pure-ish: method, path, query, payload -> status, dict)
    # principal is what authorize() established ("operator",
    # "toy:<id>"); "internal" is in-process only (bot.py enqueue)
    # and can never arrive over http. the default keeps direct
    # in-process callers (tests, operator tooling) working.
    def handle(self, method, raw_path, payload, principal="operator"):
        parsed = urlparse(raw_path)
        path, query = parsed.path, parse_qs(parsed.query)
        store = self.store
        payload = payload or {}
        # toy endpoints first: each demands its own principal
        if method == "POST" and path == "/clown/toys/register":
            if principal != f"toy:{payload.get('toy')}":
                return 401, {"error": "bad signature"}
            if self.toys is None:
                return 503, {"error": "toy registry unavailable"}
            return self.toys.register(payload)
        match = _TOY_PATH.match(path)
        if match:
            return self._handle_toy(match.group(1), match.group(2),
                                    method, payload, principal)
        if principal != "operator":
            return 401, {"error": "bad signature"}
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

    def _handle_toy(self, toy_id, action, method, payload, principal):
        """one toy's post/jobs endpoints (§5). only bacalima has a
        listener today; the shape is the generic one, so a second
        async toy is a relay object + a branch here, not a redesign.
        enqueue demands the in-process internal principal."""
        if action == "jobs":
            if principal != "internal":
                return 401, {"error": "bad signature"}
            if method != "POST":
                return 404, {"error": "unknown seam endpoint"}
        elif principal != f"toy:{toy_id}":
            return 401, {"error": "bad signature"}
        if toy_id != "bacalima":
            return 404, {"error": f"toy {toy_id!r} has no listener "
                         "endpoints"}
        if self.bacalima is None:
            return 503, {"error": "bacalima relay unavailable"}
        if action == "jobs":
            return self.bacalima.enqueue(payload)
        if action == "jobs/next" and method == "GET":
            return self.bacalima.claim()
        if action == "jobs/ack" and method == "POST":
            return self.bacalima.ack(payload)
        if action == "post" and method == "POST":
            return self.bacalima.post(payload)
        return 404, {"error": "unknown seam endpoint"}

    def enqueue_bacalima(self, payload):
        """router-internal enqueue, in-process only (bot.py). goes
        through handle() so the channel lock + queue shape are the
        same ones the http endpoints serve."""
        return self.handle("POST", "/clown/toys/bacalima/jobs",
                           payload, principal="internal")

    def serve(self, port=SEAM_PORT):
        seam = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _run(self, method):
                try:
                    length = int(self.headers.get("content-length")
                                 or 0)
                except ValueError:
                    length = 0
                if length > MAX_BODY_BYTES:
                    return self._json(413, {"error": "body too large"})
                body = self.rfile.read(length) if length else b""
                path = urlparse(self.path).path
                # parse before auth only to learn which toy a
                # register call claims to be; the signature still
                # covers the raw body and decides everything
                payload, bad_json = {}, False
                if body:
                    try:
                        payload = json.loads(body)
                    except ValueError:
                        bad_json = True
                    if not isinstance(payload, dict):
                        payload, bad_json = {}, True
                principal = seam.authorize(
                    self.headers, method, path, payload, body)
                if principal is None:
                    return self._json(401, {"error": "bad signature"})
                if bad_json:
                    return self._json(400, {"error": "bad json"})
                try:
                    status, out = seam.handle(
                        method, self.path, payload,
                        principal=principal)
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
        server.seam = seam  # in-process callers (enqueue, tests)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True, name="clown-seam")
        thread.start()
        return server


def maybe_start(store, intent_ok, guild_id, log=None, toys=None,
                bacalima=None, environ=None):
    """start seam iff any principal is configured (operator or a
    toy secret); each endpoint then fails closed on its own unset
    secret. no principal at all = seam off."""
    env = os.environ if environ is None else environ
    secret = env.get("MU_CLOWN_SEAM_SECRET", "")
    toy_secrets = toy_secrets_from_environ(env)
    if not secret and not toy_secrets:
        if log:
            log.info("clown seam off (no MU_CLOWN_SEAM_SECRET or "
                     "MU_TOY_*_SECRET configured)")
        return None
    seam = Seam(store, secret, intent_ok=intent_ok, guild_id=guild_id,
                toys=toys, toy_secrets=toy_secrets, bacalima=bacalima)
    server = seam.serve()
    if log:
        log.info("clown seam on 127.0.0.1:%d (hmac, loopback, "
                 "operator=%s toys=%s)", SEAM_PORT,
                 "on" if secret else "off",
                 ",".join(sorted(toy_secrets)) or "none")
    return server
