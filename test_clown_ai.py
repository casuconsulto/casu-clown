"""ai participant tests (spec §10, phase 4): layered cheap gate,
budget/cooldown (unprompted only), never two unprompted, kill/env,
eligibility, opt-out/bot/command, absurdity persona, classifier
parse, model picker, why/stats. provider is a fake — no network.
"""

import os
import random
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import ai_participant
from clown import dispatch
from clown.store import Store

GUILD = 1581939894119301251
ROOM = 555


class FakeProvider:
    def __init__(self, classify="silent phatic"):
        self.calls = []
        self.classify = classify

    def __call__(self, model, messages, max_tokens, timeout):
        self.calls.append((model, messages, max_tokens))
        if max_tokens == 8:  # classifier
            return self.classify, 40
        return "the purple does a small violence. i approve becausewise.", 120


def make_engine(provider=None, env=None, catalog=None):
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.unlink(path)
    store = Store(path)
    for line in ["the glitch eats the image and the image eats back",
                 "mu learns from public chat here and mocks gently"] * 6:
        store.train_message(line, channel_id=ROOM)
    engine = dispatch.Engine(
        store, guild_id=GUILD, rng=random.Random(3),
        ai_provider=provider or FakeProvider(),
        ai_catalog=catalog or (lambda: [
            "openai/gpt-oss-20b", "llama-3.1-8b-instant",
            "openai/gpt-oss-120b"]),
        ai_env=env if env is not None else {"MU_AI_ENABLED": "1"})
    return engine


def ctx(user_id=1, roles=("member",), channel_id=ROOM, **kw):
    return dispatch.Ctx(
        user_id=user_id, user_name=f"user{user_id}",
        channel_id=channel_id, channel_name="bot-commands",
        guild_id=GUILD, roles=set(roles),
        channel_public=True, channel_listening=True, **kw)


def awake(engine, absurdity=2):
    engine.store.ai_room_set(ROOM, enabled=True, absurdity=absurdity,
                             by="test")


def test_room_off_by_default_and_enable_gates():
    engine = make_engine()
    member, mod = ctx(), ctx(user_id=2, roles=("mod",))
    # off by default: gate silent layer0
    d = engine.participant.consider(member, "mu hi there friend",
                                    mentioned_mu=True)
    assert not d["speak"] and d["reason"] == "layer0:room-off"
    # member cannot enable; mod can; announcement + topic change
    reply = engine.handle_keyword(member, "mu ai on")
    assert "mod-only" in reply.text
    reply = engine.handle_keyword(mod, "mu ai on")
    assert "awake in here" in reply.text
    assert reply.ai_room_change == {"enabled": True, "absurdity": 2}
    # ineligible room refused even for admin
    back = ctx(user_id=3, roles=("admin",), channel_id=999)
    back.channel_public = back.channel_listening = False
    reply = engine.handle_keyword(back, "mu ai on")
    assert "can't wake here" in reply.text
    assert engine.store.ai_room_get(999) is None
    # absurdity dial + off
    reply = engine.handle_keyword(mod, "mu ai absurd 3")
    assert "absurdity" in reply.text and "3" in reply.text
    assert engine.store.ai_room_get(ROOM)["absurdity"] == 3
    reply = engine.handle_keyword(mod, "mu ai off")
    assert reply.ai_room_change == {"enabled": False}
    assert not engine.store.ai_room_get(ROOM)["enabled"]


def test_gate_layers():
    provider = FakeProvider()
    engine = make_engine(provider=provider)
    awake(engine)
    p = engine.participant
    now = time.time()
    p.note_human(ROOM, now=now - 60)
    # layer 0 hard rules
    for kwargs, reason in [
            ({"is_bot": True}, "bot-author"),
            ({"is_command": True}, "command"),
            ({"mentions_other_bot": True}, "other-bot"),
            ({"eligible": False}, "ineligible")]:
        d = p.consider(ctx(), "hello there room", now=now, **kwargs)
        assert not d["speak"] and reason in d["reason"], d
    d = p.consider(ctx(), "https://example.com/x", now=now)
    assert d["reason"] == "layer0:url-only"
    engine.store.set_opt_out(7, True)
    d = p.consider(ctx(user_id=7), "mu hello?", mentioned_mu=True,
                   now=now)
    assert d["reason"] == "layer0:opted-out"
    # plain phatic dies at layer 1, no provider call
    calls = len(provider.calls)
    d = p.consider(ctx(), "ok", now=now)
    assert not d["speak"] and d["layer"] == 1, d
    assert len(provider.calls) == calls
    # mention must-speak, generation only
    d = p.consider(ctx(), "mu what do you think of this piece",
                   mentioned_mu=True, now=now)
    assert d["speak"] and d["prompted"] and d["reason"] == "layer0:mention"
    assert "becausewise" in d["text"]
    # never two unprompted: mu just spoke, next unprompted silent
    p.note_human(ROOM, now=now + 200)  # human spoke since
    d = p.consider(ctx(user_id=8),
                   "anyone know why the toilet font renders sideways?",
                   now=now + 200)
    assert d["speak"] and not d["prompted"], d  # layer1 question+kw
    d = p.consider(ctx(user_id=9),
                   "what about the markov chain, is it learning?",
                   now=now + 400)
    assert not d["speak"] and d["reason"] == "layer0:mu-spoke-last", d


def test_borderline_classifier():
    provider = FakeProvider(classify="speak question")
    engine = make_engine(provider=provider)
    awake(engine)
    p = engine.participant
    now = time.time()
    p.note_human(ROOM, now=now - 30)
    context = [{"author": "a", "text": "the image eats back",
                "is_mu": False, "at": now - 20}]
    d = p.consider(ctx(), "is it eating the image",
                   context=context, reply_to_anyone=True, now=now)
    # borderline band reaches layer 3 classifier (smallest model)
    assert d["layer"] == 3 and d["speak"], d
    assert any(m == ai_participant.DEFAULT_CLASSIFIER
               for m, _msgs, _mt in provider.calls)
    stats = engine.store.ai_gate_stats()
    assert stats["layers"].get(3, 0) >= 1
    # unparseable classifier = silent
    provider2 = FakeProvider(classify="banana")
    engine2 = make_engine(provider=provider2)
    awake(engine2)
    engine2.participant.note_human(ROOM, now=now - 30)
    d = engine2.participant.consider(
        ctx(), "is it eating the image", context=context,
        reply_to_anyone=True, now=now)
    assert not d["speak"] and "unparseable" in d["reason"], d


def test_budget_cooldown_unprompted_only():
    engine = make_engine()
    awake(engine)
    p = engine.participant
    now = time.time()
    # fill unprompted hourly budget
    for i in range(ai_participant.UNPROMPTED_PER_HOUR_ROOM):
        engine.store.ai_record_speech(
            ROOM, False, "layer1:test", "m", 10, 2, "line",
            now=now - 60)
    p.note_human(ROOM, now=now - 10)
    p.rooms[str(ROOM)]["human_since_mu"] = True
    p.rooms[str(ROOM)]["last_mu_at"] = 0
    d = p.consider(ctx(), "anyone know why the toilet font is sideways?",
                   now=now)
    assert not d["speak"] and d["reason"] == "budget:hour-room", d
    # prompted ignores budget + cooldown entirely
    d = p.consider(ctx(), "mu hi", mentioned_mu=True, now=now)
    assert d["speak"] and d["prompted"], d
    # cooldown: unprompted inside 90s of last unprompted line
    engine2 = make_engine()
    awake(engine2)
    p2 = engine2.participant
    p2.note_mu_spoke(ROOM, prompted=False, now=now)
    p2.note_human(ROOM, now=now + 10)
    d = p2.consider(ctx(), "what about the markov chain learning?",
                    now=now + 30)
    assert not d["speak"] and d["reason"] == "cooldown:room", d
    d = p2.consider(ctx(), "mu hi", mentioned_mu=True, now=now + 30)
    assert d["speak"], d


def test_token_cap_and_admin_exempt():
    engine = make_engine(env={"MU_AI_ENABLED": "1",
                              "MU_AI_DAILY_TOKEN_CAP": "100"})
    awake(engine)
    engine.store.ai_debit_tokens(150)
    p = engine.participant
    now = time.time()
    p.note_human(ROOM, now=now - 10)
    # member prompted: canned out-of-breath, once
    d = p.consider(ctx(), "mu hi", mentioned_mu=True, now=now)
    assert d["speak"] and d["text"] == ai_participant.OUT_OF_BREATH, d
    d = p.consider(ctx(user_id=2), "mu hi again", mentioned_mu=True,
                   now=now + 5)
    assert not d["speak"] and "canned-throttled" in d["reason"], d
    # admin/owner prompted: cap never blocks (oz 0-cooldown)
    admin = ctx(user_id=3, roles=("admin",))
    d = p.consider(admin, "mu hi", mentioned_mu=True, now=now + 10)
    assert d["speak"] and "becausewise" in d["text"], d
    # unprompted at cap: silent
    p.note_human(ROOM, now=now + 500)
    d = p.consider(ctx(user_id=4),
                   "anyone know why the toilet font is sideways?",
                   now=now + 500)
    assert not d["speak"] and d["reason"] == "budget:daily-tokens", d


def test_kill_env_and_no_key_fail_closed():
    engine = make_engine(env={"MU_AI_ENABLED": "0"})
    awake(engine)
    d = engine.participant.consider(ctx(), "mu hi", mentioned_mu=True)
    assert not d["speak"] and d["reason"] == "layer0:env-off"
    engine = make_engine()
    awake(engine)
    engine.store.ai_kill(by="test")
    d = engine.participant.consider(ctx(), "mu hi", mentioned_mu=True)
    assert not d["speak"] and d["reason"] in (
        "layer0:room-off", "layer0:killed"), d
    # no key, no provider: fail closed, canned for prompted
    engine = make_engine(env={"MU_AI_ENABLED": "1"})
    engine.participant._provider = None
    engine.participant.api_key = ""
    awake(engine)
    d = engine.participant.consider(ctx(), "mu hi", mentioned_mu=True)
    assert d["text"] == ai_participant.OUT_OF_BREATH, d
    assert "no api key" in engine.participant.status_line()


def test_persona_absurdity_and_model_picker():
    for level in range(4):
        prompt = ai_participant.persona_prompt(level)
        assert f"absurdity {level}" in prompt
        assert "becausewise" in prompt and "lowercase" in prompt
    engine = make_engine()
    mod = ctx(user_id=2, roles=("mod",))
    reply = engine.handle_keyword(mod, "mu ai model")
    assert "gpt-oss-20b" in reply.text and "classifier pinned" in reply.text
    reply = engine.handle_keyword(mod, "mu ai model openai/gpt-oss-120b")
    assert "gpt-oss-120b" in reply.text
    assert engine.participant.model() == "openai/gpt-oss-120b"
    reply = engine.handle_keyword(mod, "mu ai model nope-9000")
    assert "not in the endpoint catalog" in reply.text
    reply = engine.handle_keyword(ctx(), "mu ai model llama-3.1-8b-instant")
    assert "mod-only" in reply.text
    assert engine.autocomplete("model", "gpt") == [
        "openai/gpt-oss-120b", "openai/gpt-oss-20b"]


def test_why_and_stats():
    engine = make_engine()
    awake(engine)
    mod = ctx(user_id=2, roles=("mod",))
    engine.participant.note_human(ROOM)
    engine.participant.consider(ctx(), "ok")
    engine.participant.consider(ctx(), "mu hi there",
                                mentioned_mu=True)
    reply = engine.handle_keyword(ctx(), "mu why")
    assert "spoke" in reply.text and "layer0:mention" in reply.text
    reply = engine.handle_keyword(mod, "mu ai stats")
    assert "decisions" in reply.text and "classifier rate" in reply.text
    reply = engine.handle_keyword(ctx(), "mu ai stats")
    assert "mod-only" in reply.text
    status = engine.status_text(ctx())
    assert "ai participant:" in status and "rooms awake: 1" in status
