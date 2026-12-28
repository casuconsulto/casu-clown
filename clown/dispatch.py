"""mu clown verb dispatch: gates, cooldowns, semantics.

verbs are declared once in clown/command_table.py; keyword (:verb)
and slash (/mu) are dual surfaces over that one table, sharing the
parser and help (oz, dec 14 2026 ~14:25 cst). handlers take typed
params, never raw surface syntax.

pure python, no discord import — bot.py adapts interactions/messages
to Ctx and sends Reply back. phase 2 scope per TCP-MIRROR-SPEC §8.1
+ §12: markov/chainsaw, arith, excuse/success manual + .add +
good/bad bot (§7.2 first wiring), barf, helo, fortune/cowsay/
toilet, art play/search/info/capture, score read, url rand, help/
plug/status, ignore/unignore, github. phase 3 (§8.3, §12):
passive trigger table, karma voting, s/// + tr/// over the
in-memory recent-visible cache, url recording into the shared
store, live training under §6.2 with opt-out enforced in every
listener. ai participant phase 4; tacitus operator mirror phase 5.
"""

import random
import re
import time
from collections import deque
from dataclasses import dataclass, field

from . import arith as arith_mod
from . import art as art_mod
from . import chainsaw as chainsaw_mod
from . import flavor as flavor_mod
from . import markov as markov_mod
from . import np as np_mod
from . import toilet as toilet_mod
from . import ai_participant
from . import command_table
from . import helptext
from . import music as music_mod
from . import passive
from . import registry as registry_mod
from . import unixfun

MEMBER_ROLES = {"member", "artist", "mod", "admin"}
MOD_ROLES = {"mod", "admin"}
FEED_CHANNELS = {"git-log", "blog", "git-misc", "welcome", "rules",
                 "announcements", "projects"}
GITHUB_LINE = ("http://github.com/oz-codes/extendobot/tree/tcpbot "
               "· casu: github.com/casuconsulto/casu-clown + "
               "casu-discord-admin")


@dataclass
class Ctx:
    user_id: int
    user_name: str
    channel_id: int
    channel_name: str
    guild_id: int | None = None
    roles: set = field(default_factory=set)
    is_owner: bool = False
    recent_speakers: list = field(default_factory=list)
    resolve_user: object = None  # callable(name) -> (id, name) | None
    # mention id -> display name, pre-resolved by the surface for
    # karma (member check needs a rest fetch sometimes, §8.3)
    mentioned_members: dict = field(default_factory=dict)
    # channel eligibility computed by the surface (§3.2): public +
    # listening (feed/back-room/private are never ai-eligible)
    channel_public: bool = False
    channel_listening: bool = False

    @property
    def exempt(self):
        """oz, dec 14 2026: "I AM ADMIN. I GET 0 COOLDOWN" — server
        owner + admin role exempt from ALL mu cooldowns/rate limits
        (clown verbs, triggers, karma pair, regice, did-you-mean,
        flavor-add daily cap; bot.py mirrors for /ransom, /glitch
        has none). exempt use is neither checked nor recorded, so
        it never starts a channel cooldown blocking anyone else.
        participant budget (phase 4) gates unprompted speech only
        and never blocks exempt commands."""
        return self.is_owner or "admin" in self.roles

    @property
    def is_member(self):
        return self.is_owner or bool(self.roles & MEMBER_ROLES)

    @property
    def is_mod(self):
        return self.is_owner or bool(self.roles & MOD_ROLES)

    def flavor_ctx(self, cmd):
        someone = None
        pool = [s for s in self.recent_speakers if s != self.user_name]
        if pool:
            someone = random.choice(pool)
        return {"nick": self.user_name, "channel": self.channel_name,
                "someone": someone, "cmd": cmd}


@dataclass
class Reply:
    text: str = ""
    file_bytes: bytes | None = None
    file_name: str | None = None
    files: list = field(default_factory=list)  # [(name, bytes)] /dl
    ephemeral: bool = False
    # ai room enable/disable: surface applies the topic marker
    # (§10.1 visible state) after sending the announcement
    ai_room_change: dict | None = None


# one command table (clown/command_table.py) drives keyword + slash
VERBS = command_table.BY_NAME
ALIASES = command_table.ALIASES


def is_public_channel(*, channel_type, parent_name, everyone_can_view,
                      everyone_can_send, channel_name):
    """§3.2 eligibility, computed from permissions by the caller.
    public = @everyone can view, not back room, text channel.
    listening (training/triggers/capture) additionally excludes
    feed channels where @everyone cannot send."""
    if channel_type != 0:
        return False
    if (parent_name or "").strip().lower() == "back room":
        return False
    if not everyone_can_view:
        return False
    return True


def is_listening_channel(**kwargs):
    if not is_public_channel(**kwargs):
        return False
    if not kwargs["everyone_can_send"]:
        return False
    if kwargs["channel_name"].lower() in FEED_CHANNELS:
        return False
    return True


class Engine:
    def __init__(self, store, art_db=None, toilet=None, cache_dir=None,
                 guild_id=None, rng=None, fetcher=None, five_dir=None,
                 ai_provider=None, ai_catalog=None, ai_env=None,
                 registry=None, toy_transport=None, toy_environ=None):
        # merged toy registry (PLATFORM-SPEC lane C): verb
        # resolution/help/autocomplete/did-you-mean and handler
        # lookup go registry-first, with the command table as
        # fallback so a refused/absent manifest can never take
        # core verbs down. toy_transport/toy_environ inject the
        # generic-invoke client seam for tests.
        self.registry = registry
        self.toy_transport = toy_transport
        self.toy_environ = toy_environ
        self.store = store
        self.art_db = art_db
        self.toilet = toilet or toilet_mod.Toilet(None)
        self.cache_dir = cache_dir
        self.guild_id = str(guild_id) if guild_id else None
        self.rng = rng or random
        self.fetcher = fetcher or chainsaw_mod.fetch_text
        self.markov = markov_mod.Markov(store, rng=self.rng)
        self.capture_sessions = {}  # user_id -> {name, channel_id, lines, started}
        self._arith_clear_pending = {}  # user_id -> (scope, expires)
        self.five_dir = five_dir
        self.participant = ai_participant.Participant(
            store, provider=ai_provider, catalog=ai_catalog,
            rng=self.rng, env=ai_env)
        # recent-visible cache for s/// (§6.4): last 30 public
        # messages per channel, memory only, gone on restart.
        # channel_id -> deque of {id, author_id, author_name, text}
        self.recent = {}
        self._inflight = {}  # user_id -> heavy verbs running now

    def autocomplete(self, source, query):
        """slash tab-completion sources declared in the command
        table: art names, toilet fonts, filters/palettes, verbs.
        model completes from the ai provider catalog (phase 4)."""
        query = (query or "").lower()
        if source == "art":
            names = []
            if self.art_db:
                names += self.art_db.names()
            names += [c["name"] for c in self.store.art_capture_names()]
        elif source == "font":
            names = ["random"] + self.toilet.available_fonts()
        elif source == "filter":
            names = toilet_mod.available_filters()
        elif source == "verb":
            if self.registry is not None:
                names = sorted(self.registry.verb_names(
                    include_aliases=True))
            else:
                names = sorted(list(VERBS) + list(ALIASES))
        elif source == "model":
            names = self.participant.catalog()
        else:
            return []
        matched = [n for n in names if query in n.lower()]
        # prefix matches first, then substring; discord caps at 25
        matched.sort(key=lambda n: (not n.lower().startswith(query),
                                    n.lower()))
        return matched[:25]

    # -- gates -------------------------------------------------------
    def guild_allowed(self, guild_id):
        """fail-closed: unset guild id = clown surface off (§3.1)."""
        return bool(self.guild_id) and str(guild_id or "") == self.guild_id

    def _excuse(self, ctx, cmd):
        return self.store.flavor_draw("excuse", ctx.flavor_ctx(cmd),
                                      rng=self.rng)

    def _success(self, ctx, cmd):
        return self.store.flavor_draw("success", ctx.flavor_ctx(cmd),
                                      rng=self.rng)

    # -- keyword entry ----------------------------------------------
    def handle_keyword(self, ctx, text):
        """returns Reply or None. caller enforces guild + public
        channel + not-a-bot before calling."""
        raw = (text or "").strip()
        if not raw:
            return None
        lowered = raw.lower()
        # opt-out phrases first (§6.6)
        if lowered in ("mu ignore me", "mu ignore"):
            return self.run_verb(ctx, "ignore", "")
        if lowered in ("mu unignore me", "mu unignore"):
            return self.run_verb(ctx, "unignore", "")
        if lowered in ("mu status",):
            return self.run_verb(ctx, "status", "")
        if lowered in ("mu why",):
            return self.run_verb(ctx, "why", "")
        ai_match = re.match(
            r"^mu ai (absurd|stats|model)\b\s*(.*)$", lowered)
        if ai_match:
            return self.run_verb(ctx, "ai." + ai_match.group(1),
                                 ai_match.group(2))
        verb = args = None
        if raw.startswith(":"):
            body = raw[1:]
            if not body or body.endswith(":") and " " not in body:
                return None  # :emoji: syntax, not a verb
            parts = body.split(None, 1)
            verb = parts[0].lower()
            args = parts[1] if len(parts) > 1 else ""
            if verb in ("toilet.random", "unix.toilet.random"):
                args = ("-r " + args).strip()
        elif lowered.startswith("mu "):
            parts = raw[3:].split(None, 1)
            if not parts:
                return None
            verb = parts[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        else:
            return None
        # merged registry first (lane C): a slash-only toy verb
        # (:glitch, :ransom) is not a keyword verb and stays on
        # the unknown path exactly as before; :roll resolves here.
        tcommand = self.registry.resolve(verb) \
            if self.registry is not None else None
        if tcommand is not None:
            if not tcommand.keyword:
                return self._unknown_verb(ctx, verb, args)
            canonical = tcommand.name
        else:
            canonical = ALIASES.get(verb, verb)
            if canonical not in VERBS:
                return self._unknown_verb(ctx, verb, args)
        return self.run_verb(ctx, canonical, args,
                             force_global=verb.startswith("arith.global"))

    def _unknown_verb(self, ctx, verb, args=""):
        """Help.rb suggest_unknown_command: damerau-levenshtein
        did-you-mean with signatures, silent when nothing is
        close. combined subcommand tried first (:ai.session nwe
        -> ai.session.new shape). keyword-reachable names only:
        suggesting :glitch would be a lie (slash-only toy)."""
        if not re.fullmatch(r"[a-z][a-z0-9._-]*", verb):
            return None
        if verb == "command":
            return None  # literal :command excuse handler owns it
        entries = self._help_entries(keyword_only=True)
        names = [e["name"] for e in entries]
        by_name = {e["name"]: e for e in entries}
        matches = []
        rest = (args or "").strip()
        if rest:
            combined = f"{verb}.{rest.split()[0].lower()}"
            if combined not in by_name:
                matches = helptext.fuzzy_matches(combined, names)
        if not matches:
            matches = helptext.fuzzy_matches(verb, names)
        if not matches:
            return None
        if not ctx.exempt:
            left = self.store.cooldown_left(
                f"didyoumean:{ctx.channel_id}", 5)
            if left > 0:
                return None
        sigs = " | ".join(helptext.signature(by_name[m])
                           for m in matches)
        return Reply(f"{ctx.user_name}: did you mean: {sigs}")

    # -- passive surface (phase 3, §8.3) ------------------------------
    @staticmethod
    def is_syntax(text):
        """command/karma/regice-shaped: never trains, never enters
        the recent cache, urls in it are not recorded. plain chat
        that merely contains a trigger word still trains (§6.2)."""
        raw = (text or "").strip()
        if re.match(r"^:[a-z][a-z0-9._-]*(\s|$)", raw, re.I):
            return True
        if passive.parse_karma(raw) or passive.parse_regice(raw):
            return True
        return False

    def cache_message(self, ctx, text, message_id=None):
        """recent-visible cache (§6.4). caller enforces listening
        channel + human + not opted out + not syntax."""
        body = (text or "").strip()
        if not body:
            return
        bucket = self.recent.setdefault(
            ctx.channel_id, deque(maxlen=30))
        bucket.append({"id": message_id, "author_id": ctx.user_id,
                       "author_name": ctx.user_name,
                       "text": body[:2000], "at": time.time()})

    def forget_message(self, channel_id, message_id):
        """delete event removes the message from the cache (§3.3);
        aggregates cannot be unmixed, raw text can be forgotten."""
        bucket = self.recent.get(channel_id)
        if not bucket:
            return False
        kept = [entry for entry in bucket
                if entry["id"] != message_id]
        removed = len(kept) != len(bucket)
        if removed:
            self.recent[channel_id] = deque(kept, maxlen=30)
        return removed

    def edit_cached_message(self, channel_id, message_id, text):
        bucket = self.recent.get(channel_id)
        if not bucket:
            return False
        for entry in bucket:
            if entry["id"] == message_id:
                entry["text"] = (text or "").strip()[:2000]
                return True
        return False

    def listen(self, ctx, text, message_id=None):
        """the listening gate in one place (§3.2, §6.2, §6.6):
        cache + url recording + training for one plain-chat
        message. caller enforces guild + listening channel +
        human; syntax and opted-out authors are refused here so
        every listener inherits the same refusal. returns a
        report dict (also the selftest's proof surface)."""
        report = {"cached": False, "urls": 0, "trained": False,
                  "opted_out": False, "syntax": False}
        if not (text or "").strip():
            return report
        if self.is_syntax(text):
            report["syntax"] = True
            return report
        if self.store.is_opted_out(ctx.user_id):
            report["opted_out"] = True
            return report
        self.cache_message(ctx, text, message_id=message_id)
        report["cached"] = True
        report["urls"] = self.record_urls(ctx, text)
        report["trained"] = self.store.train_message(
            text, ctx.channel_id)
        return report

    # -- throttle config (phase 5, §9.5): tacitus writes via seam,
    # mu enforces; cached <=60s. per-verb targets + families.
    _THROTTLE_FAMILY = {"art": "art", "art.search": "art",
                        "art.info": "art", "art.mine": "art",
                        "art.user": "art", "toilet": "toilet",
                        "toilet.fonts": "toilet",
                        "toilet.filters": "toilet", "cowsay": "cowsay",
                        "fortune": "fortune", "markov": "markov",
                        "chainsaw": "chainsaw"}

    def _throttle_cfg(self):
        now = time.time()
        cached = getattr(self, "_throttle_cache", None)
        if cached and now - cached[0] < 60:
            return cached[1]
        try:
            cfg = self.store.throttle_all()
        except Exception:
            cfg = {}
        self._throttle_cache = (now, cfg)
        return cfg

    def _throttle_for(self, verb):
        cfg = self._throttle_cfg()
        merged = dict(cfg.get("default", {}))
        family = self._THROTTLE_FAMILY.get(verb)
        if family and family != verb:
            merged.update(cfg.get(family, {}))
        merged.update(cfg.get(verb, {}))
        return merged

    def _throttle_enabled(self, verb):
        return self._throttle_for(verb).get("enabled", "1") not in (
            "0", "off", "false")

    def _throttle_cooldown(self, verb, spec_cd):
        raw = self._throttle_for(verb).get("cooldown_s")
        if raw is None:
            return spec_cd
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return spec_cd
        # §9.5: throttle may tighten, never loosen below half spec.
        return max(val, spec_cd / 2) if spec_cd else val

    def record_urls(self, ctx, text):
        """url recording (§7.3): http/https from public channels
        into the shared store. caller enforces listening + human +
        not opted out (§6.6) + not syntax. returns count."""
        urls = passive.extract_urls(text)
        for url in urls:
            self.store.url_record(url, ctx.channel_id, ctx.user_id)
        if urls:
            self.store.log_event(
                "url", f"recorded={len(urls)} c={ctx.channel_id}")
        return len(urls)

    def handle_passive(self, ctx, text):
        """triggers + karma + regices, first match wins (§8.3).
        caller enforces guild + listening channel + human.
        returns Reply or None; karma is usually silent (ack only
        on a multiple-of-10 crossing)."""
        raw = (text or "").strip()
        if not raw:
            return None
        regice = passive.parse_regice(raw)
        if regice:
            return self._regice(ctx, regice)
        karma = passive.parse_karma(raw)
        if karma:
            return self._karma(ctx, karma)
        # SocialEyes scans the raw message, unstripped
        trigger = passive.match_trigger(text or "")
        if trigger:
            return self._trigger(ctx, trigger)
        return None

    def _trigger(self, ctx, trigger):
        name, response, cooldown = trigger
        if not ctx.exempt:
            if not self._throttle_enabled("triggers"):
                return None
            cooldown = self._throttle_cooldown("triggers", cooldown)
            # SocialEyes cooldown is per pattern, bot-wide
            left = self.store.cooldown_left(
                f"pattern:{name}", cooldown)
            if left > 0:
                return None
        self.store.log_event("trigger",
                             f"{name} c={ctx.channel_id}")
        if response == "success":
            return Reply(self._success(ctx, "good bot"))
        if response == "excuse":
            return Reply(self._excuse(ctx, "bad bot"))
        if response == "five":
            return self._five(ctx)
        return Reply(response)

    def _five(self, ctx):
        banner = passive.five_banner(self.five_dir, self.rng)
        if banner is None:
            return Reply("5")
        name, text = banner
        plain = art_mod.strip_codes(text)
        if len(plain) <= 1800 and not art_mod.has_color(text):
            return Reply(f"```\n{plain}\n```")
        try:
            png, scaled = art_mod.render_png(
                text, cache_dir=self.cache_dir)
        except ValueError:
            return Reply("5")
        caption = f"5 · {name}"
        if scaled:
            caption += " · scaled down to fit"
        return Reply(caption, file_bytes=png, file_name="5ive.png")

    def _karma(self, ctx, karma):
        kind, target, delta = karma
        if kind == "mention":
            target_id = target
            target_name = ctx.mentioned_members.get(target_id)
            if target_name is None:
                return None  # not a guild member (§8.3), silent
        else:
            if not ctx.resolve_user:
                return None
            resolved = ctx.resolve_user(target)
            if not resolved:
                return None  # prefix names nobody present, silent
            target_id, target_name = resolved
        if str(target_id) == str(ctx.user_id):
            return None  # no self-vote (anti-farm divergence, §8.3)
        if not ctx.exempt:
            left = self.store.cooldown_left(
                f"karma:{ctx.user_id}:{target_id}", 60)
            if left > 0:
                return None  # 60s per voter→target pair, silent
        score = self.store.karma_vote(ctx.user_id, target_id, delta)
        self.store.log_event(
            "karma", f"v={ctx.user_id} t={target_id} d={delta} "
                     f"score={score}")
        if score != 0 and score % 10 == 0:
            return Reply(f"{target_name}: score {score}")
        return None

    def _regice(self, ctx, regice):
        """Regices.rb over the 30-message recent cache (irc reads
        the log db; mu deliberately does not keep one — privacy
        line, spec §6.4). s/tr/ss/y rewrite, m/q search."""
        kind, first, second, flags = regice
        if not ctx.exempt:
            left = self.store.cooldown_left(
                f"regice:{ctx.channel_id}", 10)
            if left > 0:
                return None
        bucket = list(self.recent.get(ctx.channel_id, ()))
        newest_first = list(reversed(bucket))
        if kind == "m":
            return self._regice_search(ctx, first, flags, newest_first)
        if kind == "s":
            result = passive.substitute_timed(
                first, second, flags,
                [entry["text"] for entry in newest_first])
            if isinstance(result, tuple) and result and \
                    result[0] in ("error", "timeout"):
                return Reply(f"{ctx.user_name}: that regex took "
                             "too long, refused.", ephemeral=True)
            if result is None:
                return Reply(
                    f"could not find any messages matching /{first}/")
            index, rewritten = result
            entry = newest_first[index]
        else:
            # tr: irc transliterates the most recent message,
            # changed or not
            if not newest_first:
                return Reply("could not find any recent messages "
                             "to transliterate")
            entry = newest_first[0]
            rewritten = passive.apply_transliterate(
                first, second, flags, entry["text"])
            if rewritten is None:
                rewritten = entry["text"]
        self.store.log_event("regice",
                             f"{kind} c={ctx.channel_id}")
        text = (f"what {entry['author_name']} *meant* to say was:\n"
                f"<{entry['author_name']}> {rewritten}")
        return Reply(text[:1900])

    def _regice_search(self, ctx, search, flags, newest_first):
        """m// q//: most recent match, or g = all matches in the
        recent cache (irc: all history; mu cache is the bound).
        >2 matches: 2 most recent inline + full list as file
        (irc pastebin equivalent)."""
        result = passive.search_timed(
            search, flags, [e["text"] for e in newest_first])
        if isinstance(result, tuple):
            return Reply(f"{ctx.user_name}: that regex took too "
                         "long, refused.", ephemeral=True)
        if not result:
            return Reply(
                f"can't find any message matching /{search}/")
        self.store.log_event("regice", f"m c={ctx.channel_id}")
        matches = [newest_first[i] for i in result]
        if "g" not in flags:
            entry = matches[0]
            return Reply(
                f"<{entry['author_name']}> {entry['text']}"[:1900])
        chronological = list(reversed(matches))
        lines = [
            "[{}] <{}> {}".format(
                time.strftime("%Y-%m-%d %H:%M",
                              time.localtime(e.get("at") or time.time())),
                e["author_name"], e["text"])
            for e in chronological]
        if len(lines) <= 2:
            return Reply("\n".join(lines)[:1900])
        recent = lines[-2:]
        text = "\n".join(recent) + (
            f"\nfor the rest ({len(lines)} total matches), "
            "see attached")
        return Reply(text[:1900],
                     file_bytes="\n".join(lines).encode(),
                     file_name="mu-search.txt")

    # -- verb runner --------------------------------------------------
    def run_verb(self, ctx, verb, args='', force_global=False,
                 params=None):
        # merged registry first (lane C), command table fallback:
        # spec values (gate/cooldowns/params) are identical either
        # way for core+dl, and verb strings stay canonical so
        # stored cooldown overrides (Ghosty 0s) keep matching.
        tcommand = self.registry.resolve(verb) \
            if self.registry is not None else None
        if tcommand is not None:
            verb = tcommand.name
            spec = tcommand.command
        else:
            spec = VERBS[verb]
        # guild scope before gate/cooldown (§4.4): clown-guild
        # verbs (core, dl, roll) refuse outside the gated guild.
        # surfaces already refuse earlier (keyword silently, slash
        # ephemerally), so this only bites direct router calls;
        # any/env-guild toys keep their bot.py-side gates. an
        # unset engine guild keeps legacy direct-call behavior.
        guild_scope = tcommand.guild_scope if tcommand \
            else "clown-guild"
        if guild_scope == "clown-guild" and self.guild_id \
                and not self.guild_allowed(ctx.guild_id):
            return Reply(f"{ctx.user_name}: mu's clown half only "
                         "lives in casuconsulto.click",
                         ephemeral=True)
        if spec.gate == "member" and not ctx.is_member:
            return Reply(f"{ctx.user_name}: that verb needs the member "
                         "role (anti-drive-by for write verbs).",
                         ephemeral=True)
        if spec.gate == "mod" and not ctx.is_mod:
            return Reply(f"{ctx.user_name}: mod-only verb.", ephemeral=True)
        # circuit breaker (§5/§7): known-down toy short-circuits
        # before cooldown recording — the user did not get the
        # thing, so no cooldown burn. health state is advisory:
        # only a polled "down" (3 consecutive failures) trips it.
        if tcommand is not None and self.registry is not None:
            toy = self.registry.toys.get(tcommand.toy_id)
            health = getattr(self.registry, "health_state",
                             {}) or {}
            if toy is not None and toy.kind in ("service", "native") \
                    and not toy.handlers \
                    and (health.get(toy.id) or {}).get("state") == "down":
                self.store.log_event(
                    "toy-down",
                    f"toy={toy.id} verb={verb} class=down "
                    "detail=circuit-open")
                return Reply(registry_mod.clown_voice_down(
                    toy.id, self._excuse(ctx, verb)), ephemeral=True)
        if not ctx.exempt and not self._throttle_enabled(verb):
            return Reply(self._excuse(ctx, verb) +
                         f" ({verb} is throttled off)", ephemeral=True)
        # cooldown overrides (oz dec 19): user-verb > user >
        # channel-verb > channel > spec/throttle default; 0 = revoked,
        # bypasses channel cooldown too and records nothing.
        override = None
        if not ctx.exempt:
            default_cd = self._throttle_cooldown(verb, spec.cooldown_user)
            cd, source = self.store.cooldown_resolve(
                ctx.user_id, ctx.channel_id, verb, default_cd)
            if source != "default":
                override = cd
            if cd and cd > 0:
                left = self.store.cooldown_left(
                    f"verb:{verb}:u:{ctx.user_id}", cd)
                if left > 0:
                    return Reply(f"{ctx.user_name}: cooldown — {left:.0f}s.",
                                 ephemeral=True)
            if override is None and spec.cooldown_channel:
                left = self.store.cooldown_left(
                    f"verb:{verb}:c:{ctx.channel_id}",
                    spec.cooldown_channel)
                if left > 0:
                    return Reply(f"cooldown in this channel — {left:.0f}s.",
                                 ephemeral=True)
            # abuse backstop (oz dec 19: pathological only, e.g. 3k
            # downloads in 5min): 600 verb runs/hour + 3 concurrent
            # heavy verbs. normal human use never feels either.
            if self.store.usage_last_hour(ctx.user_id) >= 600:
                return Reply(f"{ctx.user_name}: abuse backstop — "
                             "600 mu commands/hour. breathe.",
                             ephemeral=True)
        if params is None:
            try:
                params = command_table.parse_keyword(spec, args or "")
            except command_table.ParseError as exc:
                return Reply(f"{ctx.user_name}: {exc}", ephemeral=True)
        else:
            params = command_table.normalize_slash_params(spec, params)
        # handler lookup registry-first (dice roll),
        # _verb_* fallback for core; a registered service toy with
        # no in-process handler goes over the generic invoke
        # protocol, a native descriptor with no handler degrades
        # in clown voice instead of raising (§7).
        handler = self.registry.handler_for(verb) \
            if self.registry is not None else None
        if handler is None:
            handler = getattr(self, "_verb_" + verb.replace(".", "_"),
                              None)
        self.store.log_event("verb", f"{verb} u={ctx.user_id} "
                                     f"c={ctx.channel_id}")
        heavy = tcommand.heavy if tcommand is not None else \
            verb in ("dl", "chainsaw", "art", "toilet")
        if heavy and not ctx.exempt:
            if self._inflight.get(ctx.user_id, 0) >= 3:
                return Reply(f"{ctx.user_name}: 3 heavy jobs already "
                             "running — wait for one to land.",
                             ephemeral=True)
            self._inflight[ctx.user_id] = \
                self._inflight.get(ctx.user_id, 0) + 1
        try:
            if handler is not None:
                if verb in ("arith", "arith.encode") and \
                        handler == getattr(
                            self, "_verb_" + verb.replace(".", "_"),
                            None):
                    return handler(ctx, params,
                                   force_global=force_global)
                return handler(ctx, params)
            return self.invoke_toy(ctx, verb, params)
        finally:
            if heavy and not ctx.exempt:
                self._inflight[ctx.user_id] -= 1

    def invoke_toy(self, ctx, verb, params):
        """router invoke for a registered toy with no in-process
        handler: service toys over the generic hmac protocol
        (§4.2), everything else toy-down degradation. declared
        errors pass through verbatim ephemeral; down/timeout/
        malformed render clown voice, never raw exception text
        (§7). cooldown was already enforced by run_verb before
        dispatch, so a failure here leaves it standing."""
        tcommand = self.registry.resolve(verb) \
            if self.registry is not None else None
        if tcommand is None:
            # no registry (bare engine): service verbs degrade in
            # clown voice instead of raising (§7)
            return Reply(registry_mod.clown_voice_down(
                verb, self._excuse(ctx, verb)), ephemeral=True)
        toy = self.registry.toys[tcommand.toy_id]
        if toy.kind != "service":
            self.store.log_event(
                "toy-down", f"toy={toy.id} verb={verb} class=down "
                            "detail=no in-process handler")
            return Reply(registry_mod.clown_voice_down(
                toy.id, self._excuse(ctx, verb)), ephemeral=True)
        client = registry_mod.ToyClient.from_toy(
            toy, environ=self.toy_environ,
            transport=self.toy_transport)
        try:
            envelope = client.invoke(verb, params, ctx)
        except registry_mod.ToyDeclaredError as exc:
            self.store.log_event(
                "toy-declared", f"toy={toy.id} verb={verb} "
                                f"error={exc}")
            return Reply(f"{ctx.user_name}: {exc}", ephemeral=True)
        except registry_mod.ToyDownError as exc:
            self.store.log_event(
                "toy-down", f"toy={toy.id} verb={verb} "
                            f"class={exc.failure_class} "
                            f"detail={exc.detail}")
            return Reply(registry_mod.clown_voice_down(
                toy.id, self._excuse(ctx, verb)), ephemeral=True)
        return registry_mod.envelope_to_reply(envelope)

    def _verb_cooldown(self, ctx, _params):
        rows = [r for r in self.store.cooldown_overrides_all()
                if (r["scope"] == "user"
                    and r["subject"] == str(ctx.user_id))
                or (r["scope"] == "channel"
                    and r["subject"] == str(ctx.channel_id))]
        if ctx.exempt:
            head = "you're admin/owner: 0 cooldown everywhere."
        elif rows:
            head = "your cooldown overrides:"
        else:
            head = "no cooldown overrides for you — spec defaults apply."
        lines = [head] + [
            f"  {'you' if r['scope'] == 'user' else 'this channel'} "
            f"{r['verb'] or 'all verbs'}: {r['seconds']:.0f}s"
            for r in rows]
        lines.append("backstop for everyone non-admin: 600 mu "
                     "commands/hour, 3 concurrent heavy jobs.")
        return Reply("\n".join(lines), ephemeral=True)

    # -- np alias (§5: silence = None reply, nothing posted) ----------
    def _verb_np(self, ctx, params):
        line = np_mod.np_line(link=False)
        return Reply(line) if line else None

    def _verb_np_link(self, ctx, params):
        line = np_mod.np_line(link=True)
        return Reply(line) if line else None

    # -- markov / chainsaw -------------------------------------------
    def _verb_markov(self, ctx, params):
        length = params.get("length")
        seed = params.get("seed")
        text, err = self.markov.generate(length=length, seed=seed)
        if err == "empty":
            return Reply("markov database is empty! talk to me first or "
                         "chainsaw a URL.")
        if err:
            return Reply(f"{self._excuse(ctx, ':markov')} (nurga wtf i just "
                         f"couldn't find anything for {err[1]}, me brane "
                         "too smole)")
        return Reply(text[:1900])

    def _verb_markov_stats(self, ctx, _params):
        stats = self.store.markov_stats()
        lines = [f"markov: {stats['heads']} heads, {stats['tails']} tails"]
        for source, row in stats["by_source"].items():
            lines.append(
                f"  {source}: heads={row['heads']} edges={row['edges']} "
                f"tails={row['tails']} messages={row['messages']}")
        discord = stats["by_source"]["discord"]
        if discord["first_trained_at"]:
            lines.append("  discord training since "
                         + time.strftime("%Y-%m-%d",
                                         time.localtime(
                                             discord["first_trained_at"])))
        return Reply("\n".join(lines))

    def _verb_chainsaw(self, ctx, params):
        url = (params.get("url") or "").split()[0] \
            if (params.get("url") or "").split() else ""
        if not url:
            return Reply(f"{ctx.user_name}: usage: :chainsaw <url>")
        try:
            lines = self.fetcher(url)
        except chainsaw_mod.ChainsawError:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':chainsaw')} "
                         "(that URL you provided was SUS AF bruh)")
        trained = 0
        words_total = 0
        for line in lines:
            words = markov_mod.trainable(line)
            if words:
                self.store.markov_train_words(words, source="chainsaw")
                trained += 1
                words_total += len(words)
        self.store.log_event("chainsaw",
                             f"u={ctx.user_id} lines={trained}")
        return Reply(f"{ctx.user_name}: chainsaw engaged on {url} ... "
                     f"{self._success(ctx, ':chainsaw')} "
                     f"(CHAINSAW SUCCESSFUL! {trained} lines, "
                     f"{words_total} words, labeled chainsaw)")

    # -- arith ---------------------------------------------------------
    def _arith_scope(self, ctx, args):
        return f"discord:{ctx.channel_id}"

    def _arith_model_with_fallback(self, ctx, force_global=False):
        if force_global:
            return self.store.arith_model("discord:global"), True
        model = self.store.arith_model(self._arith_scope(ctx, ""))
        if model.empty:
            global_model = self.store.arith_model("discord:global")
            if not global_model.empty:
                return global_model, True
        return model, False

    def _verb_arith(self, ctx, params, force_global=False):
        raw = params.get("number") or ""
        num = raw.split()[0] if raw.split() else ""
        value = arith_mod.parse_unit_number(num)
        if value is None:
            return Reply(f"{ctx.user_name}: give a number in [0.0, 1.0), "
                         "fraction like 3/7, or non-negative integer like 42")
        model, used_global = self._arith_model_with_fallback(ctx, force_global)
        if model.empty:
            return Reply(f"{ctx.user_name}: lexicon is empty "
                         "(need observed channel traffic first)")
        text = model.decode(value)
        label = " [global]" if used_global else ""
        return Reply(f"{ctx.user_name}: {text!r}{label} "
                     f"(x={arith_mod.display_unit_number(num)})")

    def _verb_arith_encode(self, ctx, params, force_global=False):
        tokens = arith_mod.normalize(params.get("text") or "")
        if not tokens:
            return Reply(f"{ctx.user_name}: nothing alphanumeric/space "
                         "to encode")
        if len(tokens) > arith_mod.MAX_DECODE_LEN:
            return Reply(f"{ctx.user_name}: cannot encode: {len(tokens)} "
                         f"chars is over the {arith_mod.MAX_DECODE_LEN}-char "
                         "decode limit; it could never round-trip")
        model, used_global = self._arith_model_with_fallback(ctx, force_global)
        if model.empty:
            return Reply(f"{ctx.user_name}: lexicon is empty "
                         "(need observed channel traffic first)")
        try:
            encoded = model.encode_decimal_str(tokens)
        except ValueError as exc:
            return Reply(f"{ctx.user_name}: cannot encode: {exc}")
        label = " [global]" if used_global else ""
        return Reply(f"{ctx.user_name}: {encoded}{label}")

    def _verb_arith_stats(self, ctx, _params):
        scope = self._arith_scope(ctx, "")
        stats = self.store.arith_stats(scope)
        local, glob, seed = stats["local"], stats["global"], stats["seed_global"]
        split = " · ".join(
            f"{source}: messages={row['messages']} edges={row['edges']}"
            for source, row in stats["by_source"].items())
        return Reply(
            f"{ctx.user_name}: scope={scope} | messages={local['messages']} "
            f"| transitions={local['transitions']} | global: "
            f"messages={glob['messages']}, transitions={glob['transitions']} "
            f"| seed: messages={seed['messages']}, "
            f"transitions={seed['transitions']}\n  source split: {split}")

    def _verb_arith_clear(self, ctx, params):
        scope = self._arith_scope(ctx, "")
        now = time.time()
        pending = self._arith_clear_pending.get(ctx.user_id)
        if params.get("confirm") == "confirm" and pending and pending[0] == scope \
                and pending[1] > now:
            del self._arith_clear_pending[ctx.user_id]
            cleared = self.store.arith_clear_discord(scope)
            return Reply(f"{ctx.user_name}: cleared discord arith lexicon "
                         f"for {scope} ({cleared} edges; seed rows "
                         "untouched)")
        self._arith_clear_pending[ctx.user_id] = (scope, now + 60)
        return Reply(f"{ctx.user_name}: that clears this channel's discord "
                     "lexicon (seed stays). `:arith.clear confirm` within "
                     "60s to do it.")

    def _verb_arith_global_clear(self, ctx, params):
        scope = "discord:global"
        now = time.time()
        pending = self._arith_clear_pending.get(ctx.user_id)
        if params.get("confirm") == "confirm" and pending \
                and pending[0] == scope and pending[1] > now:
            del self._arith_clear_pending[ctx.user_id]
            cleared = self.store.arith_clear_discord(scope)
            return Reply(f"{ctx.user_name}: cleared global discord "
                         f"arith lexicon ({cleared} edges; seed rows "
                         "untouched)")
        self._arith_clear_pending[ctx.user_id] = (scope, now + 60)
        return Reply(f"{ctx.user_name}: that clears the global discord "
                     "lexicon (seed stays). `:arith.global.clear "
                     "confirm` within 60s to do it.")

    # -- flavor --------------------------------------------------------
    def _verb_excuse(self, ctx, _params):
        return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':excuse')}")

    def _verb_success(self, ctx, _params):
        return Reply(f"{ctx.user_name}: {self._success(ctx, ':success')}")

    def _flavor_add(self, ctx, kind, text):
        error = flavor_mod.validate_add(text)
        if error:
            return Reply(f"{ctx.user_name}: {error}", ephemeral=True)
        if not ctx.exempt and \
                not self.store.flavor_add_allowance(ctx.user_id):
            return Reply(f"{ctx.user_name}: flavor add limit hit "
                         "(10/day).", ephemeral=True)
        inserted = self.store.flavor_add(kind, text.strip(),
                                         added_by=str(ctx.user_id))
        if inserted:
            return Reply(f"{ctx.user_name}: "
                         f"{self._success(ctx, f':{kind}.add')}")
        return Reply(f"{ctx.user_name}: "
                     f"{self._excuse(ctx, f':{kind}.add')} "
                     "(already in the db)")

    def _verb_excuse_add(self, ctx, params):
        return self._flavor_add(ctx, "excuse", params.get("text") or "")

    def _verb_success_add(self, ctx, params):
        return self._flavor_add(ctx, "success", params.get("text") or "")

    # -- small verbs ---------------------------------------------------
    def _verb_barf(self, ctx, params):
        user = params.get("user")
        target = (user.get("name") if isinstance(user, dict)
                  else (user or "").strip()) or ctx.user_name
        target = re.sub(r"<@!?(\d+)>", r"@\1", target)
        return Reply(f"*barfs on {target}*")

    def _verb_helo(self, ctx, _params):
        return Reply(f"helo {ctx.user_name}")

    def _verb_github(self, ctx, _params):
        return Reply(GITHUB_LINE)

    def _verb_fortune(self, ctx, _params):
        text = unixfun.fortune(rng=self.rng)
        if text is None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':fortune')}")
        return Reply(text)

    def _verb_cowsay(self, ctx, params):
        args = params.get("text") or ""
        if not args:
            return Reply(f"{ctx.user_name}: usage: :cowsay <text>")
        if len(args) > 200:
            return Reply(f"{ctx.user_name}: 200 characters max for the cow.")
        return Reply("```\n" + unixfun.cowsay(args) + "\n```")

    def _verb_score(self, ctx, params):
        target_id, target_name = ctx.user_id, ctx.user_name
        user = params.get("user")
        if isinstance(user, dict):
            target_id, target_name = user["id"], user["name"]
            args = ""
        else:
            args = (user or "").strip()
        if args:
            mention = re.fullmatch(r"<@!?(\d+)>", args.strip())
            if mention:
                target_id = int(mention.group(1))
                target_name = args.strip()
            elif ctx.resolve_user:
                resolved = ctx.resolve_user(args.strip())
                if not resolved:
                    return Reply(f"{ctx.user_name}: don't know a member "
                                 f"named {args.strip()!r} — mention them.")
                target_id, target_name = resolved
            else:
                return Reply(f"{ctx.user_name}: mention who: :score @user")
        result = self.store.karma_score(target_id)
        return Reply(f"{target_name}: score {result['score']} "
                     f"({result['voters']} voter(s); `name++` / "
                     "`name--` to vote)")

    def _verb_url(self, ctx, _params):
        row = self.store.url_random(rng=self.rng)
        if row is None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':url')} "
                         "(no urls recorded yet — post one in a "
                         "public channel)")
        return Reply(f"{row['url']} (seen in <#{row['channel_id']}>, "
                     f"{row['seen_count']}x)")

    def _url_find(self, ctx, params):
        """URLThief url_find: query substring (case-insensitive)
        or /regex/[i]; <=5 inline, else first 5 + full list as
        file (irc pastebin equivalent)."""
        query = (params.get("query") or "").strip()
        rows, total = self.store.url_find("", limit=100000)
        urls = []
        seen = set()
        for row in rows:
            if row["url"] not in seen:
                seen.add(row["url"])
                urls.append(row["url"])
        if query:
            match = re.fullmatch(r"/(.+)/([iI])?", query)
            try:
                if match:
                    pattern = re.compile(
                        match.group(1),
                        re.IGNORECASE if match.group(2) else 0)
                else:
                    pattern = re.compile(re.escape(query),
                                         re.IGNORECASE)
            except re.error:
                pattern = re.compile(re.escape(query), re.IGNORECASE)
            urls = [u for u in urls if pattern.search(u)]
        if not urls:
            return Reply(
                f"{ctx.user_name}: {self._excuse(ctx, ':url.find')} "
                f"(couldn't find anything matching '{query}')")
        if len(urls) <= 5:
            return Reply(
                f"{ctx.user_name}: {len(urls)} result(s) found for "
                f"'{query}': " + ", ".join(urls))
        return Reply(
            f"{ctx.user_name}: {len(urls)} results found for "
            f"'{query}'! first 5: " + ", ".join(urls[:5])
            + "\nfor the rest, see attached",
            file_bytes="\n".join(urls).encode(),
            file_name="mu-urls.txt")

    def _verb_url_find(self, ctx, params):
        return self._url_find(ctx, params)

    def _verb_url_list(self, ctx, params):
        return self._url_find(ctx, params)

    def _verb_say(self, ctx, params):
        # Say.rb same-channel echo only; cross-channel :say #chan
        # is an impersonation surface and stays out of mu.
        # surface sends with allowed_mentions=none, so mentions
        # in the text cannot ping.
        text = (params.get("text") or "").strip()
        if re.match(r"^#\S+\s", text):
            return Reply(f"{ctx.user_name}: :say is same-channel "
                         "only in mu.", ephemeral=True)
        return Reply(text[:1900])

    # -- music read side (Music.rb; control stays operator) -----
    def _verb_music(self, ctx, _params):
        return Reply(music_mod.help_line(ctx.user_name))

    def _verb_music_help(self, ctx, _params):
        return Reply(music_mod.help_line(ctx.user_name))

    def _verb_music_now(self, ctx, _params):
        return Reply(music_mod.format_now(music_mod.fetch_now(),
                                          False))

    def _verb_music_np(self, ctx, _params):
        return Reply(music_mod.format_now(music_mod.fetch_now(),
                                          True))

    def _verb_music_search(self, ctx, params):
        return Reply(music_mod.search_line(
            (params.get("query") or "").strip()))

    def _verb_music_playlists(self, ctx, _params):
        return Reply(music_mod.playlists_line())

    def _verb_music_pls(self, ctx, _params):
        return Reply(music_mod.pls_line())

    def _verb_music_lyrics(self, ctx, _params):
        return Reply(music_mod.lyrics_line())

    def _verb_ignore(self, ctx, _params):
        self.store.set_opt_out(ctx.user_id, True)
        return Reply(f"{ctx.user_name}: noted — your public messages "
                     "won't train mu from now on. counts already folded "
                     "in can't be unmixed. `mu unignore me` reverses it.",
                     ephemeral=True)

    def _verb_unignore(self, ctx, _params):
        self.store.set_opt_out(ctx.user_id, False)
        return Reply(f"{ctx.user_name}: noted — your public messages "
                     "train mu again.", ephemeral=True)

    # -- toilet ---------------------------------------------------------
    def _verb_toilet(self, ctx, params):
        text = (params.get("text") or "").strip()
        font = params.get("font")
        filters = list(params.get("filter") or [])
        fmt = params.get("format") or "png"
        if not text:
            return Reply(f"{ctx.user_name}: usage: :toilet [-f font|-r] "
                         "[-F filter]... <text> (:toilet.filters lists "
                         "filters/palettes)")
        unknown = [f for f in filters if not toilet_mod.known_filter(f)]
        if unknown:
            return Reply(f"{ctx.user_name}: unknown filter(s): "
                         f"{', '.join(unknown)} (known: "
                         f"{', '.join(toilet_mod.available_filters())})")
        is_random = params.get("random") == "random" or \
            (font or "").lower() in ("random", "rnd")
        if is_random:
            fonts = self.toilet.available_fonts()
            font = self.rng.choice(fonts) if fonts else "standard"
        if not filters and font is None:
            filters = ["rainbow"]
        font = font or "standard"
        try:
            rows = self.toilet.render(text, font_name=font,
                                      filters=filters, rng=self.rng)
        except ValueError as exc:
            return Reply(f"{ctx.user_name}: {exc}")
        # crop blank edge rows for a tight banner
        while rows and not art_mod.strip_codes(rows[0]).strip():
            rows.pop(0)
        while rows and not art_mod.strip_codes(rows[-1]).strip():
            rows.pop()
        body = "\n".join(rows)
        if fmt == "code":
            header = f"[font: {font}]\n" if is_random else ""
            fenced = f"{header}```ansi\n{body}\n```"
            if len(fenced) > 1900:
                return Reply(
                    f"{ctx.user_name}: {self._excuse(ctx, ':toilet')} "
                    f"(banner is {len(body)} chars, over the 1900 "
                    "discord cap — try format:png or shorter text)")
            return Reply(fenced)
        # png by default (oz dec 14 14:24): same render pipeline +
        # cache as ansi art, color filters preserved in the image
        caption = f"toilet · font {font}"
        if filters:
            caption += " · filter " + ", ".join(filters)
        try:
            png, scaled = art_mod.render_png(body, cache_dir=self.cache_dir)
        except ValueError as exc:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':toilet')} "
                         f"({exc}; try format:code or shorter text)")
        if scaled:
            caption += " · scaled down to fit"
        return Reply(caption, file_bytes=png, file_name="toilet.png")

    def _verb_toilet_fonts(self, ctx, params):
        fonts = self.toilet.available_fonts()
        if not fonts:
            return Reply(f"{ctx.user_name}: no toilet/figlet fonts found.")
        query = (params.get("query") or "").strip()
        if query:
            match = re.match(r"^/(.+)/([iI])?$", query)
            if match:
                try:
                    pattern = re.compile(
                        match.group(1),
                        re.IGNORECASE if match.group(2) else 0)
                except re.error:
                    pattern = re.compile(re.escape(query), re.IGNORECASE)
            else:
                pattern = re.compile(re.escape(query), re.IGNORECASE)
            matched = [f for f in fonts if pattern.search(f)]
            if not matched:
                return Reply(f"{ctx.user_name}: no fonts matched '{query}'.")
            if len(matched) <= 15:
                return Reply(f"{ctx.user_name}: {len(matched)} font(s) "
                             f"matched '{query}': " + ", ".join(matched))
            return Reply(
                f"{ctx.user_name}: {len(matched)} fonts matched! first 15: "
                + ", ".join(matched[:15]),
                file_bytes="\n".join(matched).encode(),
                file_name="toilet-fonts.txt")
        sample = sorted(self.rng.sample(fonts, min(15, len(fonts))))
        return Reply(
            f"{ctx.user_name}: {len(fonts)} fonts available! 15 random "
            "picks: " + ", ".join(sample)
            + "\nusage: :toilet [-f font|-r] [-F filter]... <text>",
            file_bytes="\n".join(fonts).encode(),
            file_name="toilet-fonts.txt")

    def _verb_toilet_filters(self, ctx, _params):
        transforms = sorted(n for n, s in toilet_mod.FILTERS.items()
                            if s == "transform")
        decorate = sorted(n for n, s in toilet_mod.FILTERS.items()
                          if s == "decorate")
        return Reply(
            f"{ctx.user_name}: filters: "
            f"{', '.join(transforms + decorate)} "
            "(args after a colon, e.g. -F glitch:6)\n"
            f"palettes: {', '.join(toilet_mod.available_palettes())} "
            "(modes: -F neon:line, :diag, :wide; default column)")

    # -- art -------------------------------------------------------------
    def _art_piece(self, name):
        """capture first (discord), then seed archive."""
        capture = self.store.art_capture_get(name)
        if capture:
            return capture
        if self.art_db:
            return self.art_db.get(name)
        return None

    def _verb_art(self, ctx, params):
        fmt = params.get("format") or "png"
        name = (params.get("name") or "").strip()
        hidden = self.store.art_hidden_names()
        if not name:
            candidates = []
            if self.art_db:
                candidates = [n for n in self.art_db.names()
                              if n.lower() not in hidden]
            captures = [c["name"] for c in self.store.art_capture_names()
                        if c["name"].lower() not in hidden]
            pool = candidates + captures
            if not pool:
                return Reply(f"{ctx.user_name}: no art available "
                             "(archive not installed)")
            name = self.rng.choice(pool)
        piece = self._art_piece(name)
        if piece is None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art')} "
                         f"({name} does not appear to EXIST smfh lern2type)")
        try:
            text = art_mod.piece_text(piece)
        except Exception:  # noqa: BLE001
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art')} "
                         "(THERE WAS A FUCKIN ERROR OR SOME SHIT IDK)")
        caption = (f"{piece['name']} · {piece.get('source', 'tcpbot-seed')} "
                   f"· /mu art info {piece['name']}")
        plain = art_mod.strip_codes(text)
        if fmt == "code":
            body = plain
            marker = ""
            if art_mod.has_color(text):
                marker = "\n[color stripped for code format]"
            if len(body) > 1800:
                body = body[:1800]
                marker += "\n[truncated for discord]"
            return Reply(f"{caption}\n```\n{body}\n```{marker}")
        try:
            png, scaled = art_mod.render_png(text, cache_dir=self.cache_dir)
        except ValueError as exc:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art')} "
                         f"({exc}; try format:code)")
        if scaled:
            caption += " · scaled down to fit"
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", piece["name"]) + ".png"
        return Reply(caption, file_bytes=png, file_name=safe_name)

    def _verb_art_search(self, ctx, params):
        args = params.get("query") or ""
        hidden = self.store.art_hidden_names()
        seed_names = self.art_db.search(args, hidden=hidden) \
            if self.art_db else []
        capture_names = [c["name"] for c in self.store.art_capture_names()
                         if c["name"].lower() not in hidden
                         and (not args or args.lower().strip("/")
                              in c["name"].lower())]
        names = seed_names + capture_names
        if not names:
            return Reply(f"{ctx.user_name}: no art files matched '{args}'.")
        if len(names) <= 15:
            return Reply(f"{ctx.user_name}: {len(names)} result(s) found: "
                         + ", ".join(names))
        return Reply(f"{ctx.user_name}: {len(names)} results found! "
                     "first 15: " + ", ".join(names[:15])
                     + f"\n(plus {len(names) - 15} more — narrow the search)",
                     file_bytes="\n".join(names).encode(),
                     file_name="art-names.txt")

    def _verb_art_info(self, ctx, params):
        name = (params.get("name") or "").strip()
        if not name:
            return Reply(f"{ctx.user_name}: usage: :art.info <name>")
        piece = self._art_piece(name)
        if piece is None:
            return Reply(f"{ctx.user_name}: art file '{name}' not found.")
        if piece.get("source") == "discord":
            saved = time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.gmtime(piece["created_at"])) if piece.get("created_at") \
                else "unknown"
            return Reply(
                f"{ctx.user_name}: [artism] '{piece['name']}' | author: "
                f"{piece.get('author_name') or 'unknown'} | saved: {saved} "
                f"| length: {piece.get('lines')} lines | source: discord "
                "capture")
        author = piece.get("author") or "legacy / imported"
        saved = piece.get("created_at") or "initial import"
        lines = f"{piece['lines']} lines" if piece.get("lines") else "unmeasured"
        size = f"{piece.get('size')} bytes"
        hash_short = (piece.get("hash") or "unknown")[:10]
        return Reply(
            f"{ctx.user_name}: [artism] '{piece['name']}' | author: {author} "
            f"| saved: {saved} | length: {lines} | size: {size} | "
            f"sha: {hash_short} | source: tcpbot-seed")

    def _verb_art_mine(self, ctx, _params):
        return self._art_user_list(ctx, ctx.user_name,
                                   author_id=ctx.user_id)

    def _verb_art_user(self, ctx, params):
        target = (params.get("nick") or "").strip() or ctx.user_name
        return self._art_user_list(ctx, target, author_name=target)

    def _art_user_list(self, ctx, target, author_id=None, author_name=None):
        captures = self.store.art_capture_names(author_id=author_id,
                                                author_name=author_name)
        seed = self.art_db.by_author(target) if self.art_db else []
        items = [f"{c['name']} ({c['lines']} lines)" for c in captures]
        items += [s["name"] for s in seed]
        if not items:
            return Reply(f"{ctx.user_name}: no art found saved by "
                         f"'{target}'.")
        if len(items) <= 15:
            return Reply(f"{ctx.user_name}: art saved by '{target}' "
                         f"({len(items)}): " + ", ".join(items))
        return Reply(f"{ctx.user_name}: '{target}' saved {len(items)} art "
                     "pieces! first 15: " + ", ".join(items[:15]),
                     file_bytes="\n".join(items).encode(),
                     file_name="art-names.txt")

    def _verb_art_listen(self, ctx, params):
        name = (params.get("name") or "").strip().strip("()[]<>")
        if not name or len(name) > 100 or any(c.isspace() for c in name):
            return Reply(f"{ctx.user_name}: please specify a valid name "
                         "for the art file (e.g. :art.listen myart)")
        if self._art_piece(name) is not None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art.listen')} "
                         f"('{name}' already exists — pick another name, "
                         "captures never overwrite)")
        self.capture_sessions[ctx.user_id] = {
            "name": name, "channel_id": ctx.channel_id, "lines": [],
            "started": time.time()}
        return Reply(f"{ctx.user_name}: [artism] now listening for "
                     f"'{name}'. paste your art now (your messages only, "
                     "this channel). send :art.done when finished or "
                     ":art.cancel to abort. (10min timeout)")

    def capture_message(self, ctx, text):
        """collect a capturer's message; True if consumed."""
        session = self.capture_sessions.get(ctx.user_id)
        if not session:
            return False
        if time.time() - session["started"] > 600:
            del self.capture_sessions[ctx.user_id]
            return False
        if ctx.channel_id != session["channel_id"]:
            return False
        if re.match(r"^:(art\.(done|cancel|abort|status|listen|capture))",
                    text.strip()):
            return False
        # strip one layer of code fence if the paste was fenced
        body = text
        fence = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", body, re.S)
        if fence:
            body = fence.group(1)
        session["lines"].append(body)
        return True

    def _verb_art_done(self, ctx, _params):
        session = self.capture_sessions.pop(ctx.user_id, None)
        if not session:
            return Reply(f"{ctx.user_name}: you are not currently in an "
                         ":art.listen session. start one with "
                         ":art.listen <name>.")
        if not session["lines"]:
            return Reply(f"{ctx.user_name}: no lines were captured for "
                         f"'{session['name']}'. session aborted.")
        content = "\n".join(session["lines"])
        if len(content.encode()) > art_mod.MAX_SOURCE_BYTES:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art.done')} "
                         "(capture over the 256kb render guard; not saved)")
        saved = self.store.art_capture_save(session["name"], content,
                                            ctx.user_id, ctx.user_name)
        if not saved:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':art.done')} "
                         f"('{session['name']}' already exists — rename "
                         "and re-capture)")
        line_count = content.count("\n") + 1
        return Reply(f"{ctx.user_name}: successfully saved "
                     f"'{session['name']}' ({line_count} lines, "
                     f"{len(content.encode())} bytes) with provenance "
                     f"author '{ctx.user_name}'! source: discord")

    def _verb_art_cancel(self, ctx, _params):
        session = self.capture_sessions.pop(ctx.user_id, None)
        if not session:
            return Reply(f"{ctx.user_name}: you have no active "
                         ":art.listen session.")
        return Reply(f"{ctx.user_name}: cancelled art capture for "
                     f"'{session['name']}' ({len(session['lines'])} "
                     "messages discarded).")

    def _verb_art_status(self, ctx, _params):
        session = self.capture_sessions.get(ctx.user_id)
        if not session:
            return Reply(f"{ctx.user_name}: no active :art.listen session.")
        elapsed = int(time.time() - session["started"])
        return Reply(f"{ctx.user_name}: active capture for "
                     f"'{session['name']}' - {len(session['lines'])} "
                     f"messages captured ({elapsed}s elapsed). send "
                     ":art.done to save.")

    # -- help / commands / plug (Help.rb + PlugTool.rb, oz
    # 2026-12-28 semantics: :commands all, :commands <cmd>
    # subcommands, :help <cmd[.sub]> help text, bare :help
    # "help with what?" + primer) --------------------------------
    def _help_entries(self, keyword_only=False):
        """merged verb entries for discovery: registry first
        (toy verbs included), command-table fallback. aliases
        ride on their canonical entry, not as separate rows."""
        entries = []
        if self.registry is not None:
            for tcommand in self.registry.commands():
                if keyword_only and not tcommand.keyword:
                    continue
                command = tcommand.command
                entries.append({
                    "name": tcommand.name,
                    "line": f":{command.usage[1:]} - {command.desc}"
                    if tcommand.keyword else
                    f"{tcommand.slash_display} - {command.desc}",
                    "desc": command.desc,
                    "aliases": list(tcommand.aliases),
                    "toy": tcommand.toy_id,
                    "keyword": tcommand.keyword,
                    "slash": tcommand.slash_display,
                    "command": command})
        else:
            for command in command_table.COMMANDS:
                entries.append({
                    "name": command.name,
                    "line": f":{command.usage[1:]} - {command.desc}",
                    "desc": command.desc,
                    "aliases": list(command.aliases),
                    "toy": "clown-core", "keyword": True,
                    "slash": ("/mu " + " ".join(command.slash_path)
                              if command.slash_path else None),
                    "command": command})
        for name, line in helptext.PASSIVE_ENTRIES:
            entries.append({"name": name, "line": line,
                            "desc": line.split(" - ", 1)[-1],
                            "aliases": [], "toy": "clown-core",
                            "keyword": False, "slash": None,
                            "command": None})
        return entries

    def _entry_for(self, entries, name):
        for entry in entries:
            if entry["name"] == name or name in entry["aliases"]:
                return entry
        return None

    def _help_text_for(self, entry, entries):
        lines = [entry["line"]]
        command = entry["command"]
        if entry["slash"]:
            lines.append(f"slash: `{entry['slash']}`")
        if entry["aliases"]:
            lines.append("aliases: " + ", ".join(
                f":{a}" for a in entry["aliases"]))
        if command is not None:
            for param in command.params:
                bits = [param.name]
                if param.choices:
                    bits.append("choices=" + "|".join(param.choices))
                if param.help:
                    bits.append(param.help)
                lines.append("  " + " · ".join(bits))
        children = helptext.direct_subcommands(
            [e["name"] for e in entries], entry["name"])
        if children:
            lines.append(
                f"subcommands: {', '.join(children)} | "
                f"use :help {entry['name']} <subcmd>")
        return "\n".join(lines)

    def _verb_help(self, ctx, params):
        topic = (params.get("verb") or "").strip()
        if not topic:
            return Reply(helptext.primer(ctx.user_name))
        entries = self._help_entries()
        names = [e["name"] for e in entries]
        raw_target = topic.lstrip(":")
        dot_target = re.sub(r"\s+", ".", raw_target).lower()
        # 1. exact (dot or space form), alias-aware
        entry = self._entry_for(entries, dot_target) \
            or self._entry_for(entries, raw_target.lower())
        if entry is not None:
            return Reply(self._help_text_for(entry, entries))
        # 2. namespace / prefix match
        matched = [e for e in entries
                   if e["name"] == dot_target
                   or e["name"].startswith(dot_target + ".")
                   or e["name"].startswith(dot_target + "-")]
        # 3. keyword search in names + descriptions
        if not matched:
            needle = raw_target.lower()
            matched = [e for e in entries
                       if needle in e["name"].lower()
                       or needle in e["line"].lower()]
        if not matched:
            suggestions = helptext.fuzzy_matches(dot_target, names)
            if not suggestions:
                return Reply(
                    f"{ctx.user_name}: no help found for '{topic}'. "
                    "try :commands to see all commands.")
            by_name = {e["name"]: e for e in entries}
            sigs = " | ".join(helptext.signature(by_name[s])
                               for s in suggestions)
            return Reply(
                f"{ctx.user_name}: no help found for '{topic}'. "
                f"did you mean: {sigs}")
        if len(matched) == 1:
            return Reply(self._help_text_for(matched[0], entries))
        if len(matched) <= 6:
            return Reply("\n".join(e["line"] for e in matched))
        listed = ", ".join(f":{e['name']}" for e in matched)
        return Reply(
            f"{ctx.user_name}: {len(matched)} commands for "
            f"'{raw_target}': {listed}\n"
            "use :help <specific_cmd> for details.")

    def _commands_reply(self, ctx, target):
        entries = self._help_entries()
        names = [e["name"] for e in entries]
        target = (target or "").strip().lstrip(":").lower()
        target = re.sub(r"\s+", ".", target)
        if not target:
            # oz: :commands lists all commands (irc PlugTool
            # lists top-level only — divergence noted, oz wins).
            # canonical names, * = has subcommands, slash-only
            # verbs shown as their slash path.
            display = []
            for entry in sorted(entries, key=lambda e: e["name"]):
                if entry["name"] in helptext.KNOWN_ALIASES:
                    continue
                label = f":{entry['name']}" if entry["keyword"] \
                    or entry["command"] is None \
                    else entry["slash"]
                if helptext.direct_subcommands(names, entry["name"]):
                    label += "*"
                display.append(label)
            lines = [f"{ctx.user_name}: commands "
                     "(* has subcommands):"]
            lines += ["  " + chunk
                      for chunk in helptext.chunk_items(display)]
            lines.append(
                "send :commands <cmd> (e.g. :commands art) to view "
                "subcommands, or :help <cmd> for usage.")
            return Reply("\n".join(lines)[:1900])
        if target in ("aliases", "alias"):
            alias_names = sorted(
                {a for e in entries for a in e["aliases"]})
            formatted = [a if not a[0].isalnum() else f":{a}"
                         for a in alias_names]
            return Reply(
                f"{ctx.user_name}: legacy command aliases "
                f"({len(formatted)}): " + " ".join(formatted))
        # subcommands under target (PlugTool pluginfo step 1,
        # incl. unambiguous child-branch and toilet special case)
        matching = [n for n in names
                    if n.lower().startswith(target + ".")]
        if not matching and "." not in target:
            branches = [n for n in names
                        if f".{target}." in n.lower()]
            if branches:
                first = branches[0].lower()
                idx = first.index(f".{target}.")
                target = first[:idx + len(target) + 1]
                matching = [n for n in names
                            if n.lower().startswith(target + ".")]
        if target == "toilet":
            matching += [n for n in names
                         if n.startswith("unix.toilet.")
                         or n.startswith("toilet.")]
        matching = sorted(set(matching))
        if matching:
            immediate = {}
            for name in matching:
                remainder = name[len(target) + 1:]
                word = remainder.split(".")[0].lower()
                has_children = "." in remainder or any(
                    other.lower().startswith(f"{target}.{word}.")
                    for other in matching)
                immediate[word] = immediate.get(word, False) \
                    or has_children
            items = [f"{w}*" if immediate[w] else w
                     for w in sorted(immediate)]
            lines = [f"{ctx.user_name}: subcommands for :{target}:"]
            lines += ["  " + chunk
                      for chunk in helptext.chunk_items(items)]
            return Reply("\n".join(lines))
        # standalone command
        entry = self._entry_for(entries, target)
        if entry is not None:
            return Reply(
                f"{ctx.user_name}: :{target} is a standalone "
                "command with no subcommands.\n"
                f"  {entry['line']}")
        # plugin (toy id or irc plugin name)
        plugin_entries = self._plugin_entries(entries, target)
        if plugin_entries is not None:
            formatted = sorted(f":{e['name']}"
                               for e in plugin_entries)
            return Reply(
                f"{ctx.user_name}: commands registered by plugin "
                f"{target} ({len(formatted)}): "
                + " ".join(formatted))
        return Reply(
            f"{ctx.user_name}: no command, root, or plugin found "
            f"matching '{target}'. send :commands for the list.")

    def _plugin_entries(self, entries, target):
        toy_ids = {e["toy"] for e in entries}
        if target in toy_ids:
            return [e for e in entries if e["toy"] == target]
        roots = helptext.PLUGIN_ROOTS.get(target)
        if roots is None:
            return None
        return [e for e in entries
                if any(e["name"] == r
                       or e["name"].startswith(r + ".")
                       or r in e["aliases"] for r in roots)]

    def _verb_commands(self, ctx, params):
        return self._commands_reply(ctx, params.get("target"))

    def _verb_plug_commands(self, ctx, params):
        return self._commands_reply(ctx, params.get("target"))

    def _verb_command(self, ctx, _params):
        # PlugTool literal :command — deliberately fail, excuse
        return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':command')}")

    def _plug_list(self, ctx, opt):
        if self.registry is not None:
            enabled = sorted(t.id for t in self.registry.toys.values())
            disabled = sorted(
                str(source).rsplit("/", 1)[-1].removesuffix(".json")
                for source, _reason in self.registry.refused)
        else:
            enabled, disabled = ["clown-core"], []
        if opt == "enabled":
            plugins = enabled
        elif opt == "disabled":
            plugins = disabled
        else:
            plugins = sorted(set(enabled) | set(disabled))
        text = f"{len(plugins)} plugins ({opt}): " \
            + " ".join(plugins)
        # health marks only when something is not up (discord
        # adaptation; irc list is bare names)
        segment = self._toy_plug_segment()
        if segment and ("✗" in segment or "~" in segment):
            text += segment
        return Reply(text)

    def _verb_plug(self, ctx, _params):
        return self._plug_list(ctx, "all")

    def _verb_plug_list(self, ctx, params):
        filt = (params.get("filter") or "").strip()
        if filt == ".enabled":
            return self._plug_list(ctx, "enabled")
        if filt == ".disabled":
            return self._plug_list(ctx, "disabled")
        return self._plug_list(ctx, "all")

    def _verb_plug_list_enabled(self, ctx, _params):
        return self._plug_list(ctx, "enabled")

    def _verb_plug_list_disabled(self, ctx, _params):
        return self._plug_list(ctx, "disabled")

    def _toy_plug_segment(self):
        """plug health segments (§5 phase 2): one per registered
        toy, ✓ up / ✗ down / ~ degraded / ? unknown — shape as
        well as mark, never color alone."""
        if self.registry is None:
            return ""
        health = getattr(self.registry, "health_state", {}) or {}
        marks = {"up": "✓", "down": "✗", "degraded": "~",
                 "unknown": "?", "refused": "✗"}
        parts = []
        for toy in self.registry.ordered_toys():
            state = (health.get(toy.id) or {}).get("state")
            if state is None:
                state = "up" if toy.kind == "core" or toy.handlers \
                    else "unknown"
            parts.append(f"{toy.id} {marks.get(state, '?')}"
                         + ("" if state == "up" else f"({state})"))
        return " · toys: " + " · ".join(parts) if parts else ""

    def status_text(self, ctx, intent_ok=True):
        markov_stats = self.store.markov_stats()
        arith_stats = self.store.arith_stats(f"discord:{ctx.channel_id}")
        art_count = self.art_db.count() if self.art_db else 0
        lines = [
            "mu status:",
            f"  guild gate: {'casuconsulto.click ' + self.guild_id if self.guild_id else 'OFF (MU_CLOWN_GUILD_ID unset)'}",
            f"  message_content: {'ok' if intent_ok else 'missing — listening surface off'}",
        ]
        for source, row in markov_stats["by_source"].items():
            lines.append(f"  markov {source}: heads={row['heads']} "
                         f"tails={row['tails']} messages={row['messages']}")
        for source, row in arith_stats["by_source"].items():
            lines.append(f"  arith {source}: edges={row['edges']} "
                         f"messages={row['messages']}")
        lines.append(f"  art archive: {art_count} pieces (tcpbot-seed) + "
                     f"{len(self.store.art_capture_names())} discord captures")
        lines.append(f"  passive: triggers/karma/regices live · "
                     f"{self.store.karma_count()} karma votes · "
                     f"{self.store.url_count()} urls recorded")
        lines.append("  " + self.participant.status_line())
        lines.append(f"  you: {'opted out of training' if self.store.is_opted_out(ctx.user_id) else 'training on your public messages (mu ignore me to opt out)'}")
        return "\n".join(lines)

    def _verb_status(self, ctx, _params):
        return Reply(self.status_text(ctx))

    # -- ai participant verbs (phase 4, §10) -------------------------
    def _ai_eligible(self, ctx):
        return bool(ctx.channel_public and ctx.channel_listening)

    def _verb_ai(self, ctx, params):
        state = (params.get("state") or "status").lower()
        room = self.store.ai_room_get(ctx.channel_id)
        if state == "status":
            here = ("awake, absurdity " + str(room["absurdity"])
                    if room and room["enabled"] else "asleep")
            return Reply(f"mu ai in #{ctx.channel_name}: {here} · "
                         + self.participant.status_line(),
                         ephemeral=True)
        if not ctx.is_mod:
            return Reply(f"{ctx.user_name}: mod-only verb "
                         "(ai on/off/kill).", ephemeral=True)
        if state == "kill":
            self.store.ai_kill(by=ctx.user_id)
            return Reply("mu ai: killed everywhere. rooms stay "
                         "asleep until re-enabled one by one "
                         "(`/mu ai room state:on`).")
        if state == "on":
            if not self._ai_eligible(ctx):
                return Reply(
                    f"{ctx.user_name}: mu can't wake here — ai "
                    "participant only lives in public channels "
                    "where everyone can view and send (never back "
                    "room, mod rooms, threads, dms, or feed "
                    "channels).", ephemeral=True)
            if not self.participant.enabled:
                return Reply(f"{ctx.user_name}: mu ai is hard-off "
                             "(MU_AI_ENABLED=0).", ephemeral=True)
            self.store.ai_room_set(ctx.channel_id, enabled=True,
                                   by=ctx.user_id)
            room = self.store.ai_room_get(ctx.channel_id)
            return Reply(
                f"無 mu is awake in here (ai participant, absurdity "
                f"{room['absurdity']}). it may chime in, mostly it "
                f"won't. mention it to talk; `/mu ai room state:off` "
                f"to sleep it, `/mu ai why` (or `mu why`) for its last decision.",
                ai_room_change={"enabled": True,
                                "absurdity": room["absurdity"]})
        if state == "off":
            self.store.ai_room_set(ctx.channel_id, enabled=False,
                                   by=ctx.user_id)
            return Reply("mu ai: asleep in here. 無",
                         ai_room_change={"enabled": False})
        return Reply(f"{ctx.user_name}: usage: mu ai on|off|status|kill",
                     ephemeral=True)

    def _verb_ai_absurd(self, ctx, params):
        try:
            level = int(params.get("level"))
        except (TypeError, ValueError):
            return Reply(f"{ctx.user_name}: absurdity is 0-3.",
                         ephemeral=True)
        self.store.ai_room_set(ctx.channel_id, absurdity=level,
                               by=ctx.user_id)
        room = self.store.ai_room_get(ctx.channel_id)
        change = ({"enabled": True, "absurdity": level}
                  if room and room["enabled"] else None)
        return Reply(f"mu ai absurdity in #{ctx.channel_name}: "
                     f"{level} (0 almost straight .. 3 full "
                     f"off-axis).", ai_room_change=change)

    def _verb_ai_stats(self, ctx, _params):
        stats = self.store.ai_gate_stats()
        layers = " ".join(f"L{k}={v}" for k, v in
                          sorted(stats["layers"].items()))
        reasons = ", ".join(f"{r}×{n}" for r, n in
                            stats["top_reasons"][:5])
        return Reply(
            "mu ai gate (24h): "
            f"{stats['decisions']} decisions, spoke "
            f"{stats['spoke']} ({stats['prompted']} prompted), "
            f"layers {layers or 'none'}, classifier rate "
            f"{stats['classifier_rate']:.1%} (target <5%), "
            f"speech {stats['speech_lines']} lines/"
            f"{stats['speech_tokens']} tokens\n"
            f"  top reasons: {reasons or 'none'}\n"
            f"  {self.participant.status_line()}",
            ephemeral=True)

    def _verb_ai_model(self, ctx, params):
        name = (params.get("model") or "").strip()
        if not name:
            catalog = self.participant.catalog()
            return Reply(
                f"mu ai model: `{self.participant.model()}` "
                f"(classifier pinned `{self.participant.classifier_model}`)\n"
                "available: " + ", ".join(f"`{m}`" for m in catalog[:25]),
                ephemeral=True)
        if not ctx.is_mod:
            return Reply(f"{ctx.user_name}: mod-only to set the "
                         "model.", ephemeral=True)
        if name == "default":
            self.participant.set_model("")
            return Reply(f"mu ai model: back to default "
                         f"`{self.participant.model()}`.")
        catalog = self.participant.catalog()
        if name not in catalog:
            close = [m for m in catalog if name.lower() in m.lower()]
            hint = (" did you mean " + ", ".join(
                f"`{m}`" for m in close[:5]) + "?") if close else ""
            return Reply(f"{ctx.user_name}: `{name}` is not in the "
                         f"endpoint catalog.{hint}", ephemeral=True)
        self.participant.set_model(name)
        return Reply(f"mu ai model: `{name}` (classifier stays "
                     f"`{self.participant.classifier_model}`).")

    def _verb_why(self, ctx, _params):
        last = self.store.ai_last_gate(ctx.channel_id)
        if not last:
            return Reply("mu why: no gate decisions in this room "
                         "yet (is mu awake here? `/mu ai room "
                         "state:status`).", ephemeral=True)
        ago = max(0, int(time.time() - last["at"]))
        score = (f", score {last['score']:.2f}"
                 if last["score"] is not None else "")
        return Reply(
            f"mu why: last decision {ago}s ago — "
            f"{'spoke' if last['speak'] else 'silent'}"
            f"{' (prompted)' if last['prompted'] else ''}, "
            f"layer {last['layer']}, {last['reason']}{score}.",
            ephemeral=True)
