# casu-clown (mu)

mu the clown: chat interface for the fun things — glitch, ransom, dl,
bacalima, clown verbs — registered as toys (PLATFORM-SPEC.md). formerly
gigglebitch-bot; gigglebitch itself is the pure glitch tool/api. the
discord front end for gigglebitch. the bot holds no engine and
no presets and reads no engine files — it is a waiter, not a kitchen:
it takes an image + a preset (or dsl), posts it to the gigglebitch api,
and hands the png back. all rendering, presets, palettes and the
library live in the api.

## commands

- `/glitch` — glitch an image: exactly one of `image` / `image_id`,
  exactly one of `preset` / `dsl`. ephemeral by default — nothing
  is stored unless you give an `id:`, a `slug:`, or `save:true`.
  the glitch happens, then politely evaporates.
- `/ransom text:<words> [artist] [seed] [sources] [gap] [pitch]
  [pitch_vary] [engine] [timing] [speechiness] [boundary_extend]`
  — audio
  ransom note: splices the sentence out of other artists' stems
  via the ransom service (`RANSOM_API_URL`, service-token auth).
  reply is a discord voice-message bubble (ogg/opus + real
  waveform) when conversion works, plain `ransom-<hash>.wav`
  attachment otherwise; words the corpus can't say are skipped
  in the audio and named in the reply. parameters match the
  ransom web ui (same names/defaults/ranges); in-text per-word
  `word[param=val:...]` notation passes through; `sources:true`
  adds a followup listing every word's source (artist — song). guild-restricted by
  default (`RANSOM_GUILD_ONLY=1` + `RANSOM_GUILD_ID`, fail-closed);
  `RANSOM_GUILD_ONLY=0` opens it everywhere mu is, like `/glitch`.
- `/dsl [query]` — the cheat sheet: no query fetches the full sheet
  from the api (`GET /dsl/cheat-sheet`) and sends it as a file,
  falling back to the vendored `DSL-CHEAT-SHEET.md` when the api is
  unreachable. with a query (`scanline`, `overlay`, `wet_socks`,
  `fade`, `syntax`, `blends` ...) it answers from the live registry
  (`GET /builder/primitives`).
- `/preset save | list | delete | share | build` — personal presets
  by default; `share` promotes one to the server layer; `build`
  opens a private thread and builds a preset with you, turn by turn
  (20 turns max, 24h). preset resolution is user > server > global
  (shipped).
- `/palette save | list | delete | share` — custom ascii palettes,
  a character string darkest to brightest, 2–64 chars, with an
  optional `default_mode` (ramp, density, second, bag). palette
  resolution is user > server > global (the 16 shipped palettes,
  which can never be overwritten or deleted — the founding fathers
  of the character ramp).
- `/library add | list | show | delete | share | unshare` — your
  per-user image library; `add` stores an image directly, no render.

the 20 blends are the fade types: the blend name is the fade type,
the opacity after it is the fade amount, default `normal 1.0`.
`blend` is the preferred word, `fade` means the same thing. two names,
one knob, zero arguments worth having.

## where the answers come from

- effect / blend / palette / detector help: the live registry
  (`GET /builder/primitives`), cached 60s.
- shipped palette characters: the api (`GET /palettes?include=builtin`),
  refreshed at most once a minute; `palettes.json` vendored here is
  the offline fallback.
- the full cheat sheet: the api (`GET /dsl/cheat-sheet`);
  `DSL-CHEAT-SHEET.md` vendored here is the offline fallback.
- `primitives.json` vendored here is only the offline copy the
  tests answer from — the bot itself always asks the api. it is the
  generated registry payload (bacchus-nauer spec §4.12, hash-stamped
  in-file), copied from gigglebitch-core's package copy when the
  declaration changes. the vendored copies are the emergency
  rations, not the diet.

## run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # set DISCORD_TOKEN, point GIGGLE_API_URL at the api
./run_bot.sh
```

config, all from the environment, nothing hardcoded:

- `DISCORD_TOKEN` — bot token, required. never log it, never write
  it to a file.
- `GIGGLE_API_URL` — e.g. `http://127.0.0.1:8000`, default that.
- `GIGGLE_API_TOKEN` — optional bearer token for the api, if the
  api has one set.
- `DISCORD_GUILD_ID` — optional: sync commands to one guild
  instantly while testing (global sync can take up to an hour,
  because discord's clock is decorative).

## test

```bash
.venv/bin/python test_dsl.py   # /dsl + in-thread help, no server, no login
```

## layout

- `bot.py` — the whole bot
- `palettes.json` — vendored shipped palettes (offline fallback)
- `primitives.json` — vendored generated registry copy (offline test data)
- `DSL-CHEAT-SHEET.md` — vendored cheat sheet (offline fallback)
- `systemd/gigglebitch-discord.service` — draft unit for the box

## mu clown half (tcpbot mirror, phases 2–4)

`clown/` mirrors tcpbot/[0]'s fun side into mu, guild-gated
fail-closed to casuconsulto.click (`MU_CLOWN_GUILD_ID`; unset = off).
spec: `TCP-MIRROR-SPEC.md`. phase 2 verbs, slash `/mu …` + keyword
`:verb` / `mu verb` in public channels: markov + chainsaw, arith
encode/decode/stats (exact `Fraction`, dec 13 truncation fix),
excuse/success + `.add` + `good bot`/`bad bot`, barf, helo,
fortune/cowsay/toilet (pure-python figlet, 403 fonts deployed
beside the store, banners rendered png by default through the
same pipeline/cache as ansi art, format:code for ansi fence), art play/search/info/
capture (56,443-piece seed archive, png render + cache by default),
score read, url rand, help/plug/status, ignore/unignore, github.

seed: `python3 -m clown.seed --extendobot <copy> --store <store>
--art <art.sqlite3>` — labeled `tcpbot-seed`, idempotent, replaces
only seed rows. store/art/fonts live in `clown-state/` on ec2
(mode 600, never git); raw message text is never persisted,
training writes aggregates only. notice + opt-out: see #rules in
the server, `mu ignore me` stops training on your public messages.

one command table (`clown/command_table.py`) drives both surfaces:
keyword `:verb` and slash `/mu verb` named params with tab
completion (art names, fonts, filters, verbs), shared parser,
help generated for both. tacitus operator verbs are declared in
the same table shape for phase 5.

phase 3 passive surface (public channels of the gated guild only,
bots never, first match wins, per-pattern per-channel cooldowns):
SocialEyes triggers (`h`, `same`, `hi`, `the`, all-5s with 5ive
banners from `clown-state/5ive/`, `good bot`/`bad bot`,
`queed squad`, `re%`), karma voting (`name++`/`name--`/mention,
no self-vote, 60s voter→target pair cooldown, ack only at
multiples of 10, `:score` reads), regices (`s/old/new/[gi]`,
`tr/a/b/[sc]` over the in-memory last-30 recent cache — raw text
never persisted, delete-forget + edit-follow, regex subprocess
timeout), url recording (http/https, deduped per url+channel into
the shared clown store for tacitus's phase-5 query seam, `:url`
rand recall), and live markov/arith training behind one listening
gate: syntax (commands/karma/regices) and opted-out authors never
train, cache, or record urls; capture pastes never train.

phase 4 ai participant (§10): mu as a live conversational
participant, **off by default, enabled per room** by mod/admin
(`/mu ai room state:on|off`, keyword `mu ai on|off`; absurdity
0–3 per room via `/mu ai absurd`, default 2). public listening
channels only — back room/mod/feed/private/dm never eligible.
cheap layered speak gate (hard rules → heuristics → markov
surprise/overlap → smallest-model classify on borderline only),
every decision reason-logged (`/mu ai why`, keyword `mu why`;
`/mu ai stats` mod). budget/cooldowns gate **unprompted** speech
only (12/hr/room, 60/hr server, 90s room cooldown, never two
unprompted in a row; daily token cap default 200k, fail-closed;
owner/admin exempt from all mu cooldowns — oz dec 14). persona:
absurd alien-grammar 無, brief, lowercase. model picker
`/mu ai model` (groq catalog; classifier pinned
`llama-3.1-8b-instant`, generation default `openai/gpt-oss-20b`).
kill switches: per-room off, `/mu ai room state:kill`,
`MU_AI_ENABLED=0`. context is the last ≤20 public messages in
that room, memory only.

tests: `python3 test_clown_core.py`, `test_clown_unixfun.py`,
`test_clown_art.py`, `test_clown_dispatch.py`, `test_clown_table.py`,
`test_clown_passive.py`, `test_clown_fonts.py`, `test_clown_ai.py`.
