"""help / commands / plug discovery logic (tcpbot Help.rb +
PlugTool.rb port, oz 2026-12-28).

oz's stated semantics win over irc code where they diverge:
  :commands              list all commands
  :commands <command>    subcommands under it
  :help <command>        that command's help text
  :help <cmd.sub>        that subcommand's help text
  bare :help             "help with what?" + a quick primer
(irc Help.rb bare :help lists categories instead, and PlugTool
bare :commands lists top-level only — both noted divergences;
mu follows oz. everything else — exact/dot-or-space drill-down,
namespace + keyword search, damerau-levenshtein did-you-mean,
plug.list filters, :command excuse — mirrors the irc code.)

pure functions over entry dicts so dispatch owns the registry:
entry = {name, line, desc, aliases, toy, keyword, slash}
line is the irc-shaped ":usage - desc" help text.
"""

import re

# PlugTool KNOWN_ALIASES, mu subset: legacy spellings that exist
# as aliases here and stay out of the bare :commands list.
KNOWN_ALIASES = {
    "github", "add-excuse", "add-success", "plugs",
    "chainsaw", "cowsay", "figlet", "fortune",
    "++", "--", "s//", "s///", "m//",
}

# irc plugin name -> mu verb roots/prefixes, for
# :commands <plugin> / :plug.commands <plugin> drill-down.
PLUGIN_ROOTS = {
    "markovian": ("markov", "chainsaw"),
    "arithlex": ("arith",),
    "artism": ("art",),
    "unixfun": ("unix", "toilet", "figlet", "cowsay", "fortune"),
    "circumstantial": ("excuse", "success", "github"),
    "voteage": ("score",),
    "urlthief": ("url",),
    "help": ("help",),
    "plugtool": ("plug", "plugs", "commands", "command"),
    "barf": ("barf",),
    "helo": ("helo",),
    "say": ("say",),
    "music": ("music", "np"),
    "regices": (),
    "socialeyes": (),
}

PASSIVE_ENTRIES = (
    ("s///", "s/<search>/<replacement>/[flags] - replace <search> "
     "with <replacement> in recent messages (flags: g = global, "
     "i = case-insensitive); ss/// is the discord-friendly spelling"),
    ("tr///", "tr/<from>/<to>/[flags] - transliterate characters "
     "in recent messages (flags: s = squeeze, c = complement)"),
    ("m//", "m/<search>/[flags] - search recent messages (flags: "
     "g = all matches in the recent cache, i = case-insensitive)"),
    ("q//", "q/<search>/[flags] - alias for m//"),
)


def damerau_levenshtein(a, b):
    """optimal string alignment, Help.rb verbatim algorithm."""
    m, n = len(a), len(b)
    if m == 0:
        return n
    if n == 0:
        return m
    d = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        d[i][0] = i
    for j in range(n + 1):
        d[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1,
                          d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] \
                    and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + cost)
    return d[m][n]


def fuzzy_matches(query, names, limit=3):
    """Help.rb fuzzy_command_matches: length-scaled threshold,
    best distance only, sorted by (dist, len diff, name)."""
    q = (query or "").strip().lstrip(":").lower()
    if len(q) < 2:
        return []
    if len(q) <= 4:
        max_dist = 1
    elif len(q) <= 8:
        max_dist = 2
    else:
        max_dist = min(3, int(len(q) * 0.35))
    scored = []
    for raw in names:
        k = raw.lstrip(":").lower()
        if not k or k == q or not k[0].isalpha():
            continue
        dist = damerau_levenshtein(q, k)
        if dist > max_dist:
            continue
        scored.append((dist, abs(len(k) - len(q)), raw))
    if not scored:
        return []
    scored.sort(key=lambda s: (s[0], s[1], s[2]))
    best = scored[0][0]
    return [raw for dist, _diff, raw in scored
            if dist == best][:limit]


def signature(entry):
    """':command <options>' part of the help line (Help.rb
    command_signature)."""
    sig = entry["line"].split(" - ", 1)[0].strip()
    return sig or ":" + entry["name"]


def direct_subcommands(names, parent):
    prefix = parent + "."
    return sorted({n[len(prefix):].split(".")[0]
                   for n in names if n.startswith(prefix)})


def chunk_items(items, width=900):
    """PlugTool chunking, discord width instead of irc 360."""
    chunks, current, length = [], [], 0
    for item in items:
        if current and length + len(item) + 1 > width:
            chunks.append(" ".join(current))
            current, length = [item], len(item)
        else:
            current.append(item)
            length += len(item) + 1
    if current:
        chunks.append(" ".join(current))
    return chunks


def roots_of(names):
    return sorted({re.split(r"[.\-\s]", n)[0] for n in names})


def primer(nick):
    """bare :help (oz 2026-12-28): "help with what?" + quick
    primer, not a verb dump, not a category list alone."""
    return (
        "help with what?\n"
        "mu is the clown half of casuconsulto.click — tcpbot's "
        "silly verbs, in discord. markov chains and the "
        "arithmetic lexicon trained on public chat, excuse/"
        "success flavor, ansi art + toilet banners as pngs, "
        "fortune/cowsay, karma (name++ / name--), s/// + tr/// "
        "rewrites (ss/// if discord eats s//), m// recent-message "
        "search, url recording, /dl downloads, /glitch + /ransom "
        "toys, music read side. passive triggers in public "
        "channels: h, same, hi, the, all-5s, good bot, bad bot, "
        "queed squad, re%.\n"
        ":commands lists all commands · :commands <command> "
        "lists subcommands under it · :help <command> or "
        ":help <command.subcommand> is the help text · keyword "
        ":verb and slash /mu … are the same table. "
        "`mu ignore me` opts out of training + url recording.")
