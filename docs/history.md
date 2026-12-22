# casu-clown — history / design notes

detailed behavior notes moved out of the README during the newcomer
readme pass. the README summarizes; this file keeps the specifics
(passive triggers, ai participant budgets/gates, vendored-file
rationale, seeding). specs: `../PLATFORM-SPEC.md`,
`../TCP-MIRROR-SPEC.md`.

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
