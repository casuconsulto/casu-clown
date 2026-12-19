"""clown store: sqlite beside mu's state, mode 600, aggregates only.

raw message text is never persisted (spec §6.4): training writes
ngram/transition counts. every aggregate row carries
source in {tcpbot-seed, discord, chainsaw}; models sum across
sources, stats always split them back out (§6.5).
"""

import os
import random
import sqlite3
import threading
import time

from . import arith as arith_mod
from . import flavor as flavor_mod
from . import markov as markov_mod

SOURCES = ("tcpbot-seed", "discord", "chainsaw")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS markov_edges (
  head TEXT NOT NULL, tail TEXT NOT NULL DEFAULT '',
  count INTEGER NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (head, tail, source));
CREATE TABLE IF NOT EXISTS markov_meta (
  source TEXT PRIMARY KEY, messages INTEGER NOT NULL DEFAULT 0,
  first_trained_at INTEGER, last_trained_at INTEGER);
CREATE TABLE IF NOT EXISTS arith_edges (
  scope TEXT NOT NULL, prev TEXT NOT NULL, next TEXT NOT NULL,
  count INTEGER NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (scope, prev, next, source));
CREATE TABLE IF NOT EXISTS arith_meta (
  scope TEXT NOT NULL, source TEXT NOT NULL,
  messages INTEGER NOT NULL DEFAULT 0,
  first_trained_at INTEGER, last_trained_at INTEGER,
  PRIMARY KEY (scope, source));
CREATE TABLE IF NOT EXISTS flavor (
  kind TEXT NOT NULL, string TEXT NOT NULL, source TEXT NOT NULL,
  added_by TEXT, added_at INTEGER,
  PRIMARY KEY (kind, string));
CREATE TABLE IF NOT EXISTS opt_outs (user_id TEXT PRIMARY KEY, at INTEGER);
CREATE TABLE IF NOT EXISTS cooldowns (key TEXT PRIMARY KEY, last_at REAL);
CREATE TABLE IF NOT EXISTS karma (
  id INTEGER PRIMARY KEY AUTOINCREMENT, voter_id TEXT, target_id TEXT,
  delta INTEGER, at INTEGER);
CREATE TABLE IF NOT EXISTS urls (
  url TEXT NOT NULL, channel_id TEXT NOT NULL, poster_id TEXT,
  first_seen INTEGER, seen_count INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (url, channel_id));
CREATE TABLE IF NOT EXISTS art_captures (
  name TEXT PRIMARY KEY COLLATE NOCASE, content TEXT NOT NULL,
  author_id TEXT, author_name TEXT, created_at INTEGER,
  lines INTEGER, source TEXT NOT NULL DEFAULT 'discord');
CREATE TABLE IF NOT EXISTS art_hidden (
  name TEXT PRIMARY KEY COLLATE NOCASE, hidden_by TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS flavor_adds (
  user_id TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY (user_id, day));
CREATE TABLE IF NOT EXISTS cooldown_overrides (
  scope TEXT NOT NULL, subject TEXT NOT NULL, verb TEXT NOT NULL DEFAULT '',
  seconds REAL NOT NULL, set_by TEXT, at INTEGER,
  PRIMARY KEY (scope, subject, verb));
CREATE TABLE IF NOT EXISTS throttle (
  target TEXT NOT NULL, param TEXT NOT NULL, value TEXT,
  PRIMARY KEY (target, param));
CREATE TABLE IF NOT EXISTS ai_rooms (
  channel_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
  absurdity INTEGER NOT NULL DEFAULT 2, enabled_by TEXT, enabled_at INTEGER);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS ai_gate_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, channel_id TEXT,
  user_id TEXT, speak INTEGER, prompted INTEGER, layer INTEGER,
  reason TEXT, score REAL);
CREATE TABLE IF NOT EXISTS ai_speech (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, channel_id TEXT,
  prompted INTEGER, reason TEXT, model TEXT, tokens INTEGER,
  absurdity INTEGER, text TEXT);
CREATE TABLE IF NOT EXISTS ai_tokens (
  day TEXT PRIMARY KEY, tokens INTEGER NOT NULL DEFAULT 0);
"""


class Store:
    def __init__(self, path):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self._seed_flavor_defaults()

    def close(self):
        with self._lock:
            self.db.close()

    # -- flavor ------------------------------------------------------
    def _seed_flavor_defaults(self):
        with self._lock:
            for kind, defaults in (("excuse", flavor_mod.DEFAULT_EXCUSES),
                                   ("success", flavor_mod.DEFAULT_SUCCESSES)):
                count = self.db.execute(
                    "SELECT COUNT(*) FROM flavor WHERE kind=?",
                    (kind,)).fetchone()[0]
                if count == 0:
                    self.db.executemany(
                        "INSERT OR IGNORE INTO flavor(kind,string,source)"
                        " VALUES (?,?, 'tcpbot-seed')",
                        [(kind, s) for s in defaults])
            self.db.commit()

    def flavor_draw(self, kind, ctx=None, rng=None):
        rng = rng or random
        with self._lock:
            rows = [r[0] for r in self.db.execute(
                "SELECT string FROM flavor WHERE kind=?", (kind,))]
        if not rows:
            raw = ("an unknown cosmic mystery occurred" if kind == "excuse"
                   else "operation succeeded!")
        else:
            raw = rng.choice(rows)
        return flavor_mod.expand(raw, ctx, rng=rng)

    def flavor_add(self, kind, text, source="discord", added_by=None):
        """insert-or-ignore; True only when actually inserted."""
        with self._lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO flavor(kind,string,source,added_by,"
                "added_at) VALUES (?,?,?,?,?)",
                (kind, text, source, added_by, int(time.time())))
            self.db.commit()
            return cur.rowcount > 0

    def flavor_count(self):
        with self._lock:
            return {r[0]: r[1] for r in self.db.execute(
                "SELECT kind, COUNT(*) FROM flavor GROUP BY kind")}

    def flavor_add_allowance(self, user_id, limit=10):
        """≤10 adds/day/user. records and returns True if allowed."""
        day = time.strftime("%Y-%m-%d")
        with self._lock:
            row = self.db.execute(
                "SELECT count FROM flavor_adds WHERE user_id=? AND day=?",
                (str(user_id), day)).fetchone()
            count = row[0] if row else 0
            if count >= limit:
                return False
            self.db.execute(
                "INSERT INTO flavor_adds(user_id,day,count) VALUES (?,?,1)"
                " ON CONFLICT(user_id,day) DO UPDATE SET count=count+1",
                (str(user_id), day))
            self.db.commit()
            return True

    # -- markov ------------------------------------------------------
    def markov_train_words(self, words, source="discord", messages=1):
        if not words:
            return 0
        now = int(time.time())
        edges = markov_mod.edges_for(words)
        with self._lock:
            for head, tail in edges:
                self.db.execute(
                    "INSERT INTO markov_edges(head,tail,count,source)"
                    " VALUES (?,?,1,?) ON CONFLICT(head,tail,source)"
                    " DO UPDATE SET count=count+1",
                    (head, tail or "", source))
            self._bump_markov_meta(source, messages, now)
            self.db.commit()
        return len(edges)

    def _bump_markov_meta(self, source, messages, now):
        self.db.execute(
            "INSERT INTO markov_meta(source,messages,first_trained_at,"
            "last_trained_at) VALUES (?,?,?,?)"
            " ON CONFLICT(source) DO UPDATE SET"
            " messages=messages+excluded.messages,"
            " first_trained_at=COALESCE(first_trained_at,"
            " excluded.first_trained_at),"
            " last_trained_at=excluded.last_trained_at",
            (source, messages, now, now))

    def markov_tails(self, head):
        with self._lock:
            rows = self.db.execute(
                "SELECT tail, SUM(count) FROM markov_edges WHERE head=?"
                " GROUP BY tail", (head,)).fetchall()
        return [(r[0] or None, r[1]) for r in rows]

    def markov_random_head(self, rng=None):
        rng = rng or random
        with self._lock:
            count = self.db.execute(
                "SELECT COUNT(DISTINCT head) FROM markov_edges").fetchone()[0]
            if count == 0:
                return None
            row = self.db.execute(
                "SELECT head FROM markov_edges GROUP BY head"
                " ORDER BY head LIMIT 1 OFFSET ?",
                (rng.randrange(count),)).fetchone()
        return row[0] if row else None

    def markov_stats(self):
        with self._lock:
            by_source = {}
            for source in SOURCES:
                row = self.db.execute(
                    "SELECT COUNT(DISTINCT head), COUNT(*),"
                    " COALESCE(SUM(count),0) FROM markov_edges"
                    " WHERE source=?", (source,)).fetchone()
                meta = self.db.execute(
                    "SELECT messages, first_trained_at, last_trained_at"
                    " FROM markov_meta WHERE source=?", (source,)).fetchone()
                by_source[source] = {
                    "heads": row[0], "edges": row[1], "tails": row[2],
                    "messages": meta[0] if meta else 0,
                    "first_trained_at": meta[1] if meta else None,
                    "last_trained_at": meta[2] if meta else None,
                }
            total = self.db.execute(
                "SELECT COUNT(DISTINCT head), COALESCE(SUM(count),0)"
                " FROM markov_edges").fetchone()
        return {"by_source": by_source, "heads": total[0], "tails": total[1]}

    # -- arith -------------------------------------------------------
    def arith_train(self, chars, scopes, source="discord", messages=1):
        if not chars:
            return 0
        now = int(time.time())
        pairs = arith_mod.transitions(chars)
        with self._lock:
            for scope in scopes:
                for prev, nxt in pairs:
                    self.db.execute(
                        "INSERT INTO arith_edges(scope,prev,next,count,source)"
                        " VALUES (?,?,?,1,?)"
                        " ON CONFLICT(scope,prev,next,source)"
                        " DO UPDATE SET count=count+1",
                        (scope, prev, nxt, source))
                self.db.execute(
                    "INSERT INTO arith_meta(scope,source,messages,"
                    "first_trained_at,last_trained_at) VALUES (?,?,?,?,?)"
                    " ON CONFLICT(scope,source) DO UPDATE SET"
                    " messages=messages+excluded.messages,"
                    " first_trained_at=COALESCE(first_trained_at,"
                    " excluded.first_trained_at),"
                    " last_trained_at=excluded.last_trained_at",
                    (scope, source, messages, now, now))
            self.db.commit()
        return len(pairs)

    def arith_model(self, scope):
        """model for a scope; seed folds into global at load (§6.2):
        discord:global = discord global rows + seed:global rows."""
        scopes = [scope]
        if scope == "discord:global":
            scopes.append("seed:global")
        by_prev = {}
        with self._lock:
            for sc in scopes:
                for prev, nxt, count in self.db.execute(
                        "SELECT prev,next,SUM(count) FROM arith_edges"
                        " WHERE scope=? GROUP BY prev,next", (sc,)):
                    by_prev.setdefault(prev, {})[nxt] = (
                        by_prev.setdefault(prev, {}).get(nxt, 0) + count)
        return arith_mod.Model(by_prev)

    def arith_stats(self, scope):
        with self._lock:
            def one(sc):
                edges = self.db.execute(
                    "SELECT COUNT(*) FROM (SELECT 1 FROM arith_edges"
                    " WHERE scope=? GROUP BY prev,next)", (sc,)).fetchone()[0]
                msgs = self.db.execute(
                    "SELECT COALESCE(SUM(messages),0) FROM arith_meta"
                    " WHERE scope=?", (sc,)).fetchone()[0]
                return {"transitions": edges, "messages": msgs}
            by_source = {}
            for source in SOURCES:
                row = self.db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(count),0) FROM arith_edges"
                    " WHERE source=?", (source,)).fetchone()
                msgs = self.db.execute(
                    "SELECT COALESCE(SUM(messages),0) FROM arith_meta"
                    " WHERE source=?", (source,)).fetchone()[0]
                by_source[source] = {"edges": row[0], "count": row[1],
                                     "messages": msgs}
            return {"scope": scope, "local": one(scope),
                    "global": one("discord:global"),
                    "seed_global": one("seed:global"),
                    "by_source": by_source}

    def arith_clear_discord(self, scope):
        """mod clear: discord scope only, seed rows untouched (§8.1)."""
        with self._lock:
            cur = self.db.execute(
                "DELETE FROM arith_edges WHERE scope=? AND source='discord'",
                (scope,))
            self.db.execute(
                "DELETE FROM arith_meta WHERE scope=? AND source='discord'",
                (scope,))
            self.db.commit()
            return cur.rowcount

    # -- training (one message, both models) -------------------------
    def train_message(self, text, channel_id, source="discord"):
        """aggregate-only training. caller enforces guild/public/
        bot/opt-out/command gates (§6.2). returns True if trained."""
        words = markov_mod.trainable(text)
        chars = arith_mod.normalize(text)
        trained = False
        if words:
            self.markov_train_words(words, source=source)
            trained = True
        if chars and not (text or "").strip().startswith((":", "!", ";")):
            scopes = [f"discord:{channel_id}", "discord:global"]
            self.arith_train(chars, scopes, source=source)
            trained = True
        return trained

    # -- opt-out / cooldowns / misc ----------------------------------
    def is_opted_out(self, user_id):
        with self._lock:
            return self.db.execute(
                "SELECT 1 FROM opt_outs WHERE user_id=?",
                (str(user_id),)).fetchone() is not None

    def set_opt_out(self, user_id, opted_out):
        with self._lock:
            if opted_out:
                self.db.execute(
                    "INSERT OR IGNORE INTO opt_outs(user_id,at) VALUES (?,?)",
                    (str(user_id), int(time.time())))
            else:
                self.db.execute("DELETE FROM opt_outs WHERE user_id=?",
                                (str(user_id),))
            self.db.commit()

    def cooldown_left(self, key, seconds, now=None):
        """0 if allowed (and records the use), else seconds remaining.
        persisted so restarts don't reset cooldowns (§8)."""
        now = time.time() if now is None else now
        with self._lock:
            row = self.db.execute(
                "SELECT last_at FROM cooldowns WHERE key=?", (key,)).fetchone()
            last = row[0] if row else 0.0
            left = seconds - (now - last)
            if left > 0:
                return left
            self.db.execute(
                "INSERT INTO cooldowns(key,last_at) VALUES (?,?)"
                " ON CONFLICT(key) DO UPDATE SET last_at=excluded.last_at",
                (key, now))
            self.db.commit()
            return 0.0

    # -- cooldown overrides (oz dec 19 2026): per-user / per-user-verb /
    # per-channel / per-channel-verb, 0 = revoked. precedence
    # user-verb > user > channel-verb > channel > default.
    def cooldown_override_set(self, scope, subject, verb, seconds, by=None):
        with self._lock:
            self.db.execute(
                "INSERT INTO cooldown_overrides(scope,subject,verb,seconds,set_by,at)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT(scope,subject,verb)"
                " DO UPDATE SET seconds=excluded.seconds,set_by=excluded.set_by,at=excluded.at",
                (scope, str(subject), verb or "", float(seconds), by, int(time.time())))
            self.db.commit()
        return self.cooldown_overrides_all()

    def cooldown_override_reset(self, scope, subject, verb=None):
        with self._lock:
            if verb is None:
                cur = self.db.execute(
                    "DELETE FROM cooldown_overrides WHERE scope=? AND subject=?",
                    (scope, str(subject)))
            else:
                cur = self.db.execute(
                    "DELETE FROM cooldown_overrides WHERE scope=? AND subject=? AND verb=?",
                    (scope, str(subject), verb or ""))
            self.db.commit()
            return cur.rowcount

    def cooldown_overrides_all(self):
        with self._lock:
            return [{"scope": r[0], "subject": r[1], "verb": r[2],
                     "seconds": r[3], "set_by": r[4], "at": r[5]}
                    for r in self.db.execute(
                        "SELECT scope,subject,verb,seconds,set_by,at"
                        " FROM cooldown_overrides ORDER BY scope,subject,verb")]

    def cooldown_resolve(self, user_id, channel_id, verb, default):
        rows = {(r["scope"], r["subject"], r["verb"]): r["seconds"]
                for r in self.cooldown_overrides_all()}
        for scope, subject, v, label in (
                ("user", str(user_id), verb, "user-verb"),
                ("user", str(user_id), "", "user"),
                ("channel", str(channel_id), verb, "channel-verb"),
                ("channel", str(channel_id), "", "channel")):
            if (scope, subject, v) in rows:
                return rows[(scope, subject, v)], label
        return default, "default"

    def usage_last_hour(self, user_id, now=None):
        now = int(time.time()) if now is None else now
        with self._lock:
            return self.db.execute(
                "SELECT COUNT(*) FROM events WHERE at>=? AND detail LIKE ?",
                (now - 3600, f"%u={user_id}%")).fetchone()[0]

    def cooldown_clear(self, key):
        """forget one cooldown (selftest/admin; not a verb)."""
        with self._lock:
            self.db.execute("DELETE FROM cooldowns WHERE key=?",
                            (key,))
            self.db.commit()

    def log_event(self, kind, detail=""):
        with self._lock:
            self.db.execute(
                "INSERT INTO events(at,kind,detail) VALUES (?,?,?)",
                (int(time.time()), kind, detail[:300]))
            self.db.commit()

    # -- karma / urls (phase 3 writers; tacitus queries phase 5) ----
    def karma_score(self, user_id):
        with self._lock:
            row = self.db.execute(
                "SELECT COALESCE(SUM(delta),0), COUNT(DISTINCT voter_id)"
                " FROM karma WHERE target_id=?", (str(user_id),)).fetchone()
        return {"score": row[0], "voters": row[1]}

    def karma_vote(self, voter_id, target_id, delta):
        """record one vote, return the target's new score.
        anti-farm (pair cooldown, no self-vote) is dispatch's job."""
        with self._lock:
            self.db.execute(
                "INSERT INTO karma(voter_id,target_id,delta,at)"
                " VALUES (?,?,?,?)",
                (str(voter_id), str(target_id), int(delta),
                 int(time.time())))
            row = self.db.execute(
                "SELECT COALESCE(SUM(delta),0) FROM karma"
                " WHERE target_id=?", (str(target_id),)).fetchone()
            self.db.commit()
        return row[0]

    def karma_count(self):
        with self._lock:
            return self.db.execute(
                "SELECT COUNT(*) FROM karma").fetchone()[0]

    def url_random(self, rng=None):
        rng = rng or random
        with self._lock:
            count = self.db.execute("SELECT COUNT(*) FROM urls").fetchone()[0]
            if count == 0:
                return None
            row = self.db.execute(
                "SELECT url, channel_id, seen_count FROM urls"
                " ORDER BY url LIMIT 1 OFFSET ?",
                (rng.randrange(count),)).fetchone()
        return {"url": row[0], "channel_id": row[1], "seen_count": row[2]}

    def url_record(self, url, channel_id, poster_id):
        """dedupe per (url, channel), first-seen kept, seen-count
        bumped (§7.3). shared store: mu records, tacitus queries
        rand/find/list over the seam in phase 5."""
        with self._lock:
            self.db.execute(
                "INSERT INTO urls(url,channel_id,poster_id,first_seen)"
                " VALUES (?,?,?,?) ON CONFLICT(url,channel_id)"
                " DO UPDATE SET seen_count=seen_count+1",
                (url, str(channel_id), str(poster_id), int(time.time())))
            self.db.commit()

    def url_count(self):
        with self._lock:
            return self.db.execute(
                "SELECT COUNT(*) FROM urls").fetchone()[0]

    def url_find(self, query, limit=5):
        """substring find for the phase-5 tacitus query seam;
        returns (rows, total) so callers can do ≤5-inline-else-more."""
        like = "%" + (query or "").replace("%", "\\%") \
            .replace("_", "\\_") + "%"
        with self._lock:
            total = self.db.execute(
                "SELECT COUNT(*) FROM urls WHERE url LIKE ? ESCAPE '\\'",
                (like,)).fetchone()[0]
            rows = self.db.execute(
                "SELECT url, channel_id, seen_count, first_seen FROM urls"
                " WHERE url LIKE ? ESCAPE '\\'"
                " ORDER BY first_seen DESC LIMIT ?",
                (like, int(limit))).fetchall()
        return ([{"url": r[0], "channel_id": r[1], "seen_count": r[2],
                  "first_seen": r[3]} for r in rows], total)

    def url_list(self, limit=5):
        with self._lock:
            total = self.db.execute(
                "SELECT COUNT(*) FROM urls").fetchone()[0]
            rows = self.db.execute(
                "SELECT url, channel_id, seen_count, first_seen FROM urls"
                " ORDER BY first_seen DESC LIMIT ?",
                (int(limit),)).fetchall()
        return ([{"url": r[0], "channel_id": r[1], "seen_count": r[2],
                  "first_seen": r[3]} for r in rows], total)

    # -- art captures / hidden ---------------------------------------
    def art_capture_save(self, name, content, author_id, author_name):
        """collision -> False (spec: excuse + suggest rename, never
        overwrite — divergence from Artism.rb INSERT OR REPLACE)."""
        lines = content.count("\n") + 1 if content else 0
        with self._lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO art_captures(name,content,author_id,"
                "author_name,created_at,lines) VALUES (?,?,?,?,?,?)",
                (name, content, str(author_id), author_name,
                 int(time.time()), lines))
            self.db.commit()
            return cur.rowcount > 0

    def art_capture_get(self, name):
        with self._lock:
            row = self.db.execute(
                "SELECT name,content,author_id,author_name,created_at,lines"
                " FROM art_captures WHERE name=? COLLATE NOCASE",
                (name,)).fetchone()
        if not row:
            return None
        return {"name": row[0], "content": row[1], "author_id": row[2],
                "author_name": row[3], "created_at": row[4],
                "lines": row[5], "source": "discord"}

    def art_capture_names(self, author_id=None, author_name=None):
        with self._lock:
            if author_id is not None:
                rows = self.db.execute(
                    "SELECT name,lines,created_at FROM art_captures"
                    " WHERE author_id=? ORDER BY created_at DESC",
                    (str(author_id),)).fetchall()
            elif author_name is not None:
                rows = self.db.execute(
                    "SELECT name,lines,created_at FROM art_captures"
                    " WHERE author_name=? COLLATE NOCASE"
                    " ORDER BY created_at DESC", (author_name,)).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT name,lines,created_at FROM art_captures"
                    " ORDER BY name").fetchall()
        return [{"name": r[0], "lines": r[1], "created_at": r[2]}
                for r in rows]

    def art_hidden_names(self):
        with self._lock:
            return {r[0].lower() for r in self.db.execute(
                "SELECT name FROM art_hidden")}

    # -- seed import (idempotent; replaces only tcpbot-seed rows) ----
    def seed_replace(self, markov_rows, arith_rows, arith_messages,
                     flavor_rows):
        """markov_rows: (head, tail, count); arith_rows:
        (prev, next, count) already folded to seed:global;
        flavor_rows: (kind, string). re-seed replaces seed rows only."""
        now = int(time.time())
        with self._lock:
            self.db.execute(
                "DELETE FROM markov_edges WHERE source='tcpbot-seed'")
            self.db.executemany(
                "INSERT INTO markov_edges(head,tail,count,source)"
                " VALUES (?,?,?,'tcpbot-seed')",
                [(h, t or "", c) for h, t, c in markov_rows])
            self.db.execute(
                "INSERT INTO markov_meta(source,messages,first_trained_at,"
                "last_trained_at) VALUES ('tcpbot-seed',0,?,?)"
                " ON CONFLICT(source) DO UPDATE SET last_trained_at=?",
                (now, now, now))
            self.db.execute(
                "DELETE FROM arith_edges WHERE source='tcpbot-seed'")
            self.db.execute(
                "DELETE FROM arith_meta WHERE source='tcpbot-seed'")
            self.db.executemany(
                "INSERT INTO arith_edges(scope,prev,next,count,source)"
                " VALUES ('seed:global',?,?,?,'tcpbot-seed')", arith_rows)
            self.db.execute(
                "INSERT INTO arith_meta(scope,source,messages,"
                "first_trained_at,last_trained_at)"
                " VALUES ('seed:global','tcpbot-seed',?,?,?)",
                (arith_messages, now, now))
            for kind, string in flavor_rows:
                self.db.execute(
                    "INSERT OR IGNORE INTO flavor(kind,string,source)"
                    " VALUES (?,?,'tcpbot-seed')", (kind, string))
            self.db.commit()

    # -- phase 5 seam state (§7.1): throttle / ai rooms / purge /
    # art hide / event-phrase rate caps. tacitus writes via the
    # loopback hmac seam; mu enforces in dispatch.
    def throttle_all(self):
        with self._lock:
            out = {}
            for target, param, value in self.db.execute(
                    "SELECT target, param, value FROM throttle"):
                out.setdefault(target, {})[param] = value
            return out

    def throttle_set(self, target, param, value):
        with self._lock:
            self.db.execute(
                "INSERT INTO throttle(target,param,value) VALUES (?,?,?)"
                " ON CONFLICT(target,param) DO UPDATE SET"
                " value=excluded.value",
                (target, param, str(value)))
            self.db.commit()
        return self.throttle_all()

    def throttle_reset(self, target):
        with self._lock:
            cur = self.db.execute(
                "DELETE FROM throttle WHERE target=?", (target,))
            self.db.commit()
            return cur.rowcount

    def ai_rooms_all(self):
        with self._lock:
            killed = self.db.execute(
                "SELECT value FROM meta WHERE key='ai_killed'"
            ).fetchone()
            rooms = [{"channel_id": r[0], "enabled": bool(r[1]),
                      "absurdity": r[2], "enabled_by": r[3],
                      "enabled_at": r[4]}
                     for r in self.db.execute(
                         "SELECT channel_id, enabled, absurdity,"
                         " enabled_by, enabled_at FROM ai_rooms"
                         " ORDER BY channel_id")]
            return {"rooms": rooms,
                    "killed": bool(killed and killed[0] == "1")}

    def ai_room_set(self, channel_id, enabled=None, absurdity=None,
                    by=None):
        now = int(time.time())
        with self._lock:
            row = self.db.execute(
                "SELECT enabled, absurdity FROM ai_rooms"
                " WHERE channel_id=?", (str(channel_id),)).fetchone()
            cur_enabled = row[0] if row else 0
            cur_abs = row[1] if row else 2
            if enabled is not None:
                cur_enabled = 1 if enabled else 0
                if enabled:
                    # re-enabling a room clears the global latch for
                    # that room only by explicit operator action.
                    self.db.execute(
                        "DELETE FROM meta WHERE key='ai_killed'")
            if absurdity is not None:
                cur_abs = max(0, min(3, int(absurdity)))
            self.db.execute(
                "INSERT INTO ai_rooms(channel_id,enabled,absurdity,"
                "enabled_by,enabled_at) VALUES (?,?,?,?,?)"
                " ON CONFLICT(channel_id) DO UPDATE SET"
                " enabled=excluded.enabled,"
                " absurdity=excluded.absurdity,"
                " enabled_by=excluded.enabled_by,"
                " enabled_at=excluded.enabled_at",
                (str(channel_id), cur_enabled, cur_abs,
                 str(by) if by else None, now))
            self.db.commit()
        return self.ai_rooms_all()

    def ai_kill(self, by=None):
        with self._lock:
            self.db.execute("UPDATE ai_rooms SET enabled=0")
            self.db.execute(
                "INSERT INTO meta(key,value) VALUES ('ai_killed','1')"
                " ON CONFLICT(key) DO UPDATE SET value='1'")
            self.db.commit()
        self.log_event("ai-kill", f"by={by}")
        return self.ai_rooms_all()

    # -- ai participant (phase 4, §10): gate log / speech / budget.
    # gate rows carry ids+scores+reason, never message text; speech
    # rows keep mu's own lines (mu why needs them, §10.5).
    def ai_room_get(self, channel_id):
        with self._lock:
            row = self.db.execute(
                "SELECT channel_id, enabled, absurdity, enabled_by,"
                " enabled_at FROM ai_rooms WHERE channel_id=?",
                (str(channel_id),)).fetchone()
            if not row:
                return None
            return {"channel_id": row[0], "enabled": bool(row[1]),
                    "absurdity": row[2], "enabled_by": row[3],
                    "enabled_at": row[4]}

    def ai_meta_get(self, key):
        with self._lock:
            row = self.db.execute(
                "SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def ai_meta_set(self, key, value):
        with self._lock:
            if value:
                self.db.execute(
                    "INSERT INTO meta(key,value) VALUES (?,?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, str(value)))
            else:
                self.db.execute("DELETE FROM meta WHERE key=?", (key,))
            self.db.commit()

    def ai_log_gate(self, channel_id, user_id, speak, prompted,
                    layer, reason, score, now=None):
        with self._lock:
            self.db.execute(
                "INSERT INTO ai_gate_log(at,channel_id,user_id,speak,"
                "prompted,layer,reason,score) VALUES (?,?,?,?,?,?,?,?)",
                (now or time.time(), str(channel_id), str(user_id),
                 1 if speak else 0, 1 if prompted else 0, layer,
                 reason, score))
            # bound the log: keep newest 5000 decisions
            self.db.execute(
                "DELETE FROM ai_gate_log WHERE id NOT IN"
                " (SELECT id FROM ai_gate_log ORDER BY id DESC"
                "  LIMIT 5000)")
            self.db.commit()

    def ai_last_gate(self, channel_id):
        with self._lock:
            row = self.db.execute(
                "SELECT at, user_id, speak, prompted, layer, reason,"
                " score FROM ai_gate_log WHERE channel_id=?"
                " ORDER BY id DESC LIMIT 1",
                (str(channel_id),)).fetchone()
            if not row:
                return None
            return {"at": row[0], "user_id": row[1],
                    "speak": bool(row[2]), "prompted": bool(row[3]),
                    "layer": row[4], "reason": row[5], "score": row[6]}

    def ai_gate_stats(self, since=None):
        since = (time.time() - 86400) if since is None else since
        with self._lock:
            total, spoke, prompted = self.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(speak),0),"
                " COALESCE(SUM(prompted),0) FROM ai_gate_log"
                " WHERE at>=?", (since,)).fetchone()
            layers = {r[0]: r[1] for r in self.db.execute(
                "SELECT layer, COUNT(*) FROM ai_gate_log WHERE at>=?"
                " GROUP BY layer", (since,))}
            reasons = [(r[0], r[1]) for r in self.db.execute(
                "SELECT reason, COUNT(*) FROM ai_gate_log WHERE at>=?"
                " GROUP BY reason ORDER BY COUNT(*) DESC LIMIT 8",
                (since,))]
            speech = self.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(prompted),0),"
                " COALESCE(SUM(tokens),0) FROM ai_speech WHERE at>=?",
                (since,)).fetchone()
        return {"decisions": total, "spoke": spoke,
                "prompted": prompted, "layers": layers,
                "top_reasons": reasons,
                "speech_lines": speech[0],
                "speech_prompted": speech[1],
                "speech_tokens": speech[2],
                "classifier_rate": (layers.get(3, 0) / total
                                    if total else 0.0)}

    def ai_record_speech(self, channel_id, prompted, reason, model,
                         tokens, absurdity, text, now=None):
        with self._lock:
            self.db.execute(
                "INSERT INTO ai_speech(at,channel_id,prompted,reason,"
                "model,tokens,absurdity,text) VALUES (?,?,?,?,?,?,?,?)",
                (now or time.time(), str(channel_id),
                 1 if prompted else 0, reason, model, int(tokens or 0),
                 int(absurdity), text))
            self.db.commit()

    def ai_unprompted_count(self, channel_id, since):
        with self._lock:
            if channel_id is None:
                row = self.db.execute(
                    "SELECT COUNT(*) FROM ai_speech WHERE prompted=0"
                    " AND at>=?", (since,)).fetchone()
            else:
                row = self.db.execute(
                    "SELECT COUNT(*) FROM ai_speech WHERE prompted=0"
                    " AND channel_id=? AND at>=?",
                    (str(channel_id), since)).fetchone()
            return row[0]

    def ai_tokens_today(self, now=None):
        day = time.strftime("%Y-%m-%d",
                            time.localtime(now or time.time()))
        with self._lock:
            row = self.db.execute(
                "SELECT tokens FROM ai_tokens WHERE day=?",
                (day,)).fetchone()
            return row[0] if row else 0

    def ai_debit_tokens(self, tokens, now=None):
        if not tokens:
            return
        day = time.strftime("%Y-%m-%d",
                            time.localtime(now or time.time()))
        with self._lock:
            self.db.execute(
                "INSERT INTO ai_tokens(day,tokens) VALUES (?,?)"
                " ON CONFLICT(day) DO UPDATE SET"
                " tokens=tokens+excluded.tokens",
                (day, int(tokens)))
            self.db.commit()


    def purge_user(self, user_id, what="all"):
        counts = {}
        uid = str(user_id)
        with self._lock:
            if what in ("urls", "all"):
                counts["urls"] = self.db.execute(
                    "DELETE FROM urls WHERE poster_id=?",
                    (uid,)).rowcount
            if what in ("karma", "all"):
                counts["karma"] = self.db.execute(
                    "DELETE FROM karma WHERE voter_id=? OR target_id=?",
                    (uid, uid)).rowcount
            if what in ("optout", "all"):
                counts["optout"] = self.db.execute(
                    "DELETE FROM opt_outs WHERE user_id=?",
                    (uid,)).rowcount
            self.db.commit()
        return counts

    def purge_seed(self):
        counts = {}
        with self._lock:
            for table in ("markov_edges", "arith_edges", "flavor"):
                counts[table] = self.db.execute(
                    f"DELETE FROM {table} WHERE source='tcpbot-seed'"
                ).rowcount
            self.db.execute(
                "DELETE FROM markov_meta WHERE source='tcpbot-seed'")
            self.db.execute(
                "DELETE FROM arith_meta WHERE source='tcpbot-seed'")
            self.db.commit()
        return counts

    def art_hide_set(self, name, hide, by=None):
        with self._lock:
            if hide:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO art_hidden(name,hidden_by,at)"
                    " VALUES (?,?,?)",
                    (name, str(by) if by else None, int(time.time())))
            else:
                cur = self.db.execute(
                    "DELETE FROM art_hidden WHERE name=? COLLATE NOCASE",
                    (name,))
            self.db.commit()
            return cur.rowcount > 0

    def event_phrase_allowed(self, channel_id, exempt=False,
                             join=False, now=None):
        """§7.2 rate discipline: <=1/channel/10min, <=6/hour server.
        joins exempt from the channel cap, not the hour cap.
        owner/admin actor exempt from all caps (oz dec 14)."""
        if exempt:
            return True, "exempt"
        now = int(time.time()) if now is None else now
        with self._lock:
            hour = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE kind='flavor-event'"
                " AND at>?", (now - 3600,)).fetchone()[0]
            if hour >= 6:
                return False, "hour-cap"
            if not join and channel_id:
                recent = self.db.execute(
                    "SELECT COUNT(*) FROM events"
                    " WHERE kind='flavor-event' AND at>?"
                    " AND detail LIKE ?",
                    (now - 600, f"%c={channel_id} %")).fetchone()[0]
                if recent >= 1:
                    return False, "channel-cap"
        return True, "ok"

    def health_counts(self):
        with self._lock:
            def one(sql):
                return self.db.execute(sql).fetchone()[0]
            return {
                "urls": one("SELECT COUNT(*) FROM urls"),
                "karma_votes": one("SELECT COUNT(*) FROM karma"),
                "opt_outs": one("SELECT COUNT(*) FROM opt_outs"),
                "art_captures": one(
                    "SELECT COUNT(*) FROM art_captures"),
                "art_hidden": one("SELECT COUNT(*) FROM art_hidden"),
                "flavor": {r[0]: r[1] for r in self.db.execute(
                    "SELECT kind, COUNT(*) FROM flavor GROUP BY kind")},
            }
