# casu-clown toy platform — spec

status: partially landed 2026-12-20. oz chose option c (full toy
platform) 2026-12-20, over the recommended b in
`~/workspace/discord-bots/PROJECT-SPLIT.md`. landed so far:
tacitus declarations deleted from the clown (§8.6, lane B), the toy
registry + toys.d manifests + dice proof toy (lane A), and the
router integration (lane C: registry built at startup, dispatch
resolves through it, `:roll` live as the one deliberate addition,
seam discovery `/clown/toys*`, fail-closed slash inventory gate).
landed 2026-12-21: dl service extraction (§8.3, phase 3 — casu-dl
own repo/process, loopback 127.0.0.1:8028; 8026 was already
cads-preview on the box, manifest repointed), health polling +
circuit breakers + plug health segments (phase 2 remainder).
native adapter code moves for glitch/ransom landed 2026-12-21
(§8.1/§8.2 — clown/toys/glitch.py + clown/toys/ransom.py,
bot.py 2010 -> ~420 lines gateway/surface/bacalima/dl-slash).
not landed: bacalima queue/relay rehome (§8.4, phase 4 —
enqueue hook still in bot.py, pre-bot-guard, unchanged). repo rename to casu-clown
landed 2026-12-20. this document is the
contract the build implements; where it disagrees with that draft,
this wins for the platform shape and the draft wins for project
boundaries.

## 0. decisions already made (not reopened here)

- project name: **casu-clown**. discord handle: **mu**, unchanged.
  the bot account, token, and application do not change; only the
  repo/project/deploy naming does.
- tacitus bot is its own project: **casu-discord-admin** (go).
  operator/governance verbs live there, not in the clown.
- **gigglebitch** is the pure glitch tool/api. no discord code, no
  clown code, no other toy's relay living inside it (see bacalima,
  §8.4 — that relay moves out).
- "toys" = the fun things: glitch, ransom, dl, bacalima, clown
  verbs, future fun things. not the toys.casuconsulto.click
  subdomain tier.
- **zero user-visible change**: same handle, same verbs on every
  surface that exists today (`:colon`, `mu verb`, `/mu …`,
  `/glitch`, `/ransom`, `/dl`, plus `/dsl`, `/library`, `/preset`,
  `/palette`), same channels, same gates, same cooldowns —
  including stored per-user overrides such as Ghosty's 0s — same
  passive triggers, and mu still ignores bot authors (loop guard;
  bot-to-bot triggering stays closed unless oz reopens it).
- adding a toy must not require editing clown internals beyond
  registration (§3 defines exactly what registration is).

## 1. current reality (checked 2026-12-20, this repo)

- `clown/command_table.py`: 44 mu commands in `COMMANDS`, 10
  tacitus commands in `TACITUS_COMMANDS` (54 declared total; the
  split draft said 11 tacitus — the table says 10). one declaration
  generates keyword (`:verb` / `mu verb`) and slash (`/mu …`)
  surfaces; `parse_keyword` and `normalize_slash_params` produce the
  same typed params dict; help is generated from the table.
- `clown/dispatch.py`: `Engine.run_verb` is the single enforcement
  point — gate (`anyone|member|mod`), throttle config, cooldown
  resolution (user-verb > user > channel-verb > channel >
  spec/throttle default; 0 = revoked, bypasses channel cooldown,
  records nothing), owner/admin exemption (neither checked nor
  recorded), 600/hour abuse backstop, 3 concurrent heavy verbs.
  handlers are `_verb_<name>` methods; `Reply` carries text, one
  file, a file list, ephemeral flag, ai-room change.
- `clown/discord_surface.py`: generates the `/mu` slash group from
  the table (23 single-segment verbs + `art` and `ai` subgroups =
  discord's 25-child cap, exactly full), adapts messages/
  interactions to `Ctx`, enforces guild gate + public/listening
  channel eligibility + not-a-bot before dispatch.
- `bot.py` (the part that is not the clown): hand-written slash
  surfaces that bypass the table — `/glitch`, `/dsl`, `/library`,
  `/preset`, `/palette` (gigglebitch-api client), `/ransom`
  (audio-ransom-note client, own 10s cooldown dict + override
  resolution against the clown store), `/dl` (thin wrapper over
  `eng.run_verb(ctx, "dl", …)`; `:dl` rides the table), the
  bacalima channel enqueue hook in `on_message`, and builder-thread
  message handling. clown registration failure is caught so
  glitch/ransom keep working — that isolation property is kept and
  generalized (§7).
- `clown/seam.py`: loopback hmac seam on 127.0.0.1:8025
  (`MU_CLOWN_SEAM_PORT`, secret `MU_CLOWN_SEAM_SECRET`, counterpart
  `CLOWN_SEAM_SECRET` in casu-discord-admin). signature covers
  `timestamp.nonce.method.path.body`, headers `x-casu-timestamp` /
  `x-casu-nonce` / `x-casu-signature`, 300s window, nonce replay
  cache, unset secret = seam off, fail closed. endpoints:
  `/clown/healthz`, flavor, event, url, throttle, ai-room, purge,
  art-hide, cooldown, karma. this is the tacitus↔clown seam and the
  pattern every clown↔toy call reuses (§6).
- `clown/dl.py`: in-process today. `download(url, fmt)` →
  `(caption, [(filename, bytes), …])` or `DlError`; yt-dlp /
  gallery-dl subprocesses, ssrf guard, 150s timeout, 24mb
  attachment cap. stateless; no store access.
- ransom lives in `~/workspace/audio-ransom-note` as its own
  service: `POST /api/say` + audio fetch, `X-Ransom-Service-Token`
  auth, `GET /health`, reached at `RANSOM_API_URL` (default
  https://ransom.casuconsulto.click). guild-gated fail-closed
  (`RANSOM_GUILD_ONLY` / `RANSOM_GUILD_ID`) because the corpus is
  private on the web.
- bacalima lives in `~/workspace/bacalima`: engine on the vm
  (356mb model; the box has 909mb ram), vm poller
  (`bacalima/discord_bot.py`) claims jobs and replies through a
  channel-locked, rate-capped relay. today the job queue + relay
  live in gigglebitch-api (`bacalima_relay.py`, `POST
  /bacalima/jobs`, `/bacalima/jobs/next`, `/bacalima/jobs/ack`,
  `/bacalima/reply`, bearer `BACALIMA_SERVICE_TOKEN`), and mu
  enqueues from `bot.py` (`BACALIMA_CHANNEL_ID`,
  `BACALIMA_SERVICE_TOKEN`) because only mu has the gateway +
  message-content intent. mu's token never leaves the box.
- glitch lives in `~/workspace/gigglebitch-api`:
  `GIGGLE_API_URL` (default http://127.0.0.1:8000), optional bearer
  `GIGGLE_API_TOKEN`, `POST /render` (multipart), presets /
  palettes / library / builder endpoints, `GET /health`. already a
  clean service; no discord code.

## 2. shape of the platform

three kinds of participant, one router:

```
discord ── gateway/slash ── casu-clown (mu)
                              │  router: registry, gates, cooldowns,
                              │  throttle, help/plug, reply rendering
                              ├── clown core (in-process toy, §8.5)
                              ├── dl service (extracted, §8.3)
                              ├── gigglebitch-api (native adapter, §8.1)
                              ├── audio-ransom-note (native adapter, §8.2)
                              └── bacalima (async channel toy, §8.4)
tacitus (casu-discord-admin) ── hmac seam 127.0.0.1:8025 ── clown
                              (policy in, enforcement in clown)
```

- the clown owns: the discord connection, the merged verb
  registry, surface generation (keyword + slash), gates, cooldown/
  throttle/backstop enforcement, help/plug, reply rendering
  (files, voice bubbles, ephemeral, followups), passive listening,
  the store, and the seam.
- a toy owns: its verbs' behavior, its state, its service process
  (or in-process module, core only), and its manifest.
- tacitus owns: policy (cooldown overrides, throttle config,
  ai-room state, purge) written through the seam; the clown
  enforces. tacitus declarations leave the clown repo (§9 phase 5);
  nothing silly moves into tacitus, nothing operator-y stays in
  the clown beyond enforcement points.
- no new shared database, no message bus, no service mesh. http on
  loopback + the existing store + the existing seam scheme is the
  whole transport story. toys that already have a native api keep
  it (§4.3); the generic invoke protocol (§4.2) is for toys that
  don't.

## 3. registration — exactly what it is

registering a toy is three artifacts and nothing else. no clown
code edit, no router edit, no surface code:

1. **a manifest**: one json file per toy in `toys.d/<toy-id>.json`
   in the casu-clown repo (committed, reviewable — the surface a
   toy exposes is a code-reviewed fact, not a runtime surprise).
   schema in §4.1. the clown loads every manifest at startup and on
   `POST /clown/toys/reload` (seam, tacitus secret).
2. **a secret**: `MU_TOY_<TOY_ID>_SECRET` in the clown's mode-600
   env, same value in the toy's env as `CLOWN_TOY_SECRET`.
   proposed names; per-toy, never shared between toys, never the
   tacitus seam secret (§6). a toy whose secret is unset is not
   registered — fail closed, logged, absent from help/plug.
   native-adapter toys (§4.3) keep their existing service token
   instead during migration; the manifest names which env var
   holds it.
3. **a reachable service** (or, for clown core only, the in-process
   module) that answers the health/manifest endpoints in §5 and
   either the generic invoke protocol (§4.2) or its declared
   native adapter (§4.3).

dynamic registration (`POST /clown/toys/register`, §5) exists for
liveness and drift detection — a toy announces itself, its version,
and its manifest hash — but it cannot introduce verbs. the manifest
on disk is the source of truth for the surface. reasons: slash sync
must be deterministic and reviewable; a toy that is down at clown
restart must not lose its slash commands (removing them is a
user-visible change plus sync churn; §7 keeps the surface and
errors in clown voice instead); and a compromised toy process must
not be able to mint new verbs in mu's mouth.

registration validation (clown refuses the whole manifest, logs
why, other toys unaffected):

- toy id: `[a-z][a-z0-9-]*`, unique. verb names and aliases unique
  across the merged registry (clown core included); a collision
  refuses the later manifest, never silently shadows.
- slash paths unique; `/mu` group child count ≤ 25 (§8.5: it is
  full today, so new toy verbs go top-level or under a toy group —
  the validator enforces the cap instead of discord rejecting the
  whole sync).
- param types from the known set (§4.1); choices non-empty when
  declared; required params before optional on slash; desc ≤ 100
  chars (discord cap, already truncated in the surface today —
  validation makes it explicit).
- gate ∈ `anyone|member|mod|operator` (`operator` is tacitus-only
  and refused in toy manifests — toys do not get operator verbs).
- cooldowns ≥ 0; timeout within 1–900s; guild scope from the known
  set (§4.1).
- manifest hash recorded in the store as last-known-good, so a
  bad edit + reload keeps serving the previous surface and reports
  the refusal on the seam instead of dropping verbs.

## 4. toy contract

### 4.1 manifest (command-table shape, serialized)

the manifest is `clown/command_table.py`'s `Command`/`Param`
dataclasses as json, plus the fields bot.py's hand-written surfaces
prove are needed. nothing is renamed: a manifest row and a table
row mean the same thing, and clown core's manifest is generated
from the table so the two cannot drift (§8.5).

```json
{
  "toy": "dl",
  "version": "1.0.0",
  "kind": "service",
  "base_url": "http://127.0.0.1:8026",
  "auth": {"scheme": "hmac", "secret_env": "MU_TOY_DL_SECRET"},
  "timeout_s": 180,
  "commands": [
    {
      "name": "dl",
      "desc": "download public web multimedia as attachment (facebook/instagram/youtube/…; /dl slash too)",
      "aliases": [],
      "gate": "anyone",
      "cooldown_user": 60,
      "cooldown_channel": 30,
      "heavy": true,
      "guild_scope": "clown-guild",
      "surface": {"keyword": true, "slash": {"path": ["dl"], "top_level": true}},
      "params": [
        {"name": "url", "type": "str", "required": true,
         "help": "public post/reel/story/media url"},
        {"name": "format", "type": "choice",
         "choices": ["auto", "video", "audio", "image", "text"],
         "default": "auto", "help": "auto/video/audio/image/text"}
      ]
    }
  ],
  "listeners": []
}
```

field notes, each tied to an existing surface:

- `name`, `desc`, `params[]`, `aliases`, `gate`, `cooldown_user`,
  `cooldown_channel`: verbatim from `Command`. param fields
  verbatim from `Param`: `name`, `type`, `required`, `default`,
  `choices`, `autocomplete`, `rest`, `flag`, `repeat`, `help`,
  `slash`.
- param `type` set grows by exactly what bot.py already uses:
  `str|int|user|channel|role|model|choice` (table) plus `float`
  (ransom `gap`/`pitch`/…), `bool` (ransom `sources`, glitch
  `save`), `attachment` (glitch `image`, library add). `min`/`max`
  on numeric params (ransom ranges) — declared, enforced by
  discord on slash and by the shared parser on keyword.
- `surface.keyword` / `surface.slash`: which surfaces exist.
  today: clown core mostly both, `dl` both (slash top-level
  because `/mu` is full), `glitch`/`ransom`/`dsl`/`library`/
  `preset`/`palette` slash-only. zero user-visible change means
  the manifest records today's surfaces exactly — registering
  glitch does not invent a `:glitch` keyword verb. a future toy
  may declare both and gets parity for free (§4.4).
- `surface.slash.path`: the table's `slash_path`, generalized:
  `["markov"]` under `/mu` (core), `["art", "play"]` subgroup
  (core), `["dl"]` with `top_level: true`, `["library", "add"]`
  with `top_level: true` (toy group). one mechanism, all current
  shapes.
- `guild_scope`: `clown-guild` (clown core, dl — fail-closed to
  `MU_CLOWN_GUILD_ID`), `any` (glitch family), `env-guild`
  (ransom: `RANSOM_GUILD_ONLY`/`RANSOM_GUILD_ID` semantics,
  including the refusal message). declared per command, enforced
  by the router before cooldowns, exactly where bot.py enforces
  it today.
- `heavy`: joins the existing heavy set (dl, chainsaw, art,
  toilet) for the 3-concurrent cap and slash defer behavior.
- `autocomplete`: source name, as today (`art|font|filter|verb|
  model` core; glitch preset/image_id/library/palette/dsl sources
  become toy-declared). the router calls the toy (§4.2); core
  sources stay in-process.
- `listeners`: non-verb surfaces (§4.5). bacalima's channel
  listener is the only current instance; builder threads are the
  glitch native adapter's business (§8.1), not a generic listener
  kind until a second toy needs one.
- `kind`: `service` (generic invoke), `native` (adapter, §4.3),
  `core` (in-process, clown core only), `async` (listener/job
  toy, bacalima). kind is per toy, not per command.

### 4.2 generic invoke protocol (new toys, dl)

all hmac-signed (§6), json, loopback unless the manifest says
otherwise (ransom/bacalima already live off-box; new toys default
loopback).

- `POST {base_url}/toy/invoke`
  request: `{request_id, verb, params, ctx}` where `params` is the
  same typed dict both surfaces produce today (attachment params
  as `{filename, content_type, data_b64}`, user/channel/role as
  `{id, name}` — the `_slash_value` shape), and `ctx` is the
  dispatch `Ctx` serialized: `{user_id, user_name, channel_id,
  channel_name, guild_id, roles, is_owner, exempt, is_member,
  is_mod}`. the toy does not re-derive gates or cooldowns; the
  router already enforced them. `exempt` is passed so a toy with
  its own internal caps (flavor-add style) can honor it.
  response (the reply envelope, `Reply` generalized):
  `{text, ephemeral, silent, files: [{name, content_type,
  data_b64}], voice: {data_b64, duration_s, waveform_b64} | null,
  followups: [{text, ephemeral, files: […]}]}`.
  `silent: true` = post nothing (np semantics). caps enforced by
  the router on receipt: text truncated to 2000, ≤ 10 files, each
  ≤ 24mb, total ≤ 24mb — an over-cap envelope is a toy error
  (§7), not a discord api error.
- `GET {base_url}/toy/autocomplete?source=<s>&q=<query>` →
  `{values: […]}` (≤ 25, router truncates to 100 chars each, as
  today). short timeout (2s), failure = empty list, never an
  interaction error. core sources keep prefix-first ordering;
  toy sources return their own order.
- `GET {base_url}/toy/healthz` and `GET {base_url}/toy/manifest`
  (§5).
- errors: non-200 with `{error: "<plain lowercase message>"}` is a
  toy-declared user-facing failure, shown as-is (the `DlError` /
  ransom `{error: msg}` convention). anything else — timeout,
  connection refused, 5xx without that shape, malformed envelope —
  is toy-down (§7). the distinction matters: "that url is
  login-walled" is the toy talking; a stack trace never is.

### 4.3 native adapters (glitch, ransom)

toys with an existing api are not rewritten to the generic
protocol. instead the clown-side client code that lives in bot.py
today moves, unchanged in behavior, into `toys/<toy-id>.py` in the
casu-clown repo — owned by the toy's registration, not by the
router. the manifest declares `kind: "native"` and the adapter
module; the router calls `adapter.invoke(verb, params, ctx)` and
gets the same reply envelope back. the adapter is the only place
that knows about multipart renders, voice-bubble conversion,
waveforms, or per-word ransom syntax.

boundary rule: router code never imports a toy; adapters never
import router internals beyond the envelope/`Ctx` types. adding a
*native* toy is still registration (manifest + adapter module +
secret), but the generic protocol is the default for anything new
— native is grandfathered, not a second platform to grow.

### 4.4 router dispatch + keyword/slash parity

one path for every verb, core included:

1. surface adapter: keyword text → `parse_keyword` (unchanged,
   including flag/rest/format-token handling); slash interaction →
   `normalize_slash_params` (unchanged). both produce the same
   params dict; handlers and toys never see surface syntax. this
   is today's parity mechanism, kept whole.
2. resolve verb/alias in the merged registry; unknown keyword verb
   → today's did-you-mean (difflib over merged names + aliases,
   5s channel cooldown, quiet when not clearly a verb attempt).
3. guild scope, then gate, then throttle-enabled, then cooldown
   resolution (overrides, exemption, backstop, heavy cap) — the
   `run_verb` order, unchanged, now applied uniformly. this closes
   today's split where `/ransom` reimplements cooldowns in bot.py
   and `/glitch` has none: glitch declares `cooldown_user: 0`
   (today's behavior, now explicit and override-able through the
   same store), ransom declares 10 and drops its private dict.
   stored overrides (Ghosty 0s included) keep working because the
   store and resolution order do not change.
4. invoke: core in-process, service over http, native via adapter,
   with the manifest timeout. slash interactions defer first for
   heavy/long verbs, as today.
5. render the envelope: text, files, voice bubble, followups,
   ephemeral, `allowed_mentions: none` on file replies as today.
   success/excuse flavor phrases stay clown-owned: a toy may
   request one via `flavor: "success"|"excuse"` in the envelope
   and the router draws it through the existing rate-capped event
   path (`event_phrase_allowed`), on its own line, never glued —
   the ransom behavior, generalized instead of reimplemented.
6. log the verb event to the store (`verb <name> u=… c=…`), as
   today, so usage/backstop accounting covers every toy.

help and plug are generated from the merged registry: `:help` /
`/mu help` list every registered verb grouped by toy (core first,
today's order preserved within core; toy groups after, in manifest
order), `:help <verb>` works for toy verbs, `:plug` gains one
segment per toy with live health (§5). passive triggers, karma,
regices, url recording, training, opt-out: clown core only, not
a toy surface. toys receive no ambient message stream; the only
ambient input a toy can declare is a channel listener (§4.5).
bot authors are ignored before any of this, for every toy,
including listeners (bacalima's current self-check becomes the
router's not-a-bot rule; see §8.4 for the one nuance).

### 4.5 listeners (async channel toys)

a manifest may declare:

```json
"listeners": [{
  "kind": "channel-attachments",
  "channel_id_env": "BACALIMA_CHANNEL_ID",
  "attachment_kinds": ["audio"],
  "caption_passthrough": true
}]
```

the router forwards matching messages to the toy as jobs
(`POST /clown/toys/<toy>/jobs` enqueue on the clown side, toy
claims — §8.4) and the toy replies through the clown relay
(`POST /clown/toys/<toy>/post`, §5), channel-locked to the
declared channel(s), rate-capped. the clown is the only holder of
mu's token; a toy never posts to discord directly and never holds
a discord token for posting. listener traffic does not train the
clown, does not enter the recent cache, and is not recorded —
today's bacalima behavior, stated as contract.

## 5. discovery + health api

on the existing seam (127.0.0.1:8025, hmac, §6). tacitus-secret
endpoints are operator surface; toy-secret endpoints are that toy
only.

- `GET /clown/toys` (tacitus) → every registered toy:
  `{toy, version, kind, state, last_seen_s, latency_ms,
  manifest_hash, verbs: […], error}` where state ∈
  `up|degraded|down|unknown|refused`. `refused` = manifest or
  secret problem (§3); `unknown` = never health-checked yet.
- `GET /clown/toys/<toy>` (tacitus) → the above plus the full
  manifest as loaded.
- `POST /clown/toys/reload` (tacitus) → re-read `toys.d/`,
  validate, swap registry atomically, re-sync slash only if the
  surface hash changed. returns per-toy accepted/refused.
- `POST /clown/toys/register` (toy secret) →
  `{toy, version, manifest_hash, base_url}` announcement. the
  clown compares the hash to the manifest on disk: match = state
  refresh; mismatch = `degraded` + logged drift (the toy is
  running a different surface than mu advertises — visible, not
  silently adopted). register cannot add verbs (§3).
- `POST /clown/toys/<toy>/post` (toy secret) → channel-locked
  relay post `{content, reply_to_message_id}` or voice variant;
  403 if the channel is not in the toy's declared listeners;
  rate cap per toy (bacalima's 30/hour is the default).
- `POST /clown/toys/<toy>/jobs`, `GET …/jobs/next`,
  `POST …/jobs/ack` (toy secret for claim/ack; enqueue is
  router-internal) → the bacalima queue shape, generalized:
  claim with ttl, ack drops, duplicate claim is a no-op.
- `GET /clown/healthz` (existing) gains a `toys` summary map;
  existing fields unchanged so casu-discord-admin does not break.

clown→toy health: `GET {base_url}/toy/healthz` every 30s
(manifest-overridable), 3s timeout, hmac-signed. native toys map
their existing health endpoint (`/health` on gigglebitch-api and
audio-ransom-note) in the adapter. circuit breaker per toy: 3
consecutive failures → `down`, invoke short-circuits to §7
without burning cooldown; one probe per health interval
half-opens it. health state is advisory for routing (a toy marked
down that answers anyway is used) and authoritative for
`:plug`/seam reporting.

## 6. auth

- one scheme everywhere: the seam scheme. hmac-sha256 over
  `timestamp.nonce.method.path.body`, headers `x-casu-timestamp`,
  `x-casu-nonce`, `x-casu-signature`, ±300s window, nonce replay
  cache (600s), constant-time compare. `clown/seam.py:sign` is the
  reference implementation; casu-discord-admin's auth.go already
  matches it. no new auth invention.
- secrets are per-relationship, never shared across them:
  `MU_CLOWN_SEAM_SECRET` (tacitus↔clown) authorizes operator
  endpoints only; `MU_TOY_<TOY_ID>_SECRET` authorizes that toy's
  register/post/jobs endpoints and signs clown→toy invoke/health.
  a toy secret presented to an operator endpoint is a 401, and
  vice versa — a compromised toy cannot purge users or set
  cooldowns, and tacitus cannot impersonate a toy.
- native toys keep their existing service tokens
  (`GIGGLE_API_TOKEN` bearer, `RANSOM_SERVICE_TOKEN`,
  `BACALIMA_SERVICE_TOKEN`) presented by their adapter, until/unless
  those services grow hmac; the manifest names the env var so the
  secret inventory is in one place. token values live in mode-600
  env files both sides, never in manifests, never logged (bot.py's
  existing rule).
- fail closed everywhere: unset secret = toy not registered / seam
  off / relay 503, matching today's behavior in each place.
- loopback by default: seam and toy services bind 127.0.0.1, no
  caddy route, no public surface. the two existing exceptions stay
  exceptions and are named in their manifests: ransom (public
  https + service token, corpus gate on top) and bacalima (vm
  poller reaching the clown seam relay — see §8.4 risk).

## 7. failure behavior

- a toy being down never takes the clown down, and one toy's
  failure never touches another toy or core. this generalizes
  today's "clown registration failure must not take /glitch down"
  to every direction.
- toy-down (circuit open, timeout, connection error, malformed
  envelope, 5xx without `{error}`): the user gets an ephemeral
  clown-voice error — excuse phrase drawn through the flavor
  store plus a plain parenthetical, e.g. `<excuse> (dl is down —
  try again in a bit)`. no raw exception text, no stack, no http
  status. (today bot.py leaks `{e}` on glitch/ransom reachability
  failures; replacing that with clown voice is the one deliberate
  wording change in this spec, and it only shows when something is
  already broken.)
- toy-declared errors (`{error: msg}` / `DlError`) pass through
  verbatim, ephemeral, as today.
- cooldown accounting: known-down (circuit open before dispatch)
  does not record a cooldown — the user did not get the thing.
  failure after dispatch (timeout mid-render) leaves the cooldown
  standing; that is the abuse boundary. exempt users unaffected
  either way, as today.
- slash surface persists while a toy is down (§3): commands stay
  registered, invocations error in clown voice, `:help` still
  lists the verbs, `:plug` shows the toy down. recovery needs no
  re-sync and no clown restart.
- autocomplete failure = empty list. listener enqueue failure =
  the bacalima receipt pattern: plain "couldn't queue that one —
  try again?" reply, logged. relay post failure = toy retries
  with backoff; the clown does not queue posts.
- every failure logs one line with toy, verb, request_id, and
  failure class (down|timeout|declared|malformed) — correlatable
  with the toy's own journal via request_id, the bot.py/api
  rid convention extended to toys.

## 8. per-toy boundary calls

### 8.1 glitch — registered native toy, gigglebitch-api unchanged

already a service; the work is registration, not extraction.
manifest declares `/glitch`, `/dsl`, `/library …`, `/preset …`,
`/palette …` (slash-only, `guild_scope: any`, cooldown 0) with
attachment/float/bool params and toy autocomplete sources
(preset, image_id, library_id, palette, dsl_query). adapter =
bot.py's current client code moved to `toys/glitch.py`, including
exactly-one-of validation, 10mb cap, stored/ephemeral reply
wording. builder threads stay adapter-owned: the router forwards
thread messages to the adapter hook exactly as `on_message` does
today; a generic session protocol is not invented for one toy.
gigglebitch-api gains nothing discord-shaped and loses the
bacalima relay (§8.4), after which "pure glitch tool/api" is
literally true.

### 8.2 ransom — registered native toy, audio-ransom-note unchanged

already a service with its own auth and health. manifest declares
`/ransom` (slash-only, `guild_scope: env-guild`, cooldown_user 10,
float params with ranges, engine/timing choices). adapter =
bot.py's ransom client: body building, wav fetch, ogg/waveform
voice bubble, sources followups, success/excuse phrase via the
envelope flavor field (§4.4). the private cooldown dict dies;
router enforcement + stored overrides replace it (behavior
identical, including exemption). corpus privacy gate stays
fail-closed and stays the toy's declared scope, not router
folklore.

### 8.3 dl — extracted to its own service, generic protocol

the one real extraction. justification: stateless pure function
(`download(url, fmt)`), heavy subprocesses (yt-dlp/gallery-dl,
150s), ssrf surface, no store access — everything that should not
share a process with the gateway, and nothing that needs to.
`clown/dl.py` moves as-is into a small loopback service
(`POST /toy/invoke`, `/toy/healthz`, `/toy/manifest`) in its own
repo/project per the every-project-gets-a-repo rule; the ssrf
guard, caps, and `DlError` messages move with it, unchanged.
manifest declares `dl` exactly as the table row reads today
(keyword + top-level `/dl`, 60/30 cooldowns, heavy,
`clown-guild` scope). files return in the envelope (base64,
≤24mb — already the cap dl enforces). if extraction slips, dl can
register as `kind: core`-adjacent in-process behind the same
manifest as an interim step; the surface contract does not change
either way, which is the point of registering it first (§9).

### 8.4 bacalima — async channel toy; queue + relay move to the clown

engine stays on the vm, poller stays the claim loop, `#bacalima`
stays the surface, receipt wording stays. what moves: the job
queue and the channel-locked relay leave gigglebitch-api and
become the clown's generic listener machinery (§4.5, §5) — the
clown is mu's identity holder, so mu-voice relay belongs to the
clown, and gigglebitch stops hosting another toy's plumbing.
manifest declares the channel listener, no verbs (posting audio
in the channel is the interface; no `:bacalima` verb is invented).
auth: `BACALIMA_SERVICE_TOKEN` keeps working through migration;
target state is the per-toy hmac secret. nuance preserved: today
the enqueue hook runs before the bot-author check and only
excludes mu itself; under the router, bot authors are ignored for
listeners too — any bot posting audio in #bacalima stops being
transcribed. that is a behavior change only if a bot currently
uses the channel; flagged in §10 for oz to confirm, default is
the uniform loop guard.
long-term shape already named in bacalima's readme (mu-native
handler calling a bacalima api directly, once the engine fits on
the box) becomes, in platform terms, bacalima re-registering as a
`service` toy with a verb or listener invoke — a manifest change,
not a clown change.

### 8.5 clown core verbs — clown core, registered as a built-in toy

markov, chainsaw, arith, excuse/success, barf, helo, fortune,
cowsay, toilet, art, score, url, help, plug, status, ignore/
unignore, github, cooldown, np, ai participant, why, plus passive
triggers/karma/regices/training: **clown core, in-process**,
registered through the same manifest shape with `kind: "core"`,
generated from `command_table.COMMANDS` so table and manifest
cannot drift.

justification, plainly: these verbs are not separable services
wearing a trench coat. they share one store (chain, lexicon,
flavor, karma, urls, art captures, opt-outs, cooldowns), one
listening pipeline (public-channel eligibility → opt-out → train/
record/cache → passive), one recent-message cache, and the ai
participant's room state. extracting them would mean a shared
database or an event bus between clown and a "core service" —
a parallel system built to satisfy a diagram, with the passive
surface (the part that must never double-fire or train on bots)
split across a network hop. the platform contract is about how
toys register and how the router treats them; core honors that
contract (manifest, gates, cooldowns, help/plug, health segment)
without pretending to be remote. if a core verb ever grows a real
service boundary (toilet rendering and art png are the plausible
candidates), it re-registers as a service toy by manifest change.

np stays core: it is a 3s-timeout read of the la.playa api with
silent-when-idle semantics, already service-backed where it
matters.

### 8.6 tacitus verbs — out

`TACITUS_COMMANDS` (plug, throttle, remind, say, url, mu.ai,
mu.purge, np, acl, model) are deleted from the clown repo once
casu-discord-admin's implementations are confirmed as the live
surface; they are declarations for another bot's surface and do
not belong in the clown's registry. the clown keeps only the
enforcement points tacitus already drives through the seam
(throttle, cooldown, ai-room, purge, art-hide, karma, flavor,
event, url). `:cooldown` (read-only, mu surface) stays core;
setting overrides stays tacitus policy. no verb changes hands
visibly: `/tacitus …` is served by tacitus before and after.

## 9. migration phases

each phase deploys alone, rolls back alone, and changes nothing
user-visible. slash sync happens only when the surface hash
changes, guild-scoped first where a guild id is configured.

- **phase 0 — freeze + golden tests.** snapshot today's surface:
  slash tree (names, params, choices, groups), help text, plug
  text, per-verb gate/cooldown table, refusal messages. these
  become the contract tests (§10) every later phase must pass
  unchanged.
- **phase 1 — rename + registry in-process.** repo/project →
  casu-clown (github redirect covers old urls; deploy paths,
  registry, discord git feed updated; mu handle untouched).
  introduce manifest loading + merged registry + router dispatch
  with every toy registered in-process or via adapter modules
  moved out of bot.py verbatim (glitch, ransom, bacalima enqueue,
  dl still in-process behind its manifest). bot.py shrinks to
  gateway + surface adapters. zero behavior change is the test.
  *landed 2026-12-20 (lanes A+C), except:* repo rename not done;
  glitch/ransom/bacalima adapter code not moved out of bot.py
  (manifests are descriptors naming the adapter path); bot.py
  has not shrunk to gateway + surface adapters. what did land:
  toys.d manifests (clown-core generated, dl, glitch, ransom,
  bacalima, dice), merged registry built at startup with refused
  manifests logged loudly, router dispatch registry-first with
  command-table fallback, dl + dice handlers attached in-process,
  fail-closed slash inventory gate before sync (top-level set +
  /mu 25 children, tree and registry), `:roll` as the one
  deliberate user-visible addition.
- **phase 2 — seam discovery/health.** `/clown/toys*` endpoints,
  health polling + circuit breakers, plug/help from registry,
  toy-down clown-voice errors, cooldown unification for ransom/
  glitch (§4.4 step 3).
  *partially landed 2026-12-20 (lane C):* `GET /clown/toys`,
  `POST /clown/toys/register` (liveness/version/hash-drift only,
  cannot mint verbs), `POST /clown/toys/reload`
  (last-known-good kept whole on any refusal), healthz toy
  counts, help/autocomplete/did-you-mean from the merged
  registry, toy-down clown-voice degradation for service toys
  invoked through the router. *landed 2026-12-21:* health
  polling (30s, signed /toy/healthz for service toys, /health
  for native), circuit breakers (3 failures -> down, invoke
  short-circuits without cooldown burn), plug health segments.
  *not landed:* ransom/glitch cooldown unification (their
  adapter enforcement is unchanged).
- **phase 3 — dl extraction.** dl service up on loopback, manifest
  flips `kind` to `service`, in-process copy deleted after a
  soak. rollback = manifest flip back.
  *landed 2026-12-21:* casu-dl repo/service live on loopback
  8028, manifest flipped (interim flag dropped), clown/dl.py
  deleted; rollback = manifest flip + restore in-process copy
  from git history.
- **phase 4 — bacalima rehome.** queue + relay move from
  gigglebitch-api to clown seam endpoints; vm poller repointed;
  gigglebitch-api drops `bacalima_relay.py`. coordinated deploy:
  queue drain or dual-claim window so no voice message is lost or
  double-answered.
  *not landed:* manifest descriptor only; enqueue hook, queue,
  relay, and the pre-bot-guard behavior are exactly as before.
- **phase 5 — tacitus declarations out + generic toy proof.**
  delete `TACITUS_COMMANDS` from the clown; ship one small new
  toy end-to-end through registration only (manifest + secret +
  service, no clown edit) as the platform proof. if that proof
  needs a clown edit, the contract is wrong and gets fixed here,
  not worked around.
  *landed 2026-12-20, in-process form:* tacitus declarations
  deleted (lane B); dice is the proof toy, registered by
  manifest (`toys.d/dice.json`) + handler attachment only, no
  router edit. the external-service form of the proof (manifest
  + secret + separate service) is still future — dl extraction
  (phase 3) will be its first instance.

## 10. contract test list

surface freeze (phase 0 goldens, run every phase):

- slash tree snapshot identical: `/mu` group + subgroups, `/glitch`,
  `/ransom`, `/dl`, `/dsl`, `/library`, `/preset`, `/palette` —
  names, param names/types/required/choices, descriptions.
- keyword surface identical: every `:verb` + alias resolves;
  `mu verb` forms; opt-out phrases; did-you-mean behavior.
- help/plug output identical modulo toy grouping lines added in
  phase 2 (golden updated once, deliberately).
- refusal messages identical: guild gates (clown, dl, ransom),
  member/mod gates, cooldown messages, usage errors.

registration + router:

- manifest validation: collision (verb, alias, slash path),
  `/mu` 25-cap, bad gate, operator gate refused, bad param type,
  unset secret → toy absent + logged, bad reload keeps
  last-known-good surface.
- keyword/slash parity: same params dict from both surfaces for
  every verb with params (table-driven, extends
  `test_clown_table.py`); flag/rest/repeat/format-token cases.
- cooldowns: spec defaults per verb, override precedence
  (user-verb > user > channel-verb > channel > default), 0s
  override bypasses channel cooldown and records nothing
  (Ghosty case), owner/admin exemption neither checked nor
  recorded, throttle tighten-never-loosen-below-half, 600/hour
  backstop, 3-heavy cap — across core, dl, ransom, glitch alike.
- bot authors ignored on every surface including listeners;
  passive triggers/karma/regices unchanged; opt-out honored.
- envelope caps: oversize text/files, >10 files, malformed
  envelope → clown-voice error, clown stays up, other toys fine.

toy protocol + auth:

- hmac: valid signature passes; expired timestamp, replayed
  nonce, wrong secret, toy secret on operator endpoint, tacitus
  secret on toy endpoint → 401. unset secret → fail closed.
- register: hash match → up; hash mismatch → degraded + drift
  logged, surface unchanged; register cannot add verbs.
- health/circuit breaker: 3 failures → down, invoke short-circuits
  without cooldown burn, probe recovers, slash commands persist
  through down/up, plug reflects state.
- toy-down vs declared error wording; autocomplete timeout →
  empty list, no interaction error.
- relay: post outside declared channel → 403; rate cap enforced;
  jobs claim ttl + duplicate claim no-op + ack.

per-toy (existing suites keep passing, moved with the code):
`test_clown_*`, `test_cooldown.py`, `test_dl.py` (incl. ssrf
refusals), `test_ransom.py` (guild gate, cooldown, waveform,
note), `test_dsl.py` (glitch surface presence), bacalima poller
tests. new: dl service invoke/health/manifest; adapter envelope
shape for glitch/ransom against recorded fixtures.

## 11. open risks

- **`/mu` is at discord's 25-child cap today.** any new core verb
  or toy verb wanting `/mu` placement forces a regrouping, which
  is user-visible. default for toys is top-level or toy group;
  core growth needs an oz call when it happens.
- **slash sync propagation**: global sync can take up to an hour;
  a manifest change that alters the surface must be guild-synced
  first and verified, or mu advertises verbs the router rejects
  (or vice versa). surface-hash gating (§9) limits how often this
  can bite.
- **bacalima reachability**: the vm poller must reach the clown's
  seam relay, but the seam is loopback-only by design and
  gigglebitch-api's relay is reachable today because the api has a
  public route. moving the relay to the clown needs a reachability
  answer (tailscale, a narrow public route to just the toy
  endpoints, or the poller moving) that does not quietly make the
  whole seam public. decide in phase 4, before the move.
- **bacalima bot-author nuance** (§8.4): uniform loop guard stops
  bot-posted audio in #bacalima from being transcribed. confirm
  nothing relies on that.
- **envelope file size**: base64 inflates ~33%; dl/glitch files at
  the 24mb cap are ~32mb json on loopback. fine locally, worth
  measuring for ransom wav if it ever leaves the adapter. a
  streaming/multipart variant is a later optimization, not v1.
- **manifest drift**: a toy service can deploy behavior its
  manifest does not declare (new param, changed default). hash
  check catches manifest edits, not behavior drift; contract
  tests per toy are the mitigation, and they are the toy's job.
- **store remains a single point**: cooldowns, flavor, chain,
  karma all live in the clown store; the platform does not change
  that, and tacitus policy writes already depend on the seam.
  accepted, named.
- **builder threads** are adapter-owned magic (§8.1): thread
  message forwarding is the one surface the generic contract does
  not cover. a second session-style toy would force the generic
  version; until then it is documented debt, not hidden debt.
