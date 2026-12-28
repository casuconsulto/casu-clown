"""casu-clown toy registry (PLATFORM-SPEC.md §3-§7, §10): manifest
validation refusals, merged registry from the real toys.d, verb-name
pinning, envelope caps, toy-down vs declared errors, hmac roundtrip,
dice proof toy, keyword/slash param parity. no discord import; runs
under system python3 and the gigglebitch-api venv alike."""

import base64
import copy
import json
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import command_table as table
from clown import registry
from clown.dispatch import Ctx
from clown.toys import dice

TOYS_D = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "toys.d")


def load_real():
    reg = registry.Registry.load_dir(TOYS_D)
    assert reg.refused == [], reg.refused
    return reg


def ctx(user_id=1, name="someone"):
    return Ctx(user_id=user_id, user_name=name, channel_id=10,
               channel_name="general", guild_id=99, roles={"member"})


def minimal_manifest(**overrides):
    manifest = {
        "toy": "probe", "version": "1.0.0", "kind": "core",
        "commands": [{
            "name": "probe", "desc": "a probe verb", "aliases": [],
            "gate": "anyone", "cooldown_user": 5,
            "cooldown_channel": 0, "guild_scope": "clown-guild",
            "surface": {"keyword": True, "slash": None},
            "params": [],
        }],
        "listeners": [],
    }
    manifest.update(overrides)
    return manifest


def refused(manifest, needle, reg=None):
    reg = reg or registry.Registry()
    before = (dict(reg.toys), dict(reg.by_name), dict(reg.aliases),
              dict(reg.slash_paths))
    try:
        reg.register_toy(manifest)
    except registry.ManifestError as exc:
        assert needle in str(exc), f"{needle!r} not in {exc}"
    else:
        raise AssertionError(f"expected refusal containing {needle!r}")
    after = (reg.toys, reg.by_name, reg.aliases, reg.slash_paths)
    assert after == before, "refusal must leave the registry unchanged"
    return reg


# -- merged registry from the real toys.d -------------------------------

def test_real_toys_d_merges_clean():
    reg = load_real()
    assert set(reg.toys) == {"clown-core", "dl", "glitch", "ransom",
                             "bacalima", "dice"}
    # core generated from the table minus dl; /mu exactly at cap
    assert len(reg.toys["clown-core"].commands) \
        == len(table.COMMANDS) - 1
    assert reg.mu_child_count() == 25
    # help grouping: core first, manifest order inside (§4.4)
    groups = reg.help_names()
    assert groups[0][0] == "clown-core"
    assert groups[0][1][0] == "markov"
    assert dict(groups)["bacalima"] == []
    # autocomplete over merged names; keyword set excludes slash-only
    assert "glitch" in reg.autocomplete_names("gli")
    assert "ransom" in reg.autocomplete_names("ran")
    assert "dl" in reg.keyword_names()
    assert "roll" in reg.keyword_names()  # dice, lane C
    assert dict(groups)["dice"] == ["roll"]
    assert "glitch" not in reg.keyword_names()
    assert "ransom" not in reg.keyword_names()
    # aliases resolve; owners are toy ids
    assert reg.resolve("figlet").name == "toilet"
    assert reg.resolve("toilet").command.owner == "clown-core"
    assert reg.resolve("dl").command.owner == "dl"
    # slash tree snapshot shape (§10 golden input)
    displays = [row["display"] for row in reg.slash_tree()]
    for expected in ("/mu markov", "/mu art play", "/mu ai why",
                     "/dl", "/glitch", "/dsl", "/library add",
                     "/preset build", "/palette save", "/ransom"):
        assert expected in displays, expected
    assert "/mu dl" not in displays and "/mu glitch" not in displays
    # autocomplete sources routed to owning toys
    sources = reg.autocomplete_sources()
    assert sources["art"] == ["clown-core"]
    assert sources["preset"] == ["glitch"]
    assert sources["dsl_query"] == ["glitch"]
    # hashes are stable across loads
    again = load_real()
    assert again.surface_hash() == reg.surface_hash()
    assert again.toys["glitch"].manifest_hash \
        == reg.toys["glitch"].manifest_hash


def test_verb_name_pinning_dl_ransom_glitch():
    reg = load_real()
    dl = reg.resolve("dl")
    assert dl.keyword and dl.slash_display == "/dl"
    assert dl.cooldown_user == 60 and dl.cooldown_channel == 30
    assert dl.heavy and dl.guild_scope == "clown-guild"
    assert dl.gate == "anyone"
    assert [p.name for p in dl.params] == ["url", "format"]
    assert dl.params[0].required
    assert dl.params[1].choices == ("auto", "video", "audio",
                                     "image", "text")
    assert dl.params[1].default == "auto"
    # bot.py's exact slash wording preserved alongside the table row
    assert dl.slash_desc == \
        "download public web multimedia as attachment (fb/ig/yt/…)"
    assert dl.param_extras["format"]["slash_choices"] == \
        ["auto", "video", "image", "text", "audio"]
    assert reg.toys["dl"].kind == "service"
    assert "interim_in_process" not in reg.toys["dl"].manifest
    assert reg.toys["dl"].base_url == "http://127.0.0.1:8028"

    ransom = reg.resolve("ransom")
    assert not ransom.keyword and ransom.slash_display == "/ransom"
    assert ransom.cooldown_user == 10 and ransom.cooldown_channel == 0
    assert ransom.guild_scope == "env-guild" and not ransom.heavy
    assert [p.name for p in ransom.params] == [
        "text", "artist", "seed", "sources", "gap", "pitch",
        "pitch_vary", "engine", "timing", "speechiness",
        "boundary_extend"]
    by_name = {p.name: p for p in ransom.params}
    assert by_name["text"].required
    assert by_name["seed"].type == "int" and by_name["seed"].default == 0
    assert by_name["sources"].type == "bool"
    assert by_name["gap"].type == "float"
    assert ransom.param_extras["gap"]["min"] == -0.05
    assert ransom.param_extras["gap"]["max"] == 1.0
    assert ransom.param_extras["pitch"]["min"] == -12.0
    assert by_name["engine"].choices == ("rubberband", "ffmpeg",
                                          "phasevocoder")
    assert by_name["timing"].default == "model"
    assert by_name["boundary_extend"].default is True

    glitch_names = reg.toys["glitch"].verb_names
    assert glitch_names == [
        "glitch", "dsl", "library.add", "library.list", "library.show",
        "library.delete", "library.share", "library.unshare",
        "preset.save", "preset.list", "preset.delete", "preset.share",
        "preset.build", "palette.save", "palette.list",
        "palette.delete", "palette.share"]
    for name in glitch_names:
        command = reg.resolve(name)
        assert not command.keyword, name  # no invented keyword forms
        assert command.slash_top_level, name
        assert command.guild_scope == "any", name
        assert command.cooldown_user == 0, name
    glitch = reg.resolve("glitch")
    gparams = {p.name: p for p in glitch.params}
    assert gparams["image"].type == "attachment"
    assert gparams["seed"].default == 343
    assert gparams["save"].type == "bool"
    assert gparams["preset"].autocomplete == "preset"
    assert gparams["image_id"].autocomplete == "image_id"
    scope = {p.name: p for p in reg.resolve("library.add").params}
    assert scope["image"].required
    assert scope["scope"].choices == ("user", "server", "global")
    assert reg.resolve("library.add").param_extras["scope"][
        "choice_labels"]["user"] == "yours"
    groups = {g["path"]: g["desc"]
              for g in reg.toys["glitch"].slash_groups}
    assert groups[("library",)] == "your glitch image library"

    bacalima = reg.toys["bacalima"]
    assert bacalima.kind == "async" and bacalima.commands == ()
    assert bacalima.listeners[0]["kind"] == "channel-attachments"
    assert bacalima.listeners[0]["channel_id_env"] \
        == "BACALIMA_CHANNEL_ID"
    assert bacalima.listeners[0]["attachment_kinds"] == ["audio"]


def test_core_generated_rows_match_table():
    reg = load_real()
    for row in table.COMMANDS:
        if row.name == "dl":
            continue
        merged = reg.resolve(row.name)
        assert merged is not None, row.name
        assert merged.desc == row.desc
        assert merged.gate == row.gate
        assert merged.cooldown_user == row.cooldown_user
        assert merged.cooldown_channel == row.cooldown_channel
        assert merged.aliases == row.aliases
        assert merged.keyword
        assert merged.slash_path == row.slash_path
        assert merged.guild_scope == "clown-guild"
        assert [p.name for p in merged.params] \
            == [p.name for p in row.params]
    heavy = {c.name for c in reg.commands() if c.heavy}
    assert heavy == {"dl", "chainsaw", "art", "toilet"}


# -- validation refusals --------------------------------------------------

def test_refusal_collisions():
    reg = load_real()
    clash = minimal_manifest()
    clash["commands"][0]["name"] = "markov"
    refused(clash, "collides", reg)
    clash = minimal_manifest()
    clash["commands"][0]["aliases"] = ["figlet"]  # core alias
    refused(clash, "collides", reg)
    clash = minimal_manifest()
    clash["commands"][0]["name"] = "probe2"
    clash["commands"][0]["surface"] = {
        "keyword": False,
        "slash": {"path": ["glitch"], "top_level": True}}
    refused(clash, "slash path /glitch collides", reg)
    # leaf vs group: /library is a group, cannot also be a command
    clash = minimal_manifest()
    clash["commands"][0]["surface"] = {
        "keyword": False,
        "slash": {"path": ["library"], "top_level": True}}
    refused(clash, "both a command and a group", reg)
    # duplicate toy id
    refused(minimal_manifest(toy="dl"), "already registered", reg)


def test_refusal_mu_cap():
    # /mu is full in the real registry: one more /mu child refuses
    reg = load_real()
    extra = minimal_manifest()
    extra["commands"][0]["surface"] = {
        "keyword": True,
        "slash": {"path": ["probe"], "top_level": False}}
    refused(extra, "25", reg)
    # a subgroup child under an existing /mu subgroup is not a new
    # child... but art/ai subgroups have room; use a fresh registry
    # with 26 single-segment /mu verbs instead
    big = minimal_manifest(toy="big")
    big["commands"] = [{
        "name": f"verb{i}", "desc": "x", "aliases": [],
        "gate": "anyone", "cooldown_user": 0, "cooldown_channel": 0,
        "guild_scope": "clown-guild",
        "surface": {"keyword": True,
                    "slash": {"path": [f"verb{i}"],
                              "top_level": False}},
        "params": []} for i in range(26)]
    refused(big, "cap")
    big["commands"] = big["commands"][:25]
    reg2 = registry.Registry()
    reg2.register_toy(big)
    assert reg2.mu_child_count() == 25


def test_refusal_gates_scopes_cooldowns():
    bad = minimal_manifest()
    bad["commands"][0]["gate"] = "operator"
    refused(bad, "operator gate is tacitus-only")
    bad = minimal_manifest()
    bad["commands"][0]["gate"] = "admin"
    refused(bad, "bad gate")
    bad = minimal_manifest()
    bad["commands"][0]["guild_scope"] = "everywhere"
    refused(bad, "bad guild_scope")
    bad = minimal_manifest()
    bad["commands"][0]["cooldown_user"] = -1
    refused(bad, "cooldown_user")
    bad = minimal_manifest(timeout_s=901)
    refused(bad, "timeout_s")
    bad = minimal_manifest(toy="Bad Toy")
    refused(bad, "bad toy id")
    bad = minimal_manifest(kind="service")  # no base_url/hmac
    refused(bad, "service toy needs")
    bad = minimal_manifest(surprise=True)
    refused(bad, "unknown key")


def test_refusal_params():
    bad = minimal_manifest()
    bad["commands"][0]["params"] = [{"name": "x", "type": "emoji"}]
    refused(bad, "bad param type")
    bad = minimal_manifest()
    bad["commands"][0]["params"] = [{"name": "x", "type": "choice"}]
    refused(bad, "choice param needs")
    bad = minimal_manifest()
    bad["commands"][0]["desc"] = "x" * 101
    refused(bad, "desc")
    # required after optional on slash
    bad = minimal_manifest()
    bad["commands"][0]["surface"] = {
        "keyword": False,
        "slash": {"path": ["probe"], "top_level": True}}
    bad["commands"][0]["params"] = [
        {"name": "maybe", "type": "str"},
        {"name": "must", "type": "str", "required": True}]
    refused(bad, "required param")
    # no surface at all
    bad = minimal_manifest()
    bad["commands"][0]["surface"] = {"keyword": False, "slash": None}
    refused(bad, "no surface")
    # min > max, default outside choices
    bad = minimal_manifest()
    bad["commands"][0]["params"] = [
        {"name": "x", "type": "float", "min": 2, "max": 1}]
    refused(bad, "min > max")
    bad = minimal_manifest()
    bad["commands"][0]["params"] = [
        {"name": "x", "type": "choice", "choices": ["a"],
         "default": "b"}]
    refused(bad, "not in choices")


def test_load_dir_collects_refusals():
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "good.json"), "w") as handle:
            json.dump(minimal_manifest(), handle)
        with open(os.path.join(tmp, "bad.json"), "w") as handle:
            json.dump(minimal_manifest(toy="bad", kind="nope"), handle)
        with open(os.path.join(tmp, "broken.json"), "w") as handle:
            handle.write("{not json")
        reg = registry.Registry.load_dir(tmp)
    assert set(reg.toys) == {"probe"}
    assert len(reg.refused) == 2


def test_manifest_hash_drift():
    manifest = minimal_manifest()
    first = registry.manifest_hash(manifest)
    assert first == registry.manifest_hash(copy.deepcopy(manifest))
    changed = copy.deepcopy(manifest)
    changed["commands"][0]["desc"] = "a different probe"
    assert registry.manifest_hash(changed) != first


# -- keyword/slash parity -------------------------------------------------

def test_keyword_slash_param_parity_manifest_command():
    reg = load_real()
    dl = reg.resolve("dl").command
    keyword = table.parse_keyword(
        dl, "https://example.com/post/1 audio")
    slash = table.normalize_slash_params(
        dl, {"url": "https://example.com/post/1", "format": "audio"})
    assert keyword == slash == {
        "url": "https://example.com/post/1", "format": "audio"}
    # defaults agree too
    assert table.parse_keyword(dl, "https://example.com/x") == \
        table.normalize_slash_params(
            dl, {"url": "https://example.com/x"}) == {
                "url": "https://example.com/x", "format": "auto"}
    # and a generated core command keeps table parity
    markov = reg.resolve("markov").command
    assert table.parse_keyword(markov, "12 the glitch") == \
        table.normalize_slash_params(
            markov, {"length": 12, "seed": "the glitch"})


# -- envelope caps ----------------------------------------------------------

def _b64(data):
    return base64.b64encode(data).decode()


def test_envelope_ok_and_reply():
    env = registry.validate_envelope({
        "text": "here", "ephemeral": False,
        "files": [{"name": "a.txt", "content_type": "text/plain",
                   "data_b64": _b64(b"hello")}],
        "voice": {"data_b64": _b64(b"ogg"), "duration_s": 1.5,
                  "waveform_b64": _b64(b"\x01\x02")},
        "followups": [{"text": "sources: ...", "ephemeral": True}],
        "flavor": "success"})
    assert env.text == "here" and env.flavor == "success"
    assert env.files[0].data == b"hello"
    assert env.voice.duration_s == 1.5
    assert env.followups[0].ephemeral
    reply = registry.envelope_to_reply(env)
    assert reply.text == "here" and reply.files == [("a.txt", b"hello")]
    # regression (oz 2026-12-27): single-file envelope must not
    # also fill legacy file_bytes, or the surface attaches twice.
    assert reply.file_bytes is None and reply.file_name is None
    silent = registry.validate_envelope({"silent": True})
    assert registry.envelope_to_reply(silent) is None


def test_envelope_caps():
    env = registry.validate_envelope({"text": "x" * 5000})
    assert len(env.text) == 2000  # text truncates, §4.2
    cases = [
        ({"files": [{"name": f"f{i}", "data_b64": _b64(b"x")}
                    for i in range(11)]}, {}),
        ({"files": [{"name": "big", "data_b64": _b64(b"x" * 100)}]},
         {"max_file_bytes": 10}),
        ({"files": [{"name": "a", "data_b64": _b64(b"x" * 60)},
                    {"name": "b", "data_b64": _b64(b"x" * 60)}]},
         {"max_total_bytes": 100}),
        ({"files": [{"name": "a", "data_b64": "!!!not-b64!!!"}]}, {}),
        ({"text": 42}, {}),
        ({"flavor": "smug"}, {}),
        ({"followups": [{"followups": [{"text": "deep"}]}]}, {}),
        ("not an object", {}),
    ]
    for obj, kwargs in cases:
        try:
            registry.validate_envelope(obj, **kwargs)
        except registry.ToyDownError as exc:
            assert exc.failure_class == "malformed", exc
        else:
            raise AssertionError(f"expected malformed refusal: {obj!r}")


# -- generic invoke client: down vs declared -------------------------------

def fake_transport(status, payload):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append((method, url, headers, body, timeout))
        raw = payload if isinstance(payload, bytes) \
            else json.dumps(payload).encode()
        return status, {}, raw
    transport.calls = calls
    return transport


def client(transport, secret="toy-secret"):
    return registry.ToyClient("http://127.0.0.1:8026", secret,
                              timeout_s=180, transport=transport,
                              toy_id="dl")


def test_invoke_success_signs_and_sends_ctx():
    transport = fake_transport(200, {"text": "downloaded",
                                     "files": []})
    env = client(transport).invoke(
        "dl", {"url": "https://example.com/x", "format": "auto"},
        ctx(), request_id="rid123")
    assert env.text == "downloaded"
    method, url, headers, body, timeout = transport.calls[0]
    assert method == "POST" and url.endswith("/toy/invoke")
    assert timeout == 180
    # signature verifies under the seam scheme, path only
    assert registry.verify_signature(
        "toy-secret", headers, "POST", "/toy/invoke", body)
    sent = json.loads(body)
    assert sent["request_id"] == "rid123" and sent["verb"] == "dl"
    assert sent["params"]["format"] == "auto"
    assert sent["ctx"]["user_id"] == 1
    assert sent["ctx"]["is_member"] is True
    assert sent["ctx"]["exempt"] is False


def test_invoke_declared_error_vs_down():
    declared = client(fake_transport(
        400, {"error": "that url is login-walled"}))
    try:
        declared.invoke("dl", {"url": "x"}, ctx())
    except registry.ToyDeclaredError as exc:
        assert str(exc) == "that url is login-walled"
    else:
        raise AssertionError("expected ToyDeclaredError")

    for status, payload in ((500, {"traceback": "boom"}),
                            (502, b"<html>bad gateway</html>"),
                            (200, b"not json"),
                            (200, {"files": [{"name": "x",
                                              "data_b64": "!!"}]})):
        try:
            client(fake_transport(status, payload)).invoke(
                "dl", {"url": "x"}, ctx())
        except registry.ToyDeclaredError:
            raise AssertionError("down must not read as declared")
        except registry.ToyDownError:
            pass
        else:
            raise AssertionError(
                f"expected ToyDownError for {status} {payload!r}")

    def timeout_transport(*args):
        raise TimeoutError("slow")
    try:
        client(timeout_transport).invoke("dl", {}, ctx())
    except registry.ToyDownError as exc:
        assert exc.failure_class == "timeout"
    else:
        raise AssertionError("expected timeout ToyDownError")

    def refused_transport(*args):
        raise ConnectionRefusedError("nope")
    try:
        client(refused_transport).invoke("dl", {}, ctx())
    except registry.ToyDownError as exc:
        assert exc.failure_class == "down"
    else:
        raise AssertionError("expected ToyDownError")

    # unset secret fails closed: nothing is sent
    transport = fake_transport(200, {"text": "x"})
    try:
        client(transport, secret="").invoke("dl", {}, ctx())
    except registry.ToyDownError:
        assert transport.calls == []
    else:
        raise AssertionError("expected fail-closed ToyDownError")


def test_degradation_text_clown_voice():
    assert registry.clown_voice_down("dl", "sorry, my brane is soup") \
        == "sorry, my brane is soup (dl is down — try again in a bit)"
    assert registry.clown_voice_down("ransom") \
        == "(ransom is down — try again in a bit)"


def test_healthz_manifest_autocomplete_client():
    transport = fake_transport(200, {"ok": True, "version": "1.0.0"})
    assert client(transport).healthz()["ok"] is True
    assert transport.calls[0][1].endswith("/toy/healthz")
    transport = fake_transport(200, {"toy": "dl", "version": "1.0.0"})
    assert client(transport).manifest()["toy"] == "dl"
    transport = fake_transport(
        200, {"values": ["x" * 150] + [f"v{i}" for i in range(30)]})
    values = client(transport).autocomplete("preset", "x")
    assert len(values) == 25 and len(values[0]) == 100
    assert "source=preset" in transport.calls[0][1]

    def boom(*args):
        raise OSError("down")
    assert client(boom).autocomplete("preset", "x") == []
    assert client(fake_transport(500, {})).autocomplete("p") == []
    try:
        client(boom).healthz()
    except registry.ToyDownError:
        pass
    else:
        raise AssertionError("expected ToyDownError")


# -- hmac roundtrip -----------------------------------------------------------

def test_hmac_sign_verify_roundtrip():
    body = b'{"verb":"dl"}'
    headers = registry.sign_request("s3cret", "POST", "/toy/invoke",
                                    body, ts=1000, nonce="abc")
    assert registry.verify_signature(
        "s3cret", headers, "POST", "/toy/invoke", body, now=1100)
    # tampered body / wrong secret / wrong path / expired all fail
    assert not registry.verify_signature(
        "s3cret", headers, "POST", "/toy/invoke", b"{}", now=1100)
    assert not registry.verify_signature(
        "other", headers, "POST", "/toy/invoke", body, now=1100)
    assert not registry.verify_signature(
        "s3cret", headers, "POST", "/toy/healthz", body, now=1100)
    assert not registry.verify_signature(
        "s3cret", headers, "POST", "/toy/invoke", body, now=2000)
    assert not registry.verify_signature(
        "", headers, "POST", "/toy/invoke", body, now=1100)
    # replay cache: second use of the same nonce fails
    cache = {}
    assert registry.verify_signature(
        "s3cret", headers, "POST", "/toy/invoke", body, now=1100,
        nonce_cache=cache)
    assert not registry.verify_signature(
        "s3cret", headers, "POST", "/toy/invoke", body, now=1100,
        nonce_cache=cache)


# -- dice proof toy -------------------------------------------------------------

def test_dice_registers_and_rolls():
    # lane C: dice manifest lives in toys.d/dice.json, identical to
    # the in-code MANIFEST; handlers attach via register_all
    with open(os.path.join(TOYS_D, "dice.json")) as handle:
        assert json.load(handle) == dice.MANIFEST
    reg = load_real()
    assert reg.toys["dice"].id == "dice"
    assert reg.handler_for("roll") is None  # manifest only, no handler yet
    from clown.toys import register_all
    assert register_all(reg) == []
    roll = reg.resolve("roll")
    assert roll.keyword and roll.slash_path is None
    assert roll.cooldown_user == 5 and roll.guild_scope == "clown-guild"
    assert reg.mu_child_count() == 25  # cap untouched
    assert reg.handler_for("roll") is dice.roll

    dice._rng = random.Random(343)
    expected = random.Random(343).randint(1, 6)
    reply = dice.roll(ctx(name="oz"), {"sides": 6})
    assert f"d6 → {expected}" in reply.text
    assert reply.text.startswith("oz: 🎲")
    # default sides via keyword parse parity shape
    params = table.parse_keyword(roll.command, "")
    assert params == {"sides": 6}
    assert table.parse_keyword(roll.command, "20") == {"sides": 20}
    dice._rng = random.Random(7)
    coin = dice.roll(ctx(), {"sides": 2})
    assert "coin flip" in coin.text
    assert "heads" in coin.text or "tails" in coin.text
    for bad in (1, 0, -6, 10001, "six"):
        reply = dice.roll(ctx(), {"sides": bad})
        assert reply.ephemeral and ":roll" in reply.text
    # crit/fumble lines exist
    class FixedRng:
        def __init__(self, value):
            self.value = value

        def randint(self, lo, hi):
            return self.value
    dice._rng = FixedRng(20)
    assert "natural max" in dice.roll(ctx(), {"sides": 20}).text
    dice._rng = FixedRng(1)
    assert "natural 1" in dice.roll(ctx(), {"sides": 20}).text
    dice._rng = random.Random()


def test_register_toy_api_forms():
    reg = registry.Registry()
    # dict form + handlers + hooks stored
    hooks = (lambda message: None,)
    toy = registry.register_toy(
        reg, minimal_manifest(),
        handlers={"probe": lambda c, p: None},
        register_slash=lambda tree: None, message_hooks=hooks)
    assert reg.handler_for("probe") is not None
    assert toy.message_hooks == hooks
    assert toy.register_slash is not None
    # handler for an undeclared verb refuses, atomically
    reg2 = registry.Registry()
    try:
        reg2.register_toy(minimal_manifest(),
                          handlers={"nope": lambda c, p: None})
    except registry.ManifestError as exc:
        assert "undeclared verb" in str(exc)
        assert reg2.toys == {}
    else:
        raise AssertionError("expected refusal")
    # path form
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "probe.json")
        with open(path, "w") as handle:
            json.dump(minimal_manifest(), handle)
        reg3 = registry.Registry()
        toy3 = reg3.register_toy(path)
        assert toy3.source == path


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
