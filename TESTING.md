# testing

tests are published here with dated results (standing rule).
run with the gigglebitch-api venv python; most files also run
standalone (`python test_<name>.py`), three have no `__main__`
runner and need pytest (or direct function calls) to exercise.

```bash
~/workspace/gigglebitch-api/.venv/bin/python -m pytest -q test_*.py
~/workspace/gigglebitch-api/.venv/bin/python test_dsl.py   # script-style, 0 pytest tests
```

## 2026-12-20 — casu-clown lane C (registry into the live router)

| file | result |
| --- | --- |
| test_clown_ai.py | 8 passed |
| test_clown_art.py | 5 passed |
| test_clown_core.py | 16 passed |
| test_clown_dispatch.py | 13 passed |
| test_clown_fonts.py | 5 passed |
| test_clown_passive.py | 11 passed |
| test_clown_seam.py | 5 passed |
| test_clown_table.py | 6 passed |
| test_clown_unixfun.py | 5 passed |
| test_cooldown.py | 6 passed |
| test_dl.py | 10 passed |
| test_dsl.py | 34 pass, 4 FAIL, then crash (`bot._get_cheat_sheet` missing) — pre-existing, identical at HEAD 7789e28 before lane C |
| test_ransom.py | 10 passed |
| test_registry.py | 19 passed |
| test_router.py | 11 passed (new, lane C) |

lane C coverage in test_router.py: keyword/slash param parity
(core verb + roll), roll guild gate + manifest cooldown +
stored-0s override + exempt through `run_verb`, help byte-identical
to the pre-registry text plus the one `:roll` line, merged
autocomplete/did-you-mean, slash-only toys staying off the keyword
surface, dl handler registry-first, toy-down/declared/success
degradation via fake transport, refused-manifest degradation to
the command table, seam `/clown/toys*` hmac accept/reject over a
real loopback server, register drift/cannot-mint, reload
last-known-good, slash inventory assertion (pure + surface helper;
also verified against the real bot tree: top-level
{dl,dsl,glitch,library,mu,palette,preset,ransom}, /mu 25 children,
no problems).

## 2026-12-21 — dl extraction + health/circuit (option c follow-through)

full suite: 120 passed, 1 failed (test_clown_passive regice —
pre-existing, identical on clean tree before this batch).
test_dl.py moved to casu-dl (10 passed there + 5 new service
tests). test_router.py: dl service invoke via fake transport
(no in-process handler, :8028), health polling degraded->down
at 3 failures, circuit-open short-circuit with no cooldown
burn, plug toy segments, recovery reset.

## 2026-12-21 — glitch/ransom adapter move

full suite: 120 passed, 1 failed (same pre-existing passive
regice). test_dsl.py script-style: 34 pass, 4 FAIL, then crash
on missing _get_cheat_sheet — identical to 2026-12-20 baseline.
slash inventory verified against real bot tree after move:
top-level {dl,dsl,glitch,library,mu,palette,preset,ransom},
/mu 25 children, surface hash unchanged.
