"""one command table, dual surface (oz, dec 14 2026 ~14:25 cst).

every mu verb is declared once here — name, aliases, params with
types/choices/autocomplete sources, gate, cooldowns — and both
surfaces are generated from the declaration:

  keyword  :verb args / mu verb args   (tcpbot colon syntax, kept)
  slash    /mu verb named:params       (tab completion, typed)

one shared parser turns keyword text into the same typed params
dict the slash surface hands over; handlers see params, never raw
surface syntax. help on both surfaces is generated from the table.

tacitus operator verbs are NOT declared here: they live in
casu-discord-admin (its own verb table generates /tacitus +
config-thread keyword), and the clown keeps only the enforcement
points tacitus drives through the seam (PLATFORM-SPEC.md §8.6,
lane B extraction 2026-12-20). mu twins of tacitus verbs stay in
COMMANDS below (:plug :url :np/:np.link :cooldown :ai.model).
channel/role param types remain in the type vocabulary; model is
used by mu's phase-4 ai participant.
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
    Command("arith.global.clear",
            "clear the global discord lexicon (mod)",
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
            aliases=("art.play", "art.random", "art.rand"),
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
    Command("url", "spit out a random url from the url db "
            "(or view subcommands)", aliases=("url.rand",),
            cooldown_user=15, slash_path=("url",)),
    Command("url.find", "search through url list to find matching urls",
            params=(_p("query", rest=True,
                       help="query or /regex/"),),
            cooldown_user=15),
    Command("url.list", "list/search through stored urls",
            params=(_p("query", rest=True,
                       help="query or /regex/"),),
            cooldown_user=15),
    # help/commands/plug family (oz 2026-12-28, tcpbot Help.rb +
    # PlugTool.rb semantics): :commands lists all commands,
    # :commands <cmd> lists subcommands under it, :help <cmd> /
    # :help <cmd.sub> is that command's help text, bare :help is
    # "help with what?" + a quick primer. keyword-only additions
    # (no slash_path): /mu is at discord's 25-child cap.
    Command("help", "show help for <cmd>, drill into subcommands, "
            "or list categories",
            params=(_p("verb", rest=True, autocomplete="verb",
                       help="command, command subcommand, or topic"),),
            cooldown_user=15, slash_path=("help",)),
    Command("commands", "produce top-level commands, subcommands "
            "for <cmd>, or commands for <plugin>",
            params=(_p("target", rest=True,
                       help="command, plugin, or aliases"),),
            cooldown_user=15),
    Command("command", "deliberately fail with an excuse",
            params=(_p("rest", rest=True, help="anything"),),
            cooldown_user=15),
    Command("plug", "produce list of plugins available",
            aliases=("plugs",), cooldown_user=15,
            slash_path=("plug",)),
    Command("plug.list", "list plugins (optional filter)",
            params=(_p("filter", rest=True,
                       help=".enabled or .disabled"),),
            cooldown_user=15),
    Command("plug.list.enabled",
            "list currently loaded and enabled plugins",
            cooldown_user=15),
    Command("plug.list.disabled", "list currently disabled plugins",
            cooldown_user=15),
    Command("plug.commands", "produce subcommands for <cmd> or "
            "commands for <plugin>",
            params=(_p("target", rest=True,
                       help="command or plugin"),),
            cooldown_user=15),
    Command("say", "say :shyt bro!",
            params=(_p("text", required=True, rest=True,
                       help="text to speak"),),
            gate="member", cooldown_user=10),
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
    # mu twins of tacitus verbs (§8.6): :cooldown is read-only here
    # (tacitus owns the write side); :np/:np.link anyone, silent
    # when idle.
    Command("cooldown", "your cooldown overrides (read-only; tacitus sets them)",
            cooldown_user=0),
    Command("np", "now playing, silent when idle", cooldown_user=5),
    Command("np.link", "now playing + listen link, silent when idle",
            cooldown_user=5),
    # music read side (tcpbot Music.rb; control is acl-50 operator
    # lane and stays out of mu). keyword-only, /mu cap.
    Command("music", "la.playa control + lyrics; :help music lists "
            "subcommands", cooldown_user=5),
    Command("music.help", "list music subcommands", cooldown_user=5),
    Command("music.now", "now playing with position/queue state",
            cooldown_user=5),
    Command("music.np", "now playing with listen link",
            cooldown_user=5),
    Command("music.search", "search library, numbered results",
            params=(_p("query", required=True, rest=True,
                       help="search query"),),
            cooldown_user=10),
    Command("music.playlists", "list playlists with track counts",
            cooldown_user=10),
    Command("music.pls", "radio pls (stream mode: follows oz)",
            aliases=("music.radio",), cooldown_user=5),
    Command("music.lyrics", "lyrics engine status",
            aliases=("music.lyrics.status",), cooldown_user=5),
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
             "`ss/old/new/` (s/// too) + `tr/a/b/` rewrites of "
             "recent messages, urls recorded for `:url`.",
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
