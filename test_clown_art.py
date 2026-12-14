"""artism tests: ansi/irc grid parsing, png render + cache + guards,
seed db lookup/search against a synthetic archive."""

import os
import sqlite3
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import art


def synthetic_art_db():
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE blobs (blob_id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " hash TEXT UNIQUE, size INTEGER, content BLOB);"
        "CREATE TABLE art (name TEXT PRIMARY KEY COLLATE NOCASE,"
        " blob_id INTEGER REFERENCES blobs(blob_id), author TEXT,"
        " created_at TEXT, lines INTEGER);")
    pieces = {
        "dir/skull.ans": "\x1b[31m  ___\x1b[0m\n\x1b[1;37m (o o)\x1b[0m\n",
        "plain.txt": "hello\nworld\n",
        "irc.ans": "\x0304,01red on black\x03 plain\n",
    }
    for name, text in pieces.items():
        raw = text.encode()
        cur = db.execute(
            "INSERT INTO blobs(hash,size,content) VALUES (?,?,?)",
            (name, len(raw), zlib.compress(raw)))
        db.execute("INSERT INTO art(name,blob_id) VALUES (?,?)",
                   (name, cur.lastrowid))
    db.commit()
    db.close()
    return path


def test_parse_grid_ansi_and_irc():
    rows = art.parse_grid("\x1b[31mred\x1b[0m plain")
    assert [c for c, _, _ in rows[0]] == list("red plain")
    assert rows[0][0][1] == art.ANSI16[1]
    assert rows[0][4][1] == art.DEFAULT_FG
    rows = art.parse_grid("\x0304,01x\x03y")
    assert rows[0][0][1] == art.IRC_COLORS[4]
    assert rows[0][0][2] == art.IRC_COLORS[1]
    assert rows[0][1][1] == art.DEFAULT_FG
    rows = art.parse_grid("\x1b[38;5;196mhot\x1b[48;2;1;2;3mbg")
    assert rows[0][0][1] == (255, 0, 0)
    assert rows[0][3][2] == (1, 2, 3)


def test_art_db_lookup_search():
    db = art.ArtDB(synthetic_art_db())
    assert db.count() == 3
    assert db.get("skull.ans")["name"] == "dir/skull.ans"  # suffix lookup
    assert db.get("PLAIN.TXT")["name"] == "plain.txt"
    assert db.get("nope") is None
    assert db.search("skull") == ["dir/skull.ans"]
    assert db.search(r"/\.ans$/") == ["dir/skull.ans", "irc.ans"]
    assert db.search("", hidden={"plain.txt"}) == ["dir/skull.ans", "irc.ans"]
    piece = db.get("plain.txt")
    assert art.piece_text(piece) == "hello\nworld\n"
    assert db.random_name(hidden={"dir/skull.ans", "plain.txt", "irc.ans"}) \
        is None


def test_render_png_and_cache():
    cache = tempfile.mkdtemp()
    text = "\x1b[32m  /\\\x1b[0m\n\x1b[33m /  \\\x1b[0m\n"
    png, scaled = art.render_png(text, cache_dir=cache)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert scaled is False
    assert len(os.listdir(cache)) == 1
    png2, _ = art.render_png(text, cache_dir=cache)
    assert png2 == png
    assert len(os.listdir(cache)) == 1  # cache hit, no re-render file


def test_render_guards():
    try:
        art.render_png("x" * (art.MAX_SOURCE_BYTES + 1))
        raise AssertionError("expected source guard")
    except ValueError as exc:
        assert "render guard" in str(exc)
    wide = "x" * 500 + "\n"
    _png, scaled = art.render_png(wide)
    assert scaled is True  # 500 cols * cell > 2000px canvas cap


def test_strip_and_color_detect():
    assert art.has_color("\x1b[31mx")
    assert not art.has_color("plain")
    assert art.strip_codes("\x1b[31mred\x1b[0m") == "red"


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
