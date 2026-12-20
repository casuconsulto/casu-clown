"""one command table, dual surface: shared parser, help both,
autocomplete sources, slash generation shape (no discord import)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import command_table as table
from test_clown_dispatch import ctx, make_engine


def test_table_covers_phase2_and_no_tacitus_rows():
    names = {c.name for c in table.COMMANDS}
    for expected in ("markov", "chainsaw", "arith", "toilet", "art",
                     "excuse.add", "score", "help", "status", "ignore"):
        assert expected in names
    # slash group cap: mu children (incl. art subgroup) <= 25
    children = set()
    for command in table.COMMANDS:
        if command.slash_path:
            children.add(command.slash_path[0])
    assert len(children) <= 25, children
    # lane B extraction (PLATFORM-SPEC.md §8.6): tacitus operator
    # verbs are declared + implemented in casu-discord-admin, never
    # here. no tacitus-owned rows, no operator gate in the clown.
    assert not hasattr(table, "TACITUS_COMMANDS")
    assert all(c.owner == "mu" for c in table.COMMANDS)
    assert all(c.gate != "operator" for c in table.COMMANDS)
    # mu twins of tacitus verbs stay mu surface, same names
    for twin in ("plug", "url", "np", "np.link", "cooldown",
                 "ai.model"):
        assert twin in names, twin
        assert table.resolve(twin) is not None, twin
    # model/user param types still declared on mu rows
    types = {p.type for c in table.COMMANDS for p in c.params}
    assert {"model", "user"} <= types


def test_shared_parser_keyword_forms():
    markov = table.BY_NAME["markov"]
    assert table.parse_keyword(markov, "12 the glitch") == \
        {"length": 12, "seed": "the glitch"}
    assert table.parse_keyword(markov, "the glitch") == \
        {"length": None, "seed": "the glitch"}
    toilet = table.BY_NAME["toilet"]
    params = table.parse_keyword(
        toilet, "-f slant -F neon:line -F border hello world")
    assert params["font"] == "slant"
    assert params["filter"] == ["neon:line", "border"]
    assert params["text"] == "hello world"
    assert params["format"] == "png"
    params = table.parse_keyword(toilet, "--rainbow -r hi format:code")
    assert params["filter"] == ["rainbow"]
    assert params["random"] == "random"
    assert params["format"] == "code"
    art = table.BY_NAME["art"]
    assert table.parse_keyword(art, "skull.ans format:code") == \
        {"name": "skull.ans", "format": "code"}
    try:
        table.parse_keyword(table.BY_NAME["chainsaw"], "")
        raise AssertionError("expected usage error")
    except table.ParseError as exc:
        assert "usage" in str(exc)


def test_slash_params_same_shape():
    toilet = table.BY_NAME["toilet"]
    params = table.normalize_slash_params(
        toilet, {"text": "hi", "font": "slant", "filter": "neon",
                 "format": "png"})
    assert params["filter"] == ["neon"]
    assert params["random"] is None
    assert toilet.slash_usage.startswith("/mu toilet text:")


def test_help_both_surfaces():
    lines = "\n".join(table.help_lines())
    assert ":markov" in lines and "/mu markov" in lines
    assert ":toilet" in lines and "/mu toilet" in lines
    one = table.help_for(table.BY_NAME["art"])
    assert "/mu art play" in one and "autocomplete=art" in one
    assert "format" in one and "png|code" in one


def test_autocomplete_sources():
    engine = make_engine()
    assert "skull" in " ".join(engine.autocomplete("art", "skull"))
    assert "box" in engine.autocomplete("font", "bo")
    assert "rainbow" in engine.autocomplete("filter", "rain")
    assert "markov" in engine.autocomplete("verb", "mark")
    # phase 4: model completes from the provider catalog (fake in
    # test_clown_ai; here no key -> current model only, fail-closed)
    assert engine.autocomplete("model", "gpt-oss")
    assert len(engine.autocomplete("art", "")) <= 25


def test_dual_surface_same_handler():
    engine = make_engine()
    keyword = engine.handle_keyword(ctx(), ":arith.encode the glitch")
    slash = engine.run_verb(ctx(user_id=2), "arith.encode",
                            params={"text": "the glitch"})
    assert keyword.text.split(": ", 1)[1] == slash.text.split(": ", 1)[1]
    # slash user param as dict (discord.User adapted)
    reply = engine.run_verb(ctx(user_id=3), "score",
                            params={"user": {"id": 42, "name": "someone"}})
    assert "someone: score 0" in reply.text
    reply = engine.run_verb(ctx(user_id=4), "toilet",
                            params={"text": "hi", "font": "box",
                                    "filter": "neon", "format": "png"})
    assert reply.file_bytes and reply.file_bytes[:4] == b"\x89PNG"
    assert "filter neon" in reply.text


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
