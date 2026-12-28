"""passive surface (phase 3, spec §8.3): SocialEyes trigger table,
Voteage karma parsing, Regices s/// + tr///, URLThief url
extraction. pure python, no discord import — dispatch.Engine owns
cooldowns/store/cache, this module owns matching and rewriting.

first match wins, in spec table order. bots never reach here
(caller excludes them, §3.3); guild/public gates are the caller's.
"""

import json
import os
import re
import subprocess
import sys

# -- SocialEyes trigger table (§8.3) --------------------------------
# (name, pattern, response-kind, cooldown_s per channel)
# response-kind: literal text, or "success"/"excuse" flavor draw,
# or "five" for the 5ive banner.
# exact SocialEyes.rb table/order/patterns (oz 2026-12-28
# fidelity pass): five is /^(5 *|(5 )+)$/ ("55" does not fire,
# "5 5 " does), good/bad bot are unanchored substrings, cooldown
# 5s per pattern (dispatch keys it globally, irc-style).
TRIGGERS = (
    ("h", re.compile(r"^h$", re.I), "h", 5),
    ("same", re.compile(r"^same\s*$", re.I), "[✔] Same", 5),
    ("hi", re.compile(r"^hi$", re.I), "yes helo", 5),
    ("the", re.compile(r"^the$", re.I), "the", 5),
    ("five", re.compile(r"^(5 *|(5 )+)$"), "five", 5),
    ("goodbot", re.compile(r"good bot", re.I), "success", 5),
    ("badbot", re.compile(r"bad bot", re.I), "excuse", 5),
    ("queed", re.compile(r"queed squad", re.I), "QUEED SQUAD RE%", 5),
    ("re", re.compile(r"re%", re.I), "RE% 5 EVR", 5),
)


def match_trigger(text):
    """(name, response-kind, cooldown_s) or None. patterns see
    the raw message exactly as SocialEyes scan does — anchored
    patterns are anchored to the whole message, trailing space
    and all (five: "5 5 " fires, "5 5" does not)."""
    raw = text or ""
    for name, pattern, response, cooldown in TRIGGERS:
        if pattern.search(raw):
            return name, response, cooldown
    return None


# -- 5ive banners -----------------------------------------------------
def five_banner(banner_dir, rng):
    """random etc/5ive/*.5ive banner text, or None (caller says
    '5'). banners keep their irc color codes; the caller renders
    png through the art pipeline or strips for a code block."""
    if not banner_dir or not os.path.isdir(banner_dir):
        return None
    try:
        names = [n for n in os.listdir(banner_dir)
                 if n.endswith(".5ive")]
    except OSError:
        return None
    if not names:
        return None
    name = rng.choice(sorted(names))
    try:
        with open(os.path.join(banner_dir, name),
                  encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    text = text.strip("\n")
    if not text.strip() or len(text) > 16000:
        return None
    return name, text


# -- karma (Voteage) --------------------------------------------------
_KARMA_RE = re.compile(r"^(.+?)(\+\+|--)\s*$")
_MENTION_RE = re.compile(r"^<@!?(\d+)>$")


def parse_karma(text):
    """('mention', id, delta) | ('name', name, delta) | None.
    single line only; the prefix must exactly name a member
    (resolution + anti-farm are dispatch's job, §8.3)."""
    raw = (text or "").strip()
    if not raw or "\n" in raw or len(raw) > 120:
        return None
    match = _KARMA_RE.match(raw)
    if not match:
        return None
    prefix, op = match.group(1), match.group(2)
    if prefix != prefix.strip() or not prefix.strip():
        return None  # "oz ++" is chat, not a vote
    prefix = prefix.strip()
    if prefix.endswith(("+", "-")):
        return None  # c+++ / --- are not votes
    delta = 1 if op == "++" else -1
    mention = _MENTION_RE.match(prefix)
    if mention:
        return "mention", int(mention.group(1)), delta
    if "<@" in prefix or prefix.startswith((":", "mu ")):
        return None
    return "name", prefix, delta


# -- url recording (URLThief, http/https only §7.3) -------------------
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_TRAILING = ".,;:!?\"'"
MAX_URLS_PER_MESSAGE = 10
MAX_URL_LEN = 2000


def extract_urls(text):
    """urls worth recording: http/https, trailing sentence
    punctuation trimmed, unbalanced closers trimmed, deduped in
    order, capped per message."""
    out = []
    seen = set()
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0)
        while url and url[-1] in _TRAILING:
            url = url[:-1]
        for opener, closer in (("(", ")"), ("[", "]"), ("{", "}")):
            while url.endswith(closer) and \
                    url.count(opener) < url.count(closer):
                url = url[:-1]
                while url and url[-1] in _TRAILING:
                    url = url[:-1]
        if len(url) <= len("https://") or len(url) > MAX_URL_LEN:
            continue
        host = url.split("://", 1)[1].split("/")[0]
        if "." not in host and host != "localhost":
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
            if len(out) >= MAX_URLS_PER_MESSAGE:
                break
    return out


# -- regices: s/// and tr/// (recent-visible cache only) -------------
MAX_PATTERN_LEN = 200
MAX_REPLACEMENT_LEN = 500
REGEX_TIMEOUT_S = 1.0


def _split_delimited(body, delimiter):
    """split on unescaped delimiter; returns parts or None.
    backslash escapes survive into the parts for the regex engine,
    except \\<delimiter> which becomes the literal delimiter."""
    parts = []
    current = []
    i = 0
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt == delimiter:
                current.append(delimiter)
            else:
                current.append(char)
                current.append(nxt)
            i += 2
            continue
        if char == delimiter:
            parts.append("".join(current))
            current = []
            i += 1
            continue
        current.append(char)
        i += 1
    parts.append("".join(current))
    return parts


def parse_regice(text):
    """('s', search, replace, flags) | ('tr', frm, to, flags) |
    ('m', search, '', flags) | None. Regices.rb surface: s///,
    tr/// + y/// alias, m// + q// log search. delimiters / # |
    (irc is / only; # and | are a mu superset). flags are
    permissive like irc: unknown letters are ignored, known ones
    (s: gimx, tr: sc, m: gimx) take effect."""
    raw = (text or "").strip()
    if len(raw) < 4 or "\n" in raw:
        return None
    kind = None
    rest = ""
    if raw.startswith("ss") and len(raw) > 2 and raw[2] in "/#|":
        # discord-friendly alias (oz 2026-12-28): the discord
        # client eats/conflicts with s//-starting messages, so
        # ss/old/new/ is the same regice. plain s/// still works.
        kind, rest = "s", raw[3:]
        delimiter = raw[2]
    elif raw.startswith("s") and raw[1] in "/#|":
        kind, rest = "s", raw[2:]
        delimiter = raw[1]
    elif raw.startswith("tr") and len(raw) > 3 and raw[2] in "/#|":
        kind, rest = "tr", raw[3:]
        delimiter = raw[2]
    elif raw[0] in "y" and raw[1] in "/#|":
        kind, rest = "tr", raw[2:]
        delimiter = raw[1]
    elif raw[0] in "mq" and raw[1] in "/#|":
        kind, rest = "m", raw[2:]
        delimiter = raw[1]
    else:
        return None
    parts = _split_delimited(rest, delimiter)
    if kind == "m":
        if len(parts) != 2:
            return None
        first, flags = parts
        second = ""
    else:
        if len(parts) != 3:
            return None
        first, second, flags = parts
    if not first or len(first) > MAX_PATTERN_LEN:
        return None
    if len(second) > MAX_REPLACEMENT_LEN:
        return None
    if not flags.isalpha() and flags:
        return None
    return kind, first, second, flags.lower()


def _expand_replacement(template, match):
    """ruby-ish replacement: \\1..\\9 groups, & whole match,
    \\\\ literal backslash. unknown escapes pass through."""
    out = []
    i = 0
    while i < len(template):
        char = template[i]
        if char == "&":
            out.append(match.group(0))
            i += 1
        elif char == "\\" and i + 1 < len(template):
            nxt = template[i + 1]
            if nxt.isdigit() and nxt != "0":
                index = int(nxt)
                if index <= (match.re.groups or 0):
                    out.append(match.group(index) or "")
                i += 2
            elif nxt == "\\":
                out.append("\\")
                i += 2
            elif nxt == "&":
                out.append("&")
                i += 2
            else:
                out.append(char)
                out.append(nxt)
                i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def apply_substitute(search, replace, flags, text):
    """rewritten text, or None if the pattern does not match.
    raises ValueError on a bad pattern. in-process; the caller
    that faces untrusted patterns uses substitute_timed."""
    options = 0
    if "i" in flags:
        options |= re.IGNORECASE
    if "m" in flags:
        options |= re.MULTILINE
    if "x" in flags:
        options |= re.VERBOSE
    try:
        pattern = re.compile(search, options)
    except re.error:
        # Regices.rb: bad regex falls back to literal search,
        # it does not error at the user.
        pattern = re.compile(re.escape(search), options)
    if not pattern.search(text):
        return None
    count = 0 if "g" in flags else 1
    return pattern.sub(
        lambda match: _expand_replacement(replace, match), text,
        count=count)


def substitute_timed(search, replace, flags, texts,
                     timeout=REGEX_TIMEOUT_S):
    """most recent matching text rewritten, searching `texts`
    newest-first. runs in a subprocess so a catastrophic pattern
    dies at the timeout instead of wedging mu (§8.3: regex length
    cap + timeout, no backreference bombs). returns
    (index, rewritten) | None (no match) | ('error', message) |
    ('timeout', None)."""
    payload = json.dumps({"search": search, "replace": replace,
                          "flags": flags, "texts": texts})
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "clown.passive"],
            input=payload, capture_output=True, text=True,
            timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", None
    if proc.returncode != 0 or not proc.stdout.strip():
        return "error", "regex worker failed"
    result = json.loads(proc.stdout)
    if result.get("error"):
        return "error", result["error"]
    if result.get("index") is None:
        return None
    return result["index"], result["rewritten"]


def _compile(search, flags):
    options = 0
    if "i" in flags:
        options |= re.IGNORECASE
    if "m" in flags:
        options |= re.MULTILINE
    if "x" in flags:
        options |= re.VERBOSE
    try:
        return re.compile(search, options)
    except re.error:
        return re.compile(re.escape(search), options)


def search_timed(search, flags, texts, timeout=REGEX_TIMEOUT_S):
    """m// q// log search over `texts` (newest-first): matching
    indices, same subprocess timeout guard as substitute_timed.
    returns [index, ...] | ('timeout', None) | ('error', msg)."""
    payload = json.dumps({"mode": "search", "search": search,
                          "flags": flags, "texts": texts})
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "clown.passive"],
            input=payload, capture_output=True, text=True,
            timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", None
    if proc.returncode != 0 or not proc.stdout.strip():
        return "error", "regex worker failed"
    result = json.loads(proc.stdout)
    if result.get("error"):
        return "error", result["error"]
    return result.get("indices") or []


def _worker():
    """subprocess entry: json in, json out. never imported by the
    bot's event loop path except through substitute_timed."""
    payload = json.loads(sys.stdin.read())
    if payload.get("mode") == "search":
        pattern = _compile(payload["search"], payload["flags"])
        print(json.dumps({"indices": [
            i for i, text in enumerate(payload["texts"])
            if pattern.search(text)]}))
        return
    for index, text in enumerate(payload["texts"]):
        try:
            rewritten = apply_substitute(
                payload["search"], payload["replace"],
                payload["flags"], text)
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}))
            return
        if rewritten is not None:
            print(json.dumps({"index": index,
                              "rewritten": rewritten}))
            return
    print(json.dumps({"index": None}))


# -- tr/// -------------------------------------------------------------
def _tr_charset(spec):
    """ruby tr set: ranges a-z, escapes \\- \\\\ \\/ \\n \\t,
    leading ^ is literal here (complement is the c flag)."""
    chars = []
    i = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", "s": " "}
    while i < len(spec):
        char = spec[i]
        if char == "\\" and i + 1 < len(spec):
            nxt = spec[i + 1]
            chars.append(escapes.get(nxt, nxt))
            i += 2
            continue
        if char == "-" and chars and i + 1 < len(spec) \
                and spec[i + 1] != "\\":
            start, end = chars[-1], spec[i + 1]
            if ord(start) < ord(end):
                for code in range(ord(start) + 1, ord(end) + 1):
                    chars.append(chr(code))
                i += 2
                continue
        chars.append(char)
        i += 1
    return chars


def apply_transliterate(frm, to, flags, text):
    """transliterated text, or None if unchanged. c = complement
    of the from-set; s = squeeze runs of replaced chars. a short
    to-set pads with its last char, ruby-style; empty to deletes."""
    from_chars = _tr_charset(frm)
    to_chars = _tr_charset(to)
    if not from_chars:
        return None
    from_set = set(from_chars)
    complement = "c" in flags
    squeeze = "s" in flags

    def replacement(char):
        if complement:
            if char in from_set:
                return None
            return to_chars[-1] if to_chars else ""
        if char not in from_set:
            return None
        index = from_chars.index(char)
        if not to_chars:
            return ""
        return to_chars[min(index, len(to_chars) - 1)]

    out = []
    changed = False
    last_replaced = None
    for char in text:
        rep = replacement(char)
        if rep is None:
            out.append(char)
            last_replaced = None
            continue
        changed = True
        if squeeze and rep and rep == last_replaced:
            continue
        out.append(rep)
        last_replaced = rep
    if not changed:
        return None
    return "".join(out)


if __name__ == "__main__":
    _worker()
