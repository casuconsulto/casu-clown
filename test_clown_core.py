"""phase 2 clown core tests: arith exact-rational (incl. the dec 13
truncation fix), markov cleanup/generation, flavor expansion, store
provenance/cooldowns/opt-out. run: python3 -m pytest test_clown_core.py
or plain python3 test_clown_core.py."""

import os
import random
import sys
import tempfile
import time
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clown import arith, flavor, markov
from clown.store import Store


def tmp_store():
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.unlink(path)
    return Store(path), path


def trained_store():
    store, path = tmp_store()
    corpus = [
        "the glitch eats the image and the image eats back",
        "mu learns from public chat here and mocks gently",
        "chainsaw engaged on the url and the chain grows",
        "arithmetic coding turns numbers into text and back",
        "good bot bad bot same bot different day",
    ]
    for line in corpus * 4:
        store.train_message(line, channel_id=123)
    return store, path


# -- arith ------------------------------------------------------------

def test_parse_and_display_exact_echo():
    assert arith.parse_unit_number("42") == Fraction(42, 100)
    assert arith.display_unit_number("42") == "0.42"
    assert arith.parse_unit_number("3/7") == Fraction(3, 7)
    assert arith.display_unit_number("3/7") == "3/7"
    long_decimal = "0.123456789012345678901234567890123456789"
    assert arith.parse_unit_number(long_decimal) == Fraction(long_decimal)
    # dec 13 fix: echo is never truncated to fixed decimals
    assert arith.display_unit_number(long_decimal) == long_decimal
    assert arith.display_unit_number(".42") == "0.42"
    assert arith.parse_unit_number("1.5") is None
    assert arith.parse_unit_number("7/7") is None
    assert arith.parse_unit_number("nope") is None
    assert arith.parse_unit_number("") is None


def test_arith_round_trip():
    store, _ = trained_store()
    model = store.arith_model("discord:global")
    for text in ["the glitch", "mu", "good bot", "arithmetic coding",
                 "the image eats back", "a"]:
        tokens = arith.normalize(text)
        encoded = model.encode_decimal_str(tokens)
        low, high = model.encode_interval(tokens)
        assert low <= Fraction(encoded) < high
        decoded = model.decode(arith.parse_unit_number(encoded))
        assert decoded == "".join(tokens), (text, encoded, decoded)


def test_arith_rare_transition_needs_more_digits():
    # a corpus where one string rides rare transitions: its interval
    # is far narrower than 1e-20, so fixed-20 truncation would drift.
    store, _ = tmp_store()
    for _ in range(200):
        store.train_message("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 1)
    store.train_message("zqxjkvb", 1)
    model = store.arith_model("discord:global")
    tokens = arith.normalize("zqxjkvb" * 6)
    low, high = model.encode_interval(tokens)
    assert high - low < Fraction(1, 10 ** 20)
    encoded = model.encode_decimal_str(tokens)
    assert len(encoded.split(".")[1]) > 20
    assert low <= Fraction(encoded) < high
    assert model.decode(Fraction(encoded)) == "zqxjkvb" * 6


def test_arith_global_fallback_and_empty():
    store, _ = trained_store()
    local = store.arith_model("discord:999999")
    assert local.empty
    global_model = store.arith_model("discord:global")
    assert not global_model.empty
    empty_store, _ = tmp_store()
    assert empty_store.arith_model("discord:global").empty
    assert empty_store.arith_model("discord:global").decode(Fraction(1, 2)) == ""


def test_arith_normalize_and_transitions():
    assert arith.normalize("Hello, WORLD! 42") == list("hello world 42")
    pairs = arith.transitions(list("ab"))
    assert pairs == [("<START>", "a"), ("a", "b"), ("b", "<END>")]


def test_arith_unseen_symbol_refused():
    store, _ = trained_store()
    model = store.arith_model("discord:global")
    try:
        model.encode_decimal_str(arith.normalize("zzzz9"))
        raise AssertionError("expected unseen symbol")
    except ValueError as exc:
        assert "unseen symbol" in str(exc)


# -- markov -----------------------------------------------------------

def test_markov_cleanup():
    assert markov.cleanup("see https://example.com/x now") == "see now"
    assert markov.cleanup("wow!!!!! really") == "wow! really"
    assert markov.cleanup("call 12345678 ok") == "call ok"
    assert markov.cleanup("<@123> hi <#456> <:wave:789>") == " hi "
    assert markov.trainable(":markov 5") == []
    assert markov.trainable("5 5 5") == []
    assert markov.trainable("hello there") == ["hello", "there"]


def test_markov_generate_and_seed_miss():
    store, _ = trained_store()
    engine = markov.Markov(store, rng=random.Random(7))
    text, err = engine.generate(length=6, seed="the")
    assert err is None and text.startswith("the ") and len(text.split()) == 6
    text, err = engine.generate(length=4, seed="the glitch")
    assert err is None and text.startswith("the glitch")
    text, err = engine.generate(seed="nonexistentword")
    assert text is None and err == ("seed", "nonexistentword")
    empty_store, _ = tmp_store()
    text, err = markov.Markov(empty_store).generate()
    assert text is None and err == "empty"


def test_markov_frequency_is_weight():
    store, _ = tmp_store()
    store.markov_train_words(["a", "b"], source="discord")
    store.markov_train_words(["a", "b"], source="discord")
    store.markov_train_words(["a", "c"], source="tcpbot-seed")
    tails = dict(store.markov_tails("a"))
    assert tails == {"b": 2, "c": 1}
    stats = store.markov_stats()
    assert stats["by_source"]["discord"]["tails"] == 4  # a->b, b->end x2
    assert stats["by_source"]["tcpbot-seed"]["tails"] == 2


# -- flavor -----------------------------------------------------------

def test_flavor_expansion():
    rng = random.Random(3)
    ctx = {"nick": "oz", "channel": "hardchats", "someone": "dj",
           "cmd": ":excuse", "err": "EPIPE"}
    out = flavor.expand("{nick} in {channel} blamed {someone} ({err})",
                        ctx, rng=rng)
    assert out == "oz in hardchats blamed dj (EPIPE)"
    assert flavor.expand("{unknown} stays", ctx, rng=rng) == "{unknown} stays"
    assert flavor.expand("{bot} {server}", ctx, rng=rng) == \
        "mu casuconsulto.click"
    day = flavor.expand("{day}", ctx, rng=rng,
                        now=time.strptime("2026-12-14", "%Y-%m-%d"))
    assert day == "monday"


def test_flavor_validate_add():
    assert flavor.validate_add("the {nick} did it") is None
    assert flavor.validate_add("@everyone look") is not None
    assert flavor.validate_add("x" * 281) is not None
    assert flavor.validate_add("{nope} var") is not None
    assert flavor.validate_add("") is not None


def test_flavor_add_insert_or_ignore():
    store, _ = tmp_store()
    assert store.flavor_add("excuse", "a brand new excuse") is True
    assert store.flavor_add("excuse", "a brand new excuse") is False
    assert store.flavor_count()["excuse"] == len(flavor.DEFAULT_EXCUSES) + 1


# -- store ------------------------------------------------------------

def test_store_mode_600_and_cooldowns():
    store, path = tmp_store()
    assert oct(os.stat(path).st_mode)[-3:] == "600"
    assert store.cooldown_left("k", 10, now=1000.0) == 0.0
    assert store.cooldown_left("k", 10, now=1005.0) == 5.0
    assert store.cooldown_left("k", 10, now=1011.0) == 0.0


def test_opt_out_round_trip():
    store, _ = tmp_store()
    assert not store.is_opted_out(42)
    store.set_opt_out(42, True)
    assert store.is_opted_out(42)
    store.set_opt_out(42, False)
    assert not store.is_opted_out(42)


def test_seed_replace_idempotent_and_scoped():
    store, _ = trained_store()
    before = store.markov_stats()["by_source"]["discord"]["tails"]
    markov_rows = [("seedhead", "seedtail", 3), ("seedhead", "", 1)]
    arith_rows = [("<START>", "s", 5), ("s", "<END>", 5)]
    store.seed_replace(markov_rows, arith_rows, 7,
                       [("excuse", "seeded excuse phrase")])
    store.seed_replace(markov_rows, arith_rows, 7,
                       [("excuse", "seeded excuse phrase")])
    stats = store.markov_stats()
    assert stats["by_source"]["tcpbot-seed"]["tails"] == 4
    assert stats["by_source"]["discord"]["tails"] == before
    arith_stats = store.arith_stats("discord:global")
    assert arith_stats["seed_global"]["messages"] == 7
    # seed folds into the global model at load
    model = store.arith_model("discord:global")
    assert model.by_prev["<START>"].get("s", 0) >= 5


def test_arith_clear_discord_only():
    store, _ = trained_store()
    store.seed_replace([], [("<START>", "s", 5), ("s", "<END>", 5)], 1, [])
    cleared = store.arith_clear_discord("discord:global")
    assert cleared > 0
    model = store.arith_model("discord:global")
    # seed still there after a discord clear
    assert model.by_prev.get("<START>", {}).get("s") == 5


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
