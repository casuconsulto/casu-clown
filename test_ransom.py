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
        self.assertEqual(params, ["text", "artist", "seed"])

    def test_guild_gate_fail_closed(self):
        old_only, old_id = bot.RANSOM_GUILD_ONLY, bot.RANSOM_GUILD_ID
        try:
            bot.RANSOM_GUILD_ONLY, bot.RANSOM_GUILD_ID = True, "123"
            self.assertTrue(bot._ransom_allowed(123))
            self.assertFalse(bot._ransom_allowed(999))
            self.assertFalse(bot._ransom_allowed(None))
            bot.RANSOM_GUILD_ID = ""
            self.assertFalse(bot._ransom_allowed(123))
            bot.RANSOM_GUILD_ONLY = False
            self.assertTrue(bot._ransom_allowed(None))
        finally:
            bot.RANSOM_GUILD_ONLY, bot.RANSOM_GUILD_ID = old_only, old_id

    def test_cooldown(self):
        bot._ransom_last.clear()
        self.assertEqual(bot._ransom_cooldown_left(7, now=1000.0), 0.0)
        bot._ransom_last[7] = 1000.0
        self.assertGreater(bot._ransom_cooldown_left(7, now=1005.0), 0.0)
        self.assertEqual(
            bot._ransom_cooldown_left(7, now=1000.0 + bot.RANSOM_COOLDOWN_S),
            0.0)
        bot._ransom_last.clear()

    def test_waveform_shape(self):
        wf = base64.b64decode(bot._ransom_waveform(make_wav()))
        self.assertEqual(len(wf), 64)
        self.assertTrue(all(0 <= b <= 255 for b in wf))
        self.assertGreater(max(wf), 100)  # real signal, not flat
        # garbage in -> flat fallback, still valid base64 bytes
        wf2 = base64.b64decode(bot._ransom_waveform(b"not a wav"))
        self.assertEqual(len(wf2), 64)

    def test_note_names_skipped(self):
        note = bot._ransom_note(
            {"said": 3, "total": 5, "skipped": ["xyzzy", "plugh"]})
        self.assertIn("3/5", note)
        self.assertIn("xyzzy", note)
        self.assertIn("plugh", note)
        clean = bot._ransom_note({"said": 2, "total": 2, "skipped": []})
        self.assertNotIn("can't say", clean)


if __name__ == "__main__":
    unittest.main()
