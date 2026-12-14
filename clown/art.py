"""artism: 56,443-piece ansi/ascii archive — Artism.rb port, phase 2.

seed db copied read-only to ec2 beside the clown store (mode 600,
never in git, never served raw). delivery is rendered png by
default (oz ruling dec 14): discord code blocks have no ansi color
and the color is the art. renders cache on disk keyed by content
hash; the corpus is static so a piece renders once ever.
"""

import hashlib
import io
import os
import random
import re
import sqlite3
import time
import zlib

MAX_SOURCE_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_CANVAS_W = 2000
MAX_CANVAS_H = 4000
CACHE_CAP_BYTES = 512 * 1024 * 1024

# ansi 16-color palette (fg), xterm-ish
ANSI16 = [
    (0, 0, 0), (170, 0, 0), (0, 170, 0), (170, 85, 0),
    (0, 0, 170), (170, 0, 170), (0, 170, 170), (170, 170, 170),
    (85, 85, 85), (255, 85, 85), (85, 255, 85), (255, 255, 85),
    (85, 85, 255), (255, 85, 255), (85, 255, 255), (255, 255, 255),
]
# mIRC color code -> rgb
IRC_COLORS = [
    (255, 255, 255), (0, 0, 0), (0, 0, 170), (0, 170, 0),
    (255, 85, 85), (170, 0, 0), (170, 0, 170), (255, 128, 0),
    (255, 255, 85), (85, 255, 85), (0, 170, 170), (85, 255, 255),
    (85, 85, 255), (255, 85, 255), (128, 128, 128), (192, 192, 192),
]
DEFAULT_FG = (192, 192, 192)
DEFAULT_BG = (0, 0, 0)


def _color256(n):
    if n < 16:
        return ANSI16[n]
    if n < 232:
        n -= 16
        levels = [0, 95, 135, 175, 215, 255]
        return (levels[n // 36], levels[(n // 6) % 6], levels[n % 6])
    gray = 8 + (n - 232) * 10
    return (gray, gray, gray)


def decode_content(raw):
    """art bytes -> text. utf-8 when valid, cp437 for old ansi."""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp437", "replace")


_ANSI_RE = re.compile(r"\x1b\[([0-9;]*)([A-Za-z])")
_IRC_RE = re.compile(r"\x03(\d{1,2})?(?:,(\d{1,2}))?")


def parse_grid(text):
    """text with ansi/irc codes -> rows of (char, fg, bg).
    handles SGR (incl. 256/rgb), irc \\x03 colors, bold, reset,
    reverse video; other escapes are dropped."""
    rows = []
    row = []
    fg, bg = DEFAULT_FG, DEFAULT_BG
    bold = False
    i = 0
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    while i < len(text):
        char = text[i]
        if char == "\x1b":
            match = _ANSI_RE.match(text, i)
            if match:
                if match.group(2) == "m":
                    fg, bg, bold = _apply_sgr(match.group(1), fg, bg, bold)
                i = match.end()
                continue
            i += 1
            continue
        if char == "\x03":
            match = _IRC_RE.match(text, i)
            if match:
                if match.group(1) is None:
                    fg, bg = DEFAULT_FG, DEFAULT_BG
                else:
                    fg = IRC_COLORS[int(match.group(1)) % 16]
                    if match.group(2) is not None:
                        bg = IRC_COLORS[int(match.group(2)) % 16]
                i = match.end()
                continue
            i += 1
            continue
        if char == "\x02":  # irc bold toggle
            bold = not bold
            i += 1
            continue
        if char == "\x0f":  # irc reset
            fg, bg, bold = DEFAULT_FG, DEFAULT_BG, False
            i += 1
            continue
        if char == "\x16":  # irc reverse
            fg, bg = bg, fg
            i += 1
            continue
        if char in "\x1d\x1f\x11\x1e":  # italic/underline/etc: drop
            i += 1
            continue
        if char == "\n":
            rows.append(row)
            row = []
            i += 1
            continue
        if char == "\t":
            spaces = 8 - (len(row) % 8)
            row.extend([(" ", fg, bg)] * spaces)
            i += 1
            continue
        if ord(char) < 32:
            i += 1
            continue
        effective_fg = fg
        if bold and fg in ANSI16[:8]:
            effective_fg = ANSI16[ANSI16.index(fg) + 8]
        row.append((char, effective_fg, bg))
        i += 1
    if row or not rows:
        rows.append(row)
    # trim trailing blank rows
    while len(rows) > 1 and not any(c.strip() for c, _, _ in rows[-1]):
        rows.pop()
    return rows


def _apply_sgr(params, fg, bg, bold):
    codes = [int(p) if p else 0 for p in params.split(";")] if params else [0]
    i = 0
    while i < len(codes):
        code = codes[i]
        if code == 0:
            fg, bg, bold = DEFAULT_FG, DEFAULT_BG, False
        elif code == 1:
            bold = True
        elif code == 22:
            bold = False
        elif code == 7:
            fg, bg = bg, fg
        elif 30 <= code <= 37:
            fg = ANSI16[code - 30]
        elif code == 39:
            fg = DEFAULT_FG
        elif 40 <= code <= 47:
            bg = ANSI16[code - 40]
        elif code == 49:
            bg = DEFAULT_BG
        elif 90 <= code <= 97:
            fg = ANSI16[code - 90 + 8]
        elif 100 <= code <= 107:
            bg = ANSI16[code - 100 + 8]
        elif code in (38, 48):
            target = "fg" if code == 38 else "bg"
            if i + 2 < len(codes) and codes[i + 1] == 5:
                color = _color256(codes[i + 2] % 256)
                i += 2
            elif i + 4 < len(codes) and codes[i + 1] == 2:
                color = tuple(max(0, min(255, c)) for c in codes[i + 2:i + 5])
                i += 4
            else:
                color = None
            if color is not None:
                if target == "fg":
                    fg = color
                else:
                    bg = color
        i += 1
    return fg, bg, bold


def has_color(text):
    return "\x1b[" in text or "\x03" in text


def strip_codes(text):
    text = _ANSI_RE.sub("", text)
    text = _IRC_RE.sub("", text)
    return re.sub(r"[\x02\x0f\x16\x1d\x1f]", "", text)


class ArtDB:
    """read-only seed archive. captures live in the clown store."""

    def __init__(self, path):
        self.path = path
        self._names = None

    @property
    def available(self):
        return bool(self.path) and os.path.isfile(self.path)

    def _connect(self):
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)

    def count(self):
        if not self.available:
            return 0
        with self._connect() as db:
            return db.execute("SELECT COUNT(*) FROM art").fetchone()[0]

    def names(self):
        if self._names is None:
            if not self.available:
                return []
            with self._connect() as db:
                self._names = [r[0] for r in db.execute(
                    "SELECT name FROM art ORDER BY name")]
        return self._names

    def search(self, query, hidden=()):
        """substring (case-insensitive) or /regex/[i], Artism semantics."""
        names = [n for n in self.names() if n.lower() not in hidden]
        if not query:
            return names
        query = query.strip()
        match = re.match(r"^/(.+)/([iI])?$", query)
        if match:
            flags = re.IGNORECASE if match.group(2) else 0
            try:
                pattern = re.compile(match.group(1), flags)
            except re.error:
                pattern = re.compile(re.escape(query), re.IGNORECASE)
        else:
            pattern = re.compile(re.escape(query), re.IGNORECASE)
        return [n for n in names if pattern.search(n)]

    def get(self, name):
        """exact name, else %/name suffix (Artism play_art lookup)."""
        if not self.available:
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT a.name, a.author, a.created_at, a.lines, b.size,"
                " b.hash, b.content FROM art a JOIN blobs b"
                " ON a.blob_id = b.blob_id"
                " WHERE a.name = ? COLLATE NOCASE OR a.name LIKE ?"
                " ORDER BY (a.name = ? COLLATE NOCASE) DESC LIMIT 1",
                (name, f"%/{name}", name)).fetchone()
        if not row:
            return None
        return {"name": row[0], "author": row[1], "created_at": row[2],
                "lines": row[3], "size": row[4], "hash": row[5],
                "content_blob": row[6], "source": "tcpbot-seed"}

    def random_name(self, hidden=(), rng=None):
        rng = rng or random
        names = [n for n in self.names() if n.lower() not in hidden]
        return rng.choice(names) if names else None

    def by_author(self, author):
        if not self.available:
            return []
        with self._connect() as db:
            rows = db.execute(
                "SELECT name, lines, created_at FROM art"
                " WHERE author LIKE ? ORDER BY created_at DESC",
                (author,)).fetchall()
        return [{"name": r[0], "lines": r[1], "created_at": r[2]}
                for r in rows]


def piece_text(piece):
    """decompressed text of a seed piece (zlib blob) or capture."""
    if "content" in piece and piece["content"] is not None:
        return piece["content"]
    raw = zlib.decompress(piece["content_blob"])
    return decode_content(raw)


def render_png(text, cache_dir=None, font_path=None, font_size=16):
    """ansi text -> (png_bytes, scaled_down). guards per spec §8.2:
    source ≤256kb, canvas ≤2000×4000 (scale down, noted), ≤8mb out.
    cache keyed by content hash + params, lru-capped."""
    raw = text.encode("utf-8", "replace")
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError(f"piece is {len(raw)} bytes, over the "
                         f"{MAX_SOURCE_BYTES}-byte render guard")
    cache_path = None
    if cache_dir:
        key = hashlib.sha256(
            raw + f"|{font_size}|v1".encode()).hexdigest()
        cache_path = os.path.join(cache_dir, key + ".png")
        if os.path.isfile(cache_path):
            os.utime(cache_path, None)
            with open(cache_path, "rb") as handle:
                return handle.read(), False
    png, scaled = _render_png_uncached(text, font_path, font_size)
    if len(png) > MAX_OUTPUT_BYTES:
        raise ValueError("rendered png over the 8mb attachment guard")
    if cache_path:
        os.makedirs(cache_dir, mode=0o700, exist_ok=True)
        tmp = cache_path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(png)
        os.chmod(tmp, 0o600)
        os.replace(tmp, cache_path)
        _evict_cache(cache_dir)
    return png, scaled


def _evict_cache(cache_dir, cap=CACHE_CAP_BYTES):
    try:
        entries = []
        total = 0
        for name in os.listdir(cache_dir):
            path = os.path.join(cache_dir, name)
            if os.path.isfile(path):
                stat = os.stat(path)
                entries.append((stat.st_mtime, stat.st_size, path))
                total += stat.st_size
        entries.sort()
        for _mtime, size, path in entries:
            if total <= cap:
                break
            os.unlink(path)
            total -= size
    except OSError:
        pass


def _render_png_uncached(text, font_path, font_size):
    from PIL import Image, ImageDraw, ImageFont

    if font_path is None:
        font_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "data", "DejaVuSansMono.ttf")
    font = ImageFont.truetype(font_path, font_size)
    cell_w = max(1, round(font.getlength("M")))
    ascent, descent = font.getmetrics()
    cell_h = ascent + descent
    rows = parse_grid(text)
    cols = max((len(row) for row in rows), default=1) or 1
    width, height = cols * cell_w, len(rows) * cell_h
    scaled = False
    scale = 1.0
    if width > MAX_CANVAS_W or height > MAX_CANVAS_H:
        scale = min(MAX_CANVAS_W / width, MAX_CANVAS_H / height)
        scaled = True
    image = Image.new("RGB", (max(1, width), max(1, height)), DEFAULT_BG)
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(rows):
        # background runs first
        x = 0
        while x < len(row):
            bg = row[x][2]
            run = x
            while run < len(row) and row[run][2] == bg:
                run += 1
            if bg != DEFAULT_BG:
                draw.rectangle([x * cell_w, y * cell_h,
                                run * cell_w - 1, (y + 1) * cell_h - 1],
                               fill=bg)
            x = run
        for x, (char, fg, _bg) in enumerate(row):
            if char != " ":
                draw.text((x * cell_w, y * cell_h), char, font=font, fill=fg)
    if scaled:
        image = image.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue(), scaled
