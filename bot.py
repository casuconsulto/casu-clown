"""gigglebitch discord bot — thin client for the gigglebitch api.

the bot holds no engine and no presets. it takes an image + a preset
(or dsl), posts it to GIGGLE_API_URL, and hands the png back.

slash commands:
  /glitch image:<attachment> | image_id:<autocomplete> preset:<autocomplete>
          dsl:<text> seed:<int> id:<text> slug:<text> save:<bool>
    exactly one of image / image_id, exactly one of preset / dsl.
    ephemeral by default — nothing is stored. it only stores when
    you opt in: an `id:` (naming it keeps it), `save:true`, or a
    `slug:` (naming the iteration keeps it). a stored output is
    <source>/<slug>[/n]; reglitch any stored id with image_id —
    chaining works, e.g. tower/vhs_ghost/wet_socks.
  /library add <image> [id] [scope] | list | show <id> | delete <id> | share <id> [copy] | unshare <id>
    your per-user library; `add` stores an image directly, no render.
    `add scope:server` uploads straight into the server library, no
    personal entry. `add scope:global` is the experiment pool — only
    the library owners (GIGGLE_OWNERS) can add to it, anyone can
    reglitch a global entry. `share` is by reference by default
    (deleting your own takes it back); `share copy:true` is a detached
    copy that stays.
  /preset save <name> <dsl> | list | delete <name> | share <name>
    personal presets by default; share promotes one to the server layer.
    preset resolution is user > server > global (shipped).
  /palette save <name> <characters> | list | delete <name> | share <name>
    custom ascii palettes, saved like presets: a character string
    darkest to brightest, 2–64 chars. palette resolution is
    user > server > global (the 16 shipped palettes, which can never
    be overwritten or deleted).
  /preset build [image | image_id]
    opens a private thread and builds a preset with you, turn by turn.
    every message in the thread is a turn: the api calls the
    343-harness (via the ssh tunnel, lowest-cost $0 model first),
    validates the dsl against the real effect list, and replies with
    the updated dsl + a 1200px preview render. the preview source is
    an attached image, a library entry (image_id, personal first then
    the server library — iterations work too, e.g. tower/vhs_ghost),
    or the demo tower if neither is given. in-thread controls:
    `save <name>`, `show dsl`, `reset`, `done`. max 20 turns, 24h.
    in-thread help: `help <name>` answers with that filter / blend /
    palette / detector's help instead of spending a turn; `help` alone
    says how to ask.
  /dsl [query]
    the cheat sheet: no query sends DSL-CHEAT-SHEET.md as a file.
    with a query (`scanline`, `overlay`, `wet_socks`, `fade`, `syntax`,
    `blends` ...) it answers from the live registry
    (GET /builder/primitives), so the bot and the sheet cannot drift.
    the 20 blends ARE the fade types: the blend name is the fade type,
    the opacity after it is the fade amount, default `normal 1.0`.
    `blend` is the preferred word for it, `fade` means the same thing.

  /ransom text:<words> [artist:<name>] [seed:<int>] [sources:<bool>]
          [gap] [pitch] [pitch_vary] [engine] [timing]
          [speechiness] [boundary_extend]
    audio ransom note: splices the sentence out of other artists'
    stems via the ransom service (RANSOM_API_URL + service token).
    same parameters, names, defaults and ranges as the web ui
    (POST /api/say); in-text per-word syntax word[param=val:...]
    (gap/speed/hold/pitch/gain/artist) passes through untouched.
    sources:true adds a followup listing every word's source
    (artist — song), skipped words marked. reply is a discord
    voice-message bubble (ogg/opus + waveform) when conversion
    works, plain wav attachment otherwise. words the corpus
    cannot say are skipped in the audio and named in the reply.
    guild-restricted by default (RANSOM_GUILD_ONLY=1 +
    RANSOM_GUILD_ID); set RANSOM_GUILD_ONLY=0 to open it everywhere
    mu is, like /glitch.
  /dl url:<url> [format:auto|video|audio|image|text]
    download public web multimedia as attachment (facebook/
    instagram/youtube/tiktok/… posts, reels, stories, images;
    post -> markdown with metadata+comments). public only, no
    cookies. casuconsulto guild only, like the clown surface
    (:dl colon form too). oz dec 19 2026.

config, all from the environment, nothing hardcoded:
  DISCORD_TOKEN   — bot token, required. never log it, never write it to a file.
  GIGGLE_API_URL  — e.g. http://127.0.0.1:8000, default that.
  DISCORD_GUILD_ID — optional: sync commands to one guild instantly while
                     testing (global sync can take up to an hour).
  GIGGLE_API_TOKEN — optional: bearer token for the api, if the api has one set.

run:  DISCORD_TOKEN=... GIGGLE_API_URL=http://127.0.0.1:8000 python bot.py
"""

import asyncio
import base64
import json
import logging
import os
import sys

import discord
import httpx
from discord import app_commands

try:
    from clown import discord_surface as _clown_surface
except Exception:  # clown must never take /glitch down with it
    _clown_surface = None

try:
    from clown.toys import bacalima as _bacalima
except Exception:  # stdlib-only module; belt and braces (§7)
    _bacalima = None

API_URL = os.environ.get("GIGGLE_API_URL", "http://127.0.0.1:8000").rstrip("/")
API_TOKEN = os.environ.get("GIGGLE_API_TOKEN")  # may be empty; never log it
GUILD_ID = os.environ.get("DISCORD_GUILD_ID")

# bacalima: mu hears voice messages in #bacalima (message-content
# intent + gateway; the admin bot has neither) and enqueues them for
# the vm engine. replies come back as mu through a channel-locked
# relay. mu's token never leaves the box.
# queue home is an env flip (PLATFORM-SPEC.md §8.4):
#   BACALIMA_QUEUE=relay (default) — today's gigglebitch-api queue
#     + relay, bearer BACALIMA_SERVICE_TOKEN.
#   BACALIMA_QUEUE=clown — the clown's own queue + seam toy
#     endpoints (clown/toys/bacalima.py), per-toy hmac secret
#     MU_TOY_BACALIMA_SECRET; enqueue is in-process, claim/ack/post
#     ride the seam. rollback is the same flip back.
BACALIMA_CHANNEL_ID = os.environ.get(
    "BACALIMA_CHANNEL_ID",
    _bacalima.DEFAULT_CHANNEL_ID if _bacalima else "1582911912558067887")
BACALIMA_SERVICE_TOKEN = os.environ.get("BACALIMA_SERVICE_TOKEN", "")
BACALIMA_QUEUE_MODE = _bacalima.queue_mode() if _bacalima else "relay"


# ---------- correlatable logging ----------
# stdlib logging to stdout at INFO, one line per api call (method,
# path, correlation id, duration, status or exception with
# traceback). the bot used to print() only, and python block-buffers
# stdout under systemd, so nothing ever reached the journal — the
# Dec 6 "could not reach" failure left no trace at all. these lines
# go to stdout AND the unit sets PYTHONUNBUFFERED=1, so they land in
# the journal promptly. the api echoes the same rid in its own
# journal lines (X-Request-ID), so a slow or failed turn is
# co-located by grepping one id in both journals. never log headers
# (they can carry the bearer token) or full message content.
def _setup_logging() -> logging.Logger:
    logger = logging.getLogger("gigglebitch.bot")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
    logger.propagate = False
    return logger


log = _setup_logging()
_raw_queue_mode = os.environ.get("BACALIMA_QUEUE", "")
if _raw_queue_mode and _raw_queue_mode.strip().lower() not in (
        "clown", "relay"):
    log.warning("BACALIMA_QUEUE=%r not clown|relay; using relay",
                _raw_queue_mode)
log.info("bacalima queue mode=%s channel=%s",
         BACALIMA_QUEUE_MODE, BACALIMA_CHANNEL_ID)


class GiggleBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        # builder threads are driven by plain messages, so the bot needs
        # to read message content (the intent is enabled in the portal).
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # fail-closed slash inventory gate (casu-clown lane C):
        # top-level == {glitch,dsl,library,preset,palette,mu,
        # ransom,dl} and /mu children == 25 (tree + registry).
        # mismatch aborts the sync, not startup — the previously
        # synced surface stays live rather than advertising a
        # surface the router does not serve. clown import failure
        # skips the gate so glitch keeps its isolation property.
        if _clown_surface is not None:
            try:
                problems = _clown_surface.slash_inventory_problems(
                    self.tree)
            except Exception:
                log.exception("slash inventory check crashed; "
                              "aborting slash sync (fail-closed)")
                return
            if problems:
                log.error("slash inventory mismatch, aborting "
                          "slash sync (fail-closed): %s",
                          "; ".join(problems))
                return
        guild = discord.Object(id=int(GUILD_ID)) if GUILD_ID else None
        if guild:
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        log.info("synced slash commands")

    async def on_ready(self):
        log.info("logged in as %s (id %s)", self.user,
                 self.user.id if self.user else "?")
        if _clown_surface is not None:
            try:
                await _clown_surface.maybe_selftest(self)
            except Exception:
                log.exception("clown selftest failed")


bot = GiggleBot()



# ---------- native toy adapters (PLATFORM-SPEC.md §8.1/§8.2) ----------
# glitch + ransom client code lives in clown/toys/{glitch,ransom}.py;
# bot.py is gateway + surface wiring + bacalima enqueue + /dl.
# adapter import failure must not take the rest down (§7 isolation).
try:
    from clown.toys import glitch as _glitch_adapter
except Exception:
    _glitch_adapter = None
    log.exception("glitch adapter import failed; /glitch family off")
try:
    from clown.toys import ransom as _ransom_adapter
except Exception:
    _ransom_adapter = None
    log.exception("ransom adapter import failed; /ransom off")

if _glitch_adapter is not None:
    try:
        _glitch_adapter.register(bot)
    except Exception:
        log.exception("glitch adapter register failed")

# ---------- mu clown half (tcpbot mirror phases 2-3) ----------
# /mu slash group + :verb keyword surface, guild-gated fail-closed
# to casuconsulto.click (MU_CLOWN_GUILD_ID). see TCP-MIRROR-SPEC.md.
if _clown_surface is not None:
    try:
        _clown_surface.register(bot, log)
    except Exception:
        log.exception("clown surface register failed; glitch/ransom "
                      "continue without it")


# ---------- bacalima post relay: seam -> mu (PLATFORM-SPEC §5) ----------
# the seam has no discord client; bot.py owns it, so the poster is
# injected into discord_surface and looked up live at post time.
# the seam already enforced toy auth + channel lock + rate cap
# before this is called; this only posts, as mu, where told.
async def _post_as_mu(channel_id, content, reply_to_message_id,
                      audio, duration_secs):
    channel = bot.get_channel(int(channel_id))
    if channel is None:
        channel = await bot.fetch_channel(int(channel_id))
    if audio is None:
        reference = None
        if reply_to_message_id:
            reference = discord.MessageReference(
                message_id=int(reply_to_message_id),
                channel_id=int(channel_id), fail_if_not_exists=False)
        sent = await channel.send(
            content=content, reference=reference,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none())
        return {"message_id": str(sent.id),
                "channel_id": str(channel_id)}
    # voice variant: discord.py has no surface for duration/
    # waveform, so this is the relay's rest call verbatim (flag
    # 8192, fixed waveform), token from env, never logged.
    token = os.environ.get("DISCORD_TOKEN", "")
    if not token:
        raise RuntimeError("DISCORD_TOKEN unset")
    waveform = base64.b64encode(
        bytes([40, 90, 160, 220, 180, 120, 60, 30] * 8)).decode()
    payload = {"flags": 8192, "attachments": [{
        "id": 0, "filename": "voice-message.ogg",
        "duration_secs": duration_secs, "waveform": waveform}]}
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        r = await client.post(
            f"https://discord.com/api/v10/channels/{channel_id}"
            "/messages",
            data={"payload_json": json.dumps(payload)},
            files={"files[0]": ("voice-message.ogg", audio,
                                 "audio/ogg")},
            headers={"Authorization": f"Bot {token}",
                     "User-Agent":
                     "mu-bacalima-relay (casuconsulto.click)"})
    r.raise_for_status()
    return {"message_id": str(r.json()["id"]),
            "channel_id": str(channel_id)}


def _toy_poster(channel_id=None, content=None,
                reply_to_message_id=None, audio=None,
                duration_secs=None):
    """sync poster for the seam thread: schedule on the bot loop
    and wait. loop down / timeout = raise, seam answers 502 and
    the toy retries with backoff (§7); posts are never queued."""
    loop = getattr(bot, "loop", None)
    if loop is None or not loop.is_running():
        raise RuntimeError("bot loop not running")
    future = asyncio.run_coroutine_threadsafe(
        _post_as_mu(channel_id, content, reply_to_message_id,
                    audio, duration_secs), loop)
    try:
        return future.result(timeout=30)
    except Exception:
        future.cancel()
        raise


if _clown_surface is not None:
    _clown_surface.set_toy_poster(_toy_poster)


@bot.event
async def on_message_delete(message: discord.Message):
    # #bacalima listener traffic was never cached/recorded (§4.5)
    if str(message.channel.id) == BACALIMA_CHANNEL_ID:
        return
    # clown recent-cache forget (§3.3); nothing else keeps raw text
    if _clown_surface is not None:
        try:
            await _clown_surface.handle_delete(message)
        except Exception:
            log.exception("clown handle_delete failed channel=%s",
                          message.channel.id)


@bot.event
async def on_message_edit(before: discord.Message,
                          after: discord.Message):
    if str(after.channel.id) == BACALIMA_CHANNEL_ID:
        return
    if _clown_surface is not None:
        try:
            await _clown_surface.handle_edit(before, after)
        except Exception:
            log.exception("clown handle_edit failed channel=%s",
                          after.channel.id)


# ---------- builder threads: every message is a turn ----------

# NOTE: helpers go ABOVE the @bot.event decorator, never between the
# decorator and on_message (that silently unregisters on_message;
# same trap as the dec 14 ransom crash loop).
async def _bacalima_enqueue_relay(job):
    """BACALIMA_QUEUE=relay (default): today's gigglebitch-api
    queue. None = token unset, stay silent, exactly as before."""
    if not BACALIMA_SERVICE_TOKEN:
        return None
    # relay job shape: no channel_id (the relay locks by env)
    relay_job = {k: job[k] for k in
                 ("message_id", "author_name", "content",
                  "attachment_url", "filename")}
    try:
        async with httpx.AsyncClient(
                timeout=15, trust_env=False) as client:
            r = await client.post(
                f"{API_URL}/bacalima/jobs", json=relay_job,
                headers={"Authorization":
                         f"Bearer {BACALIMA_SERVICE_TOKEN}"})
    except Exception:
        log.exception("bacalima enqueue failed msg=%s (relay)",
                      job["message_id"])
        raise
    log.info("bacalima enqueue msg=%s user=%s -> %s (relay)",
             job["message_id"], job["author_name"], r.status_code)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def _bacalima_enqueue_clown(job):
    """BACALIMA_QUEUE=clown: the clown's own queue, in-process
    (enqueue is router-internal, never an http capability)."""
    if _clown_surface is None:
        return 503, {"error": "clown surface unavailable"}
    try:
        status, out = _clown_surface.bacalima_enqueue_internal(job)
    except Exception:
        log.exception("bacalima enqueue failed msg=%s (clown)",
                      job["message_id"])
        raise
    log.info("bacalima enqueue msg=%s user=%s -> %s (clown)",
             job["message_id"], job["author_name"], status)
    return status, out


@bot.event
async def on_message(message: discord.Message):
    # #bacalima listener, BEFORE the bot-author loop guard and
    # only for that channel (oz 2026-12-21: bot-posted audio
    # there transcribes; mu itself is the one exclusion, so its
    # receipts/replies never re-enqueue). consumed whole: never
    # clown learning / recent cache / recording (§4.5).
    if _bacalima is not None:
        enqueue = _bacalima_enqueue_clown \
            if BACALIMA_QUEUE_MODE == "clown" \
            else _bacalima_enqueue_relay
        try:
            if await _bacalima.handle_message(
                    message, channel_id=BACALIMA_CHANNEL_ID,
                    bot_user_id=bot.user.id if bot.user else None,
                    enqueue=enqueue):
                return
        except Exception:
            log.exception("bacalima listener failed msg=%s",
                          message.id)
            if str(message.channel.id) == BACALIMA_CHANNEL_ID:
                return  # still excluded from the clown, always
    elif str(message.channel.id) == BACALIMA_CHANNEL_ID:
        return
    if message.author.bot:
        return
    # clown keyword verbs / capture / passive triggers, karma,
    # regices / url recording / training (public channels of the
    # gated guild only; builder threads are private and disjoint)
    if _clown_surface is not None and not isinstance(
            message.channel, discord.Thread):
        try:
            if await _clown_surface.handle_message(message):
                return
        except Exception:
            log.exception("clown handle_message failed channel=%s",
                          message.channel.id)
    if not isinstance(message.channel, discord.Thread):
        return
    # builder threads are the glitch adapter's (§8.1)
    if _glitch_adapter is not None:
        try:
            await _glitch_adapter.handle_builder_message(bot, message)
        except Exception:
            log.exception("glitch builder thread failed channel=%s",
                          message.channel.id)


if _ransom_adapter is not None:
    try:
        _ransom_adapter.register(bot, _clown_surface)
    except Exception:
        log.exception("ransom adapter register failed")


@bot.tree.command(
    name="dl",
    description="download public web multimedia as attachment (fb/ig/yt/…)")
@app_commands.describe(
    url="public post/reel/story/media url",
    format="auto (default), video, audio (mp3), image, text (post as markdown)")
@app_commands.choices(format=[
    app_commands.Choice(name="auto", value="auto"),
    app_commands.Choice(name="video", value="video"),
    app_commands.Choice(name="image", value="image"),
    app_commands.Choice(name="text", value="text"),
    app_commands.Choice(name="audio", value="audio"),
])
async def dl(interaction: discord.Interaction, url: str,
             format: app_commands.Choice[str] | None = None):
    # guild-gated like the clown surface / ransom (oz call flagged):
    # a public download tool in every server mu joins is an abuse
    # and bandwidth surface; casuconsulto only until oz says else.
    eng = _clown_surface.engine() if _clown_surface else None
    if eng is None or not eng.guild_allowed(interaction.guild_id):
        await interaction.response.send_message(
            "mu's /dl only lives in casuconsulto.click",
            ephemeral=True)
        return
    await interaction.response.defer()
    ctx = _clown_surface._ctx_from_member(
        interaction.user, interaction.channel, interaction.guild)
    reply = await asyncio.to_thread(
        eng.run_verb, ctx, "dl",
        params={"url": url,
                "format": format.value if format else "auto"})
    files = _clown_surface._reply_files(reply)
    kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
    if files:
        kwargs["files"] = files
    await interaction.followup.send(
        content=(reply.text or "")[:2000], **kwargs)


def main():
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        print("error: DISCORD_TOKEN is not set — refusing to start with no token", file=sys.stderr)
        print("run: DISCORD_TOKEN=... GIGGLE_API_URL=http://127.0.0.1:8000 python bot.py", file=sys.stderr)
        raise SystemExit(2)
    # token is never printed or logged anywhere in this file
    log.info("bot starting api=%s", API_URL)
    try:
        bot.run(token)
    except discord.PrivilegedIntentsRequired:
        # spec §4 graceful degrade: slash keeps working, listening
        # surface off, status says so. oz step: developer portal ->
        # gigglebitch application -> Bot -> Message Content Intent on.
        log.error("message_content intent refused; restarting without "
                  "it — clown listening surface off, slash still up")
        if _clown_surface is not None:
            _clown_surface.set_intent_ok(False)
        bot.intents.message_content = False
        bot.run(token)


if __name__ == "__main__":
    main()
