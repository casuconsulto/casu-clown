"""ransom native adapter (PLATFORM-SPEC.md §8.2): bot.py's
audio-ransom-note client moved here 2026-12-21, behavior
unchanged. /ransom slash only, guild-gated fail-closed, own 10s
cooldown dict + override resolution against the clown store
(router cooldown unification remains future work), voice-bubble
reply with waveform, sources followups, success/excuse phrase
through the clown flavor store.

register(bot, clown_surface) attaches the slash command;
clown_surface may be None (glitch/ransom isolation property).
"""

import asyncio
import base64
import io
import logging
import os
import struct
import time
import wave

import discord
import httpx
from discord import app_commands

log = logging.getLogger("gigglebitch.bot")

RANSOM_API_URL = os.environ.get(
    "RANSOM_API_URL", "https://ransom.casuconsulto.click").rstrip("/")
RANSOM_SERVICE_TOKEN = os.environ.get("RANSOM_SERVICE_TOKEN", "")
# fail-closed: /ransom only answers in RANSOM_GUILD_ID unless oz
# flips RANSOM_GUILD_ONLY=0. the corpus is private_only on the web
# (passcode), so global-by-default would quietly make it a public
# jukebox in every server mu joins.
RANSOM_GUILD_ONLY = os.environ.get("RANSOM_GUILD_ONLY", "1") != "0"
RANSOM_GUILD_ID = os.environ.get("RANSOM_GUILD_ID", "")

_clown_surface = None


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




def register(bot, clown_surface=None):
    """attach /ransom to bot.tree."""
    global _clown_surface
    _clown_surface = clown_surface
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
            log.warning("ransom unavailable: no service token configured")
            await interaction.response.send_message(
                "ransom is unavailable right now.", ephemeral=True)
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
