"""mu clown verb dispatch: registry, gates, cooldowns, semantics.

pure python, no discord import — bot.py adapts interactions/messages
to Ctx and sends Reply back. phase 2 scope per TCP-MIRROR-SPEC §8.1
+ §12: markov/chainsaw, arith, excuse/success manual + .add +
good/bad bot (§7.2 first wiring), barf, helo, fortune/cowsay/
toilet, art play/search/info/capture, score read, url rand, help/
plug/status, ignore/unignore, github. triggers/karma-voting/s///
live-training listeners are phase 3; ai participant phase 4;
tacitus operator mirror phase 5. training itself is implemented
(store.train_message) and wired in bot.py under §6.2 scope so the
§6.6 notice is true the day it posts.
"""

import difflib
import random
import re
import shlex
import time
from dataclasses import dataclass, field

from . import arith as arith_mod
from . import art as art_mod
from . import chainsaw as chainsaw_mod
from . import flavor as flavor_mod
from . import markov as markov_mod
from . import toilet as toilet_mod
from . import unixfun

MEMBER_ROLES = {"member", "artist", "mod", "admin"}
MOD_ROLES = {"mod", "admin"}
FEED_CHANNELS = {"git-log", "blog", "git-misc", "welcome", "rules",
                 "announcements", "projects"}
GITHUB_LINE = ("http://github.com/oz-codes/extendobot/tree/tcpbot "
               "· casu: github.com/ozmos343/gigglebitch-bot + "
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
    ephemeral: bool = False


@dataclass
class Verb:
    name: str
    usage: str
    desc: str
    gate: str = "anyone"  # anyone | member | mod
    cooldown_user: float = 5
    cooldown_channel: float = 0


VERBS = {v.name: v for v in [
    Verb("markov", ":markov [length] [seed]",
         "generate from the chain (seeded from tcpbot, labeled)", "anyone", 10, 5),
    Verb("markov.stats", ":markov.stats", "chain size, seed-vs-discord split",
         "anyone", 30),
    Verb("chainsaw", ":chainsaw <url>", "fetch a url and train the chain on it",
         "member", 300, 120),
    Verb("arith", ":arith <num>", "decode a number in [0,1) via the lexicon",
         "anyone", 5),
    Verb("arith.encode", ":arith.encode <text>", "encode text to a number",
         "anyone", 5),
    Verb("arith.stats", ":arith.stats", "lexicon size + source split",
         "anyone", 30),
    Verb("arith.clear", ":arith.clear", "clear this channel's discord lexicon (mod)",
         "mod", 0),
    Verb("excuse", ":excuse", "a random excuse", "anyone", 5),
    Verb("success", ":success", "a random success phrase", "anyone", 5),
    Verb("excuse.add", ":excuse.add <text>", "add an excuse", "member", 30),
    Verb("success.add", ":success.add <text>", "add a success phrase",
         "member", 30),
    Verb("barf", ":barf [user]", "barfs on user (default: you)", "anyone", 10),
    Verb("helo", ":helo", "say helo", "anyone", 0, 30),
    Verb("fortune", ":fortune", "a short fortune", "anyone", 15),
    Verb("cowsay", ":cowsay <text>", "the cow says it", "anyone", 15),
    Verb("toilet", ":toilet [-f font|-r] [-F filter]... <text>",
         "figlet banner, ansi colors", "anyone", 30, 15),
    Verb("toilet.fonts", ":toilet.fonts [search]", "list/search fonts",
         "anyone", 30),
    Verb("toilet.filters", ":toilet.filters", "list filters + palettes",
         "anyone", 30),
    Verb("art", ":art [name] [format:png|code]", "play ansi art (png default)",
         "anyone", 30, 20),
    Verb("art.search", ":art.search <query>", "search art names", "anyone", 15),
    Verb("art.info", ":art.info <name>", "art provenance", "anyone", 15),
    Verb("art.mine", ":art.mine", "art you captured", "anyone", 15),
    Verb("art.user", ":art.user [nick]", "art captured by someone", "anyone", 15),
    Verb("art.listen", ":art.listen <name>", "start capturing your paste as art",
         "member", 5),
    Verb("art.done", ":art.done", "finish + save the capture", "member", 5),
    Verb("art.cancel", ":art.cancel", "discard the capture", "member", 5),
    Verb("art.status", ":art.status", "capture session state", "anyone", 5),
    Verb("score", ":score <user>", "karma total (voting lands phase 3)",
         "anyone", 10),
    Verb("url", ":url", "a random recorded url", "anyone", 15),
    Verb("help", ":help [verb]", "this list, or one verb", "anyone", 15),
    Verb("plug", ":plug", "mu's clown modules + state", "anyone", 15),
    Verb("status", "mu status", "corpus split, gate, opt-out state",
         "anyone", 30),
    Verb("ignore", "mu ignore me", "stop training on your public messages",
         "anyone", 60),
    Verb("unignore", "mu unignore me", "resume training on your messages",
         "anyone", 60),
    Verb("github", ":github", "tcpbot + casu repos", "anyone", 0, 60),
]}

ALIASES = {
    "markov.chainsaw": "chainsaw",
    "add-excuse": "excuse.add",
    "add-success": "success.add",
    "unix": "fortune",
    "unix.fortune": "fortune",
    "fortunes": "fortune",
    "unix.cowsay": "cowsay",
    "figlet": "toilet",
    "unix.figlet": "toilet",
    "unix.toilet": "toilet",
    "unix.toilet.fonts": "toilet.fonts",
    "unix.toilet.filters": "toilet.filters",
    "toilet.random": "toilet",  # handled: -r injected in parse
    "unix.toilet.random": "toilet",
    "art.play": "art",
    "art.random": "art",
    "art.list": "art.search",
    "art.query": "art.search",
    "art.capture": "art.listen",
    "art.abort": "art.cancel",
    "art.author": "art.user",
    "url.rand": "url",
    "commands": "help",
    "bot.github": "github",
    "arith.global": "arith",
    "arith.global.encode": "arith.encode",
    "arith.global.stats": "arith.stats",
}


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
                 guild_id=None, rng=None, fetcher=None):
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
        # good/bad bot (§7.2 first wiring, phase 2)
        if re.search(r"\bgood bot\b", lowered):
            return self._good_bad(ctx, "success")
        if re.search(r"\bbad bot\b", lowered):
            return self._good_bad(ctx, "excuse")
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
        canonical = ALIASES.get(verb, verb)
        if canonical not in VERBS:
            return self._unknown_verb(ctx, verb)
        return self.run_verb(ctx, canonical, args,
                             force_global=verb.startswith("arith.global"))

    def _good_bad(self, ctx, kind):
        left = self.store.cooldown_left(
            f"pattern:{kind}bot:{ctx.channel_id}", 5)
        if left > 0:
            return None
        phrase = (self._success(ctx, "good bot") if kind == "success"
                  else self._excuse(ctx, "bad bot"))
        return Reply(phrase)

    def _unknown_verb(self, ctx, verb):
        if not re.fullmatch(r"[a-z][a-z0-9._-]*", verb):
            return None
        names = list(VERBS) + list(ALIASES)
        close = difflib.get_close_matches(verb, names, n=1, cutoff=0.6)
        if not close and "." not in verb:
            return None  # not clearly a clown verb attempt; stay quiet
        left = self.store.cooldown_left(
            f"didyoumean:{ctx.channel_id}", 5)
        if left > 0:
            return None
        if close:
            return Reply(f"unknown verb `:{verb}` — did you mean "
                         f"`:{close[0]}`? (`:help` lists them)")
        return Reply(f"unknown verb `:{verb}` — `:help` lists them")

    # -- verb runner --------------------------------------------------
    def run_verb(self, ctx, verb, args, force_global=False):
        spec = VERBS[verb]
        if spec.gate == "member" and not ctx.is_member:
            return Reply(f"{ctx.user_name}: that verb needs the member "
                         "role (anti-drive-by for write verbs).",
                         ephemeral=True)
        if spec.gate == "mod" and not ctx.is_mod:
            return Reply(f"{ctx.user_name}: mod-only verb.", ephemeral=True)
        if spec.cooldown_user:
            left = self.store.cooldown_left(
                f"verb:{verb}:u:{ctx.user_id}", spec.cooldown_user)
            if left > 0:
                return Reply(f"{ctx.user_name}: cooldown — {left:.0f}s.",
                             ephemeral=True)
        if spec.cooldown_channel:
            left = self.store.cooldown_left(
                f"verb:{verb}:c:{ctx.channel_id}", spec.cooldown_channel)
            if left > 0:
                return Reply(f"cooldown in this channel — {left:.0f}s.",
                             ephemeral=True)
        handler = getattr(self, "_verb_" + verb.replace(".", "_"))
        self.store.log_event("verb", f"{verb} u={ctx.user_id} "
                                     f"c={ctx.channel_id}")
        if verb in ("arith", "arith.encode"):
            return handler(ctx, (args or "").strip(),
                           force_global=force_global)
        return handler(ctx, (args or "").strip())

    # -- markov / chainsaw -------------------------------------------
    def _verb_markov(self, ctx, args):
        length = None
        seed = None
        if args:
            parts = args.split(None, 1)
            if parts[0].isdigit():
                length = int(parts[0])
                seed = parts[1] if len(parts) > 1 else None
            else:
                seed = args
        text, err = self.markov.generate(length=length, seed=seed)
        if err == "empty":
            return Reply("markov database is empty! talk to me first or "
                         "chainsaw a URL.")
        if err:
            return Reply(f"{self._excuse(ctx, ':markov')} (nurga wtf i just "
                         f"couldn't find anything for {err[1]}, me brane "
                         "too smole)")
        return Reply(text[:1900])

    def _verb_markov_stats(self, ctx, _args):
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

    def _verb_chainsaw(self, ctx, args):
        url = args.split()[0] if args.split() else ""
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

    def _verb_arith(self, ctx, args, force_global=False):
        num = args.split()[0] if args.split() else ""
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

    def _verb_arith_encode(self, ctx, args, force_global=False):
        tokens = arith_mod.normalize(args)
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

    def _verb_arith_stats(self, ctx, _args):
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

    def _verb_arith_clear(self, ctx, args):
        scope = self._arith_scope(ctx, "")
        now = time.time()
        pending = self._arith_clear_pending.get(ctx.user_id)
        if args.lower() == "confirm" and pending and pending[0] == scope \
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

    # -- flavor --------------------------------------------------------
    def _verb_excuse(self, ctx, _args):
        return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':excuse')}")

    def _verb_success(self, ctx, _args):
        return Reply(f"{ctx.user_name}: {self._success(ctx, ':success')}")

    def _flavor_add(self, ctx, kind, text):
        error = flavor_mod.validate_add(text)
        if error:
            return Reply(f"{ctx.user_name}: {error}", ephemeral=True)
        if not self.store.flavor_add_allowance(ctx.user_id):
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

    def _verb_excuse_add(self, ctx, args):
        return self._flavor_add(ctx, "excuse", args)

    def _verb_success_add(self, ctx, args):
        return self._flavor_add(ctx, "success", args)

    # -- small verbs ---------------------------------------------------
    def _verb_barf(self, ctx, args):
        target = args.strip() or ctx.user_name
        target = re.sub(r"<@!?(\d+)>", r"@\1", target)
        return Reply(f"*barfs on {target}*")

    def _verb_helo(self, ctx, _args):
        return Reply(f"helo {ctx.user_name}")

    def _verb_github(self, ctx, _args):
        return Reply(GITHUB_LINE)

    def _verb_fortune(self, ctx, _args):
        text = unixfun.fortune(rng=self.rng)
        if text is None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':fortune')}")
        return Reply(text)

    def _verb_cowsay(self, ctx, args):
        if not args:
            return Reply(f"{ctx.user_name}: usage: :cowsay <text>")
        if len(args) > 200:
            return Reply(f"{ctx.user_name}: 200 characters max for the cow.")
        return Reply("```\n" + unixfun.cowsay(args) + "\n```")

    def _verb_score(self, ctx, args):
        target_id, target_name = ctx.user_id, ctx.user_name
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
                     f"({result['voters']} voter(s); voting lands phase 3)")

    def _verb_url(self, ctx, _args):
        row = self.store.url_random(rng=self.rng)
        if row is None:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':url')} "
                         "(no urls recorded yet — recording lands phase 3)")
        return Reply(f"{row['url']} (seen in <#{row['channel_id']}>, "
                     f"{row['seen_count']}x)")

    def _verb_ignore(self, ctx, _args):
        self.store.set_opt_out(ctx.user_id, True)
        return Reply(f"{ctx.user_name}: noted — your public messages "
                     "won't train mu from now on. counts already folded "
                     "in can't be unmixed. `mu unignore me` reverses it.",
                     ephemeral=True)

    def _verb_unignore(self, ctx, _args):
        self.store.set_opt_out(ctx.user_id, False)
        return Reply(f"{ctx.user_name}: noted — your public messages "
                     "train mu again.", ephemeral=True)

    # -- toilet ---------------------------------------------------------
    def _verb_toilet(self, ctx, args):
        if not args:
            return Reply(f"{ctx.user_name}: usage: :toilet [-f font|-r] "
                         "[-F filter]... <text> (:toilet.filters lists "
                         "filters/palettes)")
        try:
            tokens = shlex.split(args)
        except ValueError:
            tokens = args.split()
        font = None
        random_font = False
        filters = []
        text_parts = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("-f", "--font") and i + 1 < len(tokens):
                i += 1
                font = tokens[i]
            elif tok in ("-r", "--random", "-rnd"):
                random_font = True
            elif tok in ("-F", "--filter") and i + 1 < len(tokens):
                i += 1
                filters.append(tokens[i])
            elif tok.startswith("--") and toilet_mod.known_filter(tok[2:]):
                filters.append(tok[2:])
            else:
                text_parts.append(tok)
            i += 1
        text = " ".join(text_parts)
        if not text:
            return Reply(f"{ctx.user_name}: please provide text to render "
                         "(e.g. :toilet --rainbow Hello)")
        unknown = [f for f in filters if not toilet_mod.known_filter(f)]
        if unknown:
            return Reply(f"{ctx.user_name}: unknown filter(s): "
                         f"{', '.join(unknown)} (known: "
                         f"{', '.join(toilet_mod.available_filters())})")
        is_random = random_font or (font or "").lower() in ("random", "rnd")
        if is_random:
            fonts = self.toilet.available_fonts()
            font = self.rng.choice(fonts) if fonts else "standard"
        if not filters and font is None:
            filters = ["rainbow"]
        try:
            rows = self.toilet.render(text, font_name=font or "standard",
                                      filters=filters, rng=self.rng)
        except ValueError as exc:
            return Reply(f"{ctx.user_name}: {exc}")
        header = f"[font: {font}]\n" if is_random else ""
        body = "\n".join(rows)
        fenced = f"{header}```ansi\n{body}\n```"
        if len(fenced) > 1900:
            return Reply(f"{ctx.user_name}: {self._excuse(ctx, ':toilet')} "
                         f"(banner is {len(body)} chars, over the 1900 "
                         "discord cap — try shorter text or a smaller font)")
        return Reply(fenced)

    def _verb_toilet_fonts(self, ctx, args):
        fonts = self.toilet.available_fonts()
        if not fonts:
            return Reply(f"{ctx.user_name}: no toilet/figlet fonts found.")
        query = args.strip()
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

    def _verb_toilet_filters(self, ctx, _args):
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

    def _verb_art(self, ctx, args):
        fmt = "png"
        name = args.strip()
        format_match = re.search(r"\bformat:(png|code)\b", name)
        if format_match:
            fmt = format_match.group(1)
            name = (name[:format_match.start()]
                    + name[format_match.end():]).strip()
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

    def _verb_art_search(self, ctx, args):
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

    def _verb_art_info(self, ctx, args):
        name = args.strip()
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

    def _verb_art_mine(self, ctx, _args):
        return self._art_user_list(ctx, ctx.user_name,
                                   author_id=ctx.user_id)

    def _verb_art_user(self, ctx, args):
        target = args.strip() or ctx.user_name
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

    def _verb_art_listen(self, ctx, args):
        name = args.strip().strip("()[]<>")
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

    def _verb_art_done(self, ctx, _args):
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

    def _verb_art_cancel(self, ctx, _args):
        session = self.capture_sessions.pop(ctx.user_id, None)
        if not session:
            return Reply(f"{ctx.user_name}: you have no active "
                         ":art.listen session.")
        return Reply(f"{ctx.user_name}: cancelled art capture for "
                     f"'{session['name']}' ({len(session['lines'])} "
                     "messages discarded).")

    def _verb_art_status(self, ctx, _args):
        session = self.capture_sessions.get(ctx.user_id)
        if not session:
            return Reply(f"{ctx.user_name}: no active :art.listen session.")
        elapsed = int(time.time() - session["started"])
        return Reply(f"{ctx.user_name}: active capture for "
                     f"'{session['name']}' - {len(session['lines'])} "
                     f"messages captured ({elapsed}s elapsed). send "
                     ":art.done to save.")

    # -- help / plug / status -------------------------------------------
    def _verb_help(self, ctx, args):
        query = args.strip().lower().lstrip(":")
        if query:
            canonical = ALIASES.get(query, query)
            if canonical in VERBS:
                verb = VERBS[canonical]
                return Reply(f"`{verb.usage}` — {verb.desc} "
                             f"(gate: {verb.gate})")
            close = difflib.get_close_matches(
                query, list(VERBS) + list(ALIASES), n=3, cutoff=0.5)
            hint = (" did you mean: " + ", ".join(f":{c}" for c in close)
                    if close else "")
            return Reply(f"{ctx.user_name}: no verb `:{query}`.{hint}")
        lines = ["mu clown verbs (casuconsulto.click only; slash: /mu …):"]
        for verb in VERBS.values():
            lines.append(f"`{verb.usage}` — {verb.desc}")
        lines.append("`good bot` / `bad bot` also work. "
                     "`mu ignore me` opts out of training.")
        text = "\n".join(lines)
        if len(text) > 1900:
            return Reply(text[:1900],
                         file_bytes=text.encode(), file_name="mu-help.txt")
        return Reply(text)

    def _verb_plug(self, ctx, _args):
        markov_stats = self.store.markov_stats()
        art_count = self.art_db.count() if self.art_db else 0
        fonts = len(self.toilet.available_fonts())
        flavor = self.store.flavor_count()
        return Reply(
            "mu clown modules: markov ✓ "
            f"({markov_stats['heads']} heads) · arith ✓ · "
            f"flavor ✓ (excuses={flavor.get('excuse', 0)} "
            f"success={flavor.get('success', 0)}) · unixfun ✓ "
            f"({fonts} fonts) · artism "
            f"{'✓ (' + str(art_count) + ' pieces)' if art_count else '✗ (archive missing)'}"
            " · triggers/karma/s/// phase 3 · ai participant phase 4")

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
        lines.append("  ai participant: not built yet (phase 4), no rooms awake")
        lines.append(f"  you: {'opted out of training' if self.store.is_opted_out(ctx.user_id) else 'training on your public messages (mu ignore me to opt out)'}")
        return "\n".join(lines)

    def _verb_status(self, ctx, _args):
        return Reply(self.status_text(ctx))
