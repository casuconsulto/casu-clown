"""in-process toys (PLATFORM-SPEC.md §3 registration, lanes A+C).

registration is manifest + handler only: manifests live in toys.d/
(dice.json included), and register_all attaches the in-process
handlers to the toys the registry loaded from disk. dice is the
proof toy; dl's handler is attached here too while it is interim
in-process (§8.3 — when the dl service extraction lands and the
manifest drops interim_in_process, the handler stops attaching and
the router invokes the service instead, no router edit).

if dice.json is missing/refused, register_all falls back to
registering dice from its in-code MANIFEST so :roll survives a bad
manifest edit; the refusal is still logged loudly by the caller
(registry.refused) and the fallback failure, if any, is returned
as a problem string rather than raised — one toy must not take the
router down (§7).
"""

from ..registry import ManifestError
from . import dice


def register_all(registry, dl_handler=None, log=None):
    """attach in-process handlers to a loaded registry. returns a
    list of problem strings (empty when clean); never raises for a
    single toy's failure."""
    problems = []
    if "dice" in registry.toys:
        registry.toys["dice"].handlers.update(dice.HANDLERS)
    else:
        try:
            dice.register(registry)
        except ManifestError as exc:
            problems.append(str(exc))
            if log:
                log.error("dice in-process registration refused: %s",
                          exc)
    dl = registry.toys.get("dl")
    if dl is not None and dl_handler is not None \
            and dl.manifest.get("interim_in_process"):
        dl.handlers["dl"] = dl_handler
    return problems
