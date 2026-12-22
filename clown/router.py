"""casu-clown router wiring (PLATFORM-SPEC.md §2/§5, lane C).

the clown is the generic chat router over the merged toy registry:
this module builds that registry at startup (toys.d/ manifests +
in-process handlers via clown.toys.register_all), renders the
discovery summary the seam serves, owns liveness/drift state for
POST /clown/toys/register, reloads manifests keeping
last-known-good on refusal, and checks the slash inventory before
sync (fail-closed: a mismatch aborts the sync, not startup, so the
previously synced surface stays live on discord).

dispatch.Engine consumes the registry (verb resolution, help,
autocomplete, did-you-mean, handler lookup registry-first with
_verb_* fallback for core); bot.py's hand-written native surfaces
(glitch/ransom/bacalima) stay where they are this lane — their
manifests are registration descriptors naming the adapter path,
not moved code.
"""

import os
import threading
import time
import urllib.request

from . import registry as registry_mod
from . import toys as toys_pkg

# top-level slash inventory, exactly as today (PLATFORM-SPEC §0):
# glitch family + mu group + ransom + dl. a new top-level command
# is a user-visible change and must update this set deliberately.
EXPECTED_TOP_LEVEL = frozenset(
    {"glitch", "dsl", "library", "preset", "palette", "mu",
     "ransom", "dl"})
EXPECTED_MU_CHILDREN = 25


def build_registry(toys_dir=None, log=None):
    """load toys.d/ + attach in-process handlers. never raises:
    a missing/unreadable toys.d or a refused manifest is logged
    loudly and recorded in registry.refused; the router degrades
    to the command-table fallback for core verbs instead of dying
    (§7 isolation)."""
    directory = toys_dir or registry_mod.default_toys_dir()
    try:
        reg = registry_mod.Registry.load_dir(directory)
    except OSError as exc:
        reg = registry_mod.Registry()
        reg.refused.append(
            (directory, f"toys.d unreadable: {exc}"))
        if log:
            log.error("toy registry: toys.d %s unreadable: %s — "
                      "core verbs fall back to the command table, "
                      "toy verbs unavailable", directory, exc)
    for source, reason in reg.refused:
        if log:
            log.error("toy manifest REFUSED %s: %s", source, reason)
    problems = toys_pkg.register_all(reg, log=log)
    for problem in problems:
        reg.refused.append(("in-process", problem))
    reg.health_state = {}
    if log:
        log.info("toy registry: %s", summary_line(reg))
    return reg


def summary_line(reg):
    toys = ", ".join(
        f"{toy.id}({toy.kind},{len(toy.commands)}v)"
        for toy in reg.ordered_toys())
    return (f"{len(reg.toys)} toys [{toys}] "
            f"{len(reg.by_name)} verbs, /mu children "
            f"{reg.mu_child_count()}/{EXPECTED_MU_CHILDREN}, "
            f"refused {len(reg.refused)}, surface "
            f"{reg.surface_hash()[:12]}")


def check_slash_inventory(top_level_names, mu_child_names, reg):
    """fail-closed slash sync gate. returns a list of problems
    (empty = sync may proceed): top-level inventory must equal
    EXPECTED_TOP_LEVEL exactly, the live /mu group must have
    EXPECTED_MU_CHILDREN children, and the registry must agree
    (/mu children via registry == 25) so mu never advertises a
    surface the router does not serve, or vice versa."""
    problems = []
    top = set(top_level_names or ())
    if top != EXPECTED_TOP_LEVEL:
        problems.append(
            f"top-level slash inventory {sorted(top)} != expected "
            f"{sorted(EXPECTED_TOP_LEVEL)} "
            f"(missing {sorted(EXPECTED_TOP_LEVEL - top)}, "
            f"extra {sorted(top - EXPECTED_TOP_LEVEL)})")
    mu_children = list(mu_child_names or ())
    if len(mu_children) != EXPECTED_MU_CHILDREN:
        problems.append(
            f"/mu has {len(mu_children)} children in the tree, "
            f"expected {EXPECTED_MU_CHILDREN}")
    if reg is None:
        problems.append("toy registry unavailable")
    elif reg.mu_child_count() != EXPECTED_MU_CHILDREN:
        problems.append(
            f"registry /mu children {reg.mu_child_count()} != "
            f"{EXPECTED_MU_CHILDREN}")
    return problems


class ToyService:
    """discovery/health state behind the seam's /clown/toys*
    endpoints (§5). the seam owns hmac; this owns the registry
    reference, liveness announcements, and reload semantics.
    register is liveness/version/hash-drift reporting only — it
    cannot mint verbs; the manifest on disk is the surface."""

    def __init__(self, reg, rebuild=None, on_swap=None, log=None):
        self.registry = reg
        self.rebuild = rebuild      # () -> candidate Registry
        self.on_swap = on_swap      # (registry) -> None, adopt live
        self.log = log
        self.liveness = {}          # toy id -> announcement dict
        # health/circuit state (§5): toy id -> {state, failures,
        # last_seen_s(at), latency_ms, error}. shared dict object
        # with registry.health_state so dispatch can short-circuit
        # known-down toys without burning cooldown (§7).
        self.health = getattr(reg, "health_state", None)
        if self.health is None:
            self.health = {}
            reg.health_state = self.health
        self._poller = None

    # -- summary ------------------------------------------------------
    def _state(self, toy):
        health = self.health.get(toy.id)
        if health:
            return health["state"]
        live = self.liveness.get(toy.id)
        if live:
            return live["state"]
        # in-process toys (core, dice) are up by construction;
        # service/native toys are unknown until first poll/announce
        if toy.kind == "core" or toy.handlers:
            return "up"
        return "unknown"

    # -- health polling + circuit breaker (§5) ---------------------
    def _probe(self, toy, environ, transport):
        """one health probe -> latency_ms. raises on failure.
        service toys: signed /toy/healthz. native toys: their
        existing /health. async/core: no probe (None)."""
        if toy.kind == "service":
            client = registry_mod.ToyClient.from_toy(
                toy, environ=environ, transport=transport)
            t0 = time.monotonic()
            client.healthz()
            return int((time.monotonic() - t0) * 1000)
        if toy.kind == "native":
            base = toy.resolved_base_url(environ)
            if not base:
                raise registry_mod.ToyDownError(
                    "down", f"{toy.id}: no base_url")
            t0 = time.monotonic()
            if transport is not None:
                status, _h, _b = transport(
                    "GET", base + "/health", {}, b"", 3.0)
            else:
                req = urllib.request.Request(base + "/health")
                with urllib.request.urlopen(req, timeout=3) as resp:
                    status = resp.status
                    resp.read()
            if status != 200:
                raise registry_mod.ToyDownError(
                    "down", f"{toy.id}: health http {status}")
            return int((time.monotonic() - t0) * 1000)
        return None

    def poll_once(self, environ=None, transport=None):
        """probe every service/native toy once; update breaker
        state. 3 consecutive failures -> down (invoke
        short-circuits in dispatch, no cooldown burn); a success
        resets to up. 1-2 failures -> degraded. advisory for
        routing, authoritative for :plug/seam reporting (§5)."""
        env = os.environ if environ is None else environ
        for toy in self.registry.ordered_toys():
            if toy.kind not in ("service", "native"):
                continue
            prev = self.health.get(toy.id) or {}
            try:
                latency = self._probe(toy, env, transport)
            except Exception as exc:  # probe failure is data
                failures = prev.get("failures", 0) + 1
                state = "down" if failures >= 3 else "degraded"
                self.health[toy.id] = {
                    "state": state, "failures": failures,
                    "at": prev.get("at"),
                    "latency_ms": prev.get("latency_ms"),
                    "error": str(exc)[:200]}
                if self.log and state == "down" \
                        and prev.get("state") != "down":
                    self.log.error(
                        "toy %s circuit open (down after %d "
                        "health failures): %s",
                        toy.id, failures, exc)
            else:
                if prev.get("state") in ("down", "degraded") \
                        and self.log:
                    self.log.info("toy %s health recovered -> up",
                                  toy.id)
                self.health[toy.id] = {
                    "state": "up", "failures": 0, "at": time.time(),
                    "latency_ms": latency, "error": None}
        return self.health

    def start_poller(self, interval_s=30.0):
        """daemon health thread; first poll immediately so seam/
        plug state is real within seconds of startup."""
        if self._poller is not None:
            return self._poller
        def run():
            while True:
                try:
                    self.poll_once()
                except Exception:
                    if self.log:
                        self.log.exception("toy health poll crashed")
                time.sleep(interval_s)
        self._poller = threading.Thread(
            target=run, name="toy-health", daemon=True)
        self._poller.start()
        return self._poller

    def summary(self):
        reg = self.registry
        now = time.time()
        toys = []
        for toy in reg.ordered_toys():
            live = self.liveness.get(toy.id) or {}
            health = self.health.get(toy.id) or {}
            seen_at = health.get("at") or live.get("at")
            toys.append({
                "toy": toy.id,
                "version": toy.version,
                "kind": toy.kind,
                "state": self._state(toy),
                "last_seen_s": (int(now - seen_at)
                                if seen_at else None),
                "latency_ms": health.get(
                    "latency_ms", live.get("latency_ms")),
                "manifest_hash": toy.manifest_hash,
                "verbs": toy.verb_names,
                "listeners": [dict(l) for l in toy.listeners],
                "adapter": toy.manifest.get("adapter"),
                "source": toy.source,
                "error": health.get("error") or live.get("error"),
            })
        return {
            "toys": toys,
            "refused": [{"source": source, "reason": reason}
                        for source, reason in reg.refused],
            "counts": self.counts(),
            "surface_hash": reg.surface_hash(),
            "mu_children": reg.mu_child_count(),
        }

    def counts(self):
        reg = self.registry
        states = {}
        for toy in reg.toys.values():
            state = self._state(toy)
            states[state] = states.get(state, 0) + 1
        return {"registered": len(reg.toys),
                "verbs": len(reg.by_name),
                "refused": len(reg.refused),
                "states": states}

    # -- register (liveness/drift only) --------------------------------
    def register(self, payload):
        payload = payload or {}
        toy_id = str(payload.get("toy") or "").strip()
        if not toy_id:
            return 400, {"error": "toy required"}
        toy = self.registry.toys.get(toy_id)
        if toy is None:
            return 404, {"error": f"unknown toy {toy_id!r} — "
                         "register cannot mint verbs; the manifest "
                         "in toys.d is the surface"}
        reported_hash = str(payload.get("manifest_hash") or "")
        drift = bool(reported_hash) \
            and reported_hash != toy.manifest_hash
        state = "degraded" if drift else "up"
        ignored = [key for key in ("verbs", "commands")
                   if key in payload]
        self.liveness[toy_id] = {
            "at": time.time(), "state": state,
            "version": payload.get("version"),
            "manifest_hash": reported_hash or None,
            "base_url": payload.get("base_url"),
            "latency_ms": payload.get("latency_ms"),
            "error": ("manifest hash drift: toy reports "
                      f"{reported_hash[:12]}, disk has "
                      f"{toy.manifest_hash[:12]}") if drift else None,
        }
        if drift and self.log:
            self.log.error(
                "toy %s manifest drift: reported %s, disk %s — "
                "surface unchanged, toy degraded",
                toy_id, reported_hash[:12], toy.manifest_hash[:12])
        elif self.log:
            self.log.info("toy %s registered liveness version=%s "
                          "state=%s", toy_id,
                          payload.get("version"), state)
        out = {"toy": toy_id, "state": state, "drift": drift,
               "version": toy.version,
               "reported_version": payload.get("version"),
               "manifest_hash": toy.manifest_hash,
               "reported_hash": reported_hash or None,
               "verbs": toy.verb_names}
        if ignored:
            out["ignored"] = ignored
        return 200, out

    # -- reload (last-known-good on refusal) ----------------------------
    def reload(self):
        if self.rebuild is None:
            return 503, {"error": "toy registry reload unavailable"}
        try:
            candidate = self.rebuild()
        except Exception as exc:  # never leak a stack to caller
            if self.log:
                self.log.exception("toy registry reload failed")
            return 500, {"error": f"reload failed: {exc}"}
        refused = [{"source": source, "reason": reason}
                   for source, reason in candidate.refused]
        if refused:
            # keep last-known-good whole: a bad manifest edit must
            # not drop verbs from the live surface (§3/§5)
            if self.log:
                self.log.error(
                    "toy registry reload REFUSED (%d manifest(s)); "
                    "keeping last-known-good surface %s",
                    len(refused),
                    self.registry.surface_hash()[:12])
            return 200, {"reloaded": False,
                         "kept_last_known_good": True,
                         "accepted": sorted(candidate.toys),
                         "refused": refused,
                         "surface_hash":
                             self.registry.surface_hash(),
                         "counts": self.counts()}
        candidate.health_state = self.health
        self.registry = candidate
        if self.on_swap:
            self.on_swap(candidate)
        if self.log:
            self.log.info("toy registry reloaded: %s",
                          summary_line(candidate))
        return 200, {"reloaded": True,
                     "kept_last_known_good": False,
                     "accepted": sorted(candidate.toys),
                     "refused": [],
                     "surface_hash": candidate.surface_hash(),
                     "counts": self.counts()}
