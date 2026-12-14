"""discord adapter for the clown engine: /mu slash group generated
from clown/command_table.py (one table, dual surface — keyword
:verb and slash named params with tab completion) + keyword and
passive listeners (phase 3: triggers, karma, regices, url
recording, live training) + selftest proof hooks.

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

from . import command_table
from . import dispatch
from . import seam as seam_mod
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
FIVE_DIR = os.environ.get(
    "MU_5IVE_DIR", os.path.join(BASE_DIR, "clown-state", "5ive"))
SELFTEST_CHANNEL = os.environ.get("MU_CLOWN_SELFTEST_CHANNEL", "")
SELFTEST_ONLY = os.environ.get("MU_CLOWN_SELFTEST_ONLY", "")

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
            cache_dir=ART_CACHE, guild_id=GUILD_ID, five_dir=FIVE_DIR)
        if _log:
            _log.info("clown engine up guild=%s store=%s art=%s fonts=%s",
                      GUILD_ID, STORE_PATH, ART_DB_PATH, FONTS_DIR)
        try:
            seam_mod.maybe_start(store, lambda: _intent_ok, GUILD_ID,
                                 log=_log)
        except Exception:
            if _log:
                _log.exception("clown seam failed to start")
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


async def _resolve_karma_mention(message, text):
    """karma by mention needs the target to be a guild member
    (§8.3); the member cache misses quiet members, so fetch.
    returns {id: display_name} or {}."""
    from . import passive
    karma = passive.parse_karma(text)
    if not karma or karma[0] != "mention":
        return {}
    target_id = karma[1]
    member = message.guild.get_member(target_id)
    if member is None:
        try:
            member = await message.guild.fetch_member(target_id)
        except discord.HTTPException:
            return {}
    if member.bot:
        return {}
    return {target_id: member.display_name}


async def handle_message(message):
    """keyword verbs, capture, passive triggers/karma/regices,
    url recording, recent cache, training. returns True if the
    message was consumed as a clown verb/capture/passive reply.

    scope (§3, §6.2): gated guild only, bots never, keyword verbs
    in public channels, everything that listens (passive, url,
    cache, training) in listening channels only — never back
    room, mod rooms, threads, dms, or feed channels. opt-out
    (§6.6) stops training + url recording + cache; karma receipt
    and triggers are unaffected."""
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
    # art capture consumes the capturer's pastes whole: no passive,
    # no training on ansi art, no cache, no url recording.
    if listening and eng.capture_message(ctx, text):
        return True
    reply = await asyncio.to_thread(eng.handle_keyword, ctx, text)
    if reply is not None:
        try:
            await _send_reply(message.channel, reply)
        except discord.HTTPException:
            if _log:
                _log.exception("clown reply send failed channel=%s",
                               message.channel.id)
        return True
    if not listening:
        return False
    # passive surface: triggers, karma, regices (first match wins)
    ctx.mentioned_members = await _resolve_karma_mention(message, text)
    reply = await asyncio.to_thread(eng.handle_passive, ctx, text)
    consumed = reply is not None
    if reply is not None:
        try:
            await _send_reply(message.channel, reply)
        except discord.HTTPException:
            if _log:
                _log.exception("clown passive send failed channel=%s",
                               message.channel.id)
    speakers = _recent_speakers.setdefault(message.channel.id, [])
    speakers.append(message.author.display_name)
    del speakers[:-20]
    # cache + url recording + training behind the one listening
    # gate (syntax and opted-out authors refused, §6.2/§6.6)
    await asyncio.to_thread(eng.listen, ctx, text,
                            message_id=message.id)
    return consumed


async def handle_delete(message):
    """delete event: drop the message from the recent cache (§3.3)."""
    eng = engine()
    if eng is None or message.guild is None:
        return
    if not eng.guild_allowed(message.guild.id):
        return
    eng.forget_message(message.channel.id, message.id)


async def handle_edit(before, after):
    """edit event: cached text follows the edit, so s/// never
    rewrites a version nobody can see anymore."""
    eng = engine()
    if eng is None or after.guild is None or after.author.bot:
        return
    if not eng.guild_allowed(after.guild.id):
        return
    eng.edit_cached_message(after.channel.id, after.id,
                            after.content or "")


# -- slash surface (generated from the command table) -------------------
# one declaration in clown/command_table.py -> keyword :verb AND
# slash /mu verb with named, typed params, choices, and autocomplete
# (art names, toilet fonts/filters, verbs; model/channel/role types
# declared for phase 4/5 verbs). handlers receive the same params
# dict either way.

_HEAVY = {"chainsaw", "art", "toilet"}

_TYPE_MAP = {
    "str": str,
    "int": int,
    "user": discord.User,
    "channel": discord.TextChannel,
    "role": discord.Role,
    "model": str,
    "choice": str,
}


async def _run_slash(interaction, verb, params):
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
        reply = await asyncio.to_thread(
            eng.run_verb, ctx, verb, params=params)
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
        reply = await asyncio.to_thread(
            eng.run_verb, ctx, verb, params=params)
    kwargs = {"ephemeral": reply.ephemeral,
              "allowed_mentions": discord.AllowedMentions.none()}
    if reply.file_bytes:
        kwargs["file"] = discord.File(io.BytesIO(reply.file_bytes),
                                      filename=reply.file_name or "mu.txt")
    await interaction.response.send_message(
        content=(reply.text or "")[:2000], **kwargs)


def _slash_value(value):
    """discord objects -> plain params dict values."""
    if isinstance(value, (discord.User, discord.Member)):
        return {"id": value.id, "name": value.display_name}
    if isinstance(value, discord.abc.GuildChannel):
        return {"id": value.id, "name": value.name}
    if isinstance(value, discord.Role):
        return {"id": value.id, "name": value.name}
    if isinstance(value, app_commands.Choice):
        return value.value
    return value


def _make_slash_command(command):
    params = [p for p in command.params if p.slash]

    async def callback(interaction, **kwargs):
        raw = {name: _slash_value(value)
               for name, value in kwargs.items() if value is not None}
        await _run_slash(interaction, command.name, raw)

    annotations = {"interaction": discord.Interaction}
    defaults = {}
    for param in params:
        base = _TYPE_MAP[param.type]
        if param.required:
            annotations[param.name] = base
        else:
            annotations[param.name] = base | None
            defaults[param.name] = None
    callback.__annotations__ = annotations
    callback.__defaults__ = tuple(defaults[p.name] for p in params
                                  if not p.required)
    # discord.py inspects the signature; rebuild it from the table
    import inspect
    signature_params = [inspect.Parameter(
        "interaction", inspect.Parameter.POSITIONAL_OR_KEYWORD,
        annotation=discord.Interaction)]
    for param in params:
        signature_params.append(inspect.Parameter(
            param.name, inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=inspect.Parameter.empty if param.required else None,
            annotation=annotations[param.name]))
    callback.__signature__ = inspect.Signature(signature_params)
    callback.__name__ = "mu_" + command.name.replace(".", "_")

    describe = {p.name: (p.help or p.name)[:100] for p in params}
    if describe:
        callback = app_commands.describe(**describe)(callback)
    choices = {p.name: [app_commands.Choice(name=c, value=c)
                        for c in p.choices]
               for p in params if p.choices}
    if choices:
        callback = app_commands.choices(**choices)(callback)

    slash_name = command.slash_path[-1]
    slash_command = app_commands.Command(
        name=slash_name, description=command.desc[:100],
        callback=callback)

    for param in params:
        if not param.autocomplete:
            continue
        source = param.autocomplete

        def make_autocomplete(source_name):
            async def autocomplete(interaction, current):
                eng = engine()
                if eng is None:
                    return []
                values = await asyncio.to_thread(
                    eng.autocomplete, source_name, current)
                return [app_commands.Choice(name=v[:100], value=v[:100])
                        for v in values]
            return autocomplete

        autocomplete = make_autocomplete(source)

        slash_command.autocomplete(param.name)(autocomplete)
    return slash_command


def register(bot, log):
    global _log
    _log = log
    group = app_commands.Group(
        name="mu", description="mu's clown half (casuconsulto.click only)")
    subgroups = {}
    for command in command_table.COMMANDS:
        if not command.slash_path:
            continue
        parent = group
        if len(command.slash_path) > 1:
            subgroup_name = command.slash_path[0]
            if subgroup_name not in subgroups:
                subgroups[subgroup_name] = app_commands.Group(
                    name=subgroup_name,
                    description=f"{subgroup_name} verbs", parent=group)
            parent = subgroups[subgroup_name]
        parent.add_command(_make_slash_command(command))
    bot.tree.add_command(group)
    return group


# -- selftest proof ---------------------------------------------------------
# one-shot per phase: MU_CLOWN_SELFTEST_CHANNEL set + no marker file
# -> run the battery in-process and post labeled results to that
# channel, then write the marker. bots never trigger mu (§3.3), so
# proof cannot be tacitus typing :markov; this is mu exercising its
# own dispatch and showing the output. a human invocation remains
# oz's owed check. MU_CLOWN_SELFTEST_ONLY=phase3 re-runs phase 3.

async def maybe_selftest(bot):
    eng = engine()
    if eng is None or not SELFTEST_CHANNEL:
        return
    state_dir = os.path.dirname(STORE_PATH)
    marker2 = os.path.join(state_dir, ".selftest-done")
    marker3 = os.path.join(state_dir, ".selftest3-done")
    only = {w.strip() for w in SELFTEST_ONLY.split(",") if w.strip()}
    run2 = not os.path.exists(marker2) and "phase3" not in only
    run3 = not os.path.exists(marker3) or "phase3" in only
    if not run2 and not run3:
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
    if run2:
        await _selftest_phase2(eng, channel, marker2)
    if run3:
        await _selftest_phase3(eng, channel, marker3)


async def _selftest_phase2(eng, channel, marker):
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
    if SELFTEST_ONLY:
        wanted = {w.strip() for w in SELFTEST_ONLY.split(",") if w.strip()}
        battery = [(label, inv) for label, inv in battery
                   if label in wanted]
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
        handler = eng.handle_passive if label in ("goodbot", "badbot") \
            else eng.handle_keyword
        reply = await asyncio.to_thread(handler, ctx, invocation)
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
    if SELFTEST_ONLY:
        os.makedirs(os.path.dirname(marker), mode=0o700, exist_ok=True)
        with open(marker, "w") as handle:
            handle.write(str(int(time.time())))
        if _log:
            _log.info("clown selftest (only=%s) posted channel=%s",
                      SELFTEST_ONLY, channel.id)
        return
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


async def _selftest_phase3(eng, channel, marker):
    """phase 3 battery on a scratch store (deleted after) so test
    karma/urls/training never pollute the real corpus; trigger
    replies, regices, and the listening gate are the real code
    paths. live counts from the real store close the battery."""
    import tempfile
    fd, scratch_path = tempfile.mkstemp(
        prefix="clown-phase3-selftest-", suffix=".sqlite3",
        dir=os.path.dirname(STORE_PATH))
    os.close(fd)
    os.unlink(scratch_path)
    scratch = dispatch.Engine(
        Store(scratch_path), cache_dir=ART_CACHE,
        guild_id=GUILD_ID, five_dir=FIVE_DIR)
    target_id, target_name = 910001, "phase3-target"

    def ctx(user_id=910002, name="phase3-test", channel_id=None,
            **kw):
        return dispatch.Ctx(
            user_id=user_id, user_name=name,
            channel_id=channel_id or channel.id,
            channel_name=channel.name, guild_id=channel.guild.id,
            roles={"member"},
            resolve_user=lambda n: (target_id, target_name)
            if n == target_name else None, **kw)

    async def post(label, reply):
        if reply is None:
            text = f"[phase3 test] {label} → (silent)"
            kwargs = {}
        else:
            text = f"[phase3 test] {label} → {reply.text}"
            kwargs = {}
            if reply.file_bytes:
                kwargs["file"] = discord.File(
                    io.BytesIO(reply.file_bytes),
                    filename=reply.file_name or "mu.txt")
        await channel.send(
            content=text[:2000],
            allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        await asyncio.sleep(0.4)

    try:
        await channel.send(
            "[phase3 test] mu triggers/live-training selftest — "
            "labeled test messages, dispatch in-process on a "
            "scratch store (bots never trigger mu). human check "
            "still owed: type `h`, `name++`, `s/old/new/` here.",
            allowed_mentions=discord.AllowedMentions.none())
        for invocation in ("h", "same", "hi", "the", "555",
                           "good bot", "bad bot", "queed squad",
                           "re%"):
            reply = await asyncio.to_thread(
                scratch.handle_passive, ctx(), invocation)
            await post(invocation, reply)
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(), "h")
        await post("h again inside 5s cooldown (expect silent)",
                   reply)
        # karma: silent vote, self-vote refused, pair cooldown,
        # ack only at the multiple-of-10 crossing
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(), f"{target_name}++")
        await post(f"{target_name}++ (expect silent, score 1)",
                   reply)
        reply = await asyncio.to_thread(
            scratch.handle_passive,
            ctx(user_id=target_id, name=target_name),
            f"{target_name}++")
        await post("self-vote (expect silent, refused)", reply)
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(), f"{target_name}++")
        await post("same voter inside 60s pair cooldown "
                   "(expect silent)", reply)
        ack = None
        for voter in range(910010, 910019):
            ack = await asyncio.to_thread(
                scratch.handle_passive, ctx(user_id=voter),
                f"{target_name}++")
        await post("9 more voters, crossing 10 (expect ack)", ack)
        reply = await asyncio.to_thread(
            scratch.handle_keyword, ctx(), f":score {target_name}")
        await post(f":score {target_name}", reply)
        # regices over the recent cache (fresh channel ids dodge
        # the 10s regice cooldown between steps)
        scratch.listen(ctx(user_id=target_id, name=target_name),
                       "the glitch eats the image",
                       message_id=424242)
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(), "s/glitch/toilet/")
        await post("s/glitch/toilet/", reply)
        scratch.listen(ctx(user_id=target_id, name=target_name,
                           channel_id=channel.id + 1),
                       "mu learns public chat", message_id=424243)
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(channel_id=channel.id + 1),
            "tr/aeiou/AEIOU/")
        await post("tr/aeiou/AEIOU/", reply)
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(channel_id=channel.id + 2),
            "s/[/x/")
        await post("s/[/x/ (expect bad-regex refusal)", reply)
        scratch.forget_message(channel.id, 424242)
        scratch.store.cooldown_clear(f"regice:{channel.id}")
        reply = await asyncio.to_thread(
            scratch.handle_passive, ctx(), "s/image/picture/")
        await post("s/image/picture/ after delete-forget "
                   "(expect silent: deleted from cache)", reply)
        # url recording + dedupe + rand recall
        report = scratch.listen(
            ctx(), "see https://example.com/phase3, it rules",
            message_id=424244)
        scratch.listen(ctx(user_id=910003),
                       "again https://example.com/phase3",
                       message_id=424245)
        rows, total = scratch.store.url_find("phase3")
        await post(
            f"url recording (recorded={report['urls']}, "
            f"find total={total}, seen={rows[0]['seen_count']}x)",
            dispatch.Reply(rows[0]["url"]))
        reply = await asyncio.to_thread(
            scratch.handle_keyword, ctx(user_id=910004), ":url")
        await post(":url", reply)
        # training gate: public chat trains, syntax does not,
        # opted-out author does not
        before = scratch.store.markov_stats()["by_source"]["discord"]
        scratch.listen(ctx(user_id=910005),
                       "phase3 training proof words here",
                       message_id=424246)
        syntax_report = scratch.listen(
            ctx(user_id=910005), ":markov 5", message_id=424247)
        scratch.store.set_opt_out(910006, True)
        optout_report = scratch.listen(
            ctx(user_id=910006), "opted out words never train",
            message_id=424248)
        after = scratch.store.markov_stats()["by_source"]["discord"]
        await post(
            "training gate",
            dispatch.Reply(
                f"discord messages {before['messages']}→"
                f"{after['messages']} (url+chat lines only), "
                f"syntax refused={syntax_report['syntax']}, "
                f"opt-out refused={optout_report['opted_out']}"))
        await channel.send(
            "[phase3 test] selftest done. live store: "
            f"{eng.store.karma_count()} karma votes, "
            f"{eng.store.url_count()} urls recorded. cult server "
            "untouched (guild gate fail-closed, unit-tested).",
            allowed_mentions=discord.AllowedMentions.none())
    finally:
        scratch.store.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.unlink(scratch_path + suffix)
            except OSError:
                pass
    os.makedirs(os.path.dirname(marker), mode=0o700, exist_ok=True)
    with open(marker, "w") as handle:
        handle.write(str(int(time.time())))
    if _log:
        _log.info("clown phase3 selftest posted channel=%s",
                  channel.id)
