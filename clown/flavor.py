"""excuse/success flavor phrases — Circumstantial.rb + Util.rb port.

phrases expand {nick}/{user}, {someone}/{randuser}, {channel}/{chan},
{bot}, {server}, {time}, {date}, {day}, {rand}, {pct}, {hex}, {err},
{cmd}. unknown vars pass through untouched (tcpbot semantics).
"""

import random
import re
import time

ERR_CODES = ["ENOENT", "ECONNREFUSED", "EAGAIN", "EPIPE", "EACCES",
             "ETIMEDOUT", "ENOMEM", "EINVAL", "EPERM", "EIO", "EBADF",
             "EBUSY"]

# Util.rb seeded defaults, verbatim (used only when the table is empty).
DEFAULT_EXCUSES = [
    "brain went AFK",
    "something broke in the matrix",
    "cosmic ray flipped a bit",
    "segmentation fault (core dumped)",
    "keyboard not found, press F1 to continue",
    "insufficient mana",
    "error 418: I'm a teapot",
    "system took an arrow to the knee",
    "cat walked across the server rack",
    "out of coffee, halting all operations",
]
DEFAULT_SUCCESSES = [
    "mission accomplished!",
    "easy peasy lemon squeezy",
    "done and dusted",
    "boom, shakalaka!",
    "smooth like butter",
    "flawless victory",
    "hacker mode engaged successfully",
]

KNOWN_VARS = {"nick", "user", "someone", "randuser", "channel", "chan",
              "bot", "server", "time", "date", "day", "rand", "pct",
              "hex", "err", "cmd"}

_VAR_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def expand(text, ctx=None, rng=None, now=None):
    """expand flavor vars. ctx keys: nick, channel, bot, server,
    someone, cmd, err. missing ctx falls back the tcpbot way."""
    ctx = ctx or {}
    rng = rng or random
    if "{" not in text:
        return text
    now = now or time.localtime()
    nick = ctx.get("nick") or ctx.get("user") or "you"
    chan = ctx.get("channel") or ctx.get("chan") or "here"
    someone = ctx.get("someone") or ctx.get("randuser") or nick
    variables = {
        "nick": str(nick),
        "user": str(nick),
        "channel": str(chan),
        "chan": str(chan),
        "bot": str(ctx.get("bot") or "mu"),
        "server": str(ctx.get("server") or "casuconsulto.click"),
        "someone": str(someone),
        "randuser": str(someone),
        "time": time.strftime("%H:%M", now),
        "date": time.strftime("%Y-%m-%d", now),
        "day": time.strftime("%A", now).lower(),
        "cmd": str(ctx.get("cmd") or ":command"),
    }

    def sub(match):
        key = match.group(1).lower()
        if key == "rand":
            return str(rng.randint(1, 100))
        if key == "pct":
            return f"{rng.randint(0, 100)}%"
        if key == "hex":
            return "0x%08x" % rng.randint(0, 0xFFFFFFFF)
        if key == "err":
            return str(ctx.get("err") or rng.choice(ERR_CODES))
        return variables.get(key, match.group(0))

    return _VAR_RE.sub(sub, text)


def validate_add(text):
    """phase-2 .add rules: 280-char cap, no mass mentions, vars must
    be known. returns an error string or None."""
    text = (text or "").strip()
    if not text:
        return "add what? give me the phrase."
    if len(text) > 280:
        return "too long — 280 characters max."
    lowered = text.lower()
    if "@everyone" in lowered or "@here" in lowered:
        return "no @everyone/@here in flavor phrases."
    if re.search(r"<@&?\d+>", text):
        return "no user/role mentions in flavor phrases."
    unknown = [m.group(1) for m in _VAR_RE.finditer(text)
               if m.group(1).lower() not in KNOWN_VARS]
    if unknown:
        return ("unknown var(s): " + ", ".join("{%s}" % u for u in unknown)
                + " — known: " + ", ".join(sorted(KNOWN_VARS)))
    return None
