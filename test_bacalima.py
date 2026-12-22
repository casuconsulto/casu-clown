"""bacalima toy endpoints + seam auth split (PLATFORM-SPEC.md
§4.5/§5/§6/§8.4, oz 2026-12-21 bot-posted audio transcribes).

pins: per-toy secret authorizes only that toy's register/post/
jobs, operator secret only operator endpoints, cross-presentation
401 both ways, unset secret fail-closed, enqueue internal-only,
claim ttl + duplicate claim no-op + ack drops, channel lock 403,
rate cap 30/hour, receipt wording, bot author accepted + mu
excluded, #bacalima excluded from clown learning/cache/recording,
BACALIMA_QUEUE default relay."""
import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clown import seam as seam_mod
from clown.store import Store
from clown.toys import bacalima

CHAN = bacalima.DEFAULT_CHANNEL_ID
OTHER_CHAN = "999999999999999999"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def job(message_id="111", channel_id=CHAN, **over):
    payload = {"message_id": message_id, "channel_id": channel_id,
               "author_name": "someone", "content": "",
               "attachment_url": "https://cdn.example/voice.ogg",
               "filename": "voice-message.ogg"}
    payload.update(over)
    return payload


def relay(clock=None, poster=None, rate_cap=bacalima.RATE_CAP):
    queue = bacalima.ListenerQueue(clock=clock or time.time)
    return bacalima.BacalimaRelay(queue, CHAN, poster=poster,
                                  rate_cap=rate_cap,
                                  clock=clock or time.time)


# -- flag ----------------------------------------------------------------

def test_queue_mode_default_relay():
    assert bacalima.queue_mode({}) == "relay"
    assert bacalima.queue_mode({"BACALIMA_QUEUE": ""}) == "relay"
    assert bacalima.queue_mode({"BACALIMA_QUEUE": "relay"}) == "relay"
    assert bacalima.queue_mode({"BACALIMA_QUEUE": "clown"}) == "clown"
    assert bacalima.queue_mode({"BACALIMA_QUEUE": " Clown "}) == "clown"
    # typo at cutover keeps today's path, never black-holes
    assert bacalima.queue_mode({"BACALIMA_QUEUE": "clwon"}) == "relay"


def test_bot_wiring_pins():
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "bot.py")).read()
    assert "BACALIMA_QUEUE_MODE" in src
    assert "queue_mode()" in src  # flag logic, default relay
    # pre-loop-guard: the bacalima hook runs before author.bot
    assert src.index("_bacalima.handle_message") \
        < src.index("if message.author.bot:")
    # poster injection + internal enqueue, no new verbs
    assert "set_toy_poster" in src
    assert "bacalima_enqueue_internal" in src


# -- queue shape (lifted from gigglebitch-api bacalima_relay.py) ----------

def test_queue_enqueue_duplicate_full_validation():
    queue = bacalima.ListenerQueue(max_jobs=2)
    code, out = queue.enqueue(job("111"))
    assert code == 200 and out == {"ok": True, "queued": True,
                                   "depth": 1}
    code, out = queue.enqueue(job("111"))  # duplicate: no-op
    assert code == 200 and out["queued"] is False
    assert out["reason"] == "duplicate" and queue.depth() == 1
    assert queue.enqueue(job("222"))[0] == 200
    code, out = queue.enqueue(job("333"))  # full
    assert code == 429 and queue.depth() == 2
    assert queue.enqueue(job("not-a-snowflake"))[0] == 400
    assert queue.enqueue(job("444",
                             attachment_url="http://x/y.ogg"))[0] == 400


def test_queue_claim_ttl_duplicate_ack():
    clock = Clock()
    queue = bacalima.ListenerQueue(clock=clock)
    queue.enqueue(job("111"))
    queue.enqueue(job("222"))
    first = queue.claim()
    assert first["message_id"] == "111"
    assert first["claimed_at"] == clock.t
    # duplicate claim is a no-op for the claimed job: the next
    # claim gets the other job, never 111 twice under a fresh claim
    assert queue.claim()["message_id"] == "222"
    assert queue.claim() is None
    clock.advance(bacalima.CLAIM_TTL_S - 1)
    assert queue.claim() is None  # claims still fresh
    clock.advance(2)  # past the ttl: claimable again, oldest first
    assert queue.claim()["message_id"] == "111"
    # ack drops; acking again / unknown ids are no-ops
    assert queue.ack("111") == 1
    assert queue.ack("111") == 1
    assert queue.ack("999") == 1
    clock.advance(bacalima.CLAIM_TTL_S + 1)
    assert queue.claim()["message_id"] == "222"
    assert queue.ack("222") == 0
    assert queue.claim() is None


def test_queue_persists_to_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sub", "queue.json")
        queue = bacalima.ListenerQueue(path)
        queue.enqueue(job("111"))
        queue.claim()
        reloaded = bacalima.ListenerQueue(path)
        assert reloaded.depth() == 1
        assert reloaded.claim() is None  # claim survived restart
        assert reloaded.ack("111") == 0
        assert bacalima.ListenerQueue(path).depth() == 0


# -- relay: channel lock, rate cap, post shapes ----------------------------

def test_relay_enqueue_channel_lock():
    r = relay()
    assert r.enqueue(job("111"))[0] == 200
    code, out = r.enqueue(job("222", channel_id=OTHER_CHAN))
    assert code == 403 and "error" in out
    code, _ = r.enqueue(job("333", channel_id=""))
    assert code == 403  # fail closed: no channel named, no queueing
    assert r.queue.depth() == 1


def test_relay_post_channel_lock_and_shapes():
    posted = []

    def poster(**kwargs):
        posted.append(kwargs)
        return {"message_id": "555", "channel_id": kwargs["channel_id"]}

    r = relay(poster=poster)
    code, out = r.post({"content": "sounds out",
                        "reply_to_message_id": "111"})
    assert code == 200 and out == {"ok": True, "message_id": "555",
                                   "channel_id": CHAN}
    assert posted[-1]["channel_id"] == CHAN
    assert posted[-1]["reply_to_message_id"] == "111"
    # poller-era alias: message_id means reply target
    code, _ = r.post({"content": "again", "message_id": "222"})
    assert code == 200 and posted[-1]["reply_to_message_id"] == "222"
    # naming another channel is 403, never a redirect
    code, _ = r.post({"content": "spam", "channel_id": OTHER_CHAN})
    assert code == 403 and len(posted) == 2
    # naming the locked channel explicitly is fine
    assert r.post({"content": "ok", "channel_id": CHAN})[0] == 200
    # validation: relay caps preserved
    assert r.post({})[0] == 400
    assert r.post({"content": "  "})[0] == 400
    assert r.post({"content": "x" * 1901})[0] == 400
    assert r.post({"content": "x",
                   "reply_to_message_id": "nope"})[0] == 400
    assert r.post({"content": "x", "audio_base64": "AAAA",
                   "duration_secs": 1})[0] == 400
    # voice variant
    audio = base64.b64encode(b"ogg-bytes").decode()
    code, _ = r.post({"audio_base64": audio, "duration_secs": 2.5})
    assert code == 200 and posted[-1]["audio"] == b"ogg-bytes"
    assert posted[-1]["duration_secs"] == 2.5
    assert r.post({"audio_base64": "!!not-b64!!",
                   "duration_secs": 1})[0] == 400
    assert r.post({"audio_base64": audio,
                   "duration_secs": 121})[0] == 400


def test_relay_post_rate_cap_30_per_hour():
    assert bacalima.RATE_CAP == 30
    assert bacalima.RATE_WINDOW_S == 3600
    clock = Clock()
    posted = []
    r = relay(clock=clock,
              poster=lambda **kw: posted.append(kw) or
              {"message_id": "1"})
    # a channel-lock refusal spends no rate slot
    assert r.post({"content": "x", "channel_id": OTHER_CHAN})[0] == 403
    for i in range(30):
        assert r.post({"content": f"post {i}"})[0] == 200
    code, out = r.post({"content": "one too many"})
    assert code == 429 and "rate cap" in out["error"]
    assert len(posted) == 30
    clock.advance(3601)  # window slides, posting works again
    assert r.post({"content": "back"})[0] == 200


def test_relay_post_fail_closed():
    # no poster wired (no discord client): 503, nothing queued
    assert relay(poster=None).post({"content": "x"})[0] == 503

    def boom(**kwargs):
        raise RuntimeError("discord said no")

    code, out = relay(poster=boom).post({"content": "x"})
    assert code == 502
    assert out["error"] == "discord post failed: RuntimeError"
    # unconfigured channel: 503 both directions
    r = bacalima.BacalimaRelay(bacalima.ListenerQueue(), "",
                               poster=lambda **kw: {})
    assert r.post({"content": "x"})[0] == 503
    assert r.enqueue(job("111"))[0] == 503


# -- seam auth split ---------------------------------------------------------

def fresh_store():
    return Store(os.path.join(tempfile.mkdtemp(), "c.sqlite3"))


def make_seam(operator="operator-secret", toy_secrets=None,
              poster=None):
    if toy_secrets is None:
        toy_secrets = {"bacalima": "bacalima-secret",
                       "dl": "dl-secret"}
    r = relay(poster=poster or (lambda **kw: {"message_id": "777"}))
    seam = seam_mod.Seam(fresh_store(), operator, guild_id="123",
                         toy_secrets=toy_secrets, bacalima=r)
    return seam, r


def signed(port, method, path, payload=None, secret="operator-secret",
           nonce=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    ts = str(int(time.time()))
    nonce = nonce or f"n{time.time_ns()}"
    headers = {"x-casu-timestamp": ts, "x-casu-nonce": nonce,
               "x-casu-signature": seam_mod.sign(
                   secret, ts, nonce, method, path, body),
               "content-type": "application/json"}
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body or None,
        headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_seam_auth_split_cross_401():
    seam, r = make_seam()
    # internal enqueue seeds one job (router-internal, in-process)
    code, out = seam.enqueue_bacalima(job("111"))
    assert code == 200 and out["queued"]
    server = seam.serve(port=0)
    port = server.server_address[1]
    try:
        op, toy, dl = "operator-secret", "bacalima-secret", "dl-secret"
        # operator endpoint: operator ok, toy secrets 401
        assert signed(port, "GET", "/clown/toys", secret=op)[0] == 503
        # (503 = registry not wired in this seam; auth passed)
        assert signed(port, "GET", "/clown/toys", secret=toy)[0] == 401
        assert signed(port, "GET", "/clown/healthz", secret=toy)[0] == 401
        assert signed(port, "POST", "/clown/purge",
                      {"user_id": "1", "what": "all"},
                      secret=toy)[0] == 401
        # toy endpoints: that toy ok, operator + other toy 401
        code, out = signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                           secret=toy)
        assert code == 200 and out["job"]["message_id"] == "111"
        assert signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                      secret=op)[0] == 401
        assert signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                      secret=dl)[0] == 401
        assert signed(port, "POST", "/clown/toys/bacalima/post",
                      {"content": "sounds"}, secret=toy)[0] == 200
        assert signed(port, "POST", "/clown/toys/bacalima/post",
                      {"content": "sounds"}, secret=op)[0] == 401
        assert signed(port, "POST", "/clown/toys/bacalima/jobs/ack",
                      {"message_id": "111"}, secret=toy)[0] == 200
        assert signed(port, "POST", "/clown/toys/bacalima/jobs/ack",
                      {"message_id": "111"}, secret=op)[0] == 401
        # enqueue over http: no secret authorizes it, ever
        for secret in (op, toy, dl):
            assert signed(port, "POST", "/clown/toys/bacalima/jobs",
                          job("222"), secret=secret)[0] == 401
        assert r.queue.depth() == 0  # acked; http enqueues refused
        # register: only the named toy's secret
        assert signed(port, "POST", "/clown/toys/register",
                      {"toy": "bacalima"}, secret=toy)[0] == 503
        # (503 = registry not wired; auth passed)
        assert signed(port, "POST", "/clown/toys/register",
                      {"toy": "bacalima"}, secret=op)[0] == 401
        assert signed(port, "POST", "/clown/toys/register",
                      {"toy": "dl"}, secret=toy)[0] == 401
        assert signed(port, "POST", "/clown/toys/register",
                      {"toy": "bacalima"}, secret=dl)[0] == 401
        # unsigned / wrong secret
        assert signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                      secret="wrong")[0] == 401
    finally:
        server.shutdown()


def test_seam_unset_secrets_fail_closed():
    # toy secret unset: toy endpoints 401 even signed with ""-ish
    seam, _r = make_seam(toy_secrets={})
    server = seam.serve(port=0)
    port = server.server_address[1]
    try:
        assert signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                      secret="bacalima-secret")[0] == 401
        assert signed(port, "POST", "/clown/toys/register",
                      {"toy": "bacalima"},
                      secret="bacalima-secret")[0] == 401
        assert signed(port, "GET", "/clown/healthz")[0] == 200
    finally:
        server.shutdown()
    # operator secret unset: operator 401, toy still works
    seam, _r = make_seam(operator="")
    server = seam.serve(port=0)
    port = server.server_address[1]
    try:
        assert signed(port, "GET", "/clown/healthz",
                      secret="operator-secret")[0] == 401
        assert signed(port, "GET", "/clown/toys/bacalima/jobs/next",
                      secret="bacalima-secret")[0] == 200
    finally:
        server.shutdown()


def test_seam_handle_principal_enforcement():
    seam, _r = make_seam()
    # direct handle() calls enforce the same split
    assert seam.handle("POST", "/clown/toys/bacalima/post",
                       {"content": "x"},
                       principal="operator")[0] == 401
    assert seam.handle("GET", "/clown/healthz", {},
                       principal="toy:bacalima")[0] == 401
    assert seam.handle("POST", "/clown/toys/bacalima/jobs",
                       job("111"), principal="toy:bacalima")[0] == 401
    assert seam.handle("POST", "/clown/toys/bacalima/jobs",
                       job("111"), principal="internal")[0] == 200
    # a toy with a secret but no listener: 404 after auth
    assert seam.handle("GET", "/clown/toys/dl/jobs/next", {},
                       principal="toy:dl")[0] == 404
    # channel lock through the seam: post naming another channel
    assert seam.handle("POST", "/clown/toys/bacalima/post",
                       {"content": "x", "channel_id": OTHER_CHAN},
                       principal="toy:bacalima")[0] == 403
    # internal enqueue channel lock too
    assert seam.enqueue_bacalima(
        job("222", channel_id=OTHER_CHAN))[0] == 403


def test_toy_secrets_from_environ():
    env = {"MU_TOY_BACALIMA_SECRET": "a",
           "MU_TOY_CLOWN_CORE_SECRET": "b",
           "MU_TOY_EMPTY_SECRET": "",
           "MU_CLOWN_SEAM_SECRET": "operator",
           "BACALIMA_SERVICE_TOKEN": "bearer"}
    assert seam_mod.toy_secrets_from_environ(env) == {
        "bacalima": "a", "clown-core": "b"}


def test_maybe_start_fail_closed_and_toy_only():
    calls = []
    original = seam_mod.Seam.serve
    seam_mod.Seam.serve = lambda self, port=0: calls.append(self) \
        or "server"
    try:
        assert seam_mod.maybe_start(
            fresh_store(), lambda: True, "123",
            environ={}) is None
        assert calls == []  # no principal configured: seam off
        server = seam_mod.maybe_start(
            fresh_store(), lambda: True, "123",
            environ={"MU_TOY_BACALIMA_SECRET": "toy-secret"})
        assert server == "server" and len(calls) == 1
        assert calls[0].secret == ""  # operator off, toy on
        assert calls[0].toy_secrets == {"bacalima": "toy-secret"}
    finally:
        seam_mod.Seam.serve = original


# -- enqueue hook with fakes (oz: bot audio transcribes, mu excluded) ------

class FakeAuthor:
    def __init__(self, id, name="someone", bot=False):
        self.id, self.name, self.bot = id, name, bot


class FakeChannel:
    def __init__(self, id):
        self.id = id


class FakeAttachment:
    def __init__(self, filename="voice-message.ogg",
                 content_type="audio/ogg"):
        self.filename = filename
        self.content_type = content_type
        self.url = "https://cdn.example/voice.ogg"


class FakeMessage:
    def __init__(self, author, channel_id=int(CHAN), attachments=None,
                 id=111, content=""):
        self.author = author
        self.channel = FakeChannel(channel_id)
        self.attachments = attachments if attachments is not None \
            else [FakeAttachment()]
        self.id, self.content = id, content
        self.replies = []

    async def reply(self, text, mention_author=True):
        self.replies.append((text, mention_author))


def run_hook(message, enqueue, bot_user_id=999):
    return asyncio.run(bacalima.handle_message(
        message, channel_id=CHAN, bot_user_id=bot_user_id,
        enqueue=enqueue))


def test_enqueue_bot_author_accepted_mu_excluded():
    jobs = []

    def enqueue(payload):
        jobs.append(payload)
        return 200, {"ok": True, "queued": True}

    # another bot's audio transcribes (oz 2026-12-21)
    msg = FakeMessage(FakeAuthor(42, "otherbot", bot=True))
    assert run_hook(msg, enqueue) is True
    assert len(jobs) == 1 and jobs[0]["author_name"] == "otherbot"
    assert jobs[0]["channel_id"] == CHAN
    assert msg.replies == [(bacalima.RECEIPT_QUEUED, False)]
    assert bacalima.RECEIPT_QUEUED == "heard. chewing on the sounds…"
    # human too, obviously
    msg = FakeMessage(FakeAuthor(43, "human"))
    assert run_hook(msg, enqueue) is True and len(jobs) == 2
    # mu itself: consumed, never enqueued, no receipt loop
    msg = FakeMessage(FakeAuthor(999, "mu", bot=True))
    assert run_hook(msg, enqueue) is True
    assert len(jobs) == 2 and msg.replies == []
    # non-audio in the channel: consumed (excluded from clown),
    # not enqueued
    msg = FakeMessage(FakeAuthor(43, "human"),
                      attachments=[FakeAttachment("cat.png",
                                                  "image/png")])
    assert run_hook(msg, enqueue) is True and len(jobs) == 2
    msg = FakeMessage(FakeAuthor(43, "human"), attachments=[])
    assert run_hook(msg, enqueue) is True and len(jobs) == 2
    # other channel: not the listener's business at all
    msg = FakeMessage(FakeAuthor(42, "otherbot", bot=True),
                      channel_id=int(OTHER_CHAN))
    assert run_hook(msg, enqueue) is False and len(jobs) == 2


def test_enqueue_receipt_wording_paths():
    human = FakeAuthor(43, "human")
    # duplicate: silence
    msg = FakeMessage(human)
    run_hook(msg, lambda p: (200, {"ok": True, "queued": False,
                                   "reason": "duplicate"}))
    assert msg.replies == []
    # failure status: couldn't-queue receipt, verbatim
    msg = FakeMessage(human)
    run_hook(msg, lambda p: (503, {"error": "down"}))
    assert msg.replies == [(bacalima.RECEIPT_FAILED, False)]
    assert bacalima.RECEIPT_FAILED \
        == "couldn't queue that one — try again?"
    # enqueue raising: same receipt, hook still consumes
    def boom(payload):
        raise RuntimeError("queue exploded")

    msg = FakeMessage(human)
    assert run_hook(msg, boom) is True
    assert msg.replies == [(bacalima.RECEIPT_FAILED, False)]
    # not configured (relay token unset): silence, as today
    msg = FakeMessage(human)
    assert run_hook(msg, lambda p: None) is True
    assert msg.replies == []
    # async enqueue (relay path) works too
    async def aenqueue(payload):
        return 200, {"ok": True, "queued": True}

    msg = FakeMessage(human)
    assert run_hook(msg, aenqueue) is True
    assert msg.replies == [(bacalima.RECEIPT_QUEUED, False)]


def test_bacalima_excluded_from_clown_surface():
    """§4.5 pin: handle_message/delete/edit in #bacalima return
    before the engine exists — no learning, recent cache, or
    recording can happen, whoever calls the surface."""
    from clown import discord_surface

    def forbidden_engine():
        raise AssertionError("engine must not be touched")

    original = discord_surface.engine
    discord_surface.engine = forbidden_engine
    try:
        msg = FakeMessage(FakeAuthor(43, "human"))
        assert asyncio.run(
            discord_surface.handle_message(msg)) is False
        assert asyncio.run(
            discord_surface.handle_delete(msg)) is None
        assert asyncio.run(
            discord_surface.handle_edit(msg, msg)) is None
    finally:
        discord_surface.engine = original


def test_manifest_declares_hmac_toy_auth():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "toys.d", "bacalima.json")
    manifest = json.load(open(path))
    assert manifest["toy"] == "bacalima"
    assert manifest["kind"] == "async"
    assert manifest["commands"] == []  # no new verbs
    assert manifest["auth"] == {"scheme": "hmac",
                                "secret_env": "MU_TOY_BACALIMA_SECRET"}
    assert manifest["listeners"][0]["channel_id_env"] \
        == "BACALIMA_CHANNEL_ID"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"pass {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    raise SystemExit(1 if failures else 0)
