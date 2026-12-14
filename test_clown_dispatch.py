"""dispatch tests: guild gate fail-closed, gates, cooldowns, keyword
parsing, good/bad bot, eligibility, art capture session, chainsaw
with a fake fetcher."""

import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import art as art_mod
from clown import dispatch
from clown.store import Store
from test_clown_art import synthetic_art_db
from test_clown_unixfun import synthetic_fonts_dir
from clown.toilet import Toilet

GUILD = 1581939894119301251


def make_engine(fetcher=None):
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.unlink(path)
    store = Store(path)
    for line in ["the glitch eats the image and the image eats back",
                 "mu learns from public chat here and mocks gently"] * 4:
        store.train_message(line, channel_id=111)
    engine = dispatch.Engine(
        store, art_db=art_mod.ArtDB(synthetic_art_db()),
        toilet=Toilet(synthetic_fonts_dir()),
        cache_dir=tempfile.mkdtemp(), guild_id=GUILD,
        rng=random.Random(11), fetcher=fetcher)
    return engine


def ctx(user_id=1, roles=("member",), channel_id=None, **kw):
    if channel_id is None:
        channel_id = 1000 + user_id
    return dispatch.Ctx(user_id=user_id, user_name=f"user{user_id}",
                        channel_id=channel_id, channel_name="bot-commands",
                        guild_id=GUILD, roles=set(roles), **kw)


def test_guild_gate_fail_closed():
    engine = make_engine()
    assert engine.guild_allowed(GUILD)
    assert not engine.guild_allowed(418977829053661196)  # cult server
    assert not engine.guild_allowed(None)
    engine.guild_id = None
    assert not engine.guild_allowed(GUILD)


def test_eligibility():
    base = dict(channel_type=0, parent_name="hangout",
                everyone_can_view=True, everyone_can_send=True,
                channel_name="hardchats")
    assert dispatch.is_public_channel(**base)
    assert dispatch.is_listening_channel(**base)
    assert not dispatch.is_public_channel(
        **{**base, "parent_name": "back room"})
    assert not dispatch.is_public_channel(
        **{**base, "everyone_can_view": False})
    assert not dispatch.is_listening_channel(
        **{**base, "everyone_can_send": False, "channel_name": "rules"})
    assert not dispatch.is_public_channel(**{**base, "channel_type": 11})


def test_keyword_verbs():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":markov 5 the")
    assert reply and reply.text.startswith("the")
    reply = engine.handle_keyword(ctx(user_id=2), ":excuse")
    assert reply and reply.text.startswith("user2: ")
    reply = engine.handle_keyword(ctx(user_id=3), ":helo")
    assert reply.text == "helo user3"
    reply = engine.handle_keyword(ctx(user_id=4), "mu status")
    assert "mu status:" in reply.text
    assert "tcpbot-seed" in reply.text
    reply = engine.handle_keyword(ctx(user_id=5), ":barf")
    assert reply.text == "*barfs on user5*"
    reply = engine.handle_keyword(ctx(user_id=6), ":github")
    assert "extendobot" in reply.text
    assert engine.handle_keyword(ctx(user_id=7), "just chatting") is None
    assert engine.handle_keyword(ctx(user_id=7), ":wave:") is None


def test_good_bad_bot_cooldown():
    # phase 3: good/bad bot live in the passive trigger table
    engine = make_engine()
    reply = engine.handle_passive(ctx(channel_id=555), "good bot")
    assert reply and reply.text
    # same channel, same pattern, inside 5s: silent
    assert engine.handle_passive(ctx(user_id=2, channel_id=555),
                                 "good bot!") is None
    reply = engine.handle_passive(ctx(user_id=3, channel_id=555), "bad bot")
    assert reply and reply.text


def test_unknown_verb_suggestion():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":markvo")
    assert reply and "did you mean" in reply.text and ":markov" in reply.text
    assert engine.handle_keyword(ctx(user_id=2), ":zzzzqq") is None


def test_gates_and_cooldowns():
    engine = make_engine(fetcher=lambda url: ["hello chain world"])
    # chainsaw is member-gated
    reply = engine.handle_keyword(ctx(roles=()), ":chainsaw https://x.example")
    assert "member" in reply.text
    reply = engine.handle_keyword(ctx(), ":chainsaw https://x.example")
    assert "CHAINSAW SUCCESSFUL" in reply.text
    # second chainsaw inside 5min user cooldown
    reply = engine.handle_keyword(ctx(), ":chainsaw https://x.example")
    assert "cooldown" in reply.text
    # arith.clear is mod-gated
    reply = engine.handle_keyword(ctx(user_id=9), ":arith.clear")
    assert "mod-only" in reply.text
    reply = engine.handle_keyword(ctx(user_id=10, roles=("mod",)),
                                  ":arith.clear")
    assert "confirm" in reply.text
    reply = engine.handle_keyword(ctx(user_id=10, roles=("mod",)),
                                  ":arith.clear confirm")
    assert "cleared" in reply.text and "seed rows untouched" in reply.text


def test_arith_verbs_round_trip():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":arith.encode the glitch")
    number = reply.text.split(": ", 1)[1].split(" ")[0]
    reply = engine.handle_keyword(ctx(user_id=2), f":arith {number}")
    assert "'the glitch'" in reply.text
    assert number in reply.text  # exact echo, no truncation
    reply = engine.handle_keyword(ctx(user_id=3, channel_id=111), ":arith.stats")
    assert "scope=discord:111" in reply.text
    assert "source split" in reply.text
    # channel with no local model falls back to global, labeled
    reply = engine.handle_keyword(ctx(user_id=4, channel_id=222),
                                  ":arith 42")
    assert "[global]" in reply.text and "(x=0.42)" in reply.text


def test_flavor_add_flow():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":excuse.add the {nick} did it")
    assert reply.text.startswith("user1: ")
    reply = engine.handle_keyword(ctx(user_id=2),
                                  ":excuse.add the {nick} did it")
    assert "already in the db" in reply.text
    reply = engine.handle_keyword(ctx(user_id=3),
                                  ":excuse.add @everyone hi")
    assert "no @everyone" in reply.text
    reply = engine.handle_keyword(ctx(user_id=4, roles=()),
                                  ":excuse.add drive by")
    assert "member" in reply.text


def test_ignore_unignore():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), "mu ignore me")
    assert "won't train" in reply.text
    assert engine.store.is_opted_out(1)
    reply = engine.handle_keyword(ctx(), "mu unignore me")
    assert not engine.store.is_opted_out(1)


def test_toilet_and_fortune_cowsay():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":toilet -f box hi")
    # png by default (oz dec 14 14:24), same pipeline/cache as art
    assert reply.file_bytes and reply.file_bytes[:4] == b"\x89PNG"
    assert "font box" in reply.text
    reply = engine.handle_keyword(ctx(user_id=2),
                                  ":toilet -f box hi format:code")
    assert "```ansi" in reply.text
    reply = engine.handle_keyword(ctx(user_id=12), ":figlet -f box hi")
    assert reply.file_bytes and reply.file_bytes[:4] == b"\x89PNG"
    reply = engine.handle_keyword(ctx(user_id=3), ":toilet -F bogus hi")
    assert "unknown filter" in reply.text
    reply = engine.handle_keyword(ctx(user_id=4), ":fortune")
    assert reply.text
    reply = engine.handle_keyword(ctx(user_id=5), ":cowsay helo")
    assert "< helo >" in reply.text
    reply = engine.handle_keyword(ctx(user_id=6), ":toilet.fonts box")
    assert "box" in reply.text
    reply = engine.handle_keyword(ctx(user_id=7), ":toilet.filters")
    assert "rainbow" in reply.text and "glitch" in reply.text


def test_art_verbs_and_capture():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":art skull.ans")
    assert reply.file_bytes and reply.file_bytes[:4] == b"\x89PNG"
    assert "tcpbot-seed" in reply.text
    reply = engine.handle_keyword(ctx(user_id=2), ":art plain.txt format:code")
    assert "hello" in reply.text
    reply = engine.handle_keyword(ctx(user_id=3), ":art.search ans")
    assert "skull.ans" in reply.text
    reply = engine.handle_keyword(ctx(user_id=4), ":art.info skull.ans")
    assert "legacy / imported" in reply.text
    # capture session: only the capturer's messages, same channel
    reply = engine.handle_keyword(ctx(user_id=5), ":art.listen myart")
    assert "now listening" in reply.text
    assert engine.capture_message(ctx(user_id=5), "line one")
    assert engine.capture_message(ctx(user_id=5), "```\nline two\n```")
    assert not engine.capture_message(ctx(user_id=6), "not yours")
    reply = engine.handle_keyword(ctx(user_id=5), ":art.done")
    assert "successfully saved 'myart'" in reply.text
    reply = engine.handle_keyword(ctx(user_id=7), ":art myart format:code")
    assert "line one" in reply.text and "discord" in reply.text
    # collision refused
    reply = engine.handle_keyword(ctx(user_id=8), ":art.listen myart")
    assert "already exists" in reply.text
    reply = engine.handle_keyword(ctx(user_id=5), ":art.mine")
    assert "myart" in reply.text


def test_help_plug_score_url():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), ":help markov")
    assert ":markov" in reply.text
    reply = engine.handle_keyword(ctx(user_id=2), ":plug")
    assert "markov ✓" in reply.text and "triggers ✓" in reply.text
    reply = engine.handle_keyword(ctx(user_id=3), ":score")
    assert "score 0" in reply.text
    reply = engine.handle_keyword(ctx(user_id=4), ":url")
    assert "no urls recorded yet" in reply.text


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failures else 0)


def test_admin_owner_cooldown_exempt():
    # oz dec 14 2026: "I AM ADMIN. I GET 0 COOLDOWN" — server
    # owner + admin role exempt from ALL mu cooldowns/rate limits;
    # exempt use neither checked nor recorded.
    engine = make_engine(fetcher=lambda url: ["hello chain world"])
    admin = ctx(user_id=50, roles=("admin",), channel_id=777)
    owner = ctx(user_id=51, roles=(), channel_id=777, is_owner=True)
    member = ctx(user_id=52, roles=("member",), channel_id=777)
    assert admin.exempt and owner.exempt and not member.exempt
    # verb user+channel cooldowns: chainsaw is 300s/120s, repeat ok
    for who in (admin, admin, owner, owner):
        reply = engine.handle_keyword(who, ":chainsaw https://x.example")
        assert "CHAINSAW SUCCESSFUL" in reply.text, reply.text
    # exempt use recorded nothing: member is not channel-blocked
    reply = engine.handle_keyword(member, ":chainsaw https://x.example")
    assert "CHAINSAW SUCCESSFUL" in reply.text, reply.text
    # ...but member's own second try hits the cooldown as before
    reply = engine.handle_keyword(member, ":chainsaw https://x.example")
    assert "cooldown" in reply.text
    # trigger pattern cooldown: admin "good bot" always answered
    for _ in range(3):
        assert engine.handle_passive(admin, "good bot") is not None
    # karma pair cooldown + regice channel cooldown exempt
    engine.cache_message(member, "the glitch eats", message_id=1)
    admin.resolve_user = lambda name: (52, "user52")
    for _ in range(3):
        engine.handle_passive(admin, "user52++")
    assert engine.store.karma_score(52)["score"] == 3
    for _ in range(2):
        reply = engine.handle_passive(admin, "s/glitch/mu/")
        assert reply is not None and "meant" in reply.text
    # flavor-add 10/day cap exempt (and unrecorded)
    for i in range(12):
        reply = engine.handle_keyword(
            admin, f":excuse.add admin excuse number {i}")
        assert "limit" not in reply.text, reply.text
