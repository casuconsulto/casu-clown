"""unixfun tests: cowsay bubble, fortune corpus, toilet figlet
render + filters/palettes. uses a synthetic font so the suite does
not depend on the deployed fonts dir."""

import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import toilet as toilet_mod
from clown import unixfun


def synthetic_fonts_dir():
    """a 3-row figlet font: every char is its own letter in a box."""
    height = 3
    lines = [f"flf2a$ {height} {height} 10 0 0"]
    for cp in range(32, 127):
        char = chr(cp)
        if char == " ":
            glyph = ["   ", "   ", "   "]
        else:
            glyph = [f" {char} ", f" {char} ", f" {char} "]
        for i, row in enumerate(glyph):
            lines.append(row + ("@@" if i == height - 1 else "@"))
    path = tempfile.mkdtemp()
    with open(os.path.join(path, "box.flf"), "w") as handle:
        handle.write("\n".join(lines) + "\n")
    with open(os.path.join(path, "standard.flf"), "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def test_cowsay():
    out = unixfun.cowsay("helo world")
    assert "< helo world >" in out
    assert "^__^" in out
    long_out = unixfun.cowsay("word " * 30)
    for line in long_out.splitlines():
        assert len(line) <= 50, line
    assert unixfun.cowsay("x" * 100).count("x") == 100


def test_fortune_corpus():
    pool = unixfun.fortunes()
    assert len(pool) >= 50
    for entry in pool:
        assert len(entry.strip().splitlines()) <= 6
    assert unixfun.fortune(rng=random.Random(1)) in [p.strip() for p in pool]


def test_toilet_render_and_fonts():
    engine = toilet_mod.Toilet(synthetic_fonts_dir())
    assert engine.available_fonts() == ["box", "standard"]
    rows = engine.render("hi", font_name="box")
    assert len(rows) == 3
    assert "h" in rows[0] and "i" in rows[0]
    # unknown font falls back to standard (tcpbot semantics)
    rows = engine.render("hi", font_name="nope-not-a-font")
    assert len(rows) == 3


def test_toilet_filters():
    engine = toilet_mod.Toilet(synthetic_fonts_dir())
    rng = random.Random(5)
    bordered = engine.render("hi", font_name="box", filters=["border"])
    assert bordered[0].startswith("┌") and bordered[-1].startswith("└")
    flipped = engine.render("ab", font_name="box", filters=["flip"])
    assert flipped[0].index("b") < flipped[0].index("a")
    flopped = engine.render("hi", font_name="box", filters=["flop"])
    plain = engine.render("hi", font_name="box")
    assert flopped == list(reversed(plain))
    halftone = engine.render("hi", font_name="box", filters=["halftone"])
    assert "h" not in "".join(halftone)
    glitched = engine.render("hello", font_name="box",
                             filters=["glitch:2"], rng=rng)
    assert len(glitched) == 3
    cropped = engine.render("hi", font_name="box", filters=["crop"])
    assert len(cropped) <= 3


def test_toilet_palettes_ansi():
    engine = toilet_mod.Toilet(synthetic_fonts_dir())
    rows = engine.render("hi", font_name="box", filters=["rainbow"])
    assert "\x1b[" in rows[0] and rows[0].endswith("\x1b[0m")
    line_rows = engine.render("hi", font_name="box", filters=["neon:line"])
    assert "\x1b[" in line_rows[0]
    # chained spec: crop then palette
    chained = engine.render("hi", font_name="box", filters=["crop:neon"])
    assert "\x1b[" in "".join(chained)
    assert toilet_mod.known_filter("glitch:6")
    assert toilet_mod.known_filter("neon=line:border")
    assert not toilet_mod.known_filter("bogusfilter")
    try:
        engine.render("hi", font_name="box", filters=["bogusfilter"])
        raise AssertionError("expected unknown filter")
    except ValueError as exc:
        assert "unknown toilet filter" in str(exc)
    try:
        engine.render("hi", font_name="box", filters=["neon:sideways"])
        raise AssertionError("expected unknown palette mode")
    except ValueError as exc:
        assert "unknown palette mode" in str(exc)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failures else 0)
