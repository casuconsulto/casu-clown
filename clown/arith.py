"""arithmetic-coding lexicon — ArithLex.rb port, exact rational.

fractions.Fraction everywhere; no floats in the model path. the
dec 13 truncation fix is here twice: decode echoes the number
exactly as supplied, encode prints the shortest decimal >=20 digits
(cap 450) whose value provably lies inside the interval.
"""

import re
from fractions import Fraction

END = "<END>"
START = "<START>"
ALPHA = Fraction(1, 20)
FLOOR = Fraction(1, 10_000_000)
MAX_DECODE_LEN = 64
MIN_ENCODE_DIGITS = 20
MAX_ENCODE_DIGITS = 450

_NON_TOKEN = re.compile(r"[^a-z0-9 ]")
_SPACES = re.compile(r" +")


def normalize(text):
    """lowercase [a-z0-9 ] chars, spaces squeezed (ArithLex verbatim)."""
    cleaned = _SPACES.sub(" ", _NON_TOKEN.sub("", (text or "").lower()))
    return list(cleaned.strip())


def transitions(chars):
    """(prev, next) pairs with <START>/<END> for one message."""
    out = []
    prev = START
    for sym in list(chars) + [END]:
        out.append((prev, sym))
        prev = START if sym == END else sym
    return out


def parse_unit_number(raw):
    """decimal in [0,1), fraction a/b, or bare integer 42 -> 0.42.
    returns Fraction or None."""
    s = (raw or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d+/\d+", s):
        num, den = s.split("/")
        if int(den) == 0:
            return None
        value = Fraction(int(num), int(den))
        return value if 0 <= value < 1 else None
    if re.fullmatch(r"\d+", s):
        return Fraction(int(s), 10 ** len(s))
    if re.fullmatch(r"(?:\d+\.\d*|\.\d+)", s):
        value = Fraction(s)
        return value if 0 <= value < 1 else None
    return None


def display_unit_number(raw):
    """echo exactly as supplied, full precision — never truncated.
    integer shorthand is the one rewrite: 42 echoes as 0.42."""
    s = (raw or "").strip()
    if re.fullmatch(r"\d+", s):
        return "0." + s
    if s.startswith("."):
        return "0" + s
    return s


class Model:
    """by_prev: {prev: {next: count}} summed across sources."""

    def __init__(self, by_prev):
        self.by_prev = by_prev
        self.unigrams = {}
        vocab = {END}
        for prev, nxts in by_prev.items():
            if prev != START:
                vocab.add(prev)
            for nxt, count in nxts.items():
                vocab.add(nxt)
                self.unigrams[nxt] = self.unigrams.get(nxt, 0) + count
        self.unigrams[END] = max(self.unigrams.get(END, 0), 1)
        self.vocab = sorted(vocab)

    @property
    def empty(self):
        return len(self.vocab) <= 1

    def step_intervals(self, prev_key, low, high):
        """ArithLex step_intervals math, byte-for-byte in rationals:
        weight = (1-alpha)*ctx + alpha*uni, floored, normalized."""
        total_uni = max(sum(self.unigrams.values()), 1)
        counts = self.by_prev.get(prev_key, {})
        total_ctx = sum(counts.values())
        weights = []
        for sym in self.vocab:
            ctx_prob = (Fraction(counts.get(sym, 0), total_ctx)
                        if total_ctx > 0 else Fraction(0))
            uni_prob = Fraction(self.unigrams.get(sym, 0), total_uni)
            weight = (1 - ALPHA) * ctx_prob + ALPHA * uni_prob
            if weight <= 0:
                weight = FLOOR
            weights.append((sym, weight))
        sum_w = sum(w for _, w in weights)
        span = high - low
        acc = Fraction(0)
        out = []
        for sym, weight in weights:
            seg_low = low + (acc / sum_w) * span
            acc += weight
            seg_high = low + (acc / sum_w) * span
            out.append((sym, seg_low, seg_high))
        return out

    def decode(self, x, max_len=MAX_DECODE_LEN):
        if self.empty:
            return ""
        low, high = Fraction(0), Fraction(1)
        prev = START
        out = ""
        for _ in range(max_len):
            segs = self.step_intervals(prev, low, high)
            chosen = next((s for s in segs if s[1] <= x < s[2]), segs[-1])
            sym, low, high = chosen
            if sym == END:
                break
            out += sym
            prev = sym
            # repetition loop guard (absorbing deterministic cycles)
            if len(out) >= 12:
                match = re.search(r"(.{2,6})\1{2,}$", out)
                if match:
                    out = out[:match.start()] + match.group(1)
                    break
        return out

    def encode_interval(self, tokens):
        low, high = Fraction(0), Fraction(1)
        prev = START
        for sym in list(tokens) + [END]:
            segs = self.step_intervals(prev, low, high)
            match = next((s for s in segs if s[0] == sym), None)
            if match is None:
                raise ValueError(f"unseen symbol {sym!r}")
            _, low, high = match
            prev = START if sym == END else sym
        return low, high

    def encode_decimal_str(self, tokens):
        """shortest decimal >=20 digits provably inside [low, high).
        a fixed-20 truncation of the midpoint falls outside narrow
        intervals and decodes to drift — that bug does not cross."""
        low, high = self.encode_interval(tokens)
        mid = (low + high) / 2
        precision = MIN_ENCODE_DIGITS
        while True:
            scale = 10 ** precision
            candidate = Fraction((mid * scale).numerator
                                 // (mid * scale).denominator, scale)
            if low <= candidate < high:
                return _decimal_str(candidate, precision)
            precision += 1
            if precision > MAX_ENCODE_DIGITS:
                raise ValueError(
                    f"needs more than {MAX_ENCODE_DIGITS} decimal digits "
                    "to encode exactly; try a shorter string")


def _decimal_str(value, precision):
    if value == 0:
        return "0.0"
    scaled = (value.numerator * 10 ** precision) // value.denominator
    text = "0." + str(scaled).rjust(precision, "0")
    text = text.rstrip("0")
    return text + "0" if text.endswith(".") else text
