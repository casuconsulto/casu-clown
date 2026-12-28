"""help/commands/plug fidelity (oz 2026-12-28): :commands all,
:commands <cmd> subcommands, :help <cmd[.sub]> help text, bare
:help "help with what?" + primer, plug family, :command excuse,
ss/// discord alias, m// q// y///, :say, :url.find/list,
music read formats."""

import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import dispatch, helptext, music, passive, router
from clown.store import Store

GUILD = 99


def make_engine(registry=None):
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.unlink(path)
    return dispatch.Engine(Store(path), guild_id=str(GUILD),
                           rng=random.Random(5), registry=registry)


def ctx(user_id=1, channel_id=555, roles=("member",)):
    return dispatch.Ctx(user_id=user_id, user_name=f"user{user_id}",
                        channel_id=channel_id,
                        channel_name="bot-commands",
                        guild_id=GUILD, roles=set(roles))


def test_bare_help_primer():
    eng = make_engine()
    reply = eng.handle_keyword(ctx(), ":help")
    assert reply.text.startswith("help with what?\n")
    assert ":commands lists all commands" in reply.text
    assert ":help <command.subcommand>" in reply.text
    assert len(reply.text) < 1200  # primer, not a verb dump


def test_help_exact_dot_space_namespace_keyword_fuzzy():
    eng = make_engine()
    # exact + children
    reply = eng.handle_keyword(ctx(1), ":help art")
    assert reply.text.startswith(":art")
    assert "subcommands:" in reply.text
    assert "use :help art <subcmd>" in reply.text
    # dot and space subcommand forms agree
    dot = eng.handle_keyword(ctx(2), ":help art.search").text
    space = eng.handle_keyword(ctx(3), ":help art search").text
    assert dot == space and ":art.search" in dot
    # namespace prefix: ai.* children listed via exact ai entry
    reply = eng.handle_keyword(ctx(4), ":help arith")
    assert "subcommands:" in reply.text and "encode" in reply.text
    # keyword search in descriptions
    reply = eng.handle_keyword(ctx(5), ":help karma")
    assert "score" in reply.text
    # fuzzy did-you-mean (damerau transposition)
    reply = eng.handle_keyword(ctx(6), ":help makrov")
    assert "did you mean" in reply.text and ":markov" in reply.text
    # nothing close
    reply = eng.handle_keyword(ctx(7), ":help zzzqqq")
    assert "no help found" in reply.text
    assert ":commands" in reply.text
    # passive entries have help too
    reply = eng.handle_keyword(ctx(8), ":help s///")
    assert "ss///" in reply.text


def test_commands_all_and_subcommands():
    eng = make_engine(router.build_registry())
    listing = eng.handle_keyword(ctx(1), ":commands").text
    assert listing.startswith("user1: commands (* has subcommands):")
    for name in (":markov*", ":art*", ":help", ":commands",
                 ":plug*", ":roll", "/glitch", ":music*",
                 ":url*", ":say"):
        assert name in listing, name
    # subcommands under a command, immediate level only, * deeper
    reply = eng.handle_keyword(ctx(2), ":commands art").text
    assert "subcommands for :art:" in reply
    assert "search" in reply and "listen" in reply
    reply = eng.handle_keyword(ctx(3), ":commands plug").text
    assert "list*" in reply and "commands" in reply
    reply = eng.handle_keyword(ctx(4), ":commands plug.list").text
    assert "enabled" in reply and "disabled" in reply
    # standalone
    reply = eng.handle_keyword(ctx(5), ":commands helo").text
    assert "standalone command" in reply and ":helo" in reply
    # plugin by toy id and by irc plugin name
    reply = eng.handle_keyword(ctx(6), ":commands dice").text
    assert "plugin dice (1)" in reply and ":roll" in reply
    reply = eng.handle_keyword(ctx(7), ":commands artism").text
    assert ":art.search" in reply
    # aliases listing
    reply = eng.handle_keyword(ctx(8), ":commands aliases").text
    assert "legacy command aliases" in reply
    assert ":add-excuse" in reply
    # unknown
    reply = eng.handle_keyword(ctx(9), ":commands zzzqqq").text
    assert "no command, root, or plugin" in reply
    # plug.commands is the same drill-down
    reply = eng.handle_keyword(ctx(10), ":plug.commands art").text
    assert "subcommands for :art:" in reply


def test_plug_family_and_command_excuse():
    eng = make_engine(router.build_registry())
    reply = eng.handle_keyword(ctx(1), ":plug").text
    assert reply.startswith("6 plugins (all):")
    assert "clown-core" in reply and "dl" in reply
    assert eng.handle_keyword(ctx(2), ":plugs").text == reply
    enabled = eng.handle_keyword(ctx(3), ":plug.list .enabled").text
    assert "(enabled)" in enabled and "clown-core" in enabled
    disabled = eng.handle_keyword(ctx(4), ":plug.list.disabled").text
    assert disabled == "0 plugins (disabled): "
    enabled2 = eng.handle_keyword(ctx(5), ":plug.list.enabled").text
    assert enabled2 == enabled
    # literal :command deliberately fails with an excuse
    reply = eng.handle_keyword(ctx(6), ":command markov")
    assert reply.text.startswith("user6: ") and len(reply.text) > 8


def test_unknown_verb_fuzzy_suggester():
    eng = make_engine()
    reply = eng.handle_keyword(ctx(1, channel_id=601), ":makrov")
    assert reply.text.startswith("user1: did you mean: :markov")
    # nothing close: silent, irc-style
    assert eng.handle_keyword(ctx(2, channel_id=602),
                              ":zzzqqq") is None
    # emoticon-ish stays silent
    assert eng.handle_keyword(ctx(3, channel_id=603), ":)") is None


def test_ss_alias_and_regice_family():
    assert passive.parse_regice("ss/a/b/") == ("s", "a", "b", "")
    assert passive.parse_regice("ss#a#b#gi") == ("s", "a", "b", "gi")
    assert passive.parse_regice("s/a/b/") == ("s", "a", "b", "")
    assert passive.parse_regice("ssshh") is None
    assert passive.parse_regice("ss a/b/c") is None
    assert passive.parse_regice("y/a/b/") == ("tr", "a", "b", "")
    assert passive.parse_regice("m/cat/") == ("m", "cat", "", "")
    assert passive.parse_regice("q/cat/gi") == ("m", "cat", "", "gi")
    eng = make_engine()
    eng.listen(ctx(user_id=7), "the cat sat", message_id=1)
    # ss/// rewrites like s///
    reply = eng.handle_passive(ctx(user_id=8), "ss/cat/dog/")
    assert "<user7> the dog sat" in reply.text
    eng.store.cooldown_clear("regice:555")
    # m// most recent match
    eng.listen(ctx(user_id=7), "another cat here", message_id=2)
    reply = eng.handle_passive(ctx(user_id=8), "m/cat/")
    assert reply.text == "<user7> another cat here"
    eng.store.cooldown_clear("regice:555")
    # m//g all matches, chronological, timestamped
    reply = eng.handle_passive(ctx(user_id=8), "m/cat/g")
    assert reply.text.count("cat") >= 2
    assert reply.text.index("the cat sat") < \
        reply.text.index("another cat here")
    eng.store.cooldown_clear("regice:555")
    # no match wording
    reply = eng.handle_passive(ctx(user_id=8), "q/zebra/")
    assert reply.text == "can't find any message matching /zebra/"
    # syntax gate: ss/// never trains/caches
    report = eng.listen(ctx(user_id=9), "ss/a/b/", message_id=3)
    assert report["syntax"]


def test_say_and_url_find():
    eng = make_engine()
    reply = eng.handle_keyword(ctx(1), ":say hello there")
    assert reply.text == "hello there"
    reply = eng.handle_keyword(ctx(2), ":say #other hi")
    assert "same-channel only" in reply.text
    for i in range(7):
        eng.store.url_record(f"https://example.com/{i}", 555, 1)
    eng.store.url_record("https://other.example/x", 555, 1)
    reply = eng.handle_keyword(ctx(3), ":url.find other")
    assert "1 result(s) found for 'other'" in reply.text
    reply = eng.handle_keyword(ctx(4), ":url.list example.com")
    assert "7 results found" in reply.text
    assert reply.file_bytes and \
        reply.file_bytes.decode().count("example.com") == 7
    reply = eng.handle_keyword(ctx(5), ":url.find /EXAMPLE\\.com\\/[0-9]/i")
    assert "7 results" in reply.text
    reply = eng.handle_keyword(ctx(6), ":url.find zzz")
    assert "couldn't find anything matching 'zzz'" in reply.text


def test_music_read_formats():
    now = {"ok": True, "is_playing": True, "stale": False,
           "position": 65, "duration": 200, "queue_position": 2,
           "queue_total": 10, "shuffle": True, "repeat": "all",
           "track": {"title": "song", "artist": "artist",
                     "short_url": "/listen/abc/"}}
    line = music.format_now(now, False)
    assert line == ("♪ playing: song - artist [1:05/3:20] "
                    "queue 3/10 shuffle repeat:all")
    assert music.format_now(now, True).endswith(
        "| https://tunes.casuconsulto.click/listen/abc/")
    assert music.format_now(None, False) == \
        "♪ music: player unreachable"
    assert music.format_now({"stale": True, "track":
                             {"title": "x"}}, False) == \
        "♪ music: nothing playing (player stale)"
    tracks = [{"id": "1", "title": "blue suede shoes",
               "artist": "elvis", "album": None},
              {"id": "2", "title": "blue", "artist": "someone",
               "album": None}]
    ranked = music.rank_search(tracks, "blue")
    assert ranked[0]["id"] == "2"  # exact title wins
    eng = make_engine()
    assert ":music.now" in eng.handle_keyword(ctx(1), ":music").text
    assert "radio.pls" in eng.handle_keyword(ctx(2),
                                             ":music.pls").text


def test_arith_global_clear_and_fuzzy_units():
    eng = make_engine()
    mod = ctx(1, roles=("mod",))
    reply = eng.handle_keyword(mod, ":arith.global.clear")
    assert "global discord lexicon" in reply.text
    reply = eng.handle_keyword(mod, ":arith.global.clear confirm")
    assert "cleared global" in reply.text
    assert helptext.damerau_levenshtein("makrov", "markov") == 1
    assert helptext.fuzzy_matches("makrov",
                                  ["markov", "art", "help"]) == ["markov"]
    assert helptext.fuzzy_matches("zz", ["markov"]) == []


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
