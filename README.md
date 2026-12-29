# casu-clown (mu)

mu is a Discord bot — the chat front end for a set of small creative
tools ("toys") on casuconsulto.click: image glitching, audio
ransom notes, media downloading, audio transcription replies, and a
pile of playful chat verbs (markov chains, ascii art, fortune,
karma, and similar). the bot itself holds almost no engine: it
takes a request in Discord, calls the relevant backend service, and
posts the result back. rendering, presets, and libraries live in
those services, not here.

each toy is declared in a manifest under `toys.d/` and registered
with a small in-repo platform (`clown/registry.py`,
`clown/router.py`), so adding a toy does not mean editing bot
internals. the design contract is `PLATFORM-SPEC.md`.

## commands

top-level slash commands, available wherever the bot is (unless
noted):

- `/glitch` — glitch an image with gigglebitch (a layered
  image-glitching tool; see https://glitch.casuconsulto.click/).
  give exactly one of an uploaded `image` or a stored `image_id`,
  and exactly one of a `preset` name or inline `dsl` (the glitch
  language, one layer per line). nothing is stored unless you pass
  `id:`, `slug:`, or `save:true`.
- `/dsl [query]` — the glitch language cheat sheet, or help on one
  effect/blend/palette.
- `/preset save | list | delete | share | build` — your own glitch
  presets; `share` promotes one to the server, `build` opens a
  private thread and builds one with you turn by turn. resolution
  order: yours, then the server's, then the shipped ones.
- `/palette save | list | delete | share` — custom ASCII palettes
  (a character string, darkest to brightest, 2–64 chars) for
  ascii-art rendering.
- `/library add | list | show | delete | share | unshare` — your
  per-user image library on the glitch service.
- `/ransom text:<words> …` — an audio ransom note: the sentence is
  spliced together word by word from other artists' vocal stems by
  a separate ransom service, and returned as a voice message (or a
  `.wav` attachment). words the corpus cannot say are skipped and
  named in the reply. restricted to one configured server by
  default.
- `/dl <url>` — download public web media (video/audio/image/text)
  as a Discord attachment, via the separate casu-dl service.
- audio posted in a configured channel is transcribed and answered
  in-channel (the "bacalima" toy; no command, channel-locked).

in the bot's home server only (gated by `MU_CLOWN_GUILD_ID`, off if
unset), there is a second surface of chat verbs, usable as slash
commands under `/mu …`, as `:verb`, or as `mu verb` in public
channels: markov-chain chatter and "chainsaw", an arithmetic-coding
toy, excuse/success generators, `fortune`, `cowsay`/`toilet` banner
rendering, an ascii-art archive browser, karma scores (`name++`),
url recall and search (`:url.find`), dice (`:roll`), `:say`,
music read side (`:music.now`, `:music.search`), and the
tcpbot discovery family: `:commands` lists all commands,
`:commands <command>` lists subcommands, `:help <command>` is
the help text, bare `:help` is a quick primer, `:plug` lists
plugins. public-channel messages there also feed passive
features — markov/arithmetic training on aggregates only (raw
message text is never stored), karma voting, `ss/old/new/`
corrections (`s///` too), `tr///`, `m//` recent-message
search, and opt-out via `mu ignore me`.

mu can also participate conversationally in a room, but that is
**off by default** and enabled per room by a mod/admin, with strict
budgets on unprompted speech and several kill switches. specifics
of the passive surface and the AI participant — triggers,
cooldowns, budgets, seeding — are in
[docs/history.md](docs/history.md); the full design is
`TCP-MIRROR-SPEC.md`.

## how it works

- `bot.py` — the Discord gateway and hand-written slash surfaces.
- `clown/` — the platform and the chat-verb engine: one command
  table (`clown/command_table.py`) drives both the `:verb` and
  `/mu verb` surfaces, with a shared parser and generated help.
- `clown/toys/` — adapters for the glitch, ransom, download, dice,
  and transcription toys.
- `toys.d/*.json` — toy manifests (commands, gates, cooldowns,
  which service backs them).
- `DSL-CHEAT-SHEET.md`, `palettes.json`, `primitives.json` —
  vendored offline copies; the bot normally asks the glitch API
  live and only falls back to these.
- `systemd/` — a draft service unit for running the bot on a
  server.

backend services are separate projects: the gigglebitch API
(glitch rendering/presets/library), the ransom service, and
casu-dl (downloads). without them, the corresponding commands
cannot work; the chat verbs are self-contained.

## run it

requires Python 3.12 and a Discord bot token. several commands
also need the backend services above reachable.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # fill in at least DISCORD_TOKEN
./run_bot.sh
```

configuration is all environment variables, documented in
`.env.example`. the essentials:

- `DISCORD_TOKEN` — bot token, required. never commit it.
- `GIGGLE_API_URL` — glitch API base URL (default
  `http://127.0.0.1:8000`); `GIGGLE_API_TOKEN` if that API requires
  one.
- `DISCORD_GUILD_ID` — optional; sync slash commands to one server
  instantly while testing.
- `MU_CLOWN_GUILD_ID` — enables the chat-verb/passive surface in
  that one server; unset means that surface is off entirely.
- `RANSOM_API_URL` / `RANSOM_SERVICE_TOKEN` /
  `RANSOM_GUILD_ONLY` / `RANSOM_GUILD_ID` — the ransom service and
  its server restriction.

## tests

```bash
.venv/bin/python test_dsl.py        # /dsl + help, no server, no login
.venv/bin/python -m pytest -q test_*.py
```

see `TESTING.md` for what each test file covers and past results.

## license

WTFPL — see `LICENSE`.

## glossary

| term | meaning |
|---|---|
| casuconsulto | the org that owns these projects (and its domain) |
