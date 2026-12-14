"""one-time tcpbot seed import (spec §6.1), idempotent.

reads a read-only copy of extendobot.sqlite3 (never the live file,
never committed), folds it into the clown store labeled
source='tcpbot-seed':
  markov_ngrams(head, tails-json) -> markov_edges, duplicates folded
  arith_lex all scopes -> seed:global (irc channel scopes do not
    correspond to discord rooms; counts fold into global)
  excuses/success -> flavor, insert-or-ignore
not seeded: logs, votes, reminders, urls, ai sessions/ledger.
re-running replaces only tcpbot-seed rows. prints aggregate counts
only — no corpus text leaves this script.

usage: python3 -m clown.seed --extendobot /path/copy.sqlite3 \
           --store /path/clown.sqlite3 [--art /path/art.sqlite3]
"""

import argparse
import collections
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clown.store import Store


def read_seed(extendobot_path):
    db = sqlite3.connect(f"file:{extendobot_path}?mode=ro", uri=True)
    markov_counts = collections.Counter()
    heads = 0
    for head, tails_json in db.execute(
            "SELECT head, tails FROM markov_ngrams"):
        heads += 1
        try:
            tails = json.loads(tails_json or "[]")
        except (ValueError, TypeError):
            tails = []
        for tail in tails:
            markov_counts[(head, tail)] += 1
    markov_rows = [(head, tail, count)
                   for (head, tail), count in markov_counts.items()]

    arith_counts = collections.Counter()
    arith_messages = 0
    for kind, prev, nxt, count, messages in db.execute(
            "SELECT kind, prev, next, count, messages FROM arith_lex"):
        if kind == "edge":
            arith_counts[(prev, nxt)] += count or 0
        elif kind == "meta":
            arith_messages += messages or 0
    arith_rows = [(prev, nxt, count)
                  for (prev, nxt), count in arith_counts.items()]

    flavor_rows = []
    for kind, table in (("excuse", "excuses"), ("success", "success")):
        for (string,) in db.execute(f"SELECT string FROM {table}"):
            flavor_rows.append((kind, string))
    db.close()
    return {
        "markov_rows": markov_rows,
        "markov_heads": heads,
        "markov_tails": sum(markov_counts.values()),
        "arith_rows": arith_rows,
        "arith_messages": arith_messages,
        "flavor_rows": flavor_rows,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--extendobot", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--art")
    args = parser.parse_args()

    seed = read_seed(args.extendobot)
    store = Store(args.store)
    store.seed_replace(seed["markov_rows"], seed["arith_rows"],
                       seed["arith_messages"], seed["flavor_rows"])
    result = {
        "markov_heads": seed["markov_heads"],
        "markov_tails": seed["markov_tails"],
        "markov_edges_folded": len(seed["markov_rows"]),
        "arith_edges_folded": len(seed["arith_rows"]),
        "arith_messages_folded": seed["arith_messages"],
        "flavor_seeded": len(seed["flavor_rows"]),
        "store_markov": store.markov_stats()["by_source"]["tcpbot-seed"],
        "store_arith_seed": store.arith_stats("discord:global")["seed_global"],
    }
    if args.art:
        from clown.art import ArtDB
        result["art_pieces"] = ArtDB(args.art).count()
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
