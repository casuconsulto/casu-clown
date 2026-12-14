"""discord adapter for the clown engine: /mu slash group + keyword
listener + training scope + phase-2 selftest proof hook.

guild gate fail-closed (MU_CLOWN_GUILD_ID unset = clown off).
slash verbs answer ephemerally elsewhere; keyword verbs only fire
in public channels of the gated guild. bots never train/trigger.
"""

import asyncio
import io
import os
import time

import discord
from discord import app_commands

from . import dispatch
from .art import ArtDB
from .store import Store
from .toilet import Toilet

GUILD_ID = os.environ.get("MU_CLOWN_GUILD_ID", "")
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE_PATH = os.environ.get(
    "MU_CLOWN_STORE", os.path.join(BASE_DIR, "clown-state", "clown.sqlite3"))
ART_DB_PATH = os.environ.get(
    "MU_ART_DB", os.path.join(BASE_DIR, "clown-state", "art.sqlite3"))
FONTS_DIR = os.environ.get(
    "MU_FONTS_DIR", os.path.join(BASE_DIR, "clown-state", "fonts"))
ART_CACHE = os.environ.get(
    "MU_ART_CACHE", os.path.join(BASE_DIR, "clown-state", "art-cache"))
SELFTEST_CHANNEL = os.environ.get("MU_CLOWN_SELFTEST_CHANNEL", "")

_engine = None
_intent_ok = True
_recent_speakers = {}  # channel_id -> [names]
_log = None


def set_intent_ok(value):
    global _intent_ok
    _intent_ok = value


def engine():
    global _engine
    if _engine is None and GUILD_ID:
        store = Store(STORE_PATH)
        _engine = dispatch.Engine(
            store, art_db=ArtDB(ART_DB_PATH), toilet=Toilet(FONTS_DIR),
            cache_dir=ART_CACHE, guild_id=GUILD_ID)
        if _log:
            _log.info("clown engine up guild=%s store=%s art=%s fonts=%s",
                      GUILD_ID, STORE_PATH, ART_DB_PATH, FONTS_DIR)
    return _engine


def _ctx_from_member(user, channel, guild):
    roles = set()
    if isinstance(user, discord.Member):
        roles = {role.name.lower() for role in user.roles}
    return dispatch.Ctx(
        user_id=user.id,
        user_name=user.display_name,
        channel_id=channel.id if channel else 0,
        channel_name=getattr(channel, "name", "dm") or "dm",
        guild_id=guild.id if guild else None,
        roles=roles,
        is_owner=bool(guild and guild.owner_id == user.id),
        recent_speakers=list(_recent_speakers.get(
            channel.id if channel else 0, [])),
        resolve_user=_resolver(guild),
    )


def _resolver(guild):
    if guild is None:
        return None

    def resolve(name):
        member = guild.get_member_named(name)
        if member is None:
            lowered = name.lower()
            for candidate in guild.members:
                if candidate.display_name.lower() == lowered:
                    member = candidate
                    break
        if member is None:
            return None
        return member.id, member.display_name

    return resolve


def _channel_eligibility(channel, guild):
    """(public, listening) from @everyone permissions (§3.2)."""
    if not isinstance(channel, discord.TextChannel) or guild is None:
        return False, False
    everyone = guild.default_role
    perms = channel.permissions_for(everyone)
    parent_name = channel.category.name if channel.category else ""
    kwargs = dict(
        channel_type=0, parent_name=parent_name,
        everyone_can_view=perms.view_channel,
        everyone_can_send=perms.send_messages,
        channel_name=channel.name)
    return (dispatch.is_public_channel(**kwargs),
            dispatch.is_listening_channel(**kwargs))


async def _send_reply(channel, reply):
    kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
    if reply.file_bytes:
        kwargs["file"] = discord.File(io.BytesIO(reply.file_bytes),
                                      filename=reply.file_name or "mu.txt")
    await channel.send(content=(reply.text or "")[:2000], **kwargs)


async def handle_message(message):
    """keyword verbs, capture, good/bad bot, training. returns True
    if the message was consumed as a clown verb/capture."""
    eng = engine()
    if eng is None or message.author.bot or message.guild is None:
        return False
    if not eng.guild_allowed(message.guild.id):
        return False
    if not _intent_ok:
        return False
    public, listening = _channel_eligibility(message.channel,
                                             message.guild)
    if not public:
        return False
    ctx = _ctx_from_member(message.author, message.channel, message.guild)
    text = message.content or ""
    consumed = False
    if listening and eng.capture_message(ctx, text):
        consumed = True
    reply = None
    if not consumed:
        reply = await asyncio.to_thread(eng.handle_keyword, ctx, text)
    if reply is not None:
        consumed = True
        try:
            await _send_reply(message.channel, reply)
        except discord.HTTPException:
            if _log:
                _log.exception("clown reply send failed channel=%s",
                               message.channel.id)
    # training (§6.2): public listening channels only, human, not a
    # command invocation, not opted out. aggregates only.
    speakers = _recent_speakers.setdefault(message.channel.id, [])
    speakers.append(message.author.display_name)
    del speakers[:-20]
    is_command = consumed and text.strip().startswith((":", "mu "))
    if listening and not is_command and text.strip():
        if not eng.store.is_opted_out(message.author.id):
            await asyncio.to_thread(
                eng.store.train_message, text, message.channel.id)
    return consumed


# -- slash surface -----------------------------------------------------

_HEAVY = {"chainsaw", "art", "toilet"}


async def _run_slash(interaction, verb, args):
    eng = engine()
    if eng is None or not eng.guild_allowed(interaction.guild_id):
        await interaction.response.send_message(
            "mu's clown half only lives in casuconsulto.click",
            ephemeral=True)
        return
    ctx = _ctx_from_member(interaction.user, interaction.channel,
                           interaction.guild)
    if verb in _HEAVY:
        await interaction.response.defer()
        reply = await asyncio.to_thread(eng.run_verb, ctx, verb, args)
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        if reply.file_bytes:
            kwargs["file"] = discord.File(
                io.BytesIO(reply.file_bytes),
                filename=reply.file_name or "mu.txt")
        await interaction.followup.send(
            content=(reply.text or "")[:2000], **kwargs)
        return
    if verb == "status":
        reply = dispatch.Reply(eng.status_text(ctx, intent_ok=_intent_ok))
    else:
        reply = await asyncio.to_thread(eng.run_verb, ctx, verb, args)
    kwargs = {"ephemeral": reply.ephemeral,
              "allowed_mentions": discord.AllowedMentions.none()}
    if reply.file_bytes:
        kwargs["file"] = discord.File(io.BytesIO(reply.file_bytes),
                                      filename=reply.file_name or "mu.txt")
    await interaction.response.send_message(
        content=(reply.text or "")[:2000], **kwargs)


def register(bot, log):
    global _log
    _log = log
    group = app_commands.Group(
        name="mu", description="mu's clown half (casuconsulto.click only)")

    def cmd(name, description):
        def decorator(fn):
            group.command(name=name, description=description)(fn)
            return fn
        return decorator

    @cmd("markov", "generate from the markov chain")
    @app_commands.describe(length="words (default 4-33, max 256)",
                           seed="seed word(s)")
    async def mu_markov(interaction, length: int | None = None,
                        seed: str | None = None):
        args = " ".join(str(p) for p in (length, seed) if p is not None)
        await _run_slash(interaction, "markov", args)

    @cmd("markov-stats", "chain size, seed-vs-discord split")
    async def mu_markov_stats(interaction):
        await _run_slash(interaction, "markov.stats", "")

    @cmd("chainsaw", "fetch a url and train the chain on it (member)")
    @app_commands.describe(url="http/https url to chainsaw")
    async def mu_chainsaw(interaction, url: str):
        await _run_slash(interaction, "chainsaw", url)

    @cmd("arith", "decode a number in [0,1) via the lexicon")
    @app_commands.describe(number="decimal, fraction 3/7, or integer 42")
    async def mu_arith(interaction, number: str):
        await _run_slash(interaction, "arith", number)

    @cmd("arith-encode", "encode text to a number via the lexicon")
    @app_commands.describe(text="short text (max 64 chars)")
    async def mu_arith_encode(interaction, text: str):
        await _run_slash(interaction, "arith.encode", text)

    @cmd("arith-stats", "lexicon size + source split")
    async def mu_arith_stats(interaction):
        await _run_slash(interaction, "arith.stats", "")

    @cmd("excuse", "a random excuse")
    async def mu_excuse(interaction):
        await _run_slash(interaction, "excuse", "")

    @cmd("success", "a random success phrase")
    async def mu_success(interaction):
        await _run_slash(interaction, "success", "")

    @cmd("excuse-add", "add an excuse (member)")
    @app_commands.describe(text="phrase, vars like {nick} {someone} {err}")
    async def mu_excuse_add(interaction, text: str):
        await _run_slash(interaction, "excuse.add", text)

    @cmd("success-add", "add a success phrase (member)")
    @app_commands.describe(text="phrase, vars like {nick} {someone} {err}")
    async def mu_success_add(interaction, text: str):
        await _run_slash(interaction, "success.add", text)

    @cmd("barf", "barfs on someone (default: you)")
    @app_commands.describe(user="target name")
    async def mu_barf(interaction, user: str | None = None):
        await _run_slash(interaction, "barf", user or "")

    @cmd("fortune", "a short fortune")
    async def mu_fortune(interaction):
        await _run_slash(interaction, "fortune", "")

    @cmd("cowsay", "the cow says it")
    @app_commands.describe(text="what the cow says (max 200 chars)")
    async def mu_cowsay(interaction, text: str):
        await _run_slash(interaction, "cowsay", text)

    @cmd("toilet", "figlet banner with ansi colors")
    @app_commands.describe(text="banner text", font="font name or random",
                           filter="filter/palette, e.g. neon:line or glitch:6")
    async def mu_toilet(interaction, text: str, font: str | None = None,
                        filter: str | None = None):
        args = ""
        if font:
            args += f"-f {font} "
        if filter:
            args += f"-F {filter} "
        await _run_slash(interaction, "toilet", args + text)

    @cmd("toilet-fonts", "list/search toilet fonts")
    @app_commands.describe(query="search text or /regex/")
    async def mu_toilet_fonts(interaction, query: str | None = None):
        await _run_slash(interaction, "toilet.fonts", query or "")

    @cmd("toilet-filters", "list toilet filters + palettes")
    async def mu_toilet_filters(interaction):
        await _run_slash(interaction, "toilet.filters", "")

    # discord caps a group at 25 children; art verbs nest as a
    # subgroup (/mu art play|search|info|...) instead of art-* flat.
    art_group = app_commands.Group(
        name="art", description="ansi art archive", parent=group)

    def art_cmd(name, description):
        def decorator(fn):
            art_group.command(name=name, description=description)(fn)
            return fn
        return decorator

    @art_cmd("play", "play ansi art (rendered png by default)")
    @app_commands.describe(name="piece name (default: random)",
                           format="png (default) or code")
    @app_commands.choices(format=[
        app_commands.Choice(name="png", value="png"),
        app_commands.Choice(name="code", value="code")])
    async def mu_art(interaction, name: str | None = None,
                     format: app_commands.Choice[str] | None = None):
        args = name or ""
        if format is not None:
            args = (args + f" format:{format.value}").strip()
        await _run_slash(interaction, "art", args)

    @art_cmd("search", "search art names")
    @app_commands.describe(query="substring or /regex/")
    async def mu_art_search(interaction, query: str):
        await _run_slash(interaction, "art.search", query)

    @art_cmd("info", "art provenance")
    @app_commands.describe(name="piece name")
    async def mu_art_info(interaction, name: str):
        await _run_slash(interaction, "art.info", name)

    @art_cmd("mine", "art you captured")
    async def mu_art_mine(interaction):
        await _run_slash(interaction, "art.mine", "")

    @art_cmd("user", "art captured by someone")
    @app_commands.describe(nick="author name")
    async def mu_art_user(interaction, nick: str | None = None):
        await _run_slash(interaction, "art.user", nick or "")

    @art_cmd("capture", "start capturing your paste as art (member)")
    @app_commands.describe(name="name for the piece")
    async def mu_art_capture(interaction, name: str):
        await _run_slash(interaction, "art.listen", name)

    @art_cmd("done", "finish + save the capture")
    async def mu_art_done(interaction):
        await _run_slash(interaction, "art.done", "")

    @art_cmd("cancel", "discard the capture")
    async def mu_art_cancel(interaction):
        await _run_slash(interaction, "art.cancel", "")

    @art_cmd("status", "capture session state")
    async def mu_art_status(interaction):
        await _run_slash(interaction, "art.status", "")

    @cmd("score", "karma total")
    @app_commands.describe(user="whose score")
    async def mu_score(interaction, user: discord.User | None = None):
        args = f"<@{user.id}>" if user else ""
        await _run_slash(interaction, "score", args)

    @cmd("url", "a random recorded url")
    async def mu_url(interaction):
        await _run_slash(interaction, "url", "")

    @cmd("help", "clown verb list")
    @app_commands.describe(verb="one verb, e.g. markov")
    async def mu_help(interaction, verb: str | None = None):
        await _run_slash(interaction, "help", verb or "")

    @cmd("plug", "mu's clown modules + state")
    async def mu_plug(interaction):
        await _run_slash(interaction, "plug", "")

    @cmd("status", "corpus split, gate, your opt-out state")
    async def mu_status(interaction):
        await _run_slash(interaction, "status", "")

    @cmd("ignore", "stop training on your public messages")
    async def mu_ignore(interaction):
        await _run_slash(interaction, "ignore", "")

    @cmd("unignore", "resume training on your public messages")
    async def mu_unignore(interaction):
        await _run_slash(interaction, "unignore", "")

    bot.tree.add_command(group)
    return group


# -- phase 2 selftest proof -------------------------------------------------
# one-shot: MU_CLOWN_SELFTEST_CHANNEL set + no marker file -> run the
# verb battery in-process against the real store and post labeled
# results to that channel, then write the marker. bots never trigger
# mu (§3.3), so proof cannot be tacitus typing :markov; this is mu
# exercising its own dispatch and showing the output. a human slash
# invocation remains oz's owed check.

async def maybe_selftest(bot):
    eng = engine()
    if eng is None or not SELFTEST_CHANNEL:
        return
    marker = os.path.join(os.path.dirname(STORE_PATH), ".selftest-done")
    if os.path.exists(marker):
        return
    channel = bot.get_channel(int(SELFTEST_CHANNEL))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(SELFTEST_CHANNEL))
        except Exception:  # noqa: BLE001
            if _log:
                _log.exception("selftest channel fetch failed")
            return
    if str(channel.guild.id) != GUILD_ID:
        if _log:
            _log.error("selftest channel not in gated guild; refusing")
        return
    battery = [
        ("status", "mu status"),
        ("markov", ":markov 12"),
        ("markov.stats", ":markov.stats"),
        ("arith.encode", ":arith.encode the glitch eats"),
        ("arith", ":arith 42"),
        ("arith.stats", ":arith.stats"),
        ("excuse", ":excuse"),
        ("success", ":success"),
        ("goodbot", "good bot"),
        ("badbot", "bad bot"),
        ("barf", ":barf"),
        ("helo", ":helo"),
        ("fortune", ":fortune"),
        ("cowsay", ":cowsay phase 2 clown core live"),
        ("toilet", ":toilet -f standard mu"),
        ("toilet.fonts", ":toilet.fonts slant"),
        ("toilet.filters", ":toilet.filters"),
        ("art.search", ":art.search skull"),
        ("score", ":score"),
        ("url", ":url"),
        ("plug", ":plug"),
        ("help", ":help markov"),
        ("unknown", ":markvo"),
        ("chainsaw", ":chainsaw https://example.com/"),
    ]
    await channel.send(
        "[phase2 test] mu clown core selftest — labeled test messages, "
        "dispatch exercised in-process (bots never trigger mu). "
        "human /mu check still owed.",
        allowed_mentions=discord.AllowedMentions.none())
    for index, (label, invocation) in enumerate(battery):
        ctx = dispatch.Ctx(
            user_id=900000 + index, user_name="phase2-test",
            channel_id=channel.id, channel_name=channel.name,
            guild_id=channel.guild.id, roles={"member", "mod"})
        reply = await asyncio.to_thread(
            eng.handle_keyword, ctx, invocation)
        if reply is None:
            reply = dispatch.Reply("(no reply)")
        text = f"[phase2 test] {invocation} → {reply.text}"
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        if reply.file_bytes:
            kwargs["file"] = discord.File(
                io.BytesIO(reply.file_bytes),
                filename=reply.file_name or "mu.txt")
        await channel.send(content=text[:2000], **kwargs)
        await asyncio.sleep(0.4)
    # capture + render proof without drawing a random archive piece
    ctx = dispatch.Ctx(
        user_id=900100, user_name="phase2-test", channel_id=channel.id,
        channel_name=channel.name, guild_id=channel.guild.id,
        roles={"member", "mod"})
    steps = []
    steps.append(eng.handle_keyword(ctx, ":art.listen phase2-test-art"))
    eng.capture_message(ctx, "\x1b[35m  /\\  phase2\x1b[0m")
    eng.capture_message(ctx, "\x1b[36m /  \\ test art\x1b[0m")
    steps.append(eng.handle_keyword(ctx, ":art.done"))
    steps.append(eng.handle_keyword(ctx, ":art.info phase2-test-art"))
    for reply in steps:
        if reply:
            await channel.send(
                content=f"[phase2 test] capture → {reply.text}"[:2000],
                allowed_mentions=discord.AllowedMentions.none())
            await asyncio.sleep(0.4)
    reply = await asyncio.to_thread(
        eng.handle_keyword, ctx, ":art phase2-test-art")
    if reply:
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        if reply.file_bytes:
            kwargs["file"] = discord.File(
                io.BytesIO(reply.file_bytes),
                filename=reply.file_name or "art.png")
        await channel.send(
            content=f"[phase2 test] :art phase2-test-art → {reply.text}"[:2000],
            **kwargs)
    await channel.send(
        "[phase2 test] selftest done. guild gate: clown verbs refuse "
        "outside casuconsulto.click (fail-closed, unit-tested).",
        allowed_mentions=discord.AllowedMentions.none())
    os.makedirs(os.path.dirname(marker), mode=0o700, exist_ok=True)
    with open(marker, "w") as handle:
        handle.write(str(int(time.time())))
    if _log:
        _log.info("clown selftest posted channel=%s", channel.id)
