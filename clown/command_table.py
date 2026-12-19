"""one command table, dual surface (oz, dec 14 2026 ~14:25 cst).

every mu verb is declared once here — name, aliases, params with
types/choices/autocomplete sources, gate, cooldowns — and both
surfaces are generated from the declaration:

  keyword  :verb args / mu verb args   (tcpbot colon syntax, kept)
  slash    /mu verb named:params       (tab completion, typed)

one shared parser turns keyword text into the same typed params
dict the slash surface hands over; handlers see params, never raw
surface syntax. help on both surfaces is generated from the table.

tacitus operator verbs (phase 5) are declared in the same table
shape below (owner='tacitus', phase=5) so the phase-5 build
generates its /tacitus + config-thread keyword surface from the
same declaration style — channel/role/model param types exist for
those verbs and for mu's phase-4 ai participant.
"""

import shlex
from dataclasses import dataclass, field

# param types: str | int | user | channel | role | model | choice
# autocomplete sources: art | font | filter | verb | model


@dataclass
class Param:
    name: str
    type: str = "str"
    required: bool = False
    default: object = None
    choices: tuple = ()
    autocomplete: str | None = None
    rest: bool = False        # keyword: consume the rest of the line
    flag: str | None = None   # keyword flag spelling, e.g. "-f"
    repeat: bool = False      # keyword flag may repeat -> list
    help: str = ""
    slash: bool = True        # False = keyword-flag only (e.g. -r)


@dataclass
class Command:
    name: str                       # canonical dotted name
    desc: str
    params: tuple = ()
    aliases: tuple = ()
    gate: str = "anyone"            # anyone | member | mod | operator
    cooldown_user: float = 5
    cooldown_channel: float = 0
    slash_path: tuple | None = None  # ("markov",) / ("art", "play")
    owner: str = "mu"
    phase: int = 2

    @property
    def usage(self):
        return keyword_usage(self)

    @property
    def slash_usage(self):
        if not self.slash_path:
            return None
        parts = ["/mu"] + list(self.slash_path)
        for param in self.params:
            label = f"{param.name}:"
            parts.append(label if param.required else f"[{label}]")
        return " ".join(parts)


def _p(name, **kwargs):
    return Param(name, **kwargs)


FORMAT_PARAM = _p("format", type="choice", choices=("png", "code"),
                  default="png", help="png (default) or code")

COMMANDS = [
    Command("markov", "generate from the chain (seeded from tcpbot, labeled)",
            params=(_p("length", type="int",
                       help="words (default 4-33, max 256)"),
                    _p("seed", rest=True, help="seed word(s)")),
            cooldown_user=10, cooldown_channel=5, slash_path=("markov",)),
    Command("markov.stats", "chain size, seed-vs-discord split",
            cooldown_user=30, slash_path=("markov-stats",)),
    Command("chainsaw", "fetch a url and train the chain on it",
            params=(_p("url", required=True, help="http/https url"),),
            aliases=("markov.chainsaw",), gate="member",
            cooldown_user=300, cooldown_channel=120,
            slash_path=("chainsaw",)),
    Command("arith", "decode a number in [0,1) via the lexicon",
            params=(_p("number", required=True,
                       help="decimal, fraction 3/7, or integer 42"),),
            aliases=("arith.global",), slash_path=("arith",)),
    Command("arith.encode", "encode text to a number",
            params=(_p("text", required=True, rest=True,
                       help="short text (max 64 chars)"),),
            aliases=("arith.global.encode",), slash_path=("arith-encode",)),
    Command("arith.stats", "lexicon size + source split",
            aliases=("arith.global.stats",), cooldown_user=30,
            slash_path=("arith-stats",)),
    Command("arith.clear", "clear this channel's discord lexicon (mod)",
            params=(_p("confirm", type="choice", choices=("confirm",)),),
            gate="mod", cooldown_user=0),
    Command("excuse", "a random excuse", slash_path=("excuse",)),
    Command("success", "a random success phrase", slash_path=("success",)),
    Command("excuse.add", "add an excuse",
            params=(_p("text", required=True, rest=True,
                       help="phrase, vars like {nick} {someone} {err}"),),
            aliases=("add-excuse",), gate="member", cooldown_user=30,
            slash_path=("excuse-add",)),
    Command("success.add", "add a success phrase",
            params=(_p("text", required=True, rest=True,
                       help="phrase, vars like {nick} {someone} {err}"),),
            aliases=("add-success",), gate="member", cooldown_user=30,
            slash_path=("success-add",)),
    Command("barf", "barfs on user (default: you)",
            params=(_p("user", type="user", rest=True, help="target"),),
            cooldown_user=10, slash_path=("barf",)),
    Command("helo", "say helo", cooldown_user=0, cooldown_channel=30),
    Command("fortune", "a short fortune",
            aliases=("unix", "unix.fortune", "fortunes"),
            cooldown_user=15, slash_path=("fortune",)),
    Command("cowsay", "the cow says it",
            params=(_p("text", required=True, rest=True,
                       help="what the cow says (max 200 chars)"),),
            aliases=("unix.cowsay",), cooldown_user=15,
            slash_path=("cowsay",)),
    Command("toilet", "figlet banner, rendered png (color filters, fonts)",
            params=(_p("text", required=True, rest=True,
                       help="banner text"),
                    _p("font", flag="-f", autocomplete="font",
                       help="font name or random"),
                    _p("filter", flag="-F", repeat=True,
                       autocomplete="filter",
                       help="filter/palette, e.g. neon:line or glitch:6"),
                    _p("random", type="choice", choices=("random",),
                       flag="-r", slash=False, help="random font"),
                    FORMAT_PARAM),
            aliases=("figlet", "unix.figlet", "unix.toilet",
                     "toilet.random", "unix.toilet.random"),
            cooldown_user=30, cooldown_channel=15, slash_path=("toilet",)),
    Command("toilet.fonts", "list/search fonts",
            params=(_p("query", rest=True, autocomplete="font",
                       help="search text or /regex/"),),
            aliases=("unix.toilet.fonts",), cooldown_user=30,
            slash_path=("toilet-fonts",)),
    Command("toilet.filters", "list filters + palettes",
            aliases=("unix.toilet.filters",), cooldown_user=30,
            slash_path=("toilet-filters",)),
    Command("art", "play ansi art (rendered png by default)",
            params=(_p("name", rest=True, autocomplete="art",
                       help="piece name (default: random)"),
                    FORMAT_PARAM),
            aliases=("art.play", "art.random"),
            cooldown_user=30, cooldown_channel=20,
            slash_path=("art", "play")),
    Command("art.search", "search art names",
            params=(_p("query", required=True, rest=True,
                       help="substring or /regex/"),),
            aliases=("art.list", "art.query"), cooldown_user=15,
            slash_path=("art", "search")),
    Command("art.info", "art provenance",
            params=(_p("name", required=True, rest=True,
                       autocomplete="art", help="piece name"),),
            cooldown_user=15, slash_path=("art", "info")),
    Command("art.mine", "art you captured", cooldown_user=15,
            slash_path=("art", "mine")),
    Command("art.user", "art captured by someone",
            params=(_p("nick", rest=True, help="author name"),),
            aliases=("art.author",), cooldown_user=15,
            slash_path=("art", "user")),
    Command("art.listen", "start capturing your paste as art",
            params=(_p("name", required=True, help="name for the piece"),),
            aliases=("art.capture",), gate="member",
            slash_path=("art", "capture")),
    Command("art.done", "finish + save the capture", gate="member",
            slash_path=("art", "done")),
    Command("art.cancel", "discard the capture",
            aliases=("art.abort",), gate="member",
            slash_path=("art", "cancel")),
    Command("art.status", "capture session state",
            slash_path=("art", "status")),
    Command("score", "karma total (vote with name++/name--)",
            params=(_p("user", type="user", rest=True,
                       help="whose score"),),
            cooldown_user=10, slash_path=("score",)),
    Command("url", "a random recorded url", aliases=("url.rand",),
            cooldown_user=15, slash_path=("url",)),
    Command("help", "this list, or one verb",
            params=(_p("verb", autocomplete="verb", help="one verb"),),
            aliases=("commands",), cooldown_user=15, slash_path=("help",)),
    Command("plug", "mu's clown modules + state", cooldown_user=15,
            slash_path=("plug",)),
    Command("status", "corpus split, gate, opt-out state",
            cooldown_user=30, slash_path=("status",)),
    Command("ignore", "stop training on your public messages",
            cooldown_user=60, slash_path=("ignore",)),
    Command("unignore", "resume training on your public messages",
            cooldown_user=60, slash_path=("unignore",)),
    Command("github", "tcpbot + casu repos", aliases=("bot.github",),
            cooldown_user=0, cooldown_channel=60),
    # /dl (oz dec 19 2026): top-level slash in bot.py (mu group is
    # at discord's 25-child cap); colon form rides this table.
    Command("dl", "download public web multimedia as attachment "
            "(facebook/instagram/youtube/…; /dl slash too)",
            params=(_p("url", required=True,
                       help="public post/reel/story/media url"),
                    _p("format", type="choice",
                       choices=("auto", "video", "audio", "image", "text"),
                       default="auto",
                       help="auto/video/audio/image/text")),
            cooldown_user=60, cooldown_channel=30),
    # mu :np alias of tacitus np (§9.1): anyone, silent when idle.
    Command("cooldown", "your cooldown overrides (read-only; tacitus sets them)",
            cooldown_user=0),
    Command("np", "now playing, silent when idle", cooldown_user=5),
    Command("np.link", "now playing + listen link, silent when idle",
            cooldown_user=5),
    # ai participant (phase 4, §10): per-room opt-in, off default.
    # mutating states are mod-gated in the handler (status is not).
    Command("ai", "ai participant in this room: on|off|status|kill",
            params=(_p("state", type="choice",
                       choices=("on", "off", "status", "kill"),
                       help="on/off/status/kill (mod for on/off/kill)"),),
            cooldown_user=0, phase=4, slash_path=("ai", "room")),
    Command("ai.absurd", "ai absurdity dial 0-3 for this room (mod)",
            params=(_p("level", type="choice", required=True,
                       choices=("0", "1", "2", "3"),
                       help="0 almost straight .. 3 full off-axis"),),
            gate="mod", cooldown_user=0, phase=4,
            slash_path=("ai", "absurd")),
    Command("ai.stats", "ai gate stats: speak rate, layers, budget (mod)",
            gate="mod", cooldown_user=0, phase=4,
            slash_path=("ai", "stats")),
    Command("ai.model", "ai generation model picker (mod to set)",
            params=(_p("model", type="model", autocomplete="model",
                       rest=True, help="model id, or default"),),
            cooldown_user=0, phase=4, slash_path=("ai", "model")),
    # why nests under ai: discord caps a slash group at 25
    # children and mu is full (keyword `mu why` still works)
    Command("why", "why mu spoke or stayed silent last in this room",
            cooldown_user=5, phase=4, slash_path=("ai", "why")),
]

# tacitus operator mirror — declared now, built phase 5 (§9). same
# table shape: /tacitus slash + config-thread keyword from one row.
TACITUS_COMMANDS = [
    Command("plug", "both bots' modules + state", owner="tacitus",
            phase=5, gate="operator"),
    Command("throttle", "throttle config read/write", owner="tacitus",
            phase=5, gate="operator",
            params=(_p("target", type="choice",
                       choices=("default", "art", "toilet", "cowsay",
                                "fortune", "markov", "chainsaw",
                                "triggers", "ai")),
                    _p("param"), _p("value"))),
    Command("remind", "self reminders", owner="tacitus", phase=5,
            gate="operator", params=(_p("text", rest=True),)),
    Command("say", "speak as tacitus (confirm cross-channel)",
            owner="tacitus", phase=5, gate="operator",
            params=(_p("channel", type="channel"),
                    _p("text", required=True, rest=True))),
    Command("url", "url rand/find/list/info via seam", owner="tacitus",
            phase=5, gate="operator",
            params=(_p("mode", type="choice",
                       choices=("rand", "find", "list", "info")),
                    _p("query", rest=True))),
    Command("mu.ai", "ai participant per-room enable/absurd/kill",
            owner="tacitus", phase=5, gate="operator",
            params=(_p("channel", type="channel"),
                    _p("state", type="choice",
                       choices=("on", "off", "kill")),
                    _p("absurdity", type="int",
                       choices=("0", "1", "2", "3")))),
    Command("mu.purge", "purge user rows / seed / art hide",
            owner="tacitus", phase=5, gate="operator",
            params=(_p("user", type="user"),
                    _p("what", type="choice",
                       choices=("urls", "karma", "optout", "all", "seed")))),
    Command("np", "now playing, silent when idle", owner="tacitus",
            phase=5),
    Command("acl", "who passes the role gate and why", owner="tacitus",
            phase=5, gate="operator",
            params=(_p("user", type="user"),
                    _p("role", type="role"))),
    Command("model", "chat model picker", owner="tacitus", phase=5,
            gate="operator",
            params=(_p("model", type="model", autocomplete="model"),)),
]

BY_NAME = {c.name: c for c in COMMANDS}
ALIASES = {}
for _command in COMMANDS:
    for _alias in _command.aliases:
        ALIASES[_alias] = _command.name


def resolve(name):
    """canonical command for a verb or alias, or None."""
    return BY_NAME.get(ALIASES.get(name, name))


def keyword_usage(command):
    parts = [f":{command.name}"]
    for param in command.params:
        if param.flag:
            label = f"{param.flag} {param.name}"
            if param.repeat:
                label += "..."
            parts.append(f"[{label}]")
        elif param.required:
            parts.append(f"<{param.name}>")
        else:
            parts.append(f"[{param.name}]")
    return " ".join(parts)


class ParseError(Exception):
    pass


def parse_keyword(command, args):
    """shared parser: keyword arg text -> typed params dict, the
    same shape the slash surface produces. raises ParseError with a
    user-facing message."""
    args = (args or "").strip()
    params = {}
    for param in command.params:
        params[param.name] = [] if param.repeat else param.default
    flag_params = {p.flag: p for p in command.params if p.flag}
    positional = [p for p in command.params if not p.flag]

    # format:png|code token (art/toilet), anywhere in the line
    if any(p.name == "format" and "png" in p.choices
           for p in command.params):
        tokens = args.split()
        kept = []
        for token in tokens:
            if token.startswith("format:"):
                value = token.split(":", 1)[1].lower()
                if value not in ("png", "code"):
                    raise ParseError("format must be png or code")
                params["format"] = value
            else:
                kept.append(token)
        args = " ".join(kept)

    if flag_params:
        try:
            tokens = shlex.split(args)
        except ValueError:
            tokens = args.split()
        rest_tokens = []
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token in flag_params:
                param = flag_params[token]
                if param.type == "choice" and token == "-r":
                    params[param.name] = "random"
                    i += 1
                    continue
                if i + 1 >= len(tokens):
                    raise ParseError(f"{token} needs a value")
                value = tokens[i + 1]
                if param.repeat:
                    params[param.name].append(value)
                else:
                    params[param.name] = value
                i += 2
                continue
            if token in ("--font",) and "-f" in flag_params:
                tokens[i] = "-f"
                continue
            if token in ("--filter",) and "-F" in flag_params:
                tokens[i] = "-F"
                continue
            if token in ("--random", "-rnd") and "-r" in flag_params:
                params[flag_params["-r"].name] = "random"
                i += 1
                continue
            if token.startswith("--") and command.name == "toilet":
                # --<filter> shorthand; unknown --words stay literal
                # text (Unixfun semantics), validated in the handler
                from . import toilet as toilet_mod
                if toilet_mod.known_filter(token[2:]):
                    params["filter"].append(token[2:])
                    i += 1
                    continue
            rest_tokens.append(token)
            i += 1
        args = " ".join(rest_tokens)

    # positional / rest params in declaration order
    remaining = args
    for index, param in enumerate(positional):
        if param.name == "format" and "png" in param.choices:
            continue
        is_last = index == len(positional) - 1 or all(
            p.name == "format" and "png" in p.choices
            for p in positional[index + 1:])
        if param.rest or is_last:
            value = remaining.strip()
            remaining = ""
        else:
            parts = remaining.split(None, 1)
            value = parts[0] if parts else ""
            remaining = parts[1] if len(parts) > 1 else ""
            # optional int first param (markov length): only consume
            # when it actually looks like an int, else it belongs to
            # the rest param (the seed)
            if param.type == "int" and not param.required \
                    and value and not value.isdigit():
                remaining = (value + " " + remaining).strip()
                value = ""
        if value == "":
            if param.required:
                raise ParseError(
                    f"usage: {keyword_usage(command)}")
            continue
        params[param.name] = _coerce(param, value)
    return params


def _coerce(param, value):
    if param.type == "int":
        try:
            return int(value)
        except ValueError:
            raise ParseError(f"{param.name} must be a number")
    if param.type == "choice" and param.choices \
            and value not in param.choices:
        raise ParseError(
            f"{param.name} must be one of: {', '.join(param.choices)}")
    return value


def normalize_slash_params(command, raw):
    """slash values -> same params dict shape as parse_keyword."""
    params = {}
    for param in command.params:
        value = raw.get(param.name, param.default)
        if param.repeat:
            value = [value] if isinstance(value, str) and value else \
                list(value or [])
        params[param.name] = value
    return params


def help_lines():
    # passive + opt-out lines ride at the top: the verb list is
    # long enough that a footer would truncate away in discord.
    lines = ["mu clown verbs — keyword `:verb` and slash `/mu …` "
             "are the same table (casuconsulto.click only):",
             "passive, in public channels: `h` `same` `hi` "
             "`the` all-5s `good bot` `bad bot` `queed squad` "
             "`re%`, `name++` / `name--` karma, "
             "`s/old/new/` + `tr/a/b/` rewrites of recent "
             "messages, urls recorded for `:url`.",
             "`mu ignore me` opts out of training + url "
             "recording."]
    for command in COMMANDS:
        slash = f" · `{command.slash_usage}`" if command.slash_path else ""
        lines.append(f"`{command.usage}`{slash} — {command.desc}")
    return lines


def help_for(command):
    lines = [f"`{command.usage}` — {command.desc} (gate: {command.gate})"]
    if command.slash_path:
        lines.append(f"slash: `{command.slash_usage}`")
    for param in command.params:
        bits = [param.name, f"type={param.type}"]
        if param.choices:
            bits.append("choices=" + "|".join(param.choices))
        if param.autocomplete:
            bits.append(f"autocomplete={param.autocomplete}")
        if param.help:
            bits.append(param.help)
        lines.append("  " + " · ".join(bits))
    if command.aliases:
        lines.append("aliases: " + ", ".join(f":{a}"
                                             for a in command.aliases))
    return "\n".join(lines)
