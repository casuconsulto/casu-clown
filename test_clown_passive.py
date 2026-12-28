"""phase 3 tests: passive trigger table, karma anti-farm, s/// +
tr/// recent cache, url recording, listening gate (training /
opt-out / syntax), guild-gate-adjacent eligibility already covered
in test_clown_dispatch."""

import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import dispatch, passive
from clown.store import Store

GUILD = 1581939894119301251
CULT = 418977829053661196


def make_engine(five_dir=None):
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.unlink(path)
    engine = dispatch.Engine(Store(path), guild_id=GUILD,
                             rng=random.Random(5),
                             five_dir=five_dir)
    return engine


def ctx(user_id=1, name=None, channel_id=555, **kw):
    return dispatch.Ctx(
        user_id=user_id, user_name=name or f"user{user_id}",
        channel_id=channel_id, channel_name="bot-commands",
        guild_id=GUILD, roles={"member"}, **kw)


def resolver_for(mapping):
    return lambda name: mapping.get(name)


# -- trigger table ----------------------------------------------------

def test_trigger_table():
    engine = make_engine()
    # SocialEyes exact patterns: five is /^(5 *|(5 )+)$/ —
    # "5 5 " fires, "555"/"5 5" do not
    cases = [("h", "h"), ("same", "[✔] Same"), ("hi", "yes helo"),
             ("the", "the"), ("5", "5"), ("5 5 ", "5"),
             ("queed squad", "QUEED SQUAD RE%"),
             ("say queed squad now", "QUEED SQUAD RE%"),
             ("re%", "RE% 5 EVR"), ("RE% forever", "RE% 5 EVR")]
    for index, (text, expected) in enumerate(cases):
        engine.store.db.execute("DELETE FROM cooldowns")
        engine.store.db.commit()
        reply = engine.handle_passive(
            ctx(channel_id=600 + index), text)
        assert reply and reply.text == expected, (text, reply)
    # good/bad bot draw flavor phrases
    reply = engine.handle_passive(ctx(channel_id=700), "good bot")
    assert reply and reply.text
    reply = engine.handle_passive(ctx(channel_id=701), "bad bot!")
    assert reply and reply.text
    # non-triggers stay silent
    for text in ("hello", "same here", "the glitch", "55a",
                 "555", "5 5", "hmm"):
        assert engine.handle_passive(
            ctx(channel_id=800), text) is None, text


def test_trigger_cooldown_per_pattern_global():
    engine = make_engine()
    assert engine.handle_passive(ctx(channel_id=555), "h").text == "h"
    # same pattern + channel inside 5s: silent
    assert engine.handle_passive(ctx(user_id=2, channel_id=555),
                                 "h") is None
    # SocialEyes cooldown is per pattern bot-wide: another
    # channel is muted too
    assert engine.handle_passive(ctx(user_id=2, channel_id=556),
                                 "h") is None
    # a different pattern in the same channel still fires
    assert engine.handle_passive(ctx(user_id=2, channel_id=555),
                                 "hi").text == "yes helo"
    # first match wins: good bot beats re% in the same message
    reply = engine.handle_passive(ctx(channel_id=557),
                                  "good bot re%")
    assert reply and reply.text != "RE% 5 EVR"


def test_five_banner():
    banner_dir = tempfile.mkdtemp()
    with open(os.path.join(banner_dir, "test.5ive"), "w") as handle:
        handle.write("  555  \n 5   5 \n  555  \n")
    engine = make_engine(five_dir=banner_dir)
    reply = engine.handle_passive(ctx(), "5")
    assert reply and "555" in reply.text and "```" in reply.text
    # missing banner dir falls back to plain 5
    engine = make_engine(five_dir="/nonexistent")
    assert engine.handle_passive(ctx(), "5").text == "5"


# -- karma --------------------------------------------------------------

def test_karma_voting_and_anti_farm():
    engine = make_engine()
    resolve = resolver_for({"oz": (100, "oz")})
    # silent vote, score moves
    assert engine.handle_passive(
        ctx(user_id=1, resolve_user=resolve), "oz++") is None
    assert engine.store.karma_score(100)["score"] == 1
    # pair cooldown: same voter inside 60s, silent, no double count
    assert engine.handle_passive(
        ctx(user_id=1, resolve_user=resolve), "oz++") is None
    assert engine.store.karma_score(100)["score"] == 1
    # self-vote refused
    assert engine.handle_passive(
        ctx(user_id=100, name="oz", resolve_user=resolve),
        "oz++") is None
    assert engine.store.karma_score(100)["score"] == 1
    # unknown name: silent, nothing recorded
    assert engine.handle_passive(
        ctx(user_id=2, resolve_user=resolve), "nobody++") is None
    assert engine.store.karma_count() == 1
    # downvote from someone else
    assert engine.handle_passive(
        ctx(user_id=2, resolve_user=resolve), "oz--") is None
    assert engine.store.karma_score(100)["score"] == 0
    # ack only on the multiple-of-10 crossing
    ack = None
    for voter in range(10, 20):
        ack = engine.handle_passive(
            ctx(user_id=voter, resolve_user=resolve), "oz++")
    assert ack and ack.text == "oz: score 10"
    # :score reads it back
    reply = engine.handle_keyword(
        ctx(user_id=3, resolve_user=resolve), ":score oz")
    assert "score 10" in reply.text and "name++" in reply.text


def test_karma_mention_needs_member():
    engine = make_engine()
    # mention of a non-member (not pre-resolved): silent
    assert engine.handle_passive(ctx(user_id=1), "<@200>++") is None
    assert engine.store.karma_count() == 0
    # member mention votes
    assert engine.handle_passive(
        ctx(user_id=1, mentioned_members={200: "sab"}),
        "<@200>++") is None
    assert engine.store.karma_score(200)["score"] == 1
    # parse shapes that are not votes
    for text in ("oz+++", "++", "oz ++", "oz++\nmore"):
        assert passive.parse_karma(text) is None, text
    # "c++" parses as a name vote and dies at resolution (no
    # member named c), exactly tcpbot's exact-name rule
    assert passive.parse_karma("c++") == ("name", "c", 1)
    assert engine.handle_passive(
        ctx(user_id=2, resolve_user=resolver_for({})),
        "i love c++") is None


# -- regices --------------------------------------------------------------

def test_regice_substitute():
    engine = make_engine()
    engine.listen(ctx(user_id=7, name="oz"),
                  "the glitch eats the image", message_id=1)
    reply = engine.handle_passive(ctx(user_id=8), "s/glitch/toilet/")
    assert reply.text == ("what oz *meant* to say was:\n<oz> the "
                          "toilet eats the image")
    # cooldown: second regice in the channel inside 10s is silent
    assert engine.handle_passive(ctx(user_id=8),
                                 "s/image/picture/") is None
    engine.store.cooldown_clear("regice:555")
    # global + ignorecase + backreference
    reply = engine.handle_passive(ctx(user_id=8),
                                  "s/THE (\\w+)/a \\1/gi")
    assert "a glitch eats a image" in reply.text
    engine.store.cooldown_clear("regice:555")
    # no match anywhere in cache: irc replies could-not-find
    reply = engine.handle_passive(ctx(user_id=8),
                                  "s/zebra/giraffe/")
    assert reply.text == \
        "could not find any messages matching /zebra/"
    engine.store.cooldown_clear("regice:555")
    # bad regex: irc falls back to literal search
    reply = engine.handle_passive(ctx(user_id=8), "s/[/x/")
    assert "could not find" in reply.text
    # most recent matching message wins
    engine.listen(ctx(user_id=7, name="oz", channel_id=556),
                  "first cat", message_id=2)
    engine.listen(ctx(user_id=9, name="sab", channel_id=556),
                  "second cat", message_id=3)
    reply = engine.handle_passive(ctx(user_id=8, channel_id=556),
                                  "s/cat/dog/")
    assert "<sab> second dog" in reply.text


def test_regice_transliterate_and_cache_forget():
    engine = make_engine()
    engine.listen(ctx(user_id=7, name="oz"),
                  "mu learns public chat", message_id=1)
    reply = engine.handle_passive(ctx(user_id=8), "tr/aeiou/AEIOU/")
    assert "mU lEArns pUblIc chAt" in reply.text
    engine.store.cooldown_clear("regice:555")
    # ranges + squeeze
    engine.listen(ctx(user_id=7, name="oz", channel_id=556),
                  "hello world", message_id=2)
    reply = engine.handle_passive(ctx(user_id=8, channel_id=556),
                                  "tr/a-z/A-Z/")
    assert "HELLO WORLD" in reply.text
    # delete-forget: the message leaves the cache (§3.3)
    assert engine.forget_message(555, 1)
    engine.store.cooldown_clear("regice:555")
    reply = engine.handle_passive(ctx(user_id=8),
                                  "s/learns/forgets/")
    assert "could not find" in reply.text
    # edit follows into the cache
    engine.listen(ctx(user_id=7, name="oz", channel_id=557),
                  "before edit", message_id=3)
    assert engine.edit_cached_message(557, 3, "after edit")
    reply = engine.handle_passive(ctx(user_id=8, channel_id=557),
                                  "s/after/before/")
    assert "before edit" in reply.text
    # cache is bounded at 30 per channel, memory only
    for index in range(40):
        engine.cache_message(ctx(channel_id=558), f"msg {index}",
                             message_id=index)
    assert len(engine.recent[558]) == 30


def test_regice_safety():
    # catastrophic pattern dies at the timeout, mu stays alive
    result = passive.substitute_timed(
        "(a+)+$", "x", "", ["a" * 40 + "!"], timeout=1.0)
    assert result[0] in ("timeout", "error") or result is None
    # parse caps and shapes
    assert passive.parse_regice("s/a/b/") == ("s", "a", "b", "")
    assert passive.parse_regice("s#a#b#gi") == ("s", "a", "b", "gi")
    assert passive.parse_regice("tr/a/b/sc") == ("tr", "a", "b", "sc")
    # unknown flag letters ignored, irc-style
    assert passive.parse_regice("s/a/b/z") == ("s", "a", "b", "z")
    assert passive.parse_regice("s/" + "a" * 201 + "/b/") is None
    assert passive.parse_regice("just chatting") is None
    # escaped delimiter inside the pattern
    assert passive.parse_regice(r"s/a\/b/c/") == ("s", "a/b", "c", "")


# -- urls -----------------------------------------------------------------

def test_url_recording():
    engine = make_engine()
    report = engine.listen(
        ctx(), "see https://example.com/phase3, and "
               "(https://example.com/a_(b)) plus ftp://nope.example",
        message_id=1)
    assert report["urls"] == 2
    rows, total = engine.store.url_find("example.com")
    assert total == 2
    urls = {row["url"] for row in rows}
    assert "https://example.com/phase3" in urls
    assert "https://example.com/a_(b)" in urls
    # dedupe per (url, channel): seen-count bumps, first-seen kept
    engine.listen(ctx(user_id=2), "again https://example.com/phase3",
                  message_id=2)
    rows, total = engine.store.url_find("phase3")
    assert total == 1 and rows[0]["seen_count"] == 2
    # same url in another channel is its own row
    engine.listen(ctx(user_id=2, channel_id=556),
                  "https://example.com/phase3", message_id=3)
    assert engine.store.url_count() == 3
    # :url rand recalls from the shared store
    reply = engine.handle_keyword(ctx(user_id=3), ":url")
    assert "https://example.com/" in reply.text
    # extraction hygiene
    assert passive.extract_urls("no links here") == []
    assert passive.extract_urls("https://nodot/x") == []
    assert len(passive.extract_urls(
        " ".join(f"https://example.com/{i}" for i in range(20)))) == 10


# -- listening gate: training / opt-out / syntax ---------------------------

def test_listening_gate():
    engine = make_engine()
    before = engine.store.markov_stats()["by_source"]["discord"]
    report = engine.listen(ctx(), "public chat trains the clown",
                           message_id=1)
    assert report["trained"] and report["cached"]
    after = engine.store.markov_stats()["by_source"]["discord"]
    assert after["messages"] == before["messages"] + 1
    # syntax never trains, caches, or records urls
    for text in (":markov 5", "oz++", "s/a/b/",
                 ":chainsaw https://example.com/"):
        report = engine.listen(ctx(), text, message_id=2)
        assert report["syntax"] and not report["trained"], text
    assert engine.store.url_count() == 0
    # opted-out author: no training, no url, no cache (§6.6)
    engine.store.set_opt_out(42, True)
    report = engine.listen(
        ctx(user_id=42), "opted out https://example.com/secret",
        message_id=3)
    assert report["opted_out"] and not report["trained"]
    assert report["urls"] == 0 and not report["cached"]
    assert engine.store.url_count() == 0
    final = engine.store.markov_stats()["by_source"]["discord"]
    assert final["messages"] == after["messages"]
    # unignore reverses it
    engine.store.set_opt_out(42, False)
    report = engine.listen(ctx(user_id=42), "back to training mu",
                           message_id=4)
    assert report["trained"]
    # karma receipt is unaffected by opt-out (§6.6)
    engine.store.set_opt_out(100, True)
    resolve = resolver_for({"oz": (100, "oz")})
    engine.handle_passive(ctx(user_id=1, resolve_user=resolve),
                          "oz++")
    assert engine.store.karma_score(100)["score"] == 1


def test_status_and_plug_phase3():
    engine = make_engine()
    reply = engine.handle_keyword(ctx(), "mu status")
    assert "triggers/karma/regices live" in reply.text
    assert "urls recorded" in reply.text
    reply = engine.handle_keyword(ctx(user_id=2), ":plug")
    assert reply.text == "1 plugins (all): clown-core"
    reply = engine.handle_keyword(ctx(user_id=3), ":help")
    assert reply.text.startswith("help with what?")
    assert "name++" in reply.text and "ss///" in reply.text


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
