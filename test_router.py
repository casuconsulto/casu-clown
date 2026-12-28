"""casu-clown router integration (PLATFORM-SPEC.md lane C): registry
built from toys.d + in-process dice handler, dispatch parity
keyword vs slash params (core + roll), roll guild gate + cooldown
through run_verb, toy-down degradation via fake transport, seam
/clown/toys* hmac accept/reject + register drift + reload
last-known-good, slash inventory assertion. zero user-visible
change beyond :roll is pinned by the help test."""

import json
import os
import random
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import command_table, router, seam as seam_mod
from clown.dispatch import Ctx, Engine, Reply
from clown.store import Store
from clown.toys import dice

GUILD = 99


def make_engine(reg=None, **kwargs):
    store = Store(os.path.join(tempfile.mkdtemp(), "c.sqlite3"))
    if reg is None:
        reg = router.build_registry()
    return Engine(store, guild_id=str(GUILD), registry=reg, **kwargs)


def ctx(user_id=1, channel_id=10, guild_id=GUILD, roles=("member",)):
    return Ctx(user_id=user_id, user_name=f"user{user_id}",
               channel_id=channel_id, channel_name="general",
               guild_id=guild_id, roles=set(roles))


# -- dispatch parity + roll through run_verb ------------------------------

def test_keyword_slash_param_parity_core_and_roll():
    eng = make_engine()
    # core verb: same params dict shape, same handler output
    keyword = eng.handle_keyword(ctx(1), ":arith.encode the glitch")
    slash = eng.run_verb(ctx(2), "arith.encode",
                         params={"text": "the glitch"})
    assert keyword.text.split(": ", 1)[1] \
        == slash.text.split(": ", 1)[1]
    # roll: keyword text and slash-shaped params agree (seeded rng;
    # roll has no slash surface, parity is the params contract)
    dice._rng = random.Random(343)
    keyword = eng.handle_keyword(ctx(3), ":roll 20")
    dice._rng = random.Random(343)
    slash = eng.run_verb(ctx(4), "roll", params={"sides": 20})
    assert keyword.text.replace("user3", "user4") == slash.text
    dice._rng = random.Random(343)
    default = eng.handle_keyword(ctx(5), ":roll")
    assert "d6" in default.text or "coin" in default.text
    dice._rng = random.Random()


def test_roll_guild_gate_and_cooldown():
    eng = make_engine()
    # guild gate: clown-guild scope refuses other guilds (cult)
    reply = eng.handle_keyword(ctx(1, guild_id=12345), ":roll")
    assert "only lives in casuconsulto.click" in reply.text
    assert reply.ephemeral
    # cooldown from the dice manifest (5s user) via run_verb
    assert "🎲" in eng.handle_keyword(ctx(2), ":roll").text \
        or "coin" in eng.handle_keyword(ctx(22), ":roll 2").text
    blocked = eng.handle_keyword(ctx(2), ":roll")
    assert "cooldown" in blocked.text and blocked.ephemeral
    # stored 0s override (Ghosty shape) bypasses, verb string "roll"
    eng.store.cooldown_override_set("user", 2, "roll", 0)
    assert "cooldown" not in eng.handle_keyword(ctx(2), ":roll").text
    # exempt neither checked nor recorded
    admin = ctx(3, roles=("admin",))
    for _ in range(3):
        assert "cooldown" not in eng.handle_keyword(admin,
                                                    ":roll").text
    # parse-after-cooldown: bad sides inside cooldown reports
    # cooldown first, exactly like core verbs
    eng.handle_keyword(ctx(4), ":roll")
    assert "cooldown" in eng.handle_keyword(ctx(4), ":roll nope").text


def test_help_autocomplete_didyoumean_merged():
    eng = make_engine()
    # bare :help = "help with what?" + primer (oz 2026-12-28)
    reply = eng.handle_keyword(ctx(1), ":help")
    assert reply.text.startswith("help with what?")
    assert ":commands" in reply.text
    # :commands lists all commands incl. toy verbs
    listing = eng.handle_keyword(ctx(11), ":commands").text
    assert ":roll" in listing and ":markov*" in listing
    assert "/glitch" in listing
    assert ":roll" in eng.handle_keyword(ctx(2), ":help roll").text
    # :help <verb> works for slash-only toy verbs (merged registry)
    glitch_help = eng.handle_keyword(ctx(3), ":help glitch").text
    assert "/glitch" in glitch_help
    # autocomplete over merged names incl. toy verbs
    assert eng.autocomplete("verb", "rol") == ["roll"]
    assert "glitch" in eng.autocomplete("verb", "gli")
    assert "ransom" in eng.autocomplete("verb", "ran")
    # did-you-mean suggests keyword verbs, incl. roll
    reply = eng.handle_keyword(ctx(4, channel_id=77), ":rol")
    assert "did you mean" in reply.text and ":roll" in reply.text
    # slash-only toys do not become keyword verbs
    reply = eng.handle_keyword(ctx(5, channel_id=78), ":ransom hi")
    assert reply is None or "did you mean" in reply.text


def test_dl_service_invoke_no_in_process_handler():
    # dl extracted 2026-12-21 (§8.3): no handler attached, router
    # invokes casu-dl over the generic protocol.
    reg = router.build_registry()
    assert reg.handler_for("dl") is None
    assert reg.handler_for("roll") is dice.roll
    assert not reg.toys["dl"].manifest.get("interim_in_process")
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append((method, url, json.loads(body)))
        return 200, {}, json.dumps({
            "text": "downloaded",
            "files": [{"name": "x.mp4", "data_b64": "ZGF0YQ=="}],
        }).encode()

    eng = make_engine(reg, toy_transport=transport,
                      toy_environ={"MU_TOY_DL_SECRET": "s"})
    reply = eng.run_verb(ctx(1), "dl",
                         params={"url": "https://example.com/x",
                                 "format": "audio"})
    assert reply.text == "downloaded"
    assert calls[0][0] == "POST"
    assert calls[0][1].endswith(":8028/toy/invoke")
    assert calls[0][2]["params"] == {
        "url": "https://example.com/x", "format": "audio"}
    # dl cooldowns unchanged (60s user from the manifest)
    assert "cooldown" in eng.run_verb(
        ctx(1), "dl", params={"url": "https://example.com/y"}).text


def test_health_polling_circuit_breaker_and_plug():
    reg = router.build_registry()
    reg.register_toy(PROBE_MANIFEST)
    svc = router.ToyService(reg)
    env = {"MU_TOY_PROBE_SECRET": "probe-secret",
           "MU_TOY_DL_SECRET": "s"}

    def down(method, url, headers, body, timeout):
        raise OSError("refused")

    for _ in range(2):
        svc.poll_once(environ=env, transport=down)
    assert svc.health["probe"]["state"] == "degraded"
    svc.poll_once(environ=env, transport=down)
    assert svc.health["probe"]["state"] == "down"
    assert svc.summary()["counts"]["states"]["down"] >= 1
    # circuit open: invoke short-circuits, no cooldown burn
    eng = make_engine(reg, toy_transport=down, toy_environ=env)
    reply = eng.handle_keyword(ctx(9), ":probe")
    assert "probe is down" in reply.text
    reply2 = eng.handle_keyword(ctx(9), ":probe")
    assert "cooldown" not in reply2.text
    # plug carries toy health segments
    plug = eng.run_verb(ctx(10), "plug").text
    assert "toys:" in plug and "probe ✗(down)" in plug
    # recovery resets
    def up(method, url, headers, body, timeout):
        return 200, {}, b'{"ok": true}'
    svc.poll_once(environ=env, transport=up)
    assert svc.health["probe"]["state"] == "up"
    assert svc.health["probe"]["failures"] == 0


# -- toy-down degradation via fake transport --------------------------------

PROBE_MANIFEST = {
    "toy": "probe", "version": "1.0.0", "kind": "service",
    "base_url": "http://127.0.0.1:8026",
    "auth": {"scheme": "hmac", "secret_env": "MU_TOY_PROBE_SECRET"},
    "timeout_s": 5,
    "commands": [{
        "name": "probe", "desc": "a probe verb", "aliases": [],
        "gate": "anyone", "cooldown_user": 5, "cooldown_channel": 0,
        "guild_scope": "clown-guild",
        "surface": {"keyword": True, "slash": None}, "params": []}],
    "listeners": [],
}


def probe_engine(transport):
    reg = router.build_registry()
    reg.register_toy(PROBE_MANIFEST)
    return make_engine(
        reg, toy_transport=transport,
        toy_environ={"MU_TOY_PROBE_SECRET": "probe-secret"})


def test_toy_down_degradation_fake_transport():
    def refused(*args):
        raise ConnectionRefusedError("nope")

    eng = probe_engine(refused)
    reply = eng.handle_keyword(ctx(1), ":probe")
    assert reply.ephemeral
    assert "(probe is down — try again in a bit)" in reply.text
    assert "ConnectionRefused" not in reply.text  # no raw exception
    # failure after dispatch leaves the cooldown standing (§7)
    assert "cooldown" in eng.handle_keyword(ctx(1), ":probe").text
    # core verbs unaffected by the down toy
    assert eng.handle_keyword(ctx(2), ":helo").text == "helo user2"


def test_toy_declared_error_and_success_envelope():
    def declared(method, url, headers, body, timeout):
        return 400, {}, json.dumps(
            {"error": "that probe is login-walled"}).encode()

    eng = probe_engine(declared)
    reply = eng.handle_keyword(ctx(1), ":probe")
    assert reply.ephemeral
    assert "that probe is login-walled" in reply.text

    def ok(method, url, headers, body, timeout):
        assert url.endswith("/toy/invoke")
        return 200, {}, json.dumps({"text": "probed!"}).encode()

    eng = probe_engine(ok)
    reply = eng.handle_keyword(ctx(1), ":probe")
    assert reply.text == "probed!" and not reply.ephemeral


def test_registry_build_refusal_degrades_to_table():
    class FakeLog:
        def __init__(self):
            self.errors = []

        def error(self, *args):
            self.errors.append(args)

        def info(self, *args):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "bad.json"), "w") as handle:
            handle.write("{not json")
        log = FakeLog()
        reg = router.build_registry(toys_dir=tmp, log=log)
    assert reg.refused and log.errors  # refused = logged loudly
    assert "roll" in reg.by_name       # dice in-process fallback
    eng = make_engine(reg)
    # core verb still serves via command-table fallback
    assert eng.handle_keyword(ctx(1), ":helo").text == "helo user1"
    assert eng.handle_keyword(ctx(2), ":roll") is not None


# -- seam /clown/toys* hmac + register/reload --------------------------------

def seam_server(toys):
    store = Store(os.path.join(tempfile.mkdtemp(), "c.sqlite3"))
    seam = seam_mod.Seam(store, "sekret", guild_id=str(GUILD),
                         toys=toys,
                         toy_secrets={"dl": "dl-secret"})
    server = seam.serve(port=0)
    return seam, server, server.server_address[1]


def signed(port, method, path, payload=None, secret="sekret",
           nonce=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    ts = str(int(time.time()))
    nonce = nonce or f"n{time.time_ns()}"
    headers = {"x-casu-timestamp": ts, "x-casu-nonce": nonce,
               "x-casu-signature": seam_mod.sign(
                   secret, ts, nonce, method, path, body),
               "content-type": "application/json"}
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body or None,
        headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_seam_toys_endpoints_hmac():
    reg = router.build_registry()
    service = router.ToyService(reg)
    _seam, server, port = seam_server(service)
    try:
        # hmac accept: summary with toys/verbs/hashes/refused
        code, out = signed(port, "GET", "/clown/toys")
        assert code == 200, out
        by_id = {t["toy"]: t for t in out["toys"]}
        assert set(by_id) == {"clown-core", "bacalima", "dice", "dl",
                              "glitch", "ransom"}
        assert by_id["dice"]["verbs"] == ["roll"]
        assert by_id["dice"]["state"] == "up"
        assert by_id["glitch"]["state"] == "unknown"
        assert by_id["glitch"]["adapter"].startswith("clown/toys/glitch.py")
        assert len(by_id["dl"]["manifest_hash"]) == 64
        assert out["refused"] == [] and out["mu_children"] == 25
        assert out["counts"]["registered"] == 6
        # hmac reject: wrong secret and unsigned both 401
        code, out = signed(port, "GET", "/clown/toys",
                           secret="wrong")
        assert code == 401 and out == {"error": "bad signature"}
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/clown/toys", method="GET")
        try:
            urllib.request.urlopen(request, timeout=5)
            raise AssertionError("unsigned must 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        # healthz gains toy counts, existing fields intact
        code, out = signed(port, "GET", "/clown/healthz")
        assert code == 200 and out["ok"] and out["guild_gate"]
        assert out["toys"]["registered"] == 6
        assert out["toys"]["verbs"] == len(reg.by_name)
        # register: toy secret only (auth split §6) — the
        # operator secret is a 401 here, dl's secret is a 401 on
        # the operator discovery endpoint above
        code, out = signed(port, "POST", "/clown/toys/register", {
            "toy": "dl", "version": "1.0.0",
            "manifest_hash": reg.toys["dl"].manifest_hash})
        assert code == 401, out
        code, out = signed(port, "GET", "/clown/toys",
                           secret="dl-secret")
        assert code == 401, out
        # hash match = up; drift = degraded, surface same;
        # verbs in payload ignored (cannot mint); unknown toy 404
        code, out = signed(port, "POST", "/clown/toys/register", {
            "toy": "dl", "version": "1.0.0",
            "manifest_hash": reg.toys["dl"].manifest_hash},
            secret="dl-secret")
        assert code == 200 and out["state"] == "up" \
            and not out["drift"]
        code, out = signed(port, "POST", "/clown/toys/register", {
            "toy": "dl", "version": "9.9.9",
            "manifest_hash": "0" * 64, "verbs": ["evil"]},
            secret="dl-secret")
        assert code == 200 and out["state"] == "degraded" \
            and out["drift"] and out["ignored"] == ["verbs"]
        assert out["verbs"] == ["dl"] and "evil" not in reg.by_name
        # unknown toy has no secret configured: fail closed 401
        # (register still cannot mint; the manifest is the surface)
        code, out = signed(port, "POST", "/clown/toys/register",
                           {"toy": "nope", "verbs": ["evil"]},
                           secret="dl-secret")
        assert code == 401, out
        code, out = signed(port, "POST", "/clown/toys/register", {},
                           secret="dl-secret")
        assert code == 401, out
    finally:
        server.shutdown()


def test_seam_toys_reload_last_known_good():
    reg = router.build_registry()
    adopted = []

    def bad_rebuild():
        candidate = router.build_registry()
        candidate.refused.append(("toys.d/bad.json", "refused: x"))
        return candidate

    service = router.ToyService(reg, rebuild=bad_rebuild,
                                on_swap=adopted.append)
    _seam, server, port = seam_server(service)
    try:
        code, out = signed(port, "POST", "/clown/toys/reload", {})
        assert code == 200 and out["reloaded"] is False
        assert out["kept_last_known_good"] is True
        assert out["refused"] and adopted == []
        assert service.registry is reg  # surface unchanged
        # clean reload swaps and adopts
        service.rebuild = lambda: router.build_registry()
        code, out = signed(port, "POST", "/clown/toys/reload", {})
        assert code == 200 and out["reloaded"] is True
        assert adopted and adopted[0] is service.registry
        assert "dice" in out["accepted"]
        # hmac reject on reload too
        code, _out = signed(port, "POST", "/clown/toys/reload", {},
                            secret="wrong")
        assert code == 401
    finally:
        server.shutdown()


# -- slash inventory assertion ------------------------------------------------

def test_slash_inventory_assertion():
    reg = router.build_registry()
    top = {"glitch", "dsl", "library", "preset", "palette", "mu",
           "ransom", "dl"}
    assert router.check_slash_inventory(
        top, [f"c{i}" for i in range(25)], reg) == []
    # missing top-level, extra top-level, wrong /mu count, no registry
    assert router.check_slash_inventory(top - {"dl"},
                                        [f"c{i}" for i in range(25)],
                                        reg)
    assert router.check_slash_inventory(top | {"roll"},
                                        [f"c{i}" for i in range(25)],
                                        reg)
    assert router.check_slash_inventory(top, ["only"], reg)
    assert router.check_slash_inventory(
        top, [f"c{i}" for i in range(25)], None)
    # registry disagreement (empty registry: /mu children 0)
    from clown import registry as registry_mod
    assert router.check_slash_inventory(
        top, [f"c{i}" for i in range(25)], registry_mod.Registry())


def test_slash_inventory_via_surface_helper():
    from clown import discord_surface

    class FakeCommand:
        def __init__(self, name, commands=()):
            self.name = name
            self.commands = list(commands)

    class FakeTree:
        def __init__(self, top, mu_children):
            self._top = [FakeCommand(n) for n in top]
            self._mu = FakeCommand(
                "mu", [FakeCommand(f"c{i}")
                       for i in range(mu_children)])

        def get_commands(self):
            return self._top

        def get_command(self, name):
            return self._mu if name == "mu" else None

    top = ["glitch", "dsl", "library", "preset", "palette", "mu",
           "ransom", "dl"]
    assert discord_surface.slash_inventory_problems(
        FakeTree(top, 25)) == []
    assert discord_surface.slash_inventory_problems(
        FakeTree(top[:-1], 25))
    assert discord_surface.slash_inventory_problems(
        FakeTree(top, 24))


def test_reply_files_never_duplicates():
    # oz 2026-12-27: /dl single file attached twice — reply
    # carried both files=[...] and legacy file_bytes.
    from clown import discord_surface
    both = Reply("dl", file_bytes=b"vid", file_name="a.mp4",
                 files=[("a.mp4", b"vid")])
    assert [f.filename for f in
            discord_surface._reply_files(both)] == ["a.mp4"]
    legacy = Reply("art", file_bytes=b"png", file_name="a.png")
    assert [f.filename for f in
            discord_surface._reply_files(legacy)] == ["a.png"]
    multi = Reply("dl", files=[("a.mp4", b"1"), ("b.mp4", b"2")])
    assert [f.filename for f in
            discord_surface._reply_files(multi)] == ["a.mp4", "b.mp4"]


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
