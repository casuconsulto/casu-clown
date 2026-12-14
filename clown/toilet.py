"""pure-python TOIlet/FIGlet renderer — classes/Toilet.rb port.

figlet font parsing, kerning + smushing rules, filter pipeline
(transform -> decorate -> colorize), palette registry. the one
discord divergence: palettes emit ANSI escapes for ```ansi fences
instead of IRC color codes, because discord code blocks have no
irc colors but do have ansi. no shell anywhere.
"""

import glob
import io
import os
import zipfile
import random
import re

# palette name -> mIRC color codes, verbatim from Toilet.rb
PALETTES = {
    "rainbow": "04 07 08 09 11 12 06".split(),
    "metal": "14 15 11 10 12 11 15 14".split(),
    "neon": "09 11 13 12".split(),
    "sunset": "04 07 08 13 06".split(),
    "ice": "15 11 12 10".split(),
    "toxic": "09 03 08".split(),
    "candy": "13 11 08 09".split(),
    "ember": "08 07 04".split(),
    "vapor": "13 06 11 15".split(),
    "phosphor": "09 03 10".split(),
    "ultraviolet": "06 13 12 02".split(),
    "blood": "04 05 13 14".split(),
    "hub": "09 11 07 04 15".split(),
    "playa": "09 11 13 14".split(),
    "bbs": "12 11 09 08 04".split(),
    "terminal": "10 03 08 04 15".split(),
    "classic": "03 12 08 04".split(),
    "gameboy": "03 09 08".split(),
    "c64": "06 13 09 08".split(),
    "vhs": "13 11 09 08".split(),
    "paper": "03 02 07 05".split(),
    "midnight": "12 10 07 04 14".split(),
    "synthwave": "06 13 11 08".split(),
    "studio": "09 07 04 15".split(),
    "helm": "11 10 09 08 13".split(),
}

FILTERS = {  # name -> stage
    "crop": "transform",
    "flip": "transform",
    "flop": "transform",
    "glitch": "transform",
    "halftone": "transform",
    "border": "decorate",
}
STAGES = ("transform", "decorate", "colorize")
PALETTE_MODES = ("column", "wide", "line", "diag")

# mIRC code -> ANSI SGR foreground (discord ansi fence palette)
_IRC_TO_ANSI = {
    "00": 37, "01": 30, "02": 34, "03": 32, "04": 91, "05": 31,
    "06": 35, "07": 33, "08": 93, "09": 92, "10": 36, "11": 96,
    "12": 94, "13": 95, "14": 90, "15": 37,
}


def available_palettes():
    return sorted(PALETTES)


def available_filters():
    return sorted(set(FILTERS) | set(PALETTES))


def expand_filter_spec(spec):
    """colon chains filters; a segment naming no known filter is the
    previous filter's argument (glitch:3, neon:line, crop:neon)."""
    segments = [s for s in spec.strip().lower().split(":") if s]
    specs = []
    i = 0
    while i < len(segments):
        if "=" in segments[i]:
            name, arg = segments[i].split("=", 1)
            arg = arg or None
        else:
            name, arg = segments[i], None
        if arg is None and i + 1 < len(segments) and \
                segments[i + 1].split("=", 1)[0] not in available_filters():
            arg = segments[i + 1]
            i += 1
        specs.append((name, arg))
        i += 1
    return specs


def known_filter(spec):
    specs = expand_filter_spec(spec)
    return bool(specs) and all(n in available_filters() for n, _ in specs)


class Font:
    def __init__(self, path):
        self.path = path
        self.name = re.sub(r"\.(tlf|flf)$", "", os.path.basename(path),
                           flags=re.I)
        self.chars = {}
        self._load()

    def _load(self):
        data = open(self.path, "rb").read()
        if data[:2] == b"PK":
            # toilet ships some .tlf zipped (mono9/ascii12/... on
            # ec2 rendered as invalid-header before dec 14)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = [n for n in archive.namelist()
                         if not n.endswith("/")]
                data = archive.read(names[0]) if names else b""
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            # old figlet fonts (Pyramid) carry a non-utf8 hardblank
            # byte; latin-1 keeps bytes 1:1 instead of dropping it
            raw = data.decode("latin-1")
        lines = raw.splitlines()
        header = lines[0] if lines else ""
        match = re.match(
            r"^[tf]lf2a(.)\s+(\d+)\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(\d+)"
            r"(?:\s+(-?\d+)\s+(-?\d+))?", header)
        if not match:
            raise ValueError(f"invalid figlet/toilet font header: {self.path}")
        self.hardblank = match.group(1)
        self.height = int(match.group(2))
        self.old_layout = int(match.group(5))
        comment_lines = int(match.group(6))
        self.full_layout = int(match.group(8)) if match.group(8) else None
        idx = 1 + comment_lines

        def read_char(start):
            # endmark is per-glyph, not global (oz live bug dec 14:
            # fullcyrillic + glitch:3 rendered mangled/tofu). figlet
            # fonts use one endmark (@/#/$) for every glyph, but
            # toilet's utf8 fonts (fullcyrillic, fauxcyrillic,
            # circle, bfraktur, future, emboss, letter, ...) end
            # each glyph line with the mapped ascii char itself:
            # "Һh", "╹!!", "ⒶA". assuming "@" left that terminator
            # in the output ("Һhэeꙇl..."). derive the endmark from
            # the glyph's own last line: strip one from every line,
            # two from the last when doubled — except height-1
            # toilet fonts, whose single line carries one terminator
            # ("Һh" -> "Һ"); height-1 figlet fonts that double a
            # classic endmark ("A@@", "//-\\ ##") still strip two.
            glyph = [lines[start + h] for h in range(self.height)]
            last = glyph[-1] if glyph else ""
            endmark = last[-1] if last else "@"
            matrix = []
            for h, line in enumerate(glyph):
                if h == self.height - 1:
                    if line.endswith(endmark * 2) and (
                            self.height > 1 or endmark in "@#$%"):
                        line = line[:-2]
                    elif line.endswith(endmark):
                        line = line[:-1]
                elif line.endswith(endmark):
                    line = line[:-1]
                matrix.append(line)
            return matrix

        for cp in range(32, 127):
            if idx + self.height > len(lines):
                break
            self.chars[cp] = read_char(idx)
            idx += self.height
        while idx < len(lines):
            tag = lines[idx].strip()
            idx += 1
            if not tag:
                continue
            tag_match = re.match(r"^(-?\d+|0x[0-9a-fA-F]+)\s*", tag)
            if not tag_match:
                continue
            raw_val = tag_match.group(1)
            cp = int(raw_val, 16) if raw_val.lower().startswith("0x") \
                else int(raw_val)
            if idx + self.height > len(lines):
                break
            if cp > 0:
                self.chars[cp] = read_char(idx)
            idx += self.height

    @property
    def smush_mode(self):
        if self.full_layout is not None:
            return self.full_layout
        if self.old_layout == 0:
            return 64
        if self.old_layout == -1:
            return 0
        if self.old_layout > 0:
            return self.old_layout | 64
        return 64

    def get_char(self, char):
        matrix = (self.chars.get(ord(char))
                  or self.chars.get(ord(char.upper()))
                  or self.chars.get(32))
        return list(matrix) if matrix else [" "] * self.height


class Toilet:
    def __init__(self, fonts_dir=None):
        self.fonts_dir = fonts_dir
        self._cache = {}

    def available_fonts(self):
        if not self.fonts_dir or not os.path.isdir(self.fonts_dir):
            return []
        names = set()
        for path in glob.glob(os.path.join(self.fonts_dir, "*.flf")) + \
                glob.glob(os.path.join(self.fonts_dir, "*.tlf")):
            names.add(re.sub(r"\.(tlf|flf)$", "", os.path.basename(path),
                             flags=re.I))
        return sorted(names)

    def find_font_file(self, font_name):
        clean = re.sub(r"\.(tlf|flf)$", "", (font_name or "").strip(),
                       flags=re.I)
        if not clean or "/" in clean or "\\" in clean or ".." in clean:
            return None
        if not self.fonts_dir or not os.path.isdir(self.fonts_dir):
            return None
        for ext in (".tlf", ".flf"):
            path = os.path.join(self.fonts_dir, clean + ext)
            if os.path.isfile(path):
                return path
            for candidate in glob.glob(os.path.join(self.fonts_dir, "*" + ext)):
                if os.path.basename(candidate)[:-len(ext)].lower() == \
                        clean.lower():
                    return candidate
        return None

    def get_font(self, font_name="standard", rng=None):
        rng = rng or random
        if not font_name or not font_name.strip():
            font_name = "standard"
        if font_name.lower() in ("random", "rnd"):
            fonts = self.available_fonts()
            font_name = rng.choice(fonts) if fonts else "standard"
        path = (self.find_font_file(font_name)
                or self.find_font_file("standard")
                or self.find_font_file("slant")
                or self.find_font_file("ascii9"))
        if not path:
            raise ValueError(f"no suitable figlet/toilet font found for "
                             f"'{font_name}' (fonts dir: {self.fonts_dir})")
        if path not in self._cache:
            self._cache[path] = Font(path)
        return self._cache[path]

    def render(self, text, font_name="standard", filters=(), rng=None):
        """returns list of rows; palette filters emit ANSI escapes."""
        rng = rng or random
        font = self.get_font(font_name, rng=rng)
        specs = []
        for spec in filters:
            specs.extend(expand_filter_spec(spec))
        unknown = [n for n, _ in specs if n not in available_filters()]
        if unknown:
            raise ValueError(
                "unknown toilet filter(s): " + ", ".join(sorted(set(unknown)))
                + f" (known: {', '.join(available_filters())})")
        if not text:
            return []
        mode = font.smush_mode
        rows = font.get_char(text[0])
        for char in text[1:]:
            rows = _append_char(rows, font.get_char(char), font, mode)
        rows = [row.replace(font.hardblank, " ") for row in rows]
        for stage in STAGES:
            for name, arg in specs:
                if name in PALETTES:
                    if stage == "colorize":
                        rows = _apply_palette(rows, PALETTES[name], arg)
                elif FILTERS[name] == stage:
                    rows = _FILTER_IMPL[name](rows, arg, rng)
        return rows


# -- transform/decorate filters (Toilet.rb semantics) ----------------

def _filter_crop(rows, _arg, _rng):
    rows = list(rows)
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    return rows


def _filter_flip(rows, _arg, _rng):
    return [row[::-1] for row in rows]


def _filter_flop(rows, _arg, _rng):
    return list(reversed(rows))


def _filter_border(rows, _arg, _rng):
    max_w = max((len(r) for r in rows), default=0)
    padded = [r.ljust(max_w) for r in rows]
    return (["┌" + "─" * (max_w + 2) + "┐"]
            + [f"│ {row} │" for row in padded]
            + ["└" + "─" * (max_w + 2) + "┘"])


_GLITCH_NOISE = ["░▒", "▒▓", "▓░", "░░", "▒▒"]


def _filter_glitch(rows, arg, rng):
    try:
        intensity = max(1, min(6, int(arg))) if arg else 3
    except ValueError:
        intensity = 3
    out = []
    for row in rows:
        shift = rng.randint(-intensity, intensity)
        if shift > 0:
            sliced = " " * shift + row
        elif shift < 0:
            sliced = row[-shift:]
        else:
            sliced = row
        if len(sliced.strip()) > 4 and rng.random() < 0.35 and len(sliced) > 2:
            pos = rng.randrange(len(sliced) - 1)
            sliced = sliced[:pos] + rng.choice(_GLITCH_NOISE) + sliced[pos + 2:]
        out.append(sliced.rstrip())
    return out


_HALFTONE_SHADES = ["░", "▒", "▓", "█"]


def _filter_halftone(rows, arg, _rng):
    shades = list(reversed(_HALFTONE_SHADES)) \
        if (arg or "").lower() == "rtl" else _HALFTONE_SHADES
    max_w = max((len(r) for r in rows), default=0)
    if max_w == 0:
        return rows
    out = []
    for row in rows:
        out.append("".join(
            ch if ch == " " else shades[min(x * len(shades) // max_w,
                                            len(shades) - 1)]
            for x, ch in enumerate(row)).rstrip())
    return out


_FILTER_IMPL = {
    "crop": _filter_crop,
    "flip": _filter_flip,
    "flop": _filter_flop,
    "glitch": _filter_glitch,
    "halftone": _filter_halftone,
    "border": _filter_border,
}


def _apply_palette(rows, palette, mode=None):
    mode = (mode or "column").lower()
    if mode not in PALETTE_MODES:
        raise ValueError(f"unknown palette mode: {mode} "
                         f"(known: {', '.join(PALETTE_MODES)})")
    max_w = max((len(r) for r in rows), default=0)
    if max_w == 0:
        return rows
    step = 6 if mode == "wide" else 2
    out = []
    for y, row in enumerate(rows):
        if mode == "line":
            if not row.strip():
                out.append(row)
            else:
                code = _IRC_TO_ANSI[palette[y % len(palette)]]
                out.append(f"\x1b[{code}m{row}\x1b[0m")
            continue
        parts = []
        current = None
        for x, char in enumerate(row):
            if char in " \t":
                parts.append(char)
                continue
            idx = ((x // step) + (y if mode == "diag" else 0)) % len(palette)
            code = _IRC_TO_ANSI[palette[idx]]
            if code != current:
                parts.append(f"\x1b[{code}m")
                current = code
            parts.append(char)
        if current is not None:
            parts.append("\x1b[0m")
        out.append("".join(parts))
    return out


# -- figlet smushing (Toilet.rb rules 1-6 + universal) ---------------

def _smushem(ch1, ch2, hardblank, mode):
    if ch1 is None or ch1 == " ":
        return ch2
    if ch2 is None or ch2 == " ":
        return ch1
    if ch1 == hardblank or ch2 == hardblank:
        if mode & 32 and ch1 == hardblank and ch2 == hardblank:
            return hardblank
        return None
    if mode & 1 and ch1 == ch2:
        return ch1
    if mode & 2:
        underscores = "|/\\[]{}()<>"
        if ch1 == "_" and ch2 in underscores:
            return ch2
        if ch2 == "_" and ch1 in underscores:
            return ch1
    if mode & 4:
        classes = {"|": 1, "/": 2, "\\": 2, "[": 3, "]": 3,
                   "{": 4, "}": 4, "(": 5, ")": 5, "<": 6, ">": 6}
        c1, c2 = classes.get(ch1), classes.get(ch2)
        if c1 and c2 and c1 != c2:
            return ch1 if c1 > c2 else ch2
    if mode & 8:
        for p1, p2 in (("[", "]"), ("{", "}"), ("(", ")")):
            if (ch1 == p1 and ch2 == p2) or (ch1 == p2 and ch2 == p1):
                return "|"
    if mode & 16:
        if ch1 == "/" and ch2 == "\\":
            return "|"
        if ch1 == "\\" and ch2 == "/":
            return "Y"
        if ch1 == ">" and ch2 == "<":
            return "X"
    if mode & 128 or mode & 256:
        return ch2
    return None


def _smush_amount(cur_rows, next_rows, font, mode):
    if not mode & (64 | 1 | 2 | 4 | 8 | 16 | 32 | 128 | 256):
        return 0
    max_shift = None
    for h in range(font.height):
        cur = cur_rows[h] if h < len(cur_rows) else ""
        nxt = next_rows[h] if h < len(next_rows) else ""
        trailing = len(cur) - len(cur.rstrip(" "))
        r_char = cur[len(cur) - trailing - 1] if len(cur) > trailing else None
        leading = len(nxt) - len(nxt.lstrip(" "))
        l_char = nxt[leading] if len(nxt) > leading else None
        if r_char is None or l_char is None:
            line_shift = len(cur) + len(nxt)
        else:
            line_shift = trailing + leading
            if mode & (1 | 2 | 4 | 8 | 16 | 32 | 128 | 256):
                if _smushem(r_char, l_char, font.hardblank, mode):
                    line_shift += 1
        max_shift = line_shift if max_shift is None else min(max_shift,
                                                             line_shift)
    return max(0, max_shift or 0)


def _append_char(cur_rows, next_rows, font, mode):
    shift = _smush_amount(cur_rows, next_rows, font, mode)
    merged = []
    for h in range(font.height):
        cur = cur_rows[h] if h < len(cur_rows) else ""
        nxt = next_rows[h] if h < len(next_rows) else ""
        if shift == 0:
            merged.append(cur + nxt)
            continue
        overlap_start = len(cur) - shift
        if overlap_start < 0:
            cur = " " * (-overlap_start) + cur
            overlap_start = 0
        row_out = cur[:overlap_start]
        overlap_len = len(cur) - overlap_start
        for i in range(overlap_len):
            c_ch = cur[overlap_start + i] if overlap_start + i < len(cur) else " "
            n_ch = nxt[i] if i < len(nxt) else " "
            if c_ch == " ":
                row_out += n_ch
            elif n_ch == " ":
                row_out += c_ch
            else:
                row_out += _smushem(c_ch, n_ch, font.hardblank, mode) or n_ch
        row_out += nxt[overlap_len:]
        merged.append(row_out)
    return merged
