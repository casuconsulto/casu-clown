"""phase 5 seam tests: hmac accept/reject/replay, endpoints, caps,
throttle enforcement + owner/admin exemption (oz dec 14)."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clown import seam as seam_mod
from clown.dispatch import Ctx, Engine
from clown.store import Store

def fresh():
    d = tempfile.mkdtemp()
    return Store(os.path.join(d, "c.sqlite3"))

def test_hmac_reject_replay():
    s = seam_mod.Seam(fresh(), "sekret")
    ts, nonce = str(int(time.time())), "n1"
    sig = seam_mod.sign("sekret", ts, nonce, "GET", "/clown/healthz", b"")
    h = {"x-casu-timestamp": ts, "x-casu-nonce": nonce,
         "x-casu-signature": sig}
    assert s.verify(h, "GET", "/clown/healthz", b"")
    assert not s.verify(h, "GET", "/clown/healthz", b"")  # replay
    h2 = dict(h, **{"x-casu-nonce": "n2", "x-casu-signature": "0"*64})
    assert not s.verify(h2, "GET", "/clown/healthz", b"")
    stale = str(int(time.time()) - 1000)
    h3 = {"x-casu-timestamp": stale, "x-casu-nonce": "n3",
          "x-casu-signature": seam_mod.sign(
              "sekret", stale, "n3", "GET", "/clown/healthz", b"")}
    assert not s.verify(h3, "GET", "/clown/healthz", b"")

def test_endpoints_url_flavor_throttle_ai_purge():
    store = fresh()
    s = seam_mod.Seam(store, "x", guild_id="123")
    store.url_record("https://example.com/a", "c1", "u1")
    store.url_record("https://example.org/b", "c1", "u2")
    code, out = s.handle("GET", "/clown/url?mode=find&q=example.com", {})
    assert code == 200 and out["total"] == 1
    code, out = s.handle("GET", "/clown/url?mode=list&limit=5", {})
    assert out["total"] == 2 and len(out["rows"]) == 2
    code, out = s.handle("POST", "/clown/flavor/add",
                         {"kind": "excuse", "text": "test excuse {nick}",
                          "by": "u1"})
    assert out["inserted"]
    code, out = s.handle("POST", "/clown/flavor/add",
                         {"kind": "excuse", "text": "test excuse {nick}"})
    assert not out["inserted"]  # insert-or-ignore
    code, out = s.handle("POST", "/clown/throttle",
                         {"target": "markov", "param": "cooldown_s",
                          "value": "60"})
    assert out["throttle"]["markov"]["cooldown_s"] == "60"
    code, out = s.handle("POST", "/clown/ai-room",
                         {"channel_id": "c9", "state": "on", "by": "u1"})
    assert out["ai"]["rooms"][0]["enabled"]
    code, out = s.handle("POST", "/clown/ai-room",
                         {"channel_id": "c9", "state": "absurd",
                          "absurdity": 3})
    assert out["ai"]["rooms"][0]["absurdity"] == 3
    code, out = s.handle("POST", "/clown/ai-room", {"state": "kill"})
    assert out["ai"]["killed"] and not out["ai"]["rooms"][0]["enabled"]
    code, out = s.handle("POST", "/clown/purge",
                         {"user_id": "u1", "what": "urls"})
    assert out["counts"]["urls"] == 1
    code, out = s.handle("GET", "/clown/healthz", {})
    assert code == 200 and out["guild_gate"] and out["counts"]["urls"] == 1

def test_event_caps_and_exempt():
    store = fresh()
    s = seam_mod.Seam(store, "x")
    ev = {"kind": "excuse", "source": "deploy", "summary": "failed",
          "channel_id": "c1"}
    code, out = s.handle("POST", "/clown/event", ev)
    assert out["emit"] and out["phrase"]
    code, out = s.handle("POST", "/clown/event", ev)
    assert not out["emit"] and out["reason"] == "channel-cap"
    code, out = s.handle("POST", "/clown/event", dict(ev, exempt=True))
    assert out["emit"]  # owner/admin actor exempt from all caps

def test_throttle_enforcement_and_exemption():
    store = fresh()
    eng = Engine(store, guild_id="123")
    member = Ctx(user_id=1, user_name="m", channel_id=9,
                 channel_name="bot-commands", guild_id=123,
                 roles={"member"})
    r1 = eng.run_verb(member, "excuse")
    r2 = eng.run_verb(member, "excuse")
    assert "cooldown" in r2.text
    admin = Ctx(user_id=2, user_name="a", channel_id=9,
                channel_name="bot-commands", guild_id=123,
                roles={"admin"})
    for _ in range(3):
        assert "cooldown" not in eng.run_verb(admin, "excuse").text
    owner = Ctx(user_id=3, user_name="o", channel_id=9,
                channel_name="bot-commands", guild_id=123, is_owner=True)
    for _ in range(3):
        assert "cooldown" not in eng.run_verb(owner, "excuse").text
    # throttle off: member gets excuse+note, admin exempt entirely
    store.throttle_set("excuse", "enabled", "0")
    eng._throttle_cache = None
    member2 = Ctx(user_id=4, user_name="m2", channel_id=9,
                  channel_name="bot-commands", guild_id=123,
                  roles={"member"})
    assert "throttled off" in eng.run_verb(member2, "excuse").text
    assert "throttled" not in eng.run_verb(admin, "excuse").text
    # cooldown_s cannot loosen below half the spec floor (excuse=5s)
    assert eng._throttle_cooldown("excuse", 5) == 5  # unset -> spec
    store.throttle_set("excuse", "cooldown_s", "0")
    eng._throttle_cache = None
    assert eng._throttle_cooldown("excuse", 5) == 2.5

def test_mu_np_silence():
    from clown import np as np_mod
    import io, json as _json
    class Resp:
        status = 200
        def __init__(self, payload): self._b = _json.dumps(payload).encode()
        def read(self, n=-1): return self._b
        def __enter__(self): return self
        def __exit__(self, *a): pass
    idle = lambda req, timeout=3: Resp(
        {"ok": True, "is_playing": False, "stale": False,
         "track": {"title": "x"}})
    assert np_mod.np_line(opener=idle) == ""
    playing = lambda req, timeout=3: Resp(
        {"ok": True, "is_playing": True, "stale": False,
         "track": {"title": "song", "artist": "ozmos",
                   "short_url": "/listen/abc/"}})
    assert np_mod.np_line(link=True, opener=playing) == \
        "♪ NP: song - ozmos · https://tunes.casuconsulto.click/listen/abc/"
    def boom(req, timeout=3): raise OSError("down")
    assert np_mod.np_line(opener=boom) == ""
