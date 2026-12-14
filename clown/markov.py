"""order-1 markov chain — Markovian.rb / Markov.rb port.

head word + one tail word; frequency is the weight. cleanup is
Markovian's CLEANUPS, plus discord markup stripped first (spec §6.2).
"""

import random
import re
import string

# discord mention/emoji markup, stripped before the tcpbot cleanups.
_DISCORD_MARKUP = re.compile(r"<@[!&]?\d+>|<#\d+>|<a?:[A-Za-z0-9_]+:\d+>")
# URI.regexp(http https ftp gemini gopher irc ssh) equivalent enough:
# scheme://... up to whitespace. tcpbot stripped these before training.
_URL = re.compile(r"\b(?:https?|ftp|gemini|gopher|irc|ssh)://\S+", re.I)
_NONPRINT = re.compile(r"[^\x20-\x7e -￿]")
_PUNCT_RUN = re.compile(
    "([" + re.escape(string.punctuation) + "]){3,}")
_NUM_CRAP = re.compile(r"\d+,\d+.")
_BIG_NUM = re.compile(r"\b\d{8,}\b")
_SPACES = re.compile(r"\s+")
_ALL_NUMBERS = re.compile(r"^(\d+ ?)+$")


def cleanup(text):
    text = _DISCORD_MARKUP.sub("", text or "")
    text = _URL.sub("", text)
    text = _NONPRINT.sub("", text)
    text = _PUNCT_RUN.sub(r"\1", text)
    text = _NUM_CRAP.sub("", text)
    text = _BIG_NUM.sub("", text)
    text = _SPACES.sub(" ", text)
    return text


def trainable(text):
    """cleaned words for a message, or [] if it should not train:
    commands, all-number messages, empty after cleanup."""
    raw = (text or "").strip()
    if not raw or raw.startswith(":"):
        return []
    if _ALL_NUMBERS.match(raw):
        return []
    words = [w for w in cleanup(raw).strip().split(" ") if w]
    return words


def edges_for(words):
    """(head, tail-or-None) pairs, Markovin8or arity 2: every word is
    a head, its tail is the next word (None at end of message)."""
    out = []
    for i, head in enumerate(words):
        tail = words[i + 1] if i + 1 < len(words) else None
        out.append((head, tail))
    return out


class Markov:
    """generation over a store. store needs:
    markov_tails(head) -> [(tail, count)] summed across sources,
    markov_random_head(rng) -> head or None, markov_empty() -> bool.
    """

    def __init__(self, store, rng=None):
        self.store = store
        self.rng = rng or random

    def _pick_tail(self, head):
        tails = self.store.markov_tails(head)
        if not tails:
            return None, False
        total = sum(c for _, c in tails)
        roll = self.rng.randrange(total)
        acc = 0
        for tail, count in tails:
            acc += count
            if roll < acc:
                return tail, True
        return tails[-1][0], True

    def generate(self, length=None, seed=None):
        """returns (text, error). error is 'empty' or ('seed', word)
        for the caller to dress with an excuse phrase, tcpbot-style."""
        if length is None:
            length = 4 + self.rng.randrange(30)
        length = max(1, min(256, int(length)))
        prefix = ""
        if seed:
            seed = seed.strip()
            if " " in seed:
                parts = seed.split(" ")
                prefix = " ".join(parts[:-1]) + " "
                seed = parts[-1]
        else:
            seed = self.store.markov_random_head(self.rng)
            if seed is None:
                return None, "empty"
        if not self.store.markov_tails(seed):
            return None, ("seed", seed)
        words = []
        head = seed
        for _ in range(length):
            words.append(head)
            tail, found = self._pick_tail(head)
            if not found or tail is None:
                # end of a trained message: tcpbot re-seeds randomly
                nxt = self.store.markov_random_head(self.rng)
                if nxt is None:
                    break
                head = nxt
            else:
                head = tail
        return prefix + " ".join(words), None
