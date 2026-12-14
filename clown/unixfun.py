"""fortune + cowsay — Unixfun.rb port, pure python, no shell.

fortune reads the bundled corpus (data/fortunes.txt, %-separated,
short ones only, ≤6 lines like `fortune -s`). cowsay is the ruby
fallback bubble, width 45.
"""

import os
import random
import textwrap

_FORTUNES = None


def fortunes():
    global _FORTUNES
    if _FORTUNES is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "fortunes.txt")
        try:
            raw = open(path, encoding="utf-8").read()
        except OSError:
            raw = ""
        entries = [e.strip("\n") for e in raw.split("\n%\n")]
        _FORTUNES = [e for e in entries
                     if e.strip() and len(e.strip().splitlines()) <= 6]
    return _FORTUNES


def fortune(rng=None):
    rng = rng or random
    pool = fortunes()
    if not pool:
        return None
    return rng.choice(pool).strip()


COW = (
    "        \\   ^__^\n"
    "         \\  (oo)\\_______\n"
    "            (__)\\       )\\/\\\n"
    "                ||----w |\n"
    "                ||     ||"
)


def cowsay(text, width=45):
    """ruby_cowsay bubble: wrap at width-5, classic cow."""
    text = " ".join((text or "").split())
    wrap_at = max(10, width - 5)
    lines = []
    for word in text.split(" "):
        while len(word) > wrap_at:  # overlong word: hard-split
            lines.append(word[:wrap_at])
            word = word[wrap_at:]
        if not lines or len(lines[-1]) + len(word) + 1 > wrap_at:
            lines.append(word)
        else:
            lines[-1] = lines[-1] + " " + word if lines[-1] else word
    if not lines:
        lines = [""]
    max_w = max(len(line) for line in lines)
    top = " " + "_" * (max_w + 2)
    bottom = " " + "-" * (max_w + 2)
    if len(lines) == 1:
        body = [f"< {lines[0].ljust(max_w)} >"]
    else:
        body = []
        for i, line in enumerate(lines):
            left = "/" if i == 0 else ("\\" if i == len(lines) - 1 else "|")
            right = "\\" if i == 0 else ("/" if i == len(lines) - 1 else "|")
            body.append(f"{left} {line.ljust(max_w)} {right}")
    return "\n".join([top] + body + [bottom, COW])


def wrap_lines(text, width=45):
    return textwrap.wrap(text, width=width)
