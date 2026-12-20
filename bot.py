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

import ast
import asyncio
import base64
import difflib
import io
import logging
import os
import struct
import sys
import time
import wave
import urllib.parse
import uuid
from pathlib import Path

import discord
import httpx
from discord import app_commands

try:
    from clown import discord_surface as _clown_surface
except Exception:  # clown must never take /glitch down with it
    _clown_surface = None

MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_SEED = 343

API_URL = os.environ.get("GIGGLE_API_URL", "http://127.0.0.1:8000").rstrip("/")
API_TOKEN = os.environ.get("GIGGLE_API_TOKEN")  # may be empty; never log it
GUILD_ID = os.environ.get("DISCORD_GUILD_ID")
RANSOM_API_URL = os.environ.get(
    "RANSOM_API_URL", "https://ransom.casuconsulto.click").rstrip("/")
RANSOM_SERVICE_TOKEN = os.environ.get("RANSOM_SERVICE_TOKEN", "")
# fail-closed: /ransom only answers in RANSOM_GUILD_ID unless oz
# flips RANSOM_GUILD_ONLY=0. the corpus is private_only on the web
# (passcode), so global-by-default would quietly make it a public
# jukebox in every server mu joins.
RANSOM_GUILD_ONLY = os.environ.get("RANSOM_GUILD_ONLY", "1") != "0"
RANSOM_GUILD_ID = os.environ.get("RANSOM_GUILD_ID", "")

# bacalima: mu hears voice messages in #bacalima (message-content
# intent + gateway; the admin bot has neither) and enqueues them for
# the vm engine via gigglebitch-api. replies come back as mu through
# the same api's channel-locked relay. mu's token never leaves the box.
BACALIMA_CHANNEL_ID = os.environ.get(
    "BACALIMA_CHANNEL_ID", "1582911912558067887")
BACALIMA_SERVICE_TOKEN = os.environ.get("BACALIMA_SERVICE_TOKEN", "")


def _headers():
    return {"Authorization": f"Bearer {API_TOKEN}"} if API_TOKEN else {}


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


def _new_request_id() -> str:
    """one correlation id per user message / turn attempt, shared
    with the api as X-Request-ID."""
    return uuid.uuid4().hex[:12]


def _api_error(r) -> str:
    try:
        detail = r.json()
        return "; ".join(detail.get("errors", [detail.get("detail", "unknown error")]))
    except Exception:
        return r.text[:500] or f"http {r.status_code}"


def _quote_id(entry_id: str) -> str:
    return "/".join(urllib.parse.quote(seg, safe="") for seg in entry_id.split("/"))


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


async def _api_get(path: str, params: dict | None = None, request_id: str | None = None):
    rid = request_id or _new_request_id()
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            r = await client.get(f"{API_URL}{path}", params=params or {},
                                 headers={**_headers(), "X-Request-ID": rid})
    except Exception:
        # full traceback in the journal — this is the text that was
        # missing entirely on Dec 6 ("could not reach" with no cause).
        log.exception("api GET %s rid=%s failed after %.0fms",
                      path, rid, (time.monotonic() - t0) * 1000)
        raise
    log.info("api GET %s rid=%s %s %.0fms", path, rid, r.status_code,
             (time.monotonic() - t0) * 1000)
    return r


async def _api_post(path: str, json_body: dict | None = None, data=None, files=None,
                   request_id: str | None = None):
    rid = request_id or _new_request_id()
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
            r = await client.post(f"{API_URL}{path}", json=json_body, data=data,
                                  files=files,
                                  headers={**_headers(), "X-Request-ID": rid})
    except Exception:
        log.exception("api POST %s rid=%s failed after %.0fms",
                      path, rid, (time.monotonic() - t0) * 1000)
        raise
    log.info("api POST %s rid=%s %s %.0fms", path, rid, r.status_code,
             (time.monotonic() - t0) * 1000)
    return r


async def _api_delete(path: str, params: dict | None = None, request_id: str | None = None):
    rid = request_id or _new_request_id()
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            r = await client.delete(f"{API_URL}{path}", params=params or {},
                                    headers={**_headers(), "X-Request-ID": rid})
    except Exception:
        log.exception("api DELETE %s rid=%s failed after %.0fms",
                      path, rid, (time.monotonic() - t0) * 1000)
        raise
    log.info("api DELETE %s rid=%s %s %.0fms", path, rid, r.status_code,
             (time.monotonic() - t0) * 1000)
    return r


# ---------- dsl help: answers come from the live registry only ----------
# GET /builder/primitives (the same primitives.json the cheat sheet was
# generated from). nothing about an effect, param, blend, palette or
# detector is hardcoded here except the two short description maps
# below, which repeat what DSL-CHEAT-SHEET.md says about palettes and
# detectors — the registry itself lists those as bare names.

_REGISTRY_CACHE = {"at": 0.0, "data": None}
_REGISTRY_TTL = 60.0  # seconds; the registry only changes on a redeploy

_PALETTE_NOTES = {
    "dense": "a full greyscale ramp",
    "brutal": "almost all black or white",
    "matrix": "0s and 1s",
    "wet_socks": "mostly blank with `~` marks",
}


def _load_palette_chars():
    """exact palette character strings, darkest to brightest, parsed
    out of the engine itself — gigglebitch/filters/ascii.py PALETTES.
    parsed with ast, never copied from memory, so the bot's palette
    answers and the engine cannot drift apart."""
    try:
        src = (Path(__file__).resolve().parent / "gigglebitch" / "filters" / "ascii.py"
               ).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "PALETTES"
                    for t in node.targets):
                chars = ast.literal_eval(node.value)
                if isinstance(chars, dict):
                    return {str(k): str(v) for k, v in chars.items()}
    except Exception:
        pass
    return {}


_PALETTE_CHARS = _load_palette_chars()

_DETECTOR_DESCRIPTIONS = {
    "lightness": "brightness",
    "darkness": "inverted brightness",
    "edges": "where detail is",
    "saturation": "where colour is strong",
}

_DSL_HELP_OVERVIEW = (
    "ask me about any effect, blend, palette, detector, sub or alias — e.g. "
    "`help scanline`, `help overlay`, `help wet_socks`, `help fade`, "
    "`help sub`, `help alias`, `help syntax`. or run `/dsl` for the full cheat sheet as a file."
)


async def _get_registry(request_id: str | None = None):
    now = time.monotonic()
    if _REGISTRY_CACHE["data"] is not None and now - _REGISTRY_CACHE["at"] < _REGISTRY_TTL:
        return _REGISTRY_CACHE["data"]
    r = await _api_get("/builder/primitives", request_id=request_id)
    r.raise_for_status()
    reg = r.json()
    _REGISTRY_CACHE["data"] = reg
    _REGISTRY_CACHE["at"] = now
    return reg


def _fmt_default(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _fmt_param(p):
    # a /dsl answer is one discord message (<2000 chars), while the
    # registry descriptions are written for the builder prompt — so
    # the answer shows a shortened description and, for long value
    # lists, the first few values. the full detail lives in the cheat
    # sheet (/dsl with no query) and in primitives.json.
    bits = f"`{p['name']}` ({p['type']}, default `{_fmt_default(p.get('default'))}`"
    if p.get("range"):
        bits += f", range {p['range']}"
    if p.get("values"):
        values = list(p["values"])
        shown = values[:8]
        bits += ", values: " + ", ".join(f"`{v}`" for v in shown)
        if len(values) > len(shown):
            bits += f", … ({len(values)} total)"
    bits += ")"
    if p.get("description"):
        # one sentence, capped — the full description lives in the
        # cheat sheet. registry descriptions are written so the first
        # sentence stands alone.
        desc = p["description"]
        i = desc.find(". ")
        short = desc[:i + 1] if i > 0 else desc
        if len(short) > 120:
            short = short[:117].rsplit(" ", 1)[0] + "…"
        bits += f": {short}"
    return "- " + bits


def _fmt_effect(effect):
    desc = effect.get("description", "")
    i = desc.find(". ")
    if i > 0:
        desc = desc[:i + 1]
    head = [f"**effect `{effect['name']}`**", desc, ""]
    tail = ["",
            f"use it as e.g. `layer {effect['name']} "
            + " ".join(f"{p['name']} <{p['type']}>" for p in effect.get("params", [])[:2])
            + "` — one line = one layer, max 20 layers."]
    params = [_fmt_param(p) for p in effect.get("params", [])]
    # a discord message is <2000 chars: an effect with many params
    # (ghost_ascii has 11) would overflow, so drop params from the
    # end until it fits and say how many were cut — the full list
    # lives in the cheat sheet (/dsl with no query).
    while params and len("\n".join(head + params + tail)) > 1900:
        params.pop()
    if len(params) < len(effect.get("params", [])):
        params.append(f"- … +{len(effect['params']) - len(params)} more params — "
                      "see `/dsl` for the full sheet.")
    return "\n".join(head + params + tail)


def _fmt_blend(blend):
    return (f"**blend `{blend['name']}`** — {blend.get('description', '')}\n"
            f"use as `blend {blend['name']} <opacity>`, e.g. `layer scanline bands 12 blend {blend['name']} 80%`. "
            f"`fade` means the same thing as `blend`. "
            "the blend name is the fade type, the opacity is the fade amount; "
            "default is `normal 1.0` — the blend picks HOW the layer and what's underneath combine, "
            "the opacity picks HOW MUCH of the layer shows.")


def _fmt_palette(reg, name, customs=None):
    customs = customs or {}
    if name in customs:
        # a saved custom palette: its characters are the whole answer.
        c = customs[name]
        source = {"user": "yours", "server": "this server's"}.get(c.get("source"), c.get("source", ""))
        lines = [f"**palette `{name}`** — a custom palette ({source}), used as `palette {name}`.",
                 f"characters, darkest → brightest: `{c.get('chars', '')}` "
                 "(leading spaces count — a space draws nothing)."]
        if c.get("default_mode"):
            lines.append(f"default reading mode: `{c['default_mode']}` — a line without "
                         f"`mode <mode>` after the palette name reads it as {c['default_mode']}; "
                         f"`mode <mode>` on the line overrides it.")
        if c.get("source") == "server":
            lines.append("shared to this server — anyone here can use it.")
        return "\n".join(lines)
    lines = [f"**palette `{name}`** — an `ascii` / `ghost_ascii` palette, used as `palette {name}`."]
    chars = _PALETTE_CHARS.get(name)
    if chars is not None:
        lines.append(f"characters, darkest → brightest: `{chars}` "
                     "(leading spaces count — a space draws nothing).")
    if name in _PALETTE_NOTES:
        lines.append(_PALETTE_NOTES[name] + ".")
    if name == "random":
        lines.append("`random` is only valid on `ghost_ascii` — it picks a different palette each render.")
    lines.append("all palettes: " + ", ".join(f"`{p}`" for p in reg.get("palettes", [])) + ".")
    if customs:
        lines.append("custom palettes: " + ", ".join(f"`{n}`" for n in sorted(customs)) + ".")
    return "\n".join(lines)


def _fmt_palettes_list(reg, customs=None):
    lines = ["**palettes** — `palette <name>` on `ascii` / `ghost_ascii`. "
             "characters darkest → brightest; leading spaces count. "
             "`ghost_ascii` also accepts `random`.\n"]
    for p in reg.get("palettes", []):
        chars = _PALETTE_CHARS.get(p)
        if chars is not None:
            lines.append(f"- **`{p}`**: `{chars}`")
        else:
            lines.append(f"- **`{p}`**")
    customs = customs or {}
    if customs:
        lines.append("\n**custom palettes** (saved like presets, user > server):")
        for n in sorted(customs):
            c = customs[n]
            label = {"user": "yours", "server": "server"}.get(c.get("source"), c.get("source", ""))
            lines.append(f"- **`{n}`** ({label}): `{c.get('chars', '')}`")
    return "\n".join(lines)


def _fmt_detector(reg, name):
    desc = _DETECTOR_DESCRIPTIONS.get(name, "")
    lines = [f"**detector `{name}`** — {desc}. "
             f"used as `detector {name}` on `ascii` / `ghost_ascii`."]
    lines.append("all detectors: " + ", ".join(f"`{d}`" for d in reg.get("detectors", [])) + ".")
    return "\n".join(lines)


def _fmt_blends_list(reg):
    # twenty blends with full descriptions do not fit one discord
    # message (<2000 chars), so the list is names only — one blend's
    # detail is a query away, and the full descriptions live in the
    # cheat sheet. names stay present so the list is still complete.
    blends = reg.get("blends", [])
    lines = ["**blends** — the blend name is the fade type, the opacity after it is "
             "the fade amount. syntax: `blend <blend> <opacity>` at the end of a layer line "
             "(`fade` is accepted as a synonym and means the same thing), default `normal 1.0`. "
             "the blend picks HOW the layer and what's underneath combine, the opacity picks HOW MUCH "
             "of the layer shows — its transparency relative to the original image.\n"]
    lines.append(", ".join(f"`{b['name']}`" for b in blends) + ".")
    lines.append("\nquery one blend for its detail, e.g. `/dsl query:soft_light`.")
    return "\n".join(lines)


def _fmt_fade(reg):
    # the fade IS the blend: every blend with its description, plus
    # the secondary fade-like controls, read from the registry itself.
    lines = [_fmt_blends_list(reg), ""]
    secondary = []
    effects = {e["name"]: e for e in reg.get("effects", [])}
    feedback = effects.get("feedback", {})
    for p in feedback.get("params", []):
        if p["name"] == "decay":
            secondary.append(f"- `feedback decay 60%` (range {p.get('range', '')}, default "
                             f"{_fmt_default(p.get('default'))}) — {p.get('description', '')}")
    ghost = effects.get("ghost_ascii", {})
    for p in ghost.get("params", []):
        if p["name"] in ("dim", "glyph_opacity"):
            secondary.append(f"- `ghost_ascii {p['name']} 40%` (range {p.get('range', '')}, default "
                             f"{_fmt_default(p.get('default'))}) — {p.get('description', '')}")
    smear = effects.get("channel_smear", {})
    for p in smear.get("params", []):
        if p["name"] == "mode":
            secondary.append(f"- `channel_smear mode {p.get('values', ['max'])[0]}` (one of "
                             f"{', '.join(p.get('values', []))}) — "
                             f"{p.get('description', '')}")
    if secondary:
        lines.append("other fade-like controls, secondary to the blend:\n")
        lines.extend(secondary)
    return "\n".join(lines)


async def _get_custom_palettes(user_id=None, guild_id=None, request_id: str | None = None):
    """resolved custom palettes for this caller: name -> {name, chars,
    source}. empty dict on any failure — the bot falls back to the
    shipped palettes only, never to an invented answer."""
    params = {}
    if user_id:
        params["user_id"] = str(user_id)
    if guild_id:
        params["guild_id"] = str(guild_id)
    try:
        r = await _api_get("/palettes", params, request_id=request_id)
        r.raise_for_status()
        out = {}
        for p in r.json().get("palettes", []):
            if p.get("source") in ("user", "server"):
                out[p["name"]] = p
        return out
    except Exception:
        return {}


def _dsl_all_names(reg, customs=None):
    names = [e["name"] for e in reg.get("effects", [])]
    names += [b["name"] for b in reg.get("blends", [])]
    names += list(reg.get("palettes", []))
    names += list(reg.get("detectors", []))
    names += [k["name"] for k in reg.get("keywords", [])]
    if customs:
        names += sorted(customs)
    # one name can live in two categories (`edges` is an effect and a
    # detector) — suggest it once, not twice.
    return list(dict.fromkeys(names))


def _fmt_keyword(reg, name):
    for kw in reg.get("keywords", []):
        if kw["name"].lower() == name:
            return (f"**keyword `{kw['name']}`** — {kw.get('description', '')}\n"
                    f"e.g. `{kw.get('usage', '')}`")
    return None


def _dsl_suggestions(reg, q, customs=None):
    names = _dsl_all_names(reg, customs)
    prefixed = [n for n in names if n.startswith(q)]
    contained = [n for n in names if q in n and n not in prefixed]
    out = prefixed + contained
    if not out:
        # a typo has no prefix/substring match — fall back to close matches
        out = difflib.get_close_matches(q, names, n=5, cutoff=0.6)
    return out


def _resolve_dsl_query(reg, query, customs=None):
    """answer a /dsl or `help` query from the registry. returns the
    reply text (always < 2000 chars). never invents anything: if the
    name is not in the registry, it says so and suggests close names.
    customs is the caller's resolved custom palettes (name -> chars);
    a custom palette answers with its characters, like a builtin."""
    q = (query or "").strip().lower()
    customs = customs or {}
    if not q or q == "help":
        return _DSL_HELP_OVERVIEW
    if q in ("fade", "fades"):
        return _fmt_fade(reg)
    if q in ("syntax",):
        # the registry's dsl_syntax is the model-facing reference and
        # runs long with the subs paragraph — a single discord message
        # caps at 2000 chars, so the syntax reply carries the core
        # syntax and points at the sub/alias entries for the rest.
        # the registry text itself stays verbatim (spec §5).
        full = reg.get("dsl_syntax", "")
        head = full.split("a sub is a named group")[0].rstrip()
        return ("**dsl syntax**\n" + head + "\n\n"
                "subs and aliases: /dsl sub, /dsl alias\n\n"
                "example:\n```\nlayer channel_shift amount 3% blend screen 80%\n"
                "layer scanline bands 12 blend normal\n```")
    if q in ("parens", "paren", "("):
        # the parenthesised filter form — answered from the `parens`
        # keyword entry, whether the query names it or types the
        # character itself.
        return _fmt_keyword(reg, "parens")
    if q in ("blend", "blends"):
        return _fmt_blends_list(reg)
    if q in ("palette", "palettes"):
        return _fmt_palettes_list(reg, customs)
    if q in ("detector", "detectors"):
        lines = ["**detectors** — `detector <name>` on `ascii` / `ghost_ascii`:"]
        for d in reg.get("detectors", []):
            lines.append(f"- **`{d}`** — {_DETECTOR_DESCRIPTIONS.get(d, '')}")
        return "\n".join(lines)
    if q in ("effect", "effects"):
        return ("**effects** (" + str(len(reg.get("effects", []))) + "): " +
                ", ".join(f"`{e['name']}`" for e in reg.get("effects", [])) + ".")
    for e in reg.get("effects", []):
        if e["name"].lower() == q:
            answer = _fmt_effect(e)
            if q in [d.lower() for d in reg.get("detectors", [])]:
                # one name, two meanings: `edges` is an effect and a
                # detector. answer both so neither is unreachable.
                answer += "\n\n" + _fmt_detector(reg, q)
            return answer
    for b in reg.get("blends", []):
        if b["name"].lower() == q:
            return _fmt_blend(b)
    kw = _fmt_keyword(reg, q)
    if kw is not None:
        return kw
    if q in customs:
        return _fmt_palette(reg, q, customs)
    if q in [p.lower() for p in reg.get("palettes", [])]:
        return _fmt_palette(reg, q, customs)
    if q == "random":
        return _fmt_palette(reg, "random", customs)
    if q in [d.lower() for d in reg.get("detectors", [])]:
        return _fmt_detector(reg, q)
    sugg = _dsl_suggestions(reg, q, customs)
    reply = (f"there is no effect, blend, palette, detector or keyword called `{q}`. "
             "everything that exists is in the registry — try `/dsl` for the full sheet.")
    if sugg:
        reply += "\ndid you mean: " + ", ".join(f"`{s}`" for s in sugg[:5]) + "?"
    else:
        reply += ("\ntry `/dsl query:blends`, `/dsl query:palettes`, "
                  "`/dsl query:detectors` or `/dsl query:syntax`.")
    return reply


def _clip_reply(text):
    return text if len(text) <= 1900 else text[:1897] + "…"


# ---------- autocompletes ----------

async def preset_autocomplete(interaction: discord.Interaction, current: str):
    params = {"user_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get("/presets", params)
        r.raise_for_status()
        presets = r.json().get("presets", [])
    except Exception:
        return []
    labels = {"user": "yours", "server": "server", "builtin": "global", "file": "global"}
    out = []
    for p in presets:
        if current.lower() not in p["name"].lower():
            continue
        out.append(app_commands.Choice(
            name=f"{p['name']} ({labels.get(p['source'], p['source'])})",
            value=p["name"],
        ))
    return out[:25]


async def image_id_autocomplete(interaction: discord.Interaction, current: str):
    params = {"scope": "all", "owner_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get("/library", params)
        r.raise_for_status()
        entries = r.json().get("entries", [])
    except Exception:
        return []
    seen = set()
    out = []
    for e in entries:  # personal entries come first (api returns user, then server)
        eid = e["id"]
        if eid in seen or current.lower() not in eid.lower():
            continue
        seen.add(eid)
        label = "yours" if e["scope"] == "user" else "server"
        out.append(app_commands.Choice(name=f"{eid} ({label})", value=eid))
    return out[:25]


async def library_id_autocomplete(interaction: discord.Interaction, current: str):
    # same list as image_id, but only the caller's own entries (for share/delete)
    params = {"scope": "user", "owner_id": str(interaction.user.id)}
    try:
        r = await _api_get("/library", params)
        r.raise_for_status()
        entries = r.json().get("entries", [])
    except Exception:
        return []
    return [app_commands.Choice(name=e["id"], value=e["id"])
            for e in entries if current.lower() in e["id"].lower()][:25]


async def preset_name_autocomplete(interaction: discord.Interaction, current: str):
    # only the caller's own presets (for share/delete)
    params = {"user_id": str(interaction.user.id), "include": "user"}
    try:
        r = await _api_get("/presets", params)
        r.raise_for_status()
        presets = r.json().get("presets", [])
    except Exception:
        return []
    return [app_commands.Choice(name=p["name"], value=p["name"])
            for p in presets if current.lower() in p["name"].lower()][:25]


async def palette_name_autocomplete(interaction: discord.Interaction, current: str):
    # only the caller's own palettes (for delete/share)
    params = {"user_id": str(interaction.user.id), "include": "user"}
    try:
        r = await _api_get("/palettes", params)
        r.raise_for_status()
        palettes = r.json().get("palettes", [])
    except Exception:
        return []
    return [app_commands.Choice(name=p["name"], value=p["name"])
            for p in palettes if current.lower() in p["name"].lower()][:25]


async def dsl_query_autocomplete(interaction: discord.Interaction, current: str):
    try:
        reg = await _get_registry()
    except Exception:
        return []
    customs = await _get_custom_palettes(interaction.user.id, interaction.guild_id)
    names = _dsl_all_names(reg, customs) + ["blend", "fade", "syntax", "blends", "palettes", "detectors", "help"]
    cur = current.lower()
    return [app_commands.Choice(name=n, value=n)
            for n in names if cur in n.lower()][:25]


# ---------- /glitch ----------

@bot.tree.command(name="glitch", description="glitch an image with gigglebitch")
@app_commands.describe(
    image="upload an image to glitch (or use image_id instead)",
    image_id="reglitch a stored library image, e.g. tower/vhs_ghost",
    preset="a preset name (or leave blank and use dsl instead)",
    dsl="inline .glitch dsl, one layer per line (or leave blank and use a preset)",
    seed="seed for the random ranges — same preset + seed = same image",
    id="id to store a fresh upload under, e.g. tower (storing opts in; auto gig-xxxxxx if blank)",
    slug="name for this iteration, e.g. wet_socks (naming it stores it; preset name / dsl hash if blank)",
    save="store this render in your library (true) — otherwise the render is ephemeral",
)
@app_commands.autocomplete(preset=preset_autocomplete, image_id=image_id_autocomplete)
async def glitch(
    interaction: discord.Interaction,
    image: discord.Attachment | None = None,
    image_id: str | None = None,
    preset: str | None = None,
    dsl: str | None = None,
    seed: int = DEFAULT_SEED,
    id: str | None = None,
    slug: str | None = None,
    save: bool = False,
):
    if (preset and dsl) or (not preset and not dsl):
        await interaction.response.send_message(
            "give exactly one of preset or dsl — e.g. `/glitch preset:vhs_ghost` or `/glitch dsl:\"layer channel_shift amount 3% blend screen 80%\"`",
            ephemeral=True,
        )
        return
    if (image and image_id) or (not image and not image_id):
        await interaction.response.send_message(
            "give exactly one of image (upload) or image_id (a stored library id, e.g. `tower/vhs_ghost`)",
            ephemeral=True,
        )
        return
    if image is not None:
        if image.content_type and not image.content_type.startswith("image/"):
            await interaction.response.send_message("that attachment is not an image.", ephemeral=True)
            return
        if image.size and image.size > MAX_IMAGE_BYTES:
            await interaction.response.send_message("image is over 10mb.", ephemeral=True)
            return

    await interaction.response.defer()
    form = {
        "seed": str(seed),
        "user_id": str(interaction.user.id),
    }
    if interaction.guild_id:
        form["guild_id"] = str(interaction.guild_id)
    if id:
        form["id"] = id.strip().lower()
    if slug:
        form["slug"] = slug.strip().lower()
    if save:
        form["save"] = "true"
    if image_id:
        form["image_id"] = image_id.strip().lower()
    files = None
    if image is not None:
        try:
            image_bytes = await image.read()
        except Exception as e:
            await interaction.followup.send(f"could not download that image: {e}")
            return
        files = {"image": (image.filename or "image.png", image_bytes,
                           image.content_type or "image/png")}
    if preset:
        form["preset"] = preset
    else:
        form["dsl"] = dsl or ""

    try:
        r = await _api_post("/render", data=form, files=files)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}")
        return

    if r.status_code != 200:
        await interaction.followup.send(f"render failed: {_api_error(r)}")
        return

    layers = r.headers.get("X-Giggle-Layers", "?")
    used_seed = r.headers.get("X-Giggle-Seed", str(seed))
    used_preset = r.headers.get("X-Giggle-Preset", preset or "dsl")
    entry_id = r.headers.get("X-Giggle-Entry-Id")
    stored = r.headers.get("X-Giggle-Stored", "false").lower() == "true"
    label = f"preset `{used_preset}`" if preset else "custom dsl"
    reply = f"glitched — {label}, seed `{used_seed}`, {layers} layers"
    if stored and entry_id:
        reply += f"\nsaved as `{entry_id}` — reglitch it with `/glitch image_id:{entry_id} preset:…`"
    else:
        reply += "\nnot saved to your library — add `id:`, `slug:`, or `save:true` to keep it, or store the image first with `/library add`"
    png = io.BytesIO(r.content)
    await interaction.followup.send(
        content=reply,
        file=discord.File(png, filename=f"gigglebitch-{used_preset}-seed{used_seed}.png"),
    )


# ---------- /dsl ----------

@bot.tree.command(name="dsl", description="gigglebitch dsl cheat sheet — full sheet, or help on one filter/blend/palette/sub/alias")
@app_commands.describe(query="an effect, blend, palette or detector — or blend, fade, syntax, blends, palettes, detectors")
@app_commands.autocomplete(query=dsl_query_autocomplete)
async def dsl_cmd(interaction: discord.Interaction, query: str | None = None):
    if not query:
        # full sheet as a file: read the repo's DSL-CHEAT-SHEET.md live
        # at command time, never a hardcoded copy.
        await interaction.response.defer(ephemeral=True)
        path = Path(__file__).resolve().parent / "DSL-CHEAT-SHEET.md"
        try:
            text = path.read_text(encoding="utf-8")
        except Exception as e:
            await interaction.followup.send(
                f"could not read the cheat sheet file: {e}", ephemeral=True)
            return
        await interaction.followup.send(
            content="gigglebitch dsl cheat sheet — 29 effects, 20 blends "
                    "(the blends are the fade types), 16 palettes, 4 detectors. "
                    "generated from the same registry the bot answers from.",
            file=discord.File(io.BytesIO(text.encode("utf-8")),
                              filename="gigglebitch-dsl-cheat-sheet.md"),
            ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        reg = await _get_registry()
    except Exception as e:
        await interaction.followup.send(
            f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    customs = await _get_custom_palettes(interaction.user.id, interaction.guild_id)
    await interaction.followup.send(
        _clip_reply(_resolve_dsl_query(reg, query, customs)), ephemeral=True)


# ---------- /library ----------

library_group = app_commands.Group(name="library", description="your glitch image library")


@library_group.command(name="add", description="add an image directly to a library, no render")
@app_commands.describe(
    image="the image to store",
    id="id to store it under, e.g. tower (auto gig-xxxxxx if blank)",
    scope="your library, or this server's library directly (server only)",
)
@app_commands.choices(scope=[
    app_commands.Choice(name="yours", value="user"),
    app_commands.Choice(name="server", value="server"),
    app_commands.Choice(name="global", value="global"),
])
async def library_add(
    interaction: discord.Interaction,
    image: discord.Attachment,
    id: str | None = None,
    scope: str = "user",
):
    if image.content_type and not image.content_type.startswith("image/"):
        await interaction.response.send_message("that attachment is not an image.", ephemeral=True)
        return
    if image.size and image.size > MAX_IMAGE_BYTES:
        await interaction.response.send_message("image is over 10mb.", ephemeral=True)
        return
    if scope == "server" and not interaction.guild_id:
        await interaction.response.send_message(
            "server scope only works in a server — there's no server library in dms.", ephemeral=True)
        return
    if scope == "global":
        # add gate, checked here too so a non-owner gets a clear 403
        # in discord instead of a silent personal add. the api checks
        # the same allowlist (GIGGLE_OWNERS, comma-separated discord
        # user ids, set in the box .env) — the bot never hardcodes it.
        import os
        owners = {v.strip() for v in os.environ.get("GIGGLE_OWNERS", "").split(",") if v.strip()}
        if str(interaction.user.id) not in owners:
            await interaction.response.send_message(
                "only the library owners can add to the global library — "
                "add it to your own library instead.", ephemeral=True)
            return
    await interaction.response.defer(ephemeral=True)
    try:
        image_bytes = await image.read()
    except Exception as e:
        await interaction.followup.send(f"could not download that image: {e}", ephemeral=True)
        return
    data = {"user_id": str(interaction.user.id), "scope": scope}
    if scope == "server":
        data["guild_id"] = str(interaction.guild_id)
    if id:
        data["id"] = id.strip().lower()
    files = {"image": (image.filename or "image.png", image_bytes,
                       image.content_type or "image/png")}
    try:
        r = await _api_post("/library", data=data, files=files)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code not in (200, 201):
        await interaction.followup.send(f"could not add that image: {_api_error(r)}", ephemeral=True)
        return
    entry_id = r.json().get("id", id or "?")
    where = "this server's library" if scope == "server" else "your library"
    await interaction.followup.send(
        f"added `{entry_id}` to {where} — reglitch it with `/glitch image_id:{entry_id} preset:…`",
        ephemeral=True)


@library_group.command(name="list", description="list your library entries (and the server's, if in a server)")
async def library_list(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    params = {"scope": "all", "owner_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get("/library", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not list the library: {_api_error(r)}", ephemeral=True)
        return
    entries = r.json().get("entries", [])
    if not entries:
        await interaction.followup.send(
            "your library is empty — add an image with `/library add`, or run `/glitch` with an `id:`, `slug:`, or `save:true` to keep a render.",
            ephemeral=True)
        return
    lines = []
    for e in entries[:25]:
        scope = "yours" if e["scope"] == "user" else "server"
        src = f" ← {e['source_id']}" if e.get("source_id") else ""
        lines.append(f"`{e['id']}` ({scope}){src}")
    extra = f"\n…and {len(entries) - 25} more" if len(entries) > 25 else ""
    await interaction.followup.send("\n".join(lines) + extra, ephemeral=True)


@library_group.command(name="show", description="show a stored library image")
@app_commands.describe(id="the library id, e.g. tower/vhs_ghost")
@app_commands.autocomplete(id=image_id_autocomplete)
async def library_show(interaction: discord.Interaction, id: str):
    await interaction.response.defer(ephemeral=True)
    params = {"owner_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get(f"/library/{_quote_id(id.strip().lower())}/image", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not show that image: {_api_error(r)}", ephemeral=True)
        return
    entry_id = r.headers.get("X-Giggle-Entry-Id", id)
    await interaction.followup.send(
        content=f"`{entry_id}`",
        file=discord.File(io.BytesIO(r.content), filename=f"{entry_id.replace('/', '-')}.png"),
        ephemeral=True)


@library_group.command(name="delete", description="delete one of your library entries")
@app_commands.describe(id="the library id to delete")
@app_commands.autocomplete(id=library_id_autocomplete)
async def library_delete(interaction: discord.Interaction, id: str):
    await interaction.response.defer(ephemeral=True)
    params = {"scope": "user", "owner_id": str(interaction.user.id)}
    try:
        r = await _api_delete(f"/library/{_quote_id(id.strip().lower())}", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not delete that entry: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(f"deleted `{id.strip().lower()}` from your library.", ephemeral=True)


@library_group.command(name="share", description="contribute one of your library entries to this server's library")
@app_commands.describe(
    id="the library id to share",
    copy="gift it and walk away: a detached copy that stays even if you delete your own",
)
@app_commands.autocomplete(id=library_id_autocomplete)
async def library_share(interaction: discord.Interaction, id: str, copy: bool = False):
    if not interaction.guild_id:
        await interaction.response.send_message(
            "sharing only works in a server — there's no server library in dms.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    body = {"user_id": str(interaction.user.id), "guild_id": str(interaction.guild_id), "copy": copy}
    try:
        r = await _api_post(f"/library/{_quote_id(id.strip().lower())}/share", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not share that entry: {_api_error(r)}", ephemeral=True)
        return
    how = "as a detached copy — it stays even if you delete your own" if copy else "by reference — deleting your own takes it back"
    await interaction.followup.send(
        f"shared `{id.strip().lower()}` to this server's library ({how}) — anyone here can reglitch it with `/glitch image_id:{id.strip().lower()} …`",
        ephemeral=True)


@library_group.command(name="unshare", description="remove one of your entries from this server's library")
@app_commands.describe(id="the library id to unshare")
@app_commands.autocomplete(id=library_id_autocomplete)
async def library_unshare(interaction: discord.Interaction, id: str):
    if not interaction.guild_id:
        await interaction.response.send_message("unsharing only works in a server.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    body = {"user_id": str(interaction.user.id), "guild_id": str(interaction.guild_id)}
    try:
        r = await _api_post(f"/library/{_quote_id(id.strip().lower())}/unshare", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not unshare that entry: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(f"unshared `{id.strip().lower()}` — it's out of this server's library (still in yours).", ephemeral=True)


bot.tree.add_command(library_group)


# ---------- /preset ----------

preset_group = app_commands.Group(name="preset", description="glitch presets — yours, the server's, and the shipped ones")


@preset_group.command(name="save", description="save a dsl as one of your own presets")
@app_commands.describe(name="preset name, lowercase letters/digits/_/-", dsl="the dsl, one layer per line")
async def preset_save(interaction: discord.Interaction, name: str, dsl: str):
    await interaction.response.defer(ephemeral=True)
    body = {"name": name.strip().lower(), "dsl": dsl, "scope": "user",
            "user_id": str(interaction.user.id)}
    try:
        r = await _api_post("/presets", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code not in (200, 201):
        await interaction.followup.send(f"could not save that preset: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(f"saved preset `{name.strip().lower()}` as yours — use it with `/glitch preset:{name.strip().lower()}`", ephemeral=True)


@preset_group.command(name="list", description="list presets — yours first, then the server's, then the shipped ones")
async def preset_list(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    params = {"user_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get("/presets", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not list presets: {_api_error(r)}", ephemeral=True)
        return
    presets = r.json().get("presets", [])
    yours = [p["name"] for p in presets if p["source"] == "user"]
    server = [p["name"] for p in presets if p["source"] == "server"]
    glob = [p["name"] for p in presets if p["source"] in ("builtin", "file")]
    lines = []
    if yours:
        lines.append("**yours:** " + ", ".join(f"`{n}`" for n in yours))
    if server:
        lines.append("**server:** " + ", ".join(f"`{n}`" for n in server))
    lines.append(f"**shipped:** {len(glob)} presets (use `/glitch preset:` and start typing to see them)")
    await interaction.followup.send("\n".join(lines), ephemeral=True)


@preset_group.command(name="delete", description="delete one of your presets")
@app_commands.describe(name="the preset name to delete")
@app_commands.autocomplete(name=preset_name_autocomplete)
async def preset_delete(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)
    params = {"scope": "user", "user_id": str(interaction.user.id)}
    try:
        r = await _api_delete(f"/presets/{urllib.parse.quote(name.strip().lower(), safe='')}", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not delete that preset: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(f"deleted your preset `{name.strip().lower()}`.", ephemeral=True)


@preset_group.command(name="share", description="contribute one of your presets to this server's presets")
@app_commands.describe(name="the preset name to share")
@app_commands.autocomplete(name=preset_name_autocomplete)
async def preset_share(interaction: discord.Interaction, name: str):
    if not interaction.guild_id:
        await interaction.response.send_message(
            "sharing only works in a server — there's no server preset layer in dms.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    body = {"user_id": str(interaction.user.id), "guild_id": str(interaction.guild_id)}
    try:
        r = await _api_post(f"/presets/{urllib.parse.quote(name.strip().lower(), safe='')}/share", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not share that preset: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(
        f"shared preset `{name.strip().lower()}` to this server — anyone here can use it with `/glitch preset:{name.strip().lower()}`",
        ephemeral=True)


@preset_group.command(name="build", description="build a preset with me, turn by turn, in a private thread")
@app_commands.describe(
    image="optional: upload an image to preview on (or use image_id instead)",
    image_id="optional: preview on a stored library image, e.g. tower/vhs_ghost",
)
@app_commands.autocomplete(image_id=image_id_autocomplete)
async def preset_build(interaction: discord.Interaction, image: discord.Attachment | None = None,
                       image_id: str | None = None):
    if not interaction.guild_id:
        await interaction.response.send_message(
            "preset building needs a server — threads don't exist in dms.", ephemeral=True)
        return
    if image is not None and image_id:
        await interaction.response.send_message(
            "give exactly one of image (upload) or image_id (a stored library id) — or neither, to preview on the demo tower.",
            ephemeral=True)
        return
    if image is not None:
        if image.content_type and not image.content_type.startswith("image/"):
            await interaction.response.send_message("that attachment is not an image.", ephemeral=True)
            return
        if image.size and image.size > MAX_IMAGE_BYTES:
            await interaction.response.send_message("image is over 10mb.", ephemeral=True)
            return
    await interaction.response.defer(ephemeral=True)
    try:
        thread = await interaction.channel.create_thread(
            name=f"preset build — {interaction.user.display_name}"[:100],
            type=discord.ChannelType.private_thread,
            auto_archive_duration=1440,
            invitable=False,
        )
    except Exception as e:
        await interaction.followup.send(f"could not create a private thread here: {e}", ephemeral=True)
        return
    image_bytes = None
    if image is not None:
        try:
            image_bytes = await image.read()
        except Exception as e:
            await interaction.followup.send(f"could not download that image: {e}", ephemeral=True)
            return
    data = {"user_id": str(interaction.user.id), "guild_id": str(interaction.guild_id),
            "thread_id": str(thread.id)}
    if image_id:
        data["image_id"] = image_id.strip().lower()
    files = None
    if image_bytes is not None:
        files = {"image": (image.filename or "image.png", image_bytes,
                           image.content_type or "image/png")}
    try:
        r = await _api_post("/builder/sessions", data=data, files=files)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code not in (200, 201):
        await interaction.followup.send(f"could not start a build: {_api_error(r)}", ephemeral=True)
        return
    session = r.json()
    intro = (
        f"hey {interaction.user.mention} — let's build a preset. tell me what you want it to do, "
        "in plain words, and i'll reply with the updated dsl + a preview render every turn. "
        "i edit the last version instead of starting over, so say what to keep and what to change.\n\n"
        "controls in here: `save <name>` saves the current dsl as one of your presets, "
        "`show dsl` shows it, `reset` starts over, `done` closes this build. "
        "`help <name>` — e.g. `help scanline` — tells you what a filter does "
        "without spending a turn.\n\n"
        "max 20 turns, and the session expires after 24h. "
        "previews are on " + (f"your library image `{image_id.strip().lower()}`" if image_id
                              else "your image" if image is not None else "the demo tower")
        + " — the preview is ephemeral, nothing is stored unless you `save` it."
    )
    try:
        await thread.send(intro)
    except Exception as e:
        await interaction.followup.send(f"thread created but i could not post in it: {e}", ephemeral=True)
        return
    await interaction.followup.send(
        f"your build thread is {thread.mention} — talk to me in there.",
        ephemeral=True)


bot.tree.add_command(preset_group)


# ---------- /palette ----------

palette_group = app_commands.Group(name="palette", description="custom ascii palettes — yours, the server's, and the shipped ones")


@palette_group.command(name="save", description="save a custom ascii palette (characters darkest to brightest)")
@app_commands.describe(name="palette name, lowercase letters/digits/_/-",
                       characters="the characters, darkest to brightest, 2–64 chars — e.g. ' .#@'",
                       default_mode="default reading mode for this palette (a palette_mode= on the line overrides it)")
@app_commands.choices(default_mode=[
    app_commands.Choice(name="ramp — characters in written order (default)", value="ramp"),
    app_commands.Choice(name="density — engine sorts by measured ink", value="density"),
    app_commands.Choice(name="second — second detector picks within a band", value="second"),
    app_commands.Choice(name="bag — brightness sets the odds", value="bag"),
])
async def palette_save(interaction: discord.Interaction, name: str, characters: str,
                       default_mode: str | None = None):
    await interaction.response.defer(ephemeral=True)
    body = {"name": name.strip().lower(), "chars": characters, "scope": "user",
            "user_id": str(interaction.user.id)}
    if default_mode:
        body["default_mode"] = default_mode
    try:
        r = await _api_post("/palettes", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code not in (200, 201):
        await interaction.followup.send(f"could not save that palette: {_api_error(r)}", ephemeral=True)
        return
    data = r.json()
    note = data.get("font_note", "")
    mode_line = (f"\ndefault reading mode: `{default_mode}` — lines without "
                 f"`palette_mode=` read it as {default_mode}."
                 if default_mode and default_mode != "ramp" else "")
    await interaction.followup.send(
        f"saved palette `{name.strip().lower()}` as yours — use it with "
        f"`ascii palette:{name.strip().lower()}` or `ghost_ascii palette:{name.strip().lower()}`."
        + mode_line
        + (f"\n{note}" if note else ""), ephemeral=True)


@palette_group.command(name="list", description="list palettes — yours first, then the server's, then the shipped ones")
async def palette_list(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    params = {"user_id": str(interaction.user.id)}
    if interaction.guild_id:
        params["guild_id"] = str(interaction.guild_id)
    try:
        r = await _api_get("/palettes", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not list palettes: {_api_error(r)}", ephemeral=True)
        return
    palettes = r.json().get("palettes", [])
    yours = [p for p in palettes if p["source"] == "user"]
    server = [p for p in palettes if p["source"] == "server"]
    glob = [p for p in palettes if p["source"] == "global"]
    lines = []
    if yours:
        lines.append("**yours:** " + ", ".join(f"`{p['name']}`: `{p['chars']}`" for p in yours))
    if server:
        lines.append("**server:** " + ", ".join(f"`{p['name']}`: `{p['chars']}`" for p in server))
    lines.append(f"**shipped:** {len(glob)} palettes (use `/dsl query:palettes` to see their characters)")
    await interaction.followup.send("\n".join(lines), ephemeral=True)


@palette_group.command(name="delete", description="delete one of your custom palettes")
@app_commands.describe(name="the palette name to delete")
@app_commands.autocomplete(name=palette_name_autocomplete)
async def palette_delete(interaction: discord.Interaction, name: str):
    await interaction.response.defer(ephemeral=True)
    params = {"scope": "user", "user_id": str(interaction.user.id)}
    try:
        r = await _api_delete(f"/palettes/{urllib.parse.quote(name.strip().lower(), safe='')}", params)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not delete that palette: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(f"deleted your palette `{name.strip().lower()}`.", ephemeral=True)


@palette_group.command(name="share", description="contribute one of your palettes to this server's palettes")
@app_commands.describe(name="the palette name to share")
@app_commands.autocomplete(name=palette_name_autocomplete)
async def palette_share(interaction: discord.Interaction, name: str):
    if not interaction.guild_id:
        await interaction.response.send_message(
            "sharing only works in a server — there's no server palette layer in dms.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    body = {"user_id": str(interaction.user.id), "guild_id": str(interaction.guild_id)}
    try:
        r = await _api_post(f"/palettes/{urllib.parse.quote(name.strip().lower(), safe='')}/share", json_body=body)
    except Exception as e:
        await interaction.followup.send(f"could not reach the gigglebitch api: {e}", ephemeral=True)
        return
    if r.status_code != 200:
        await interaction.followup.send(f"could not share that palette: {_api_error(r)}", ephemeral=True)
        return
    await interaction.followup.send(
        f"shared palette `{name.strip().lower()}` to this server — anyone here can use it with "
        f"`ascii palette:{name.strip().lower()}`", ephemeral=True)


bot.tree.add_command(palette_group)

# ---------- mu clown half (tcpbot mirror phases 2-3) ----------
# /mu slash group + :verb keyword surface, guild-gated fail-closed
# to casuconsulto.click (MU_CLOWN_GUILD_ID). see TCP-MIRROR-SPEC.md.
if _clown_surface is not None:
    try:
        _clown_surface.register(bot, log)
    except Exception:
        log.exception("clown surface register failed; glitch/ransom "
                      "continue without it")


@bot.event
async def on_message_delete(message: discord.Message):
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
async def _bacalima_enqueue(message: discord.Message):
    """voice/audio in #bacalima -> job queue for the vm engine."""
    att = None
    for a in message.attachments:
        if (a.content_type or "").startswith("audio/") or \
                a.filename.endswith((".ogg", ".mp3", ".wav", ".m4a")):
            att = a
            break
    if att is None or not BACALIMA_SERVICE_TOKEN:
        return
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            r = await client.post(
                f"{API_URL}/bacalima/jobs",
                json={"message_id": str(message.id),
                      "author_name": message.author.name,
                      "content": message.content or "",
                      "attachment_url": att.url,
                      "filename": att.filename},
                headers={"Authorization":
                         f"Bearer {BACALIMA_SERVICE_TOKEN}"})
        log.info("bacalima enqueue msg=%s user=%s -> %s",
                 message.id, message.author.name, r.status_code)
        # receipt: tiling takes ~2min, silence reads as broken.
        # only on a fresh queueing, not a duplicate.
        queued = False
        try:
            queued = r.status_code == 200 and r.json().get("queued")
        except Exception:
            pass
        if queued:
            await message.reply("heard. chewing on the sounds…",
                                mention_author=False)
        elif r.status_code != 200:
            await message.reply(
                "couldn't queue that one — try again?",
                mention_author=False)
    except Exception:
        log.exception("bacalima enqueue failed msg=%s", message.id)
        try:
            await message.reply("couldn't queue that one — try again?",
                                mention_author=False)
        except Exception:
            pass


@bot.event
async def on_message(message: discord.Message):
    if str(message.channel.id) == BACALIMA_CHANNEL_ID and \
            (bot.user is None or message.author.id != bot.user.id):
        await _bacalima_enqueue(message)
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
    # one correlation id per user message, sent on every api call
    # this message triggers — the api logs the same rid, so the
    # whole attempt is co-located across both journals.
    rid = _new_request_id()
    # is this a builder thread? the api owns the session map, so ask it.
    try:
        r = await _api_get(f"/builder/sessions/by-thread/{message.channel.id}",
                           request_id=rid)
    except Exception:
        return
    if r.status_code != 200:
        return
    session = r.json()
    if str(session.get("owner_id")) != str(message.author.id):
        return
    text = (message.content or "").strip()
    if not text:
        return
    low = text.lower()
    log.info("builder msg thread=%s user=%s rid=%s text=%.80s",
             message.channel.id, message.author.id, rid, text.replace("\n", " "))
    body = {"user_id": str(message.author.id)}
    if low.startswith("save "):
        name = text[5:].strip().lower()
        if not name:
            await message.channel.send("save what? use `save <name>` — e.g. `save wet_again`.")
            return
        try:
            r = await _api_post(f"/builder/sessions/{session['id']}/save",
                                json_body={**body, "name": name}, request_id=rid)
        except Exception as e:
            await message.channel.send(f"could not reach the gigglebitch api: {e}")
            return
        if r.status_code not in (200, 201):
            await message.channel.send(f"could not save that preset: {_api_error(r)}")
            return
        log.info("builder save session=%s name=%s rid=%s", session["id"], name, rid)
        await message.channel.send(
            f"saved preset `{name}` as yours — use it with `/glitch preset:{name}`, "
            f"or share it with `/preset share {name}`.")
        return
    if low == "show dsl":
        dsl = (session.get("dsl") or "").strip()
        if not dsl:
            await message.channel.send("no dsl yet — tell me what you want the preset to do.")
            return
        await message.channel.send(f"current dsl:\n```\n{dsl[:1900]}\n```")
        return
    if low == "reset":
        try:
            r = await _api_post(f"/builder/sessions/{session['id']}/reset", json_body=body,
                                request_id=rid)
        except Exception as e:
            await message.channel.send(f"could not reach the gigglebitch api: {e}")
            return
        if r.status_code != 200:
            await message.channel.send(f"could not reset: {_api_error(r)}")
            return
        log.info("builder reset session=%s rid=%s", session["id"], rid)
        await message.channel.send("reset — clean slate. tell me what you want the preset to do.")
        return
    if low == "done":
        try:
            await _api_post(f"/builder/sessions/{session['id']}/close", json_body=body,
                            request_id=rid)
        except Exception:
            pass
        log.info("builder done session=%s rid=%s", session["id"], rid)
        await message.channel.send("done — closing this build. the thread will archive.")
        try:
            await message.channel.edit(archived=True)
        except Exception:
            pass
        return
    if low == "help" or low.startswith("help "):
        # help is not a turn: no model call, no preview, turns unchanged.
        # it sits after the controls above so save / show dsl / reset /
        # done keep their existing precedence.
        try:
            reg = await _get_registry(request_id=rid)
        except Exception as e:
            await message.channel.send(f"could not reach the gigglebitch api: {e}")
            return
        guild_id = message.guild.id if getattr(message, "guild", None) else None
        customs = await _get_custom_palettes(message.author.id, guild_id, request_id=rid)
        arg = text[4:].strip()
        await message.channel.send(_clip_reply(_resolve_dsl_query(reg, arg, customs)))
        return
    # a turn: harness call + validation + preview, via the api
    async with message.channel.typing():
        try:
            r = await _api_post(f"/builder/sessions/{session['id']}/turn",
                                json_body={**body, "message": text}, request_id=rid)
        except Exception as e:
            await message.channel.send(f"could not reach the gigglebitch api: {e}")
            return
    if r.status_code != 200:
        log.info("turn rejected session=%s rid=%s status=%s: %s",
                 session["id"], rid, r.status_code, _api_error(r)[:200])
        await message.channel.send(f"that turn did not work: {_api_error(r)}")
        return
    result = r.json()
    dsl = (result.get("dsl") or "").strip()
    model = result.get("model", "?")
    turns = result.get("turns", "?")
    log.info("turn ok session=%s turns=%s model=%s rid=%s", session["id"], turns, model, rid)
    try:
        pr = await _api_get(f"/builder/sessions/{session['id']}/preview", request_id=rid)
    except Exception:
        pr = None
    reply = f"turn {turns}/20 · model `{model}`\n```\n{dsl[:1800]}\n```"
    if pr is not None and pr.status_code == 200:
        await message.channel.send(
            content=reply,
            file=discord.File(io.BytesIO(pr.content), filename="builder-preview.png"),
        )
    else:
        await message.channel.send(reply + "\n(preview render failed — the dsl above is still the current one)")


# ---------- /ransom ----------

RANSOM_MAX_CHARS = 280
RANSOM_COOLDOWN_S = 10.0
_ransom_last: dict[int, float] = {}


def _ransom_allowed(guild_id: int | None) -> bool:
    if not RANSOM_GUILD_ONLY:
        return True
    return bool(RANSOM_GUILD_ID) and str(guild_id or "") == RANSOM_GUILD_ID


def _cooldown_exempt(user, guild) -> bool:
    """oz, dec 14 2026: "I AM ADMIN. I GET 0 COOLDOWN" — server
    owner + admin role exempt from ALL mu cooldowns/rate limits
    (clown in clown/dispatch.py Ctx.exempt, /ransom here;
    /glitch has no cooldown to exempt)."""
    if guild is not None and guild.owner_id == user.id:
        return True
    roles = getattr(user, "roles", None) or []
    return any((getattr(r, "name", "") or "").lower() == "admin"
               for r in roles)


def _ransom_cooldown_left(user_id: int, now: float | None = None,
                          exempt: bool = False) -> float:
    if exempt:
        return 0.0
    now = time.time() if now is None else now
    left = RANSOM_COOLDOWN_S - (now - _ransom_last.get(user_id, 0.0))
    return max(0.0, left)


def _ransom_waveform(wav_bytes: bytes, points: int = 64) -> str:
    """discord voice-message waveform: base64 of per-bucket peak
    amplitudes, each a byte 0-255. computed from the wav itself so
    the bubble shows the real shape, not a fake flat line."""
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            frames = w.readframes(w.getnframes())
            width, channels = w.getsampwidth(), w.getnchannels()
    except Exception:
        return base64.b64encode(bytes([128] * points)).decode()
    if width != 2 or not frames:
        return base64.b64encode(bytes([128] * points)).decode()
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    if channels > 1:
        samples = samples[::channels]
    bucket = max(1, len(samples) // points)
    peaks = []
    for i in range(points):
        chunk = samples[i * bucket:(i + 1) * bucket] or (0,)
        peaks.append(min(255, int(255 * max(abs(s) for s in chunk) / 32768)))
    return base64.b64encode(bytes(peaks)).decode()


def _ransom_note(payload: dict, text: str = "") -> str:
    said, total = payload.get("said", "?"), payload.get("total", "?")
    note = f"ransom note — {said}/{total} words spliced"
    if text:
        # oz dec 19 2026: mu outputs the string used to generate it;
        # expanded form too when normalization changed it (343 -> words)
        note += f"\n> {text}"
        expanded = " ".join(w.get("token", "") for w in
                             payload.get("words") or [])
        if expanded and expanded != text.lower().strip():
            note += f"\n> {expanded}"
    skipped = payload.get("skipped") or []
    if skipped:
        note += ("\ncorpus can't say: "
                 + ", ".join(f"`{w}`" for w in skipped)
                 + " (skipped in the audio)")
    return note


def _ransom_body(text: str, artist: str | None, seed: int, gap: float,
                 pitch: float, pitch_vary: float, engine: str,
                 timing: str, speechiness: float,
                 boundary_extend: bool) -> dict:
    """the /api/say request body — web-ui parameter parity: same
    names, defaults and ranges as the ransom web ui. text goes
    through untouched, so in-text word[param=val:...] notation
    reaches the server parser exactly as typed."""
    body = {
        "text": text,
        "seed": seed,
        "gap": gap,
        "pitch": pitch,
        "pitch_vary": pitch_vary,
        "engine": engine,
        "timing": timing,
        "speechiness": speechiness,
        "boundary_extend": boundary_extend,
    }
    if artist:
        body["artist"] = artist.strip()[:64]
    return body


def _ransom_error(r) -> str:
    """ransom api errors are {"error": msg} — surface msg verbatim;
    bad word[param] notation names the offending token in it."""
    try:
        detail = r.json()
        if isinstance(detail, dict) and detail.get("error"):
            return str(detail["error"])
    except Exception:
        pass
    return _api_error(r)


def _ransom_sources(payload: dict, limit: int = 1900) -> list[str]:
    """sources followup(s): every word with where it was spliced
    from (artist — song), skipped words marked. chunked under
    discord's 2000-char message limit."""
    words = payload.get("words") or []
    said, total = payload.get("said", "?"), payload.get("total", "?")
    lines = [f"sources — {said}/{total} words spliced"]
    for w in words:
        token = str(w.get("token") or "?").replace("`", "'")
        if w.get("skipped") or not w.get("artist"):
            lines.append(f"`{token}` — skipped (corpus can't say it)")
            continue
        artist = str(w["artist"]).replace("`", "'")
        song = str(w.get("song") or "?").replace("`", "'")
        line = f"`{token}` — {artist} — {song}"
        if w.get("confidence") is not None:
            line += f" (conf {w['confidence']:.2f})"
        if w.get("flagged_fallback"):
            line += " [flagged fallback]"
        lines.append(line)
    chunks, cur = [], ""
    for line in lines:
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


async def _ransom_to_ogg(wav_bytes: bytes) -> bytes | None:
    """wav -> ogg/opus for the voice-message bubble. None on any
    failure; caller falls back to the plain wav attachment, which
    discord also plays inline."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-v", "error", "-i", "pipe:0",
            "-c:a", "libopus", "-b:a", "64k", "-f", "ogg", "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(wav_bytes), 30)
        return out if proc.returncode == 0 and out else None
    except Exception:
        return None


async def _send_voice_message(interaction, ogg: bytes, filename: str,
                              duration_s: float, waveform: str) -> bool:
    """post the followup as a discord voice message (flag 8192).
    discord.py has no surface for duration/waveform, so this goes
    through the interaction webhook directly. False -> caller
    falls back to a plain attachment."""
    app_id = interaction.application_id
    url = (f"https://discord.com/api/v10/webhooks/{app_id}/"
           f"{interaction.token}")
    payload = {
        "flags": 8192,  # IS_VOICE_MESSAGE
        "attachments": [{
            "id": 0, "filename": filename,
            "duration_secs": max(0.1, float(duration_s or 0.1)),
            "waveform": waveform,
        }],
    }
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            r = await client.post(
                url, data={"payload_json": json.dumps(payload)},
                files={"files[0]": (filename, ogg, "audio/ogg")})
        return r.status_code in (200, 201, 204)
    except Exception:
        return False


def _event_phrase(kind: str, channel_id, exempt: bool = False) -> str:
    """excuse/success event seam (§7.2): phrase rides the factual
    line, rate-capped in the clown store; "" when capped/asleep."""
    try:
        if _clown_surface is None:
            return ""
        eng = _clown_surface.engine()
        if eng is None:
            return ""
        allowed, _reason = eng.store.event_phrase_allowed(
            str(channel_id or ""), exempt=exempt)
        if not allowed:
            return ""
        phrase = eng.store.flavor_draw(kind, {"cmd": "ransom"})
        eng.store.log_event(
            "flavor-event", f"{kind} src=ransom c={channel_id} summary=")
        return phrase
    except Exception:
        return ""


@bot.tree.command(name="ransom",
                  description="splice a sentence out of other artists' stems — audio ransom note")
@app_commands.describe(
    text="the sentence to splice; word[param=val] per-word params ok (gap/speed/hold/pitch/gain/artist)",
    artist="bias word picks toward this artist (optional)",
    seed="seed for word choices — same text + seed = same note",
    sources="also list every word's source (artist — song)",
    gap="extra silence between words, seconds (-0.05..1.0, default 0)",
    pitch="global pitch shift, semitones (-12..12, default 0)",
    pitch_vary="random per-word pitch wobble, semitones (0..6, default 0)",
    engine="stretch engine (default rubberband)",
    timing="word timing: model or constant (default model)",
    speechiness="timing model speechiness (0..2, default 1.0)",
    boundary_extend="extend word boundaries into the stem (default true)",
)
@app_commands.choices(
    engine=[
        app_commands.Choice(name="rubberband", value="rubberband"),
        app_commands.Choice(name="ffmpeg", value="ffmpeg"),
        app_commands.Choice(name="phasevocoder", value="phasevocoder"),
    ],
    timing=[
        app_commands.Choice(name="model", value="model"),
        app_commands.Choice(name="constant", value="constant"),
    ],
)
async def ransom_cmd(
        interaction: discord.Interaction, text: str,
        artist: str | None = None, seed: int = 0,
        sources: bool = False,
        gap: app_commands.Range[float, -0.05, 1.0] = 0.0,
        pitch: app_commands.Range[float, -12.0, 12.0] = 0.0,
        pitch_vary: app_commands.Range[float, 0.0, 6.0] = 0.0,
        engine: app_commands.Choice[str] = "rubberband",
        timing: app_commands.Choice[str] = "model",
        speechiness: app_commands.Range[float, 0.0, 2.0] = 1.0,
        boundary_extend: bool = True):
    if not _ransom_allowed(interaction.guild_id):
        await interaction.response.send_message(
            "ransom notes only happen in the casuconsulto.click server "
            "for now.", ephemeral=True)
        return
    text = (text or "").strip()
    if not text:
        await interaction.response.send_message(
            "give me words to splice — e.g. `/ransom text:we have your "
            "attention`", ephemeral=True)
        return
    if len(text) > RANSOM_MAX_CHARS:
        await interaction.response.send_message(
            f"too long — {RANSOM_MAX_CHARS} characters max per note.",
            ephemeral=True)
        return
    exempt = _cooldown_exempt(interaction.user, interaction.guild)
    # cooldown overrides (oz dec 19): same store/precedence as clown
    ransom_cd = RANSOM_COOLDOWN_S
    if not exempt and _clown_surface is not None:
        try:
            store = _clown_surface.engine().store
            ransom_cd, _src = store.cooldown_resolve(
                interaction.user.id, interaction.channel_id,
                "ransom", RANSOM_COOLDOWN_S)
            if store.usage_last_hour(interaction.user.id) >= 600:
                await interaction.response.send_message(
                    "abuse backstop — 600 mu commands/hour. breathe.",
                    ephemeral=True)
                return
            store.log_event("verb", f"ransom u={interaction.user.id} "
                                    f"c={interaction.channel_id}")
        except Exception:
            pass
    left = 0.0 if exempt or not ransom_cd else max(
        0.0, ransom_cd - (time.time()
                          - _ransom_last.get(interaction.user.id, 0.0)))
    if left > 0:
        await interaction.response.send_message(
            f"one note at a time — {left:.0f}s cooldown.", ephemeral=True)
        return
    if not RANSOM_SERVICE_TOKEN:
        await interaction.response.send_message(
            "ransom is not wired up on this bot yet (no service token).",
            ephemeral=True)
        return
    if not exempt:
        _ransom_last[interaction.user.id] = time.time()
    log.info("ransom user=%s guild=%s chars=%d", interaction.user.id,
             interaction.guild_id, len(text))
    await interaction.response.defer()
    headers = {"X-Ransom-Service-Token": RANSOM_SERVICE_TOKEN}
    body = _ransom_body(
        text, artist, seed, gap, pitch, pitch_vary,
        engine.value if isinstance(engine, app_commands.Choice) else engine,
        timing.value if isinstance(timing, app_commands.Choice) else timing,
        speechiness, boundary_extend)
    try:
        async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
            r = await client.post(f"{RANSOM_API_URL}/api/say",
                                  json=body, headers=headers)
            if r.status_code != 200:
                phrase = _event_phrase("excuse", interaction.channel_id,
                                       exempt=exempt)
                await interaction.followup.send(
                    f"ransom failed: {_ransom_error(r)}"
                    + (f" {phrase}" if phrase else ""), ephemeral=True)
                return
            payload = r.json()
            audio_url = payload.get("audio_url") or ""
            ar = await client.get(f"{RANSOM_API_URL}{audio_url}",
                                  headers=headers)
            if ar.status_code != 200:
                await interaction.followup.send(
                    "rendered, but fetching the audio failed "
                    f"(http {ar.status_code}).", ephemeral=True)
                return
            wav_bytes = ar.content
    except Exception as e:
        phrase = _event_phrase("excuse", interaction.channel_id,
                               exempt=exempt)
        await interaction.followup.send(
            f"could not reach the ransom service: {e}"
            + (f" {phrase}" if phrase else ""), ephemeral=True)
        return

    stem = Path(audio_url).stem or "note"
    note = _ransom_note(payload, text)
    phrase = _event_phrase("success", interaction.channel_id,
                           exempt=exempt)
    if phrase:
        # own line, never glued to the rendered string (oz dec 19)
        note = note.replace("\n> ", f"\n{phrase}\n> ", 1) \
            if "\n> " in note else note + f"\n{phrase}"
    ogg = await _ransom_to_ogg(wav_bytes)
    if ogg and await _send_voice_message(
            interaction, ogg, f"ransom-{stem}.ogg",
            payload.get("duration_s") or 0.1,
            _ransom_waveform(wav_bytes)):
        # voice bubbles carry no text; the coverage note rides after
        await interaction.followup.send(note)
    else:
        await interaction.followup.send(
            content=note,
            file=discord.File(io.BytesIO(wav_bytes),
                              filename=f"ransom-{stem}.wav"))
    if sources:
        for chunk in _ransom_sources(payload):
            await interaction.followup.send(chunk)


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
