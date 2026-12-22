"""bacalima async channel toy (PLATFORM-SPEC.md §4.5/§5/§8.4).

the queue + channel-locked relay that used to live in
gigglebitch-api (bacalima_relay.py), generalized and rehomed to
the clown: mu is the identity holder, so mu-voice relay belongs
here, and gigglebitch stops hosting another toy's plumbing.

shape, lifted from the relay with behavior preserved:
  enqueue   router-internal only (bot.py on_message, pre-loop-guard
            for #bacalima only — oz 2026-12-21: bot-posted audio
            in that channel transcribes; mu itself excluded).
            never an http capability: no secret authorizes it.
  claim     GET .../jobs/next (toy secret): first unclaimed job,
            or one whose claim is older than the ttl (600s).
            a duplicate claim while a claim is fresh is a no-op
            for that job — it is skipped, never handed out twice.
  ack       POST .../jobs/ack (toy secret): drops the job;
            acking an unknown id is a no-op.
  post      POST .../post (toy secret): relay as mu through the
            poster callback bot.py injects (the seam has no
            discord client; bot.py owns it). channel-locked to
            BACALIMA_CHANNEL_ID, rate-capped 30/hour, text reply
            or voice variant, exactly the relay's caps.

listener traffic does not train the clown, does not enter the
recent cache, and is not recorded (§4.5): bot.py consumes every
#bacalima message here and returns before the clown surface.

cutover is an env flip, not a deploy: BACALIMA_QUEUE=clown|relay
(default relay = today's gigglebitch-api path, rollback is the
same flip back). this module is stdlib-only so importing it can
never take the bot down.
"""

import base64
import inspect
import json
import os
import re
import threading
import time
from pathlib import Path

TOY_ID = "bacalima"
DEFAULT_CHANNEL_ID = "1582911912558067887"  # #bacalima, the lab
SNOWFLAKE = re.compile(r"^\d{1,20}$")
CLAIM_TTL_S = 600
MAX_JOBS = 100
RATE_CAP = 30            # posts per window (relay parity)
RATE_WINDOW_S = 3600
MAX_CONTENT_CHARS = 1900  # relay cap (discord's is 2000)
MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_DURATION_SECS = 120

# receipt wording, preserved verbatim from bot.py / spec §7:
# tiling takes ~2min and silence reads as broken, so a fresh
# queueing says so; a duplicate says nothing; a failure says so.
RECEIPT_QUEUED = "heard. chewing on the sounds…"
RECEIPT_FAILED = "couldn't queue that one — try again?"

_AUDIO_SUFFIXES = (".ogg", ".mp3", ".wav", ".m4a")


def queue_mode(environ=None):
    """BACALIMA_QUEUE=clown|relay, default relay. anything that is
    not exactly "clown" is relay — the rollback-safe side: a typo
    at cutover keeps today's path instead of black-holing jobs."""
    env = os.environ if environ is None else environ
    raw = str(env.get("BACALIMA_QUEUE") or "").strip().lower()
    return "clown" if raw == "clown" else "relay"


def configured_channel_id(environ=None):
    env = os.environ if environ is None else environ
    return str(env.get("BACALIMA_CHANNEL_ID") or DEFAULT_CHANNEL_ID)


def is_listener_channel(channel_id, environ=None):
    return str(channel_id) == configured_channel_id(environ)


def audio_attachment(attachments):
    """first audio attachment on a message, or None (bot.py's
    exact rule: audio/* content type or a known audio suffix)."""
    for att in attachments or []:
        if (getattr(att, "content_type", None) or "").startswith(
                "audio/") or \
                (getattr(att, "filename", "") or "").endswith(
                    _AUDIO_SUFFIXES):
            return att
    return None


def job_payload(message, attachment):
    """the job dict the vm poller consumes (relay shape, plus
    channel_id so enqueue can enforce the channel lock)."""
    return {
        "message_id": str(message.id),
        "channel_id": str(message.channel.id),
        "author_name": message.author.name,
        "content": message.content or "",
        "attachment_url": attachment.url,
        "filename": attachment.filename,
    }


class ListenerQueue:
    """file-backed job queue, generalized from bacalima_relay.py:
    claim with ttl, ack drops, duplicate enqueue/claim no-ops.
    path=None keeps it in memory (tests). corrupt file = empty
    queue, same as the relay."""

    def __init__(self, path=None, claim_ttl_s=CLAIM_TTL_S,
                 max_jobs=MAX_JOBS, clock=time.time):
        self.path = Path(path) if path else None
        self.claim_ttl_s = claim_ttl_s
        self.max_jobs = max_jobs
        self.clock = clock
        self._lock = threading.Lock()
        self._jobs = self._load() if self.path else []

    def _load(self):
        if not self.path.exists():
            return []
        try:
            jobs = json.loads(self.path.read_text())
            return jobs if isinstance(jobs, list) else []
        except Exception:
            return []

    def _save_locked(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._jobs))
        tmp.replace(self.path)

    def depth(self):
        with self._lock:
            return len(self._jobs)

    def enqueue(self, payload):
        """-> (status, dict). duplicate message_id is a no-op
        (queued False, no receipt); full queue is 429."""
        payload = payload or {}
        message_id = str(payload.get("message_id") or "")
        if not SNOWFLAKE.match(message_id):
            return 400, {"error": "message_id must be a snowflake"}
        attachment_url = str(payload.get("attachment_url") or "")
        if not attachment_url.startswith("https://"):
            return 400, {"error": "attachment_url must be https"}
        job = {
            "message_id": message_id,
            "channel_id": str(payload.get("channel_id") or ""),
            "author_name": str(payload.get("author_name") or ""),
            "content": str(payload.get("content") or ""),
            "attachment_url": attachment_url,
            "filename": str(payload.get("filename")
                            or "voice-message.ogg"),
            "queued_at": self.clock(),
            "claimed_at": None,
        }
        with self._lock:
            if any(j.get("message_id") == message_id
                   for j in self._jobs):
                return 200, {"ok": True, "queued": False,
                             "reason": "duplicate"}
            if len(self._jobs) >= self.max_jobs:
                return 429, {"error": "bacalima queue full"}
            self._jobs.append(job)
            self._save_locked()
            return 200, {"ok": True, "queued": True,
                         "depth": len(self._jobs)}

    def claim(self):
        """next claimable job (unclaimed, or claim older than the
        ttl) with claimed_at stamped, or None. a job under a fresh
        claim is skipped — duplicate claim is a no-op."""
        now = self.clock()
        with self._lock:
            for job in self._jobs:
                claimed_at = job.get("claimed_at")
                if claimed_at is None or \
                        now - claimed_at > self.claim_ttl_s:
                    job["claimed_at"] = now
                    self._save_locked()
                    return dict(job)
            return None

    def ack(self, message_id):
        """drop the job; unknown id is a no-op. -> depth."""
        message_id = str(message_id or "")
        with self._lock:
            self._jobs = [j for j in self._jobs
                          if j.get("message_id") != message_id]
            self._save_locked()
            return len(self._jobs)


class RateCap:
    """sliding-window post cap (relay: 30/hour, all post routes
    combined). a hit is recorded when the post is attempted, as
    the relay did — a failed discord post still spent the slot."""

    def __init__(self, cap=RATE_CAP, window_s=RATE_WINDOW_S,
                 clock=time.time):
        self.cap = cap
        self.window_s = window_s
        self.clock = clock
        self._hits = []
        self._lock = threading.Lock()

    def allow(self):
        now = self.clock()
        with self._lock:
            self._hits = [t for t in self._hits
                          if now - t < self.window_s]
            if len(self._hits) >= self.cap:
                return False
            self._hits.append(now)
            return True


class BacalimaRelay:
    """queue + post relay behind the seam's toy endpoints.

    channel_id: str, or a zero-arg callable returning it (env is
    read live in production). poster: callable injected by bot.py,
    poster(channel_id=, content=, reply_to_message_id=, audio=,
    duration_secs=) -> {"message_id": ..., "channel_id": ...},
    raising on failure. poster=None (no discord client wired)
    fails closed with 503 — the clown never queues posts (§7).
    """

    def __init__(self, queue, channel_id, poster=None,
                 rate_cap=RATE_CAP, clock=time.time):
        self.queue = queue
        self._channel_id = channel_id
        self.poster = poster
        self.rate = RateCap(cap=rate_cap, clock=clock)

    def channel_id(self):
        value = self._channel_id() if callable(self._channel_id) \
            else self._channel_id
        return str(value or "")

    # -- enqueue (router-internal; the seam never authorizes it
    #    over http — bot.py calls this in-process) ----------------
    def enqueue(self, payload):
        payload = payload or {}
        locked = self.channel_id()
        if not locked:
            return 503, {"error": "bacalima channel not configured"}
        if str(payload.get("channel_id") or "") != locked:
            return 403, {"error": "channel is not #bacalima"}
        return self.queue.enqueue(payload)

    # -- claim / ack (toy secret, via the seam) --------------------
    def claim(self):
        return 200, {"ok": True, "job": self.queue.claim()}

    def ack(self, payload):
        payload = payload or {}
        depth = self.queue.ack(payload.get("message_id"))
        return 200, {"ok": True, "depth": depth}

    # -- post as mu (toy secret, via the seam) ---------------------
    def post(self, payload):
        payload = payload or {}
        locked = self.channel_id()
        if not locked:
            return 503, {"error": "bacalima channel not configured"}
        # channel lock: the target is always the configured
        # channel; a payload naming any other channel is 403,
        # never a redirect. checked before validation/rate so a
        # refused post spends nothing.
        named = payload.get("channel_id")
        if named is not None and str(named) != locked:
            return 403, {"error": "channel is not #bacalima"}
        content = payload.get("content")
        audio_b64 = payload.get("audio_base64")
        if bool(content) == bool(audio_b64):
            return 400, {"error": "exactly one of content / "
                         "audio_base64 required"}
        reply_to = payload.get("reply_to_message_id",
                               payload.get("message_id"))
        if reply_to is not None:
            reply_to = str(reply_to)
            if not SNOWFLAKE.match(reply_to):
                return 400, {"error": "reply_to_message_id must "
                             "be a snowflake"}
        audio = None
        duration = None
        if content:
            content = str(content).strip()
            if not content or len(content) > MAX_CONTENT_CHARS:
                return 400, {"error": "content must be 1..1900 chars"}
        else:
            content = None
            try:
                audio = base64.b64decode(str(audio_b64), validate=True)
            except Exception:
                return 400, {"error": "audio_base64 is not base64"}
            if not audio or len(audio) > MAX_AUDIO_BYTES:
                return 400, {"error": "audio must be 1 byte..2MB"}
            try:
                duration = float(payload.get(
                    "duration_secs", payload.get("duration_s")))
            except (TypeError, ValueError):
                duration = 0
            if not (0 < duration <= MAX_DURATION_SECS):
                return 400, {"error": "duration_secs must be 0..120"}
        if self.poster is None:
            return 503, {"error": "bacalima post relay unavailable"}
        if not self.rate.allow():
            return 429, {"error": "bacalima relay rate cap"}
        try:
            out = self.poster(
                channel_id=locked, content=content,
                reply_to_message_id=reply_to, audio=audio,
                duration_secs=duration) or {}
        except Exception as exc:  # relay wording; never leak detail
            return 502, {"error": "discord post failed: "
                         f"{type(exc).__name__}"}
        return 200, {"ok": True,
                     "message_id": str(out.get("message_id") or ""),
                     "channel_id": locked}


async def handle_message(message, *, channel_id, bot_user_id, enqueue):
    """the #bacalima listener hook (bot.py on_message, before the
    bot-author loop guard — oz 2026-12-21).

    returns True when the message is in the listener channel and
    therefore consumed: it never reaches clown learning, the
    recent cache, or recording, audio or not, bot author or not.
    the one exclusion is mu itself (its receipts/replies must not
    re-enqueue). every other bot's audio transcribes.

    enqueue(job) -> (status, dict) | dict | None, sync or async.
    None = not configured, stay silent (today's relay behavior
    when BACALIMA_SERVICE_TOKEN is unset). fresh queueing gets
    the receipt, duplicate gets silence, failure gets the
    couldn't-queue receipt (§7)."""
    if str(message.channel.id) != str(channel_id):
        return False
    if bot_user_id is not None and message.author.id == bot_user_id:
        return True
    attachment = audio_attachment(message.attachments)
    if attachment is None:
        return True
    try:
        result = enqueue(job_payload(message, attachment))
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        result = (502, {"error": "enqueue failed"})
    if result is None:
        return True
    if isinstance(result, tuple):
        status, out = result
    else:
        status, out = 200, result or {}
    try:
        if status == 200 and out.get("queued"):
            await message.reply(RECEIPT_QUEUED, mention_author=False)
        elif status != 200:
            await message.reply(RECEIPT_FAILED, mention_author=False)
    except Exception:
        pass  # a failed receipt must not break the listener
    return True
