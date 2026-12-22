"""cooldown overrides (oz dec 19 2026): precedence, persist, backstop."""
import os
import tempfile
import unittest

from clown import router
from clown.dispatch import Ctx, Engine
from clown.store import Store


def make_engine():
    path = os.path.join(tempfile.mkdtemp(), "clown.db")
    store = Store(path)
    # dl is a service toy now: fake transport declared-errors fast
    def transport(method, url, headers, body, timeout):
        return 400, {}, b'{"error": "dl failed \u2014 bad url"}'
    eng = Engine(store, registry=router.build_registry(),
                 toy_transport=transport,
                 toy_environ={"MU_TOY_DL_SECRET": "s"})
    return eng, store, path


def ctx(user=111, channel=222, roles=()):
    return Ctx(user_id=user, user_name="ghosty", channel_id=channel,
               channel_name="bot-commands", guild_id=999,
               roles=set(roles))


class TestCooldownOverrides(unittest.TestCase):
    def test_precedence(self):
        _, store, _ = make_engine()
        self.assertEqual(store.cooldown_resolve(111, 222, "dl", 60),
                         (60, "default"))
        store.cooldown_override_set("channel", 222, "", 30)
        self.assertEqual(store.cooldown_resolve(111, 222, "dl", 60),
                         (30, "channel"))
        store.cooldown_override_set("channel", 222, "dl", 20)
        self.assertEqual(store.cooldown_resolve(111, 222, "dl", 60)[0], 20)
        store.cooldown_override_set("user", 111, "", 0)
        self.assertEqual(store.cooldown_resolve(111, 222, "dl", 60),
                         (0, "user"))
        store.cooldown_override_set("user", 111, "dl", 5)
        self.assertEqual(store.cooldown_resolve(111, 222, "dl", 60),
                         (5, "user-verb"))

    def test_persist_and_reset(self):
        _, store, path = make_engine()
        store.cooldown_override_set("user", 111, "", 0, by="oz")
        store.close()
        store2 = Store(path)
        self.assertEqual(store2.cooldown_resolve(111, 222, "dl", 60)[0], 0)
        self.assertEqual(store2.cooldown_override_reset("user", 111), 1)
        self.assertEqual(store2.cooldown_resolve(111, 222, "dl", 60)[0], 60)

    def test_zero_override_bypasses_dl_cooldown(self):
        eng, store, _ = make_engine()
        store.cooldown_override_set("user", 111, "", 0)
        # dl with bad url fails fast but must not cooldown-block second try
        r1 = eng.run_verb(ctx(), "dl", "notaurl")
        r2 = eng.run_verb(ctx(), "dl", "notaurl")
        self.assertNotIn("cooldown", r2.text)

    def test_default_dl_cooldown_still_applies(self):
        eng, _, _ = make_engine()
        eng.run_verb(ctx(), "dl", "notaurl")
        r2 = eng.run_verb(ctx(), "dl", "notaurl")
        self.assertIn("cooldown", r2.text)

    def test_hourly_backstop(self):
        eng, store, _ = make_engine()
        store.cooldown_override_set("user", 111, "", 0)
        for _ in range(600):
            store.log_event("verb", "dl u=111 c=222")
        r = eng.run_verb(ctx(), "helo", "")
        self.assertIn("abuse backstop", r.text)

    def test_cooldown_info_verb(self):
        eng, store, _ = make_engine()
        store.cooldown_override_set("user", 111, "", 0)
        r = eng.run_verb(ctx(), "cooldown", "")
        self.assertIn("all verbs: 0s", r.text)


if __name__ == "__main__":
    unittest.main()
