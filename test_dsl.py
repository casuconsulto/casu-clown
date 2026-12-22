"""verify the gigglebitch dsl help: /dsl command + in-thread `help`.

the bot is standalone: it holds no engine and reads no engine files.
palette characters come from the api (GET /palettes?include=builtin)
with palettes.json vendored here as the offline fallback; the full
cheat sheet comes from the api (GET /dsl/cheat-sheet) with
DSL-CHEAT-SHEET.md vendored here as the offline fallback; query
answers come from the live registry shape, vendored here as
primitives.json for the offline checks.

checks (no server, no discord login — the bot module is imported and
its pure helpers + on_message are driven with mocks):
  - /dsl exists in the command tree, with an optional `query` param
  - query resolution from the live registry shape (primitives.json):
    one effect, one blend, one palette, one detector, fade, syntax,
    blends/palettes/detectors/effects lists, and an unknown name with
    suggestions (including a typo, via close matches)
  - fade IS the blend: the fade answer lists all 20 blends, says the
    blend name is the fade type and the opacity is the fade amount,
    default normal 1.0 — and "there is no fade type" appears nowhere
    in bot.py, the cheat sheet, or the README
  - the full-sheet path fetches GET /dsl/cheat-sheet and falls back
    to the vendored DSL-CHEAT-SHEET.md when the api is unreachable
  - palette characters: the vendored palettes.json matches the
    registry's 16 palettes, and the bot answers with those exact
    characters; a refresh from the api replaces them
  - `help <effect>` in a builder thread answers with that filter's
    help and makes NO turn call and NO model call (no POST to /turn);
    bare `help` answers with how to ask, also with no turn call;
    `help fade` answers with the blends; control words (save) still
    work and a plain message still becomes a turn
  - the registry fetch is cached (60s): two calls, one http call

usage:  .venv/bin/python test_dsl.py
exit 0 on all pass, 1 on any failure.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

HERE = Path(__file__).resolve().parent

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


class FakeResp:
    def __init__(self, status_code, payload=None, content=b"", text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


def main():
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    sheet = (HERE / "DSL-CHEAT-SHEET.md").read_text(encoding="utf-8")
    bot_src = (HERE / "clown" / "toys" / "glitch.py").read_text(encoding="utf-8")
    readme = (HERE / "README.md").read_text(encoding="utf-8")

    # ---- resolution, pure functions on the registry ----
    sys.path.insert(0, str(HERE))
    os.environ.setdefault("DISCORD_TOKEN", "x")
    import bot
    from clown.toys import glitch as adapter

    a = adapter._resolve_dsl_query(reg, "scanline")
    check("effect: scanline detail has bands + default 12",
          "bands" in a and "12" in a and "scanline" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "overlay")
    check("blend: overlay detail",
          "overlay" in a and "darkens darks" in a and "fade" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "wet_socks")
    check("palette: wet_socks detail",
          "wet_socks" in a and "palette" in a, a[:200])
    # palette characters come from the vendored palettes.json (the
    # offline fallback for GET /palettes?include=builtin) — the bot
    # must answer with exactly those characters.
    _vendored = json.loads((HERE / "palettes.json").read_text(encoding="utf-8"))
    _engine_palettes = _vendored["palettes"]
    check("bot palette chars == vendored palettes.json (16, registry names)",
          adapter._PALETTE_CHARS == _engine_palettes
          and len(adapter._PALETTE_CHARS) == len(reg["palettes"]) == 16
          and set(adapter._PALETTE_CHARS) == set(reg["palettes"]),
          f"bot={len(adapter._PALETTE_CHARS)} vendored={len(_engine_palettes)}")
    check("palette answer shows exact characters, darkest to brightest",
          all(f"`{_engine_palettes[p]}`" in adapter._resolve_dsl_query(reg, p)
              for p in reg["palettes"]),
          "wet_socks: " + adapter._resolve_dsl_query(reg, "wet_socks")[:200])
    a = adapter._resolve_dsl_query(reg, "palettes")
    check("palettes list shows every palette's exact characters",
          all(f"`{_engine_palettes[p]}`" in a for p in reg["palettes"])
          and len(a) < 2000, f"{len(a)} chars")
    check("cheat sheet palette table matches the engine",
          "` .:-=+*#%@`" in sheet and "`  əɪʊæɔŋʃ`" in sheet
          and "`  ~`" in sheet, "")
    a = adapter._resolve_dsl_query(reg, "edges")
    check("edges answers both meanings (effect + detector)",
          "edge detection" in a and "where detail is" in a, a[:200])
    check("edges is suggested once, not twice",
          adapter._dsl_all_names(reg).count("edges") == 1, "")
    a = adapter._resolve_dsl_query(reg, "fade")
    check("fade: all 20 blends, blend is the fade type, default normal 1.0",
          all(f"`{b['name']}`" in a for b in reg["blends"])
          and "the blend name is the fade type" in a
          and "normal 1.0" in a
          and "there is no fade" not in a.lower(), f"{len(a)} chars")
    check("fade: secondary controls from the registry",
          "feedback decay" in a and "ghost_ascii dim" in a
          and "glyph_opacity" in a and "channel_smear mode" in a, "")
    a = adapter._resolve_dsl_query(reg, "syntax")
    check("syntax: dsl_syntax line",
          "one line = one layer" in a and "max 20 layers" in a, a[:150])
    a = adapter._resolve_dsl_query(reg, "blends")
    check("blends list: all 20 names",
          all(b["name"] in a for b in reg["blends"]), "")
    a = adapter._resolve_dsl_query(reg, "palettes")
    check("palettes list: all 16 names",
          all(p in a for p in reg["palettes"]), "")
    a = adapter._resolve_dsl_query(reg, "detectors")
    check("detectors list: all 4 names",
          all(d in a for d in reg["detectors"]), "")
    a = adapter._resolve_dsl_query(reg, "effects")
    check("effects list: all 29 names",
          all(e["name"] in a for e in reg["effects"]), "")
    a = adapter._resolve_dsl_query(reg, "scnaline")
    check("unknown typo suggests scanline",
          "no effect" in a and "scanline" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "zzzznothing")
    check("unknown name: no such effect + category hint",
          "no effect" in a and "/dsl query:blends" in a, a[:200])
    # ---- keywords resolve from the registry, like everything else ----
    a = adapter._resolve_dsl_query(reg, "layer")
    check("keyword: layer answers with the layer line shape",
          "layer <effect>" in a and "layer" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "use")
    check("keyword: use answers (named layer + preset)",
          "use <name>" in a and "use preset" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "as")
    check("keyword: as answers (names a layer)",
          "as <name>" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "mode")
    check("keyword: mode answers (palette reading modes)",
          "palette <name> mode" in a and "density" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "syntax")
    check("syntax: example is the dsl (layer lines, no param=value)",
          "layer channel_shift" in a and "amount=" not in a and "| screen" not in a,
          a[:300])
    check("keyword names in autocomplete/suggestions",
          all(k in adapter._dsl_all_names(reg) for k in
              ["layer", "use", "as", "block", "alias", "?", "blend", "fade", "mode"]), "")
    check("every answer under 2000 chars",
          all(len(adapter._resolve_dsl_query(reg, q)) < 2000 for q in
              ["scanline", "ascii", "ghost_ascii", "fade", "syntax", "blends",
               "palettes", "detectors", "effects", "overlay", "wet_socks", "help",
               "layer", "use", "as", "block", "alias", "?", "mode"]),
          "")

    # ---- no old-format surface anywhere in docs or commands ----
    # the dsl is the only dsl: no param=value lines, no pipe blends,
    # no version marker, no mention of an old format in anything the
    # user reads (bot replies, cheat sheet, README).
    for label, text in [("bot.py", bot_src), ("cheat sheet", sheet), ("README", readme)]:
        check(f"no param=value dsl in {label}",
              "param=value" not in text
              and not any(f"| {b}" in text for b in
                          ["screen", "normal", "overlay", "multiply",
                           "difference", "add", "hard_light"]), "")
        check(f"no version marker / old-format mention in {label}",
              "version 2" not in text and "the old format" not in text
              and "old dsl" not in text.lower(), "")
    check("help overview names examples",
          "help scanline" in adapter._DSL_HELP_OVERVIEW and "/dsl" in adapter._DSL_HELP_OVERVIEW, "")

    # ---- fade wording: nowhere in the bot or docs ----
    for label, text in [("bot.py", bot_src), ("cheat sheet", sheet), ("README", readme)]:
        check(f"no 'there is no fade type' in {label}",
              "there is no fade type" not in text.lower()
              and "there is no fade" not in text.lower(), "")

    # ---- cheat sheet: api first, vendored file as the fallback ----
    check("cheat sheet exists and is the full sheet",
          len(sheet) > 10000 and "## fades — the blend is the fade" in sheet,
          f"{len(sheet)} chars")
    check("cheat sheet help section matches the bot",
          "/dsl query:scanline" in sheet and "help scanline" in sheet, "")
    check("cheat sheet lists all 20 blends + Photoshop note",
          all(f"`{b['name']}`" in sheet for b in reg["blends"])
          and "Photoshop" in sheet
          and "fade` is accepted as a synonym" in sheet, "")

    async def _cheat_down():
        async def _raise(path, params=None):
            raise RuntimeError("api down")
        adapter._api_get = _raise
        return await adapter._get_cheat_sheet()

    check("cheat sheet falls back to the vendored file when the api is down",
          asyncio.run(_cheat_down()) == sheet, "")

    async def _cheat_up():
        async def _serve(path, params=None):
            return FakeResp(200, text="live sheet from the api")
        adapter._api_get = _serve
        return await adapter._get_cheat_sheet()

    check("cheat sheet prefers the api when it answers",
          asyncio.run(_cheat_up()) == "live sheet from the api", "")

    async def _pal_refresh():
        async def _serve(path, params=None):
            return FakeResp(200, {"palettes": [
                {"name": "dense", "chars": " .:-=+*#%@", "source": "global"}]})
        adapter._api_get = _serve
        adapter._PALETTE_CACHE = {"at": 0.0}
        await adapter._refresh_palette_chars()
        return dict(adapter._PALETTE_CHARS)

    got = asyncio.run(_pal_refresh())
    check("palette refresh from the api replaces the vendored chars",
          got.get("dense") == " .:-=+*#%@", f"{got.get('dense')!r}")
    adapter._PALETTE_CHARS = adapter._load_palette_chars()

    # ---- bot answers from the blends batch (moved from test_blends) ----
    a = adapter._resolve_dsl_query(reg, "blend")
    check("bot: query blend lists all 20 blends",
          all(b["name"] in a for b in reg["blends"]), f"{len(a)} chars")
    a = adapter._resolve_dsl_query(reg, "fade")
    check("bot: query fade lists all 20 blends too",
          all(b["name"] in a for b in reg["blends"]), f"{len(a)} chars")
    a = adapter._resolve_dsl_query(reg, "soft_light")
    check("bot: query soft_light has its detail",
          "soft_light" in a and "softly" in a, a[:200])

    # ---- bot palette commands (moved from test_ascii_features) ----
    cmds = {cmd.name: cmd for cmd in bot.bot.tree.get_commands()}
    save_cmd = None
    if "palette" in cmds:
        save_cmd = next((s for s in cmds["palette"].commands if s.name == "save"), None)
    params = {p.name for p in getattr(save_cmd, "parameters", [])} if save_cmd else set()
    check("bot: /palette save has a default_mode parameter",
          "default_mode" in params, f"{sorted(params)}")
    alpha = "abcdefghijklmnopqrstuvwxyz"
    customs = {"alphabet2": {"name": "alphabet2", "chars": alpha,
                             "source": "user", "default_mode": "density"}}
    a = adapter._resolve_dsl_query(reg, "alphabet2", customs)
    check("bot: /dsl query for a custom palette shows its default mode",
          "alphabet2" in a and alpha in a and "density" in a, a[:300])

    # ---- command-tree inventory (moved from test_builder.py) ----
    cmds = {c.name: c for c in bot.bot.tree.get_commands()}
    check("bot: /glitch, /dsl, /preset, /palette, /library all exist",
          {"glitch", "dsl", "preset", "palette", "library"} <= set(cmds),
          f"{sorted(cmds)}")
    preset_cmds = {c.name for c in cmds["preset"].commands} if "preset" in cmds else set()
    check("bot: /preset has save, list, delete, share, build",
          preset_cmds == {"save", "list", "delete", "share", "build"}, f"{sorted(preset_cmds)}")
    palette_cmds = {c.name for c in cmds["palette"].commands} if "palette" in cmds else set()
    check("bot: /palette has save, list, delete, share",
          palette_cmds == {"save", "list", "delete", "share"}, f"{sorted(palette_cmds)}")
    library_cmds = {c.name for c in cmds["library"].commands} if "library" in cmds else set()
    check("bot: /library has add, list, show, delete, share, unshare",
          library_cmds == {"add", "list", "show", "delete", "share", "unshare"},
          f"{sorted(library_cmds)}")
    build = next((c for c in cmds["preset"].commands if c.name == "build"),
                 None) if "preset" in cmds else None
    bparams = {p.name for p in getattr(build, "parameters", [])} if build else set()
    check("bot: /preset build has image + image_id params",
          "image_id" in bparams and "image" in bparams, f"{sorted(bparams)}")
    add = next((c for c in cmds["library"].commands if c.name == "add"),
               None) if "library" in cmds else None
    share = next((c for c in cmds["library"].commands if c.name == "share"),
                 None) if "library" in cmds else None
    add_params = {p.name for p in getattr(add, "parameters", [])} if add else set()
    share_params = {p.name for p in getattr(share, "parameters", [])} if share else set()
    check("bot: /library add has scope param, /library share has copy param",
          "scope" in add_params and "copy" in share_params,
          f"add={sorted(add_params)} share={sorted(share_params)}")

    # ---- custom-palette queries (moved from test_palettes.py) ----
    customs = {"inkblot": {"name": "inkblot", "chars": " .#@", "source": "user"}}
    a = adapter._resolve_dsl_query(reg, "inkblot", customs)
    check("/dsl query:<custom palette> answers with its characters",
          "inkblot" in a and " .#@" in a and "custom" in a, a[:200])
    a = adapter._resolve_dsl_query(reg, "palettes", customs)
    check("/dsl query:palettes lists customs with characters",
          "inkblot" in a and " .#@" in a, a[:300])
    check("bot /dsl autocomplete includes custom palette names",
          "inkblot" in adapter._dsl_all_names(reg, customs), "")

    # ---- /dsl in the command tree, query optional ----
    env = dict(os.environ, DISCORD_TOKEN="x", GIGGLE_API_URL="http://127.0.0.1:8000")
    out = subprocess.run(
        [sys.executable, "-c",
         "import bot; "
         "cmds={c.name: c for c in bot.bot.tree.get_commands()}; "
         "d=cmds['dsl']; "
         "print(sorted(p.name for p in d.parameters)); "
         "print([p.required for p in d.parameters if p.name=='query'])"],
        capture_output=True, text=True, cwd=HERE, env=env, timeout=60)
    lines = out.stdout.strip().splitlines()
    check("/dsl exists with optional query param",
          len(lines) == 2 and "'query'" in lines[0] and lines[1].strip() == "[False]",
          out.stdout.strip() or out.stderr[-300:])

    # ---- registry cache: two fetches, one http call ----
    calls = {"n": 0}

    async def fake_get(path, params=None):
        calls["n"] += 1
        return FakeResp(200, reg)

    adapter._api_get = fake_get
    adapter._REGISTRY_CACHE = {"at": 0.0, "data": None}

    async def cache_check():
        r1 = await adapter._get_registry()
        r2 = await adapter._get_registry()
        return r1 is r2

    check("registry fetch cached (60s)",
          asyncio.run(cache_check()) and calls["n"] == 1, f"http calls={calls['n']}")

    # ---- on_message: help never becomes a turn ----
    session = {"id": "bld-test", "owner_id": "111111", "dsl": 'layer scanline bands 12',
               "turns": 0, "thread_id": "123"}

    async def fake_get2(path, params=None):
        if path.startswith("/builder/sessions/by-thread/"):
            return FakeResp(200, session)
        if path.endswith("/preview"):
            return FakeResp(200, content=b"\x89PNG\r\n\x1a\nfake")
        return FakeResp(404, {"detail": "not found"})

    post_calls = []

    async def fake_post(path, json_body=None, data=None, files=None):
        post_calls.append(path)
        if "/turn" in path:
            raise AssertionError("turn was called for a help message")
        return FakeResp(200, {"dsl": session["dsl"], "model": "x", "turns": 1})

    adapter._api_get = fake_get2
    adapter._api_post = fake_post
    adapter._REGISTRY_CACHE = {"at": time.monotonic(), "data": reg}

    def make_message(text):
        channel = MagicMock(spec=discord.Thread)
        channel.id = 123
        channel.send = AsyncMock()
        author = MagicMock()
        author.bot = False
        author.id = 111111
        return SimpleNamespace(author=author, channel=channel, content=text), channel

    async def run_help():
        msg, ch = make_message("help scanline")
        await bot.on_message(msg)
        sent = ch.send.await_args.args[0] if ch.send.await_args else ""
        return sent, list(post_calls)

    sent, posts = asyncio.run(run_help())
    check("help scanline: answers with the filter, no turn call",
          "scanline" in sent and "bands" in sent and not posts,
          f"sent={sent[:120]!r} posts={posts}")

    async def run_help_bare():
        msg, ch = make_message("help")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_bare())
    check("bare help: how to ask, no turn call",
          "help scanline" in sent and not posts, f"sent={sent[:120]!r}")

    async def run_help_fade():
        msg, ch = make_message("help fade")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_fade())
    check("help fade: blends, no turn call",
          all(b["name"] in sent for b in reg["blends"]) and not posts, "")

    async def run_help_unknown():
        msg, ch = make_message("help zzzznothing")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_unknown())
    check("help unknown: no such effect, no turn call",
          "no effect" in sent and not posts, f"sent={sent[:120]!r}")

    async def run_save():
        post_calls.clear()
        msg, ch = make_message("save wet_again")
        await bot.on_message(msg)
        return list(post_calls), ch.send.await_args.args[0] if ch.send.await_args else ""

    posts, sent = asyncio.run(run_save())
    check("control word save still works (no turn)",
          any("/save" in p for p in posts) and not any("/turn" in p for p in posts)
          and "saved preset" in sent, f"posts={posts}")

    async def run_turn():
        post_calls.clear()
        msg, ch = make_message("make it look like old vhs static")
        await bot.on_message(msg)
        return list(post_calls)

    posts = asyncio.run(run_turn())
    check("plain message still becomes a turn",
          any("/turn" in p for p in posts), f"posts={posts}")

    # ---- help sits after the controls, before the turn, in on_message ----
    src = bot_src
    help_at = src.find('low.startswith("help ")')
    turn_at = src.find('"/builder/sessions/{session[\'id\']}/turn"')
    done_at = src.find('low == "done"')
    check("help intercept is after done, before the turn call",
          0 < done_at < help_at < turn_at, f"done={done_at} help={help_at} turn={turn_at}")

    print(f"\n{'ALL PASS' if not failures else f'{len(failures)} FAILURES: {failures}'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
