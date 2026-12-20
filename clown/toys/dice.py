"""dice: the proof toy (PLATFORM-SPEC.md §9 phase 5 shape, early).

one keyword verb, :roll [sides], manifest in toys.d/dice.json
(identical to MANIFEST below; a test pins the two together) with
handlers attached in-process through clown.toys.register_all — no
router edit, no slash command (/mu is at discord's
25-child cap and a top-level /roll would be a user-visible addition
nobody asked for). genuinely fun, so it stays.

handler signature matches dispatch convention: (ctx, params) ->
Reply. Reply is imported from clown.dispatch; no circularity —
dispatch imports command_table and the core verb modules, never
clown.toys or clown.registry.
"""

import random

from ..dispatch import Reply

MANIFEST = {
    "toy": "dice",
    "version": "1.0.0",
    "kind": "core",  # in-process; see registry module docstring
    "adapter": "clown/toys/dice.py",
    "note": "proof toy: keyword-only :roll, registered in-process "
            "through Registry.register_toy. no slash surface — /mu "
            "is full and top-level slash is a user-visible addition.",
    "commands": [{
        "name": "roll",
        "desc": "roll a die: :roll [sides] (default d6, d2 flips a coin)",
        "aliases": [],
        "gate": "anyone",
        "cooldown_user": 5,
        "cooldown_channel": 0,
        "heavy": False,
        "guild_scope": "clown-guild",
        "surface": {"keyword": True, "slash": None},
        "params": [{
            "name": "sides", "type": "int", "default": 6,
            "help": "sides on the die (default 6)",
        }],
    }],
    "listeners": [],
}

# module-level so tests (and only tests) can seed it
_rng = random.Random()

_FACES = {1: "⚀", 2: "⚁", 3: "⚂", 4: "⚃", 5: "⚄", 6: "⚅"}


def roll(ctx, params):
    sides = params.get("sides")
    if sides is None:
        sides = 6
    if not isinstance(sides, int) or isinstance(sides, bool) \
            or sides < 2 or sides > 10000:
        return Reply(f"{ctx.user_name}: :roll [sides] — a die needs "
                     "2 to 10000 sides. a d1 is just a point with "
                     "ambitions.", ephemeral=True)
    value = _rng.randint(1, sides)
    if sides == 2:
        return Reply(f"{ctx.user_name}: 🪙 coin flip — "
                     f"{'heads' if value == 1 else 'tails'}")
    face = f" {_FACES[value]}" if sides == 6 else ""
    line = f"{ctx.user_name}: 🎲 d{sides} → {value}{face}"
    if value == sides:
        line += " — natural max. the die has spoken well of you."
    elif value == 1:
        line += " — natural 1. the die has spoken, and it was rude."
    return Reply(line)


HANDLERS = {"roll": roll}


def register(registry):
    """register dice on a Registry; returns the Toy. the whole
    integration surface for an in-process toy is this call."""
    return registry.register_toy(MANIFEST, handlers=HANDLERS)
