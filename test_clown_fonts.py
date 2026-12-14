"""font fallback + toilet endmark tests (oz live bug dec 14 2026:
mu toilet font fullcyrillic filter glitch:3 rendered tofu+mangled).

mangled: toilet's utf8 fonts end each glyph line with the mapped
ascii char ("Һh"), not a global "@" endmark — parser must derive
the endmark per glyph. tofu: no single mono font covers cyrillic-
extended / enclosed / math-alphanumeric / fullwidth glyphs, so
art.render_png walks an embedded fallback chain
(clown/data/, see FONTS.md). these tests use synthetic fonts in
the real fonts' shapes so the suite needs no deployed fonts dir,
plus coverage checks against the embedded chain itself.
"""

import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import art
from clown import toilet as toilet_mod

# the exact glyphs fullcyrillic maps a-z to (from the deployed
# fullcyrillic.tlf), incl. the cyrillic-extended tofu cases
FULLCYRILLIC = {
    "a": "д", "b": "Ь", "c": "с", "d": "ԁ", "e": "э", "f": "ғ",
    "g": "ԍ", "h": "Һ", "i": "ї", "j": "ј", "k": "к", "l": "ꙇ",
    "m": "щ", "n": "п", "o": "ѻ", "p": "ҏ", "q": "ԛ", "r": "я",
    "s": "ꙅ", "t": "ꚍ", "u": "џ", "v": "ѵ", "w": "ш", "x": "ж",
    "y": "ү", "z": "ӆ",
}


def _write_font(path, name, height, glyph_for):
    lines = [f"tlf2a\x7f {height} {height} 3 -1 0 0 0 0"]
    for cp in range(32, 127):
        lines.extend(glyph_for(chr(cp)))
    with open(os.path.join(path, name), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def synthetic_toilet_fonts():
    """fullcyrillic-shaped (height 1, terminator = mapped char),
    future-shaped (height 3, same), mnemonic-shaped (height 1,
    classic @@ double endmark), wow-shaped (## double)."""
    path = tempfile.mkdtemp()

    def fullcyrillic(char):
        glyph = FULLCYRILLIC.get(char, char if char == " " else char)
        if char == " ":
            return ["\x7f@"]
        return [glyph + char]  # "Һh" — terminator is the source char

    def future(char):
        if char == " ":
            return ["  \x7f@", "  \x7f@", "  \x7f@@"]
        return [f"╻{char}", f"╹{char}", f"╹{char}{char}"]

    _write_font(path, "fullcyrillic.tlf", 1, fullcyrillic)
    _write_font(path, "future.tlf", 3, future)
    _write_font(path, "mnemonic.flf", 1, lambda c: [c + "@@"])
    _write_font(path, "wow.flf", 1, lambda c: [f"//{c} ##"])
    _write_font(path, "standard.flf", 1, lambda c: [c + "@"])
    return path


def test_toilet_per_glyph_endmark():
    engine = toilet_mod.Toilet(synthetic_toilet_fonts())
    # the oz bug: was "Һhэeꙇlꙇlѻo шwѻoяrꙇlԁd"
    rows = engine.render("hello world", font_name="fullcyrillic")
    assert rows == ["Һэꙇꙇѻ шѻяꙇԁ"], rows
    rows = engine.render("hi", font_name="future")
    assert rows == ["╻╻", "╹╹", "╹╹"], rows
    # classic double endmarks still strip both
    assert engine.render("ab", font_name="mnemonic") == ["ab"]
    assert engine.render("a", font_name="wow") == ["//a "]
    assert engine.render("ab", font_name="standard") == ["ab"]


def test_toilet_filters_no_mangle_no_tofu():
    engine = toilet_mod.Toilet(synthetic_toilet_fonts())
    for font in ("fullcyrillic", "future", "mnemonic", "standard"):
        for spec in ("glitch:3", "glitch:6", "halftone", "border",
                     "flip", "flop", "crop", "rainbow", "neon:line",
                     "glitch:3:rainbow"):
            rows = engine.render("hello world", font_name=font,
                                 filters=[spec], rng=random.Random(7))
            plain = art.strip_codes("\n".join(rows))
            # no terminator leakage: source ascii never doubles a
            # cyrillic glyph, and every glyph is font-covered
            assert "Һh" not in plain and "ꙇl" not in plain, (font, spec)
            missing = art.missing_chars(plain)
            assert missing == [], (font, spec, missing)


def test_fallback_chain_coverage():
    # one representative per fallback font + ansi-art staples
    sample = ("ꙇꙨꙅꚍ"          # cyrillic-extended -> DejaVu Sans
              "ⒶⒷ①"            # enclosed -> Noto Symbols
              "⠁⚀♞♠"           # braille/dice/chess -> Symbols2
              "𝕬𝔄𝖆"            # math alphanumeric -> Noto Math
              "Ａｱア無"         # fullwidth/kana/無 -> CJK subset
              "┏┳┓┃░▒▓█▀▄✔★♥♪")  # box/block/dingbat -> primary
    assert art.missing_chars(sample) == [], art.missing_chars(sample)
    # every fullcyrillic glyph specifically (the reported bug)
    assert art.missing_chars("".join(FULLCYRILLIC.values())) == []


def test_render_png_fallback_not_tofu():
    # a covered char must not render as the .notdef box: compare
    # against a codepoint no font covers
    tofu, _ = art.render_png("\U0010fffe")
    for char in "ꙇⒶ𝕬Ａ無⠁":
        png, _ = art.render_png(char)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        assert png != tofu, f"{char} rendered as tofu"
    # wide chars take two cells: ＡＡ is wider than AA
    from PIL import Image
    import io
    wide = Image.open(io.BytesIO(art.render_png("ＡＡ")[0]))
    narrow = Image.open(io.BytesIO(art.render_png("AA")[0]))
    assert wide.width == narrow.width * 2


def test_toilet_zipped_and_latin1_fonts():
    import zipfile
    path = tempfile.mkdtemp()
    lines = ["tlf2a$ 1 1 3 -1 0 0 0 0"]
    lines += [chr(cp) + "@" for cp in range(32, 127)]
    with zipfile.ZipFile(os.path.join(path, "mono9.tlf"), "w") as z:
        z.writestr("-", "\n".join(lines) + "\n")
    # Pyramid-shaped: hardblank is a raw non-utf8 byte
    raw = ["flf2a\xa0 1 1 3 -1 0".encode("latin-1")]
    raw += [(chr(cp) + "@").encode("latin-1") for cp in range(32, 127)]
    with open(os.path.join(path, "pyramid.flf"), "wb") as fh:
        fh.write(b"\n".join(raw) + b"\n")
    engine = toilet_mod.Toilet(path)
    assert engine.render("hi", font_name="mono9") == ["hi"]
    assert engine.render("hi", font_name="pyramid") == ["hi"]
