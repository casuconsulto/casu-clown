"""verify /ransom: command shape, guild gate, cooldown, waveform, note.

no server, no discord login — pure helpers driven directly.
run: python3 -m unittest test_ransom
"""
import base64
import io
import math
import struct
import unittest
import wave

import bot
from clown.toys import ransom as adapter


def make_wav(seconds=0.5, rate=16000, amp=20000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(amp * math.sin(2 * math.pi * 220 * i / rate)))
            for i in range(int(seconds * rate)))
        w.writeframes(frames)
    return buf.getvalue()


class TestRansomCommand(unittest.TestCase):
    def test_command_registered(self):
        names = [c.name for c in bot.bot.tree.get_commands()]
        self.assertIn("ransom", names)
        cmd = bot.bot.tree.get_command("ransom")
        params = [p.name for p in cmd.parameters]
        self.assertEqual(params, [
            "text", "artist", "seed", "sources", "gap", "pitch",
            "pitch_vary", "engine", "timing", "speechiness",
            "boundary_extend"])
        by_name = {p.name: p for p in cmd.parameters}
        # web-ui parity: same defaults and ranges as POST /api/say
        self.assertEqual(by_name["gap"].default, 0.0)
        self.assertEqual((by_name["gap"].min_value,
                          by_name["gap"].max_value), (-0.05, 1.0))
        self.assertEqual((by_name["pitch"].min_value,
                          by_name["pitch"].max_value), (-12.0, 12.0))
        self.assertEqual((by_name["pitch_vary"].min_value,
                          by_name["pitch_vary"].max_value), (0.0, 6.0))
        self.assertEqual(by_name["speechiness"].default, 1.0)
        self.assertEqual((by_name["speechiness"].min_value,
                          by_name["speechiness"].max_value), (0.0, 2.0))
        self.assertEqual(by_name["boundary_extend"].default, True)
        self.assertEqual(by_name["sources"].default, False)
        self.assertEqual(
            [c.value for c in by_name["engine"].choices],
            ["rubberband", "ffmpeg", "phasevocoder"])
        self.assertEqual(
            [c.value for c in by_name["timing"].choices],
            ["model", "constant"])

    def test_guild_gate_fail_closed(self):
        old_only, old_id = adapter.RANSOM_GUILD_ONLY, adapter.RANSOM_GUILD_ID
        try:
            adapter.RANSOM_GUILD_ONLY, adapter.RANSOM_GUILD_ID = True, "123"
            self.assertTrue(adapter._ransom_allowed(123))
            self.assertFalse(adapter._ransom_allowed(999))
            self.assertFalse(adapter._ransom_allowed(None))
            adapter.RANSOM_GUILD_ID = ""
            self.assertFalse(adapter._ransom_allowed(123))
            adapter.RANSOM_GUILD_ONLY = False
            self.assertTrue(adapter._ransom_allowed(None))
        finally:
            adapter.RANSOM_GUILD_ONLY, adapter.RANSOM_GUILD_ID = old_only, old_id

    def test_cooldown(self):
        adapter._ransom_last.clear()
        self.assertEqual(adapter._ransom_cooldown_left(7, now=1000.0), 0.0)
        adapter._ransom_last[7] = 1000.0
        self.assertGreater(adapter._ransom_cooldown_left(7, now=1005.0), 0.0)
        self.assertEqual(
            adapter._ransom_cooldown_left(7, now=1000.0 + adapter.RANSOM_COOLDOWN_S),
            0.0)
        adapter._ransom_last.clear()
        # oz dec 14: owner + admin role get 0 cooldown
        adapter._ransom_last[7] = 1000.0
        self.assertEqual(
            adapter._ransom_cooldown_left(7, now=1001.0, exempt=True), 0.0)
        adapter._ransom_last.clear()

        class Role:
            def __init__(self, name):
                self.name = name

        class User:
            def __init__(self, uid, roles=()):
                self.id, self.roles = uid, [Role(r) for r in roles]

        class Guild:
            owner_id = 99

        self.assertTrue(adapter._cooldown_exempt(User(99), Guild()))
        self.assertTrue(adapter._cooldown_exempt(User(1, ("Admin",)), Guild()))
        self.assertFalse(adapter._cooldown_exempt(User(1, ("mod",)), Guild()))
        self.assertFalse(adapter._cooldown_exempt(User(1), None))

    def test_waveform_shape(self):
        wf = base64.b64decode(adapter._ransom_waveform(make_wav()))
        self.assertEqual(len(wf), 64)
        self.assertTrue(all(0 <= b <= 255 for b in wf))
        self.assertGreater(max(wf), 100)  # real signal, not flat
        # garbage in -> flat fallback, still valid base64 bytes
        wf2 = base64.b64decode(adapter._ransom_waveform(b"not a wav"))
        self.assertEqual(len(wf2), 64)

    def test_note_names_skipped(self):
        note = adapter._ransom_note(
            {"said": 3, "total": 5, "skipped": ["xyzzy", "plugh"]})
        self.assertIn("3/5", note)
        self.assertIn("xyzzy", note)
        self.assertIn("plugh", note)
        clean = adapter._ransom_note({"said": 2, "total": 2, "skipped": []})
        self.assertNotIn("can't say", clean)

    def test_note_echoes_input_and_expansion(self):
        note = adapter._ransom_note(
            {"said": 3, "total": 3, "skipped": [],
             "words": [{"token": "three"}, {"token": "hundred"},
                       {"token": "forty"}]}, "343")
        self.assertIn("> 343", note)
        self.assertIn("> three hundred forty", note)
        plain = adapter._ransom_note(
            {"said": 1, "total": 1, "skipped": [],
             "words": [{"token": "hello"}]}, "hello")
        self.assertEqual(plain.count("> hello"), 1)


    def test_body_forwards_all_params(self):
        body = adapter._ransom_body(
            "we[gap=0.5] have your attention", " Adele ", 7, 0.2,
            -3.0, 1.5, "ffmpeg", "constant", 0.5, False)
        self.assertEqual(body, {
            # in-text word[param] syntax passes through untouched
            "text": "we[gap=0.5] have your attention",
            "seed": 7, "gap": 0.2, "pitch": -3.0, "pitch_vary": 1.5,
            "engine": "ffmpeg", "timing": "constant",
            "speechiness": 0.5, "boundary_extend": False,
            "artist": "Adele"})
        bare = adapter._ransom_body("hello", None, 0, 0.0, 0.0, 0.0,
                                "rubberband", "model", 1.0, True)
        self.assertNotIn("artist", bare)

    def test_sources_lists_words_and_skipped(self):
        payload = {"said": 2, "total": 3, "words": [
            {"token": "we", "skipped": False, "artist": "Adele",
             "song": "Hello", "confidence": 0.91,
             "flagged_fallback": False},
            {"token": "xyzzy", "skipped": True, "artist": None,
             "song": None, "confidence": None,
             "flagged_fallback": False},
            {"token": "attention", "skipped": False,
             "artist": "Tommy Wright III", "song": "Gangsta",
             "confidence": 0.5, "flagged_fallback": True}]}
        chunks = adapter._ransom_sources(payload)
        self.assertEqual(len(chunks), 1)
        self.assertIn("`we` — Adele — Hello (conf 0.91)", chunks[0])
        self.assertIn("`xyzzy` — skipped", chunks[0])
        self.assertIn("[flagged fallback]", chunks[0])

    def test_sources_chunks_under_limit(self):
        payload = {"said": 60, "total": 60, "words": [
            {"token": f"word{i}", "skipped": False,
             "artist": "Some Artist With A Long Name",
             "song": "A Fairly Long Song Title Here",
             "confidence": 0.5, "flagged_fallback": False}
            for i in range(60)]}
        chunks = adapter._ransom_sources(payload)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 1900 for c in chunks))

    def test_error_names_bad_token(self):
        class FakeResp:
            status_code = 400
            text = ""
            def json(self):
                return {"error": "word-params: unknown param 'bogus' "
                                 "in token 'we[bogus=1]'"}
        self.assertIn("we[bogus=1]", adapter._ransom_error(FakeResp()))


if __name__ == "__main__":
    unittest.main()
