"""casu-clown toy registry (PLATFORM-SPEC.md §3-§7, lane A).

manifest loading/validation, the merged verb registry with collision
refusal, in-process toy registration, and the generic hmac invoke
client. lane C wired it into the live router: clown/router.py
builds it at startup from toys.d/ (+ in-process dice/dl handlers),
dispatch.Engine resolves verbs/help/autocomplete/did-you-mean and
handlers through it with command-table fallback, and the seam
serves discovery under /clown/toys*. bot.py's native slash surfaces
(glitch/ransom/bacalima) remain hand-written descriptors this lane.

design notes / deviations, each deliberate:

- stdlib only. bot.py's http client is httpx (already a dependency),
  but the generic client here is sync + injectable-transport over
  urllib so it is testable under system python and the coordinator
  can run it via asyncio.to_thread exactly like eng.run_verb today.
  a transport callable can swap in httpx later without API change.
- kind "core" means in-process toy. spec §8.5 reserves it for clown
  core; the dice proof toy (clown/toys/dice.py) also registers
  in-process through the same API, so the validator does not restrict
  core to the clown-core id. generated_from is restricted to
  clown-core (see below).
- clown-core's manifest carries "generated_from": "command_table"
  and an empty commands list: its rows are expanded from
  command_table.COMMANDS at load so table and manifest cannot drift
  (§8.5). "exclude": ["dl"] is required because the dl row still
  lives in COMMANDS (keyword :dl rides the table today) while the
  dl toy manifest also declares it; without the exclusion the merge
  would — correctly — refuse one of them as a collision.
- manifest extensions beyond §4.1, all optional, all preserving
  today's exact surface where bot.py and the table disagree:
  command "slash_desc" (dl's slash description differs from its
  table desc), param "slash_help" / "slash_choices" (same, for
  dl format), param "choice_labels" {value: display name}
  (library scope yours/server/global, palette default_mode),
  top-level "slash_groups" [{path, desc}] (library/preset/palette
  group descriptions), "base_url_env" (env var that overrides
  base_url, e.g. GIGGLE_API_URL), "interim_in_process" (dl until
  extraction, §8.3), and free-text "note".
- the loader validates manifest shape only; it does not check that
  secret env vars are set. spec §3 fail-closed-on-unset-secret is
  coordinator policy at wiring time — enforcing it here would make
  dl/glitch/ransom vanish during migration before their secrets
  exist in the clown env.
- Command.slash_path is set only for slash commands under /mu.
  top-level slash paths live on ToyCommand.slash_path (+
  slash_top_level), because Command.slash_usage hardcodes /mu and
  would lie about /dl, /glitch, etc.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets as _secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import command_table
from . import seam
from .command_table import Command, Param

# -- spec constants ---------------------------------------------------

TOY_ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
VERB_RE = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)*$")
SLASH_SEGMENT_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
PARAM_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SOURCE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")

KINDS = ("service", "native", "core", "async")
GATES = ("anyone", "member", "mod")  # operator refused, §3
GUILD_SCOPES = ("clown-guild", "any", "env-guild")
PARAM_TYPES = ("str", "int", "float", "bool", "user", "channel",
               "role", "model", "choice", "attachment")
AUTH_SCHEMES = ("hmac", "bearer", "header-token", "none")
LISTENER_KINDS = ("channel-attachments",)
ATTACHMENT_KINDS = ("audio", "image", "video", "file")

MU_CHILD_CAP = 25          # discord group child cap, §3/§8.5
SLASH_GROUP_CAP = 25
MAX_PARAMS = 25            # discord option cap
DESC_CAP = 100             # discord description cap
TEXT_CAP = 2000            # envelope text cap, §4.2
MAX_FILES = 10             # envelope file count cap, §4.2
MAX_FILE_BYTES = 24 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
AUTOCOMPLETE_CAP = 25
AUTOCOMPLETE_TIMEOUT_S = 2.0

# heavy verbs today (dispatch.run_verb); generated core rows inherit
_HEAVY = {"dl", "chainsaw", "art", "toilet"}

_TOP_KEYS = {"toy", "version", "kind", "base_url", "base_url_env",
             "auth", "timeout_s", "commands", "listeners",
             "generated_from", "exclude", "slash_groups", "adapter",
             "interim_in_process", "note"}
_COMMAND_KEYS = {"name", "desc", "slash_desc", "aliases", "gate",
                 "cooldown_user", "cooldown_channel", "heavy",
                 "guild_scope", "surface", "params"}
_PARAM_KEYS = {"name", "type", "required", "default", "choices",
               "choice_labels", "slash_choices", "autocomplete",
               "rest", "flag", "repeat", "help", "slash_help",
               "slash", "min", "max"}
_SURFACE_KEYS = {"keyword", "slash"}
_SLASH_KEYS = {"path", "top_level"}
_AUTH_KEYS = {"scheme", "secret_env", "header"}
_LISTENER_KEYS = {"kind", "channel_id_env", "attachment_kinds",
                  "caption_passthrough"}
_GROUP_KEYS = {"path", "desc"}


class ManifestError(ValueError):
    """a manifest (or registration) was refused; str() says why.
    refusal is whole-manifest and atomic: the registry is unchanged."""


class ToyDeclaredError(Exception):
    """the toy answered with {error: msg} — user-facing, verbatim,
    ephemeral (§4.2/§7). str() is the message to show."""


class ToyDownError(Exception):
    """toy-down class failure (§7): timeout, connection, 5xx without
    {error}, malformed envelope. never shown raw to users; the
    router renders clown_voice_down() instead. failure_class is one
    of down|timeout|malformed for the one-line log (§7)."""

    def __init__(self, failure_class, detail=""):
        self.failure_class = failure_class
        self.detail = detail
        super().__init__(f"{failure_class}: {detail}" if detail
                         else failure_class)


def clown_voice_down(toy_id, excuse=None):
    """§7 degradation text: excuse phrase (drawn by the router
    through the flavor store) plus a plain parenthetical. without
    an excuse, just the parenthetical — never raw exception text."""
    parenthetical = f"({toy_id} is down — try again in a bit)"
    if excuse:
        return f"{excuse} {parenthetical}"
    return parenthetical


# -- manifest -> Command/Param -----------------------------------------

@dataclass
class ToyCommand:
    """one manifest command row: the table-shaped Command (owner =
    toy id) plus the platform fields Command has no slots for."""
    command: Command
    toy_id: str
    guild_scope: str = "clown-guild"
    heavy: bool = False
    keyword: bool = True
    slash_path: tuple | None = None     # full path, e.g. ("library", "add")
    slash_top_level: bool = False       # False = under /mu
    slash_desc: str | None = None       # defaults to command.desc
    # param name -> {min, max, choice_labels, slash_help, slash_choices}
    param_extras: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.command.name

    @property
    def desc(self):
        return self.command.desc

    @property
    def params(self):
        return self.command.params

    @property
    def aliases(self):
        return self.command.aliases

    @property
    def gate(self):
        return self.command.gate

    @property
    def cooldown_user(self):
        return self.command.cooldown_user

    @property
    def cooldown_channel(self):
        return self.command.cooldown_channel

    @property
    def slash_display(self):
        """'/mu art play' / '/library add' / None."""
        if not self.slash_path:
            return None
        prefix = [] if self.slash_top_level else ["mu"]
        return "/" + " ".join(prefix + list(self.slash_path))

    def slash_key(self):
        """collision key for the merged slash tree."""
        if not self.slash_path:
            return None
        if self.slash_top_level:
            return self.slash_path
        return ("mu",) + self.slash_path


@dataclass
class Toy:
    id: str
    version: str
    kind: str
    manifest: dict                  # as loaded (commands may be [])
    manifest_hash: str              # over the effective manifest
    commands: tuple = ()            # ToyCommand, manifest order
    listeners: tuple = ()
    slash_groups: tuple = ()        # ({path: tuple, desc}, ...)
    base_url: str | None = None
    base_url_env: str | None = None
    auth: dict = field(default_factory=dict)
    timeout_s: float | None = None
    source: str | None = None       # path it was loaded from
    handlers: dict = field(default_factory=dict)      # verb -> callable
    register_slash: object = None   # stored verbatim, coordinator calls
    message_hooks: tuple = ()

    def resolved_base_url(self, environ=None):
        env = os.environ if environ is None else environ
        if self.base_url_env and env.get(self.base_url_env):
            return env[self.base_url_env].rstrip("/")
        return self.base_url.rstrip("/") if self.base_url else None

    @property
    def verb_names(self):
        return [c.name for c in self.commands]


def manifest_hash(manifest):
    """sha256 of the canonical json (sorted keys), so formatting
    edits don't read as drift but any surface edit does (§3/§5)."""
    canonical = json.dumps(manifest, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_number(value):
    return isinstance(value, (int, float)) \
        and not isinstance(value, bool)


def _check_unknown(obj, allowed, where, problems):
    for key in sorted(set(obj) - allowed):
        problems.append(f"{where}: unknown key {key!r}")


def _validate_param(row, where, problems):
    if not isinstance(row, dict):
        problems.append(f"{where}: param must be an object")
        return
    _check_unknown(row, _PARAM_KEYS, where, problems)
    name = row.get("name")
    if not isinstance(name, str) or not PARAM_NAME_RE.match(name):
        problems.append(f"{where}: bad param name {name!r}")
        return
    where = f"{where}.{name}"
    ptype = row.get("type", "str")
    if ptype not in PARAM_TYPES:
        problems.append(f"{where}: bad param type {ptype!r} "
                        f"(known: {'|'.join(PARAM_TYPES)})")
    choices = row.get("choices")
    if ptype == "choice" and not choices:
        problems.append(f"{where}: choice param needs non-empty choices")
    if choices is not None:
        if not isinstance(choices, list) or not choices \
                or not all(isinstance(c, (str, int, float))
                           and not isinstance(c, bool) for c in choices):
            problems.append(f"{where}: choices must be a non-empty "
                            "list of scalars")
        elif len(set(map(str, choices))) != len(choices):
            problems.append(f"{where}: duplicate choices")
    labels = row.get("choice_labels")
    if labels is not None:
        if not isinstance(labels, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                and 1 <= len(v) <= DESC_CAP
                for k, v in labels.items()):
            problems.append(f"{where}: choice_labels must map value "
                            f"-> display name (1-{DESC_CAP} chars)")
        elif choices and not set(labels) <= {str(c) for c in choices}:
            problems.append(f"{where}: choice_labels for undeclared "
                            "choice value")
    slash_choices = row.get("slash_choices")
    if slash_choices is not None:
        if not isinstance(slash_choices, list) or not slash_choices:
            problems.append(f"{where}: slash_choices must be non-empty")
        elif choices and {str(c) for c in slash_choices} \
                != {str(c) for c in choices}:
            problems.append(f"{where}: slash_choices must be the same "
                            "values as choices, possibly reordered")
    default = row.get("default")
    if choices and default is not None and default not in choices \
            and str(default) not in {str(c) for c in choices}:
        problems.append(f"{where}: default {default!r} not in choices")
    for bound in ("min", "max"):
        if bound in row and row[bound] is not None:
            if ptype not in ("int", "float"):
                problems.append(f"{where}: {bound} only on int/float")
            elif not _is_number(row[bound]):
                problems.append(f"{where}: {bound} must be a number")
    if _is_number(row.get("min")) and _is_number(row.get("max")) \
            and row["min"] > row["max"]:
        problems.append(f"{where}: min > max")
    if _is_number(default):
        if _is_number(row.get("min")) and default < row["min"]:
            problems.append(f"{where}: default below min")
        if _is_number(row.get("max")) and default > row["max"]:
            problems.append(f"{where}: default above max")
    for text_key in ("help", "slash_help"):
        value = row.get(text_key, "")
        if not isinstance(value, str) or len(value) > DESC_CAP:
            problems.append(f"{where}: {text_key} must be a string "
                            f"<= {DESC_CAP} chars")
    source = row.get("autocomplete")
    if source is not None and (not isinstance(source, str)
                               or not SOURCE_RE.match(source)):
        problems.append(f"{where}: bad autocomplete source {source!r}")
    flag = row.get("flag")
    if flag is not None and not (isinstance(flag, str)
                                 and re.match(r"^-[A-Za-z]$", flag)):
        problems.append(f"{where}: bad flag {flag!r}")
    for bool_key in ("required", "rest", "repeat", "slash"):
        if bool_key in row and not isinstance(row[bool_key], bool):
            problems.append(f"{where}: {bool_key} must be a bool")


def _validate_command(row, toy_id, problems):
    if not isinstance(row, dict):
        problems.append("command row must be an object")
        return
    _check_unknown(row, _COMMAND_KEYS, "command", problems)
    name = row.get("name")
    if not isinstance(name, str) or not VERB_RE.match(name):
        problems.append(f"bad verb name {name!r}")
        return
    where = f"command {name}"
    for text_key in ("desc", "slash_desc"):
        value = row.get(text_key)
        if text_key == "desc" and not value:
            problems.append(f"{where}: desc required")
        elif value is not None and (not isinstance(value, str)
                                    or not 1 <= len(value) <= DESC_CAP):
            problems.append(f"{where}: {text_key} must be "
                            f"1-{DESC_CAP} chars")
    aliases = row.get("aliases", [])
    if not isinstance(aliases, list) or not all(
            isinstance(a, str) and VERB_RE.match(a) for a in aliases):
        problems.append(f"{where}: bad aliases {aliases!r}")
    elif name in aliases or len(set(aliases)) != len(aliases):
        problems.append(f"{where}: alias duplicates itself/the verb")
    gate = row.get("gate", "anyone")
    if gate == "operator":
        problems.append(f"{where}: operator gate is tacitus-only and "
                        "refused in toy manifests (§3)")
    elif gate not in GATES:
        problems.append(f"{where}: bad gate {gate!r} "
                        f"(known: {'|'.join(GATES)})")
    for cd_key in ("cooldown_user", "cooldown_channel"):
        value = row.get(cd_key, 5 if cd_key == "cooldown_user" else 0)
        if not _is_number(value) or value < 0:
            problems.append(f"{where}: {cd_key} must be a number >= 0")
    if row.get("guild_scope", "clown-guild") not in GUILD_SCOPES:
        problems.append(f"{where}: bad guild_scope "
                        f"{row.get('guild_scope')!r} "
                        f"(known: {'|'.join(GUILD_SCOPES)})")
    if "heavy" in row and not isinstance(row["heavy"], bool):
        problems.append(f"{where}: heavy must be a bool")
    surface = row.get("surface")
    if not isinstance(surface, dict):
        problems.append(f"{where}: surface object required")
        surface = {}
    else:
        _check_unknown(surface, _SURFACE_KEYS, where, problems)
    keyword = surface.get("keyword", True)
    slash = surface.get("slash")
    if not isinstance(keyword, bool):
        problems.append(f"{where}: surface.keyword must be a bool")
        keyword = False
    if slash is not None:
        if not isinstance(slash, dict):
            problems.append(f"{where}: surface.slash must be an "
                            "object or null")
            slash = None
        else:
            _check_unknown(slash, _SLASH_KEYS, where, problems)
            path = slash.get("path")
            if not isinstance(path, list) or not 1 <= len(path) <= 2 \
                    or not all(isinstance(s, str)
                               and SLASH_SEGMENT_RE.match(s)
                               for s in path):
                problems.append(f"{where}: bad slash path {path!r} "
                                "(1-2 segments, discord naming)")
            elif slash.get("top_level") and path[0] == "mu":
                problems.append(f"{where}: top-level /mu would "
                                "collide with the clown group")
            if "top_level" in slash \
                    and not isinstance(slash["top_level"], bool):
                problems.append(f"{where}: slash.top_level must be "
                                "a bool")
    if not keyword and not slash:
        problems.append(f"{where}: no surface (keyword and slash "
                        "both off) — the verb would be unreachable")
    params = row.get("params", [])
    if not isinstance(params, list) or len(params) > MAX_PARAMS:
        problems.append(f"{where}: params must be a list of "
                        f"<= {MAX_PARAMS}")
        params = params if isinstance(params, list) else []
    seen = set()
    for param in params:
        _validate_param(param, where, problems)
        if isinstance(param, dict):
            if param.get("name") in seen:
                problems.append(f"{where}: duplicate param "
                                f"{param.get('name')!r}")
            seen.add(param.get("name"))
    if slash:
        # discord: required options before optional ones
        optional_seen = False
        for param in params:
            if not isinstance(param, dict) \
                    or param.get("slash", True) is False:
                continue
            if param.get("required"):
                if optional_seen:
                    problems.append(
                        f"{where}: required param "
                        f"{param.get('name')!r} after an optional "
                        "one (discord slash ordering)")
            else:
                optional_seen = True


def _generated_core_rows(exclude, problems):
    """clown-core rows expanded from command_table.COMMANDS (§8.5),
    serialized in manifest shape so they pass the same validation
    and hash as any other toy's rows."""
    known = {c.name for c in command_table.COMMANDS}
    for name in exclude:
        if name not in known:
            problems.append(f"exclude: {name!r} is not a "
                            "command_table verb")
    rows = []
    for command in command_table.COMMANDS:
        if command.name in exclude:
            continue
        params = []
        for param in command.params:
            prow = {"name": param.name, "type": param.type,
                    "required": param.required,
                    "default": param.default,
                    "choices": list(param.choices),
                    "autocomplete": param.autocomplete,
                    "rest": param.rest, "flag": param.flag,
                    "repeat": param.repeat, "help": param.help,
                    "slash": param.slash}
            # empty choices/autocomplete/flag are table defaults,
            # not declarations; drop them so validation sees the
            # manifest shape a human would write
            params.append({k: v for k, v in prow.items()
                           if v not in (None, [], False)
                           or k in ("required", "slash")})
        rows.append({
            "name": command.name, "desc": command.desc,
            "aliases": list(command.aliases), "gate": command.gate,
            "cooldown_user": command.cooldown_user,
            "cooldown_channel": command.cooldown_channel,
            "heavy": command.name in _HEAVY,
            "guild_scope": "clown-guild",
            "surface": {
                "keyword": True,
                "slash": ({"path": list(command.slash_path),
                           "top_level": False}
                          if command.slash_path else None)},
            "params": params})
    return rows


def validate_manifest(manifest):
    """validate one manifest dict; return the effective manifest
    (generated rows expanded). raises ManifestError listing every
    problem found. merge-time checks (collisions, /mu cap) live in
    Registry, since they need the other toys."""
    problems = []
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be a json object")
    _check_unknown(manifest, _TOP_KEYS, "manifest", problems)
    toy_id = manifest.get("toy")
    if not isinstance(toy_id, str) or not TOY_ID_RE.match(toy_id):
        problems.append(f"bad toy id {toy_id!r} "
                        "([a-z][a-z0-9-]*)")
        toy_id = toy_id if isinstance(toy_id, str) else "?"
    if not isinstance(manifest.get("version"), str) \
            or not manifest["version"]:
        problems.append("version required (string)")
    kind = manifest.get("kind")
    if kind not in KINDS:
        problems.append(f"bad kind {kind!r} (known: {'|'.join(KINDS)})")
    timeout_s = manifest.get("timeout_s")
    if timeout_s is not None and (not _is_number(timeout_s)
                                  or not 1 <= timeout_s <= 900):
        problems.append("timeout_s must be within 1-900 (§3)")
    base_url = manifest.get("base_url")
    if base_url is not None:
        parsed = urllib.parse.urlparse(base_url) \
            if isinstance(base_url, str) else None
        if not parsed or parsed.scheme not in ("http", "https") \
                or not parsed.netloc:
            problems.append(f"bad base_url {base_url!r}")
    base_url_env = manifest.get("base_url_env")
    if base_url_env is not None and (not isinstance(base_url_env, str)
                                     or not ENV_NAME_RE.match(
                                         base_url_env)):
        problems.append(f"bad base_url_env {base_url_env!r}")
    if kind == "service" and not base_url and not base_url_env:
        problems.append("service toy needs base_url (or base_url_env)")
    auth = manifest.get("auth") or {}
    if not isinstance(auth, dict):
        problems.append("auth must be an object")
        auth = {}
    else:
        _check_unknown(auth, _AUTH_KEYS, "auth", problems)
    scheme = auth.get("scheme", "none")
    if scheme not in AUTH_SCHEMES:
        problems.append(f"bad auth scheme {scheme!r} "
                        f"(known: {'|'.join(AUTH_SCHEMES)})")
    secret_env = auth.get("secret_env")
    if secret_env is not None and (not isinstance(secret_env, str)
                                   or not ENV_NAME_RE.match(secret_env)):
        problems.append(f"bad auth.secret_env {secret_env!r}")
    if kind == "service" and (scheme != "hmac" or not secret_env):
        problems.append("service toy needs hmac auth with secret_env "
                        "(§3/§6; native toys keep their token instead)")
    if scheme in ("bearer", "header-token") and not secret_env:
        problems.append(f"auth scheme {scheme} needs secret_env")
    if scheme == "header-token" and not auth.get("header"):
        problems.append("header-token auth needs the header name")
    if "interim_in_process" in manifest and not isinstance(
            manifest["interim_in_process"], bool):
        problems.append("interim_in_process must be a bool")
    if "adapter" in manifest and not isinstance(
            manifest["adapter"], str):
        problems.append("adapter must be a module path string")

    effective = dict(manifest)
    generated_from = manifest.get("generated_from")
    commands = manifest.get("commands", [])
    if generated_from is not None:
        if generated_from != "command_table":
            problems.append(f"bad generated_from {generated_from!r} "
                            "(only 'command_table')")
        elif toy_id != "clown-core" or kind != "core":
            problems.append("generated_from command_table is "
                            "clown-core only (§8.5)")
        elif commands:
            problems.append("generated manifest must leave commands "
                            "empty; rows come from the table")
        else:
            exclude = manifest.get("exclude", [])
            if not isinstance(exclude, list) or not all(
                    isinstance(n, str) for n in exclude):
                problems.append("exclude must be a list of verb names")
                exclude = []
            commands = _generated_core_rows(exclude, problems)
            effective["commands"] = commands
    elif manifest.get("exclude"):
        problems.append("exclude only means something with "
                        "generated_from")

    if not isinstance(commands, list):
        problems.append("commands must be a list")
        commands = []
    if kind in ("service", "native", "core") and not commands:
        problems.append(f"{kind} toy declares no commands")
    for row in commands:
        _validate_command(row, toy_id, problems)

    listeners = manifest.get("listeners", [])
    if not isinstance(listeners, list):
        problems.append("listeners must be a list")
        listeners = []
    for listener in listeners:
        if not isinstance(listener, dict):
            problems.append("listener must be an object")
            continue
        _check_unknown(listener, _LISTENER_KEYS, "listener", problems)
        if listener.get("kind") not in LISTENER_KINDS:
            problems.append(f"bad listener kind "
                            f"{listener.get('kind')!r} (known: "
                            f"{'|'.join(LISTENER_KINDS)})")
        channel_env = listener.get("channel_id_env")
        if not isinstance(channel_env, str) \
                or not ENV_NAME_RE.match(channel_env):
            problems.append("listener needs channel_id_env (env var "
                            "name; channel ids are config, not code)")
        kinds = listener.get("attachment_kinds", [])
        if not isinstance(kinds, list) or not kinds \
                or not set(kinds) <= set(ATTACHMENT_KINDS):
            problems.append(f"bad attachment_kinds {kinds!r}")
        if "caption_passthrough" in listener and not isinstance(
                listener["caption_passthrough"], bool):
            problems.append("caption_passthrough must be a bool")
    if kind == "async" and not listeners and not commands:
        problems.append("async toy declares neither commands nor "
                        "listeners")

    groups = manifest.get("slash_groups", [])
    if not isinstance(groups, list):
        problems.append("slash_groups must be a list")
        groups = []
    for group in groups:
        if not isinstance(group, dict):
            problems.append("slash group must be an object")
            continue
        _check_unknown(group, _GROUP_KEYS, "slash_group", problems)
        path = group.get("path")
        if not isinstance(path, list) or not 1 <= len(path) <= 2 \
                or not all(isinstance(s, str)
                           and SLASH_SEGMENT_RE.match(s) for s in path):
            problems.append(f"bad slash group path {path!r}")
        desc = group.get("desc")
        if not isinstance(desc, str) or not 1 <= len(desc) <= DESC_CAP:
            problems.append(f"slash group {path!r}: desc must be "
                            f"1-{DESC_CAP} chars")

    if problems:
        raise ManifestError(
            f"manifest {toy_id!r} refused: " + "; ".join(problems))
    return effective


def _build_toy(manifest, effective, source=None, handlers=None,
               register_slash=None, message_hooks=()):
    toy_id = manifest["toy"]
    commands = []
    for row in effective.get("commands", []):
        surface = row.get("surface") or {}
        slash = surface.get("slash")
        slash_path = tuple(slash["path"]) if slash else None
        top_level = bool(slash and slash.get("top_level"))
        params = []
        extras = {}
        for prow in row.get("params", []):
            params.append(Param(
                name=prow["name"], type=prow.get("type", "str"),
                required=bool(prow.get("required", False)),
                default=prow.get("default"),
                choices=tuple(prow.get("choices") or ()),
                autocomplete=prow.get("autocomplete"),
                rest=bool(prow.get("rest", False)),
                flag=prow.get("flag"),
                repeat=bool(prow.get("repeat", False)),
                help=prow.get("help", ""),
                slash=bool(prow.get("slash", True))))
            extra = {k: prow[k] for k in
                     ("min", "max", "choice_labels", "slash_help",
                      "slash_choices") if k in prow}
            if extra:
                extras[prow["name"]] = extra
        command = Command(
            name=row["name"], desc=row["desc"], params=tuple(params),
            aliases=tuple(row.get("aliases") or ()),
            gate=row.get("gate", "anyone"),
            cooldown_user=row.get("cooldown_user", 5),
            cooldown_channel=row.get("cooldown_channel", 0),
            # only /mu children carry slash_path on the Command;
            # see module docstring
            slash_path=slash_path if slash_path and not top_level
            else None,
            owner=toy_id)
        commands.append(ToyCommand(
            command=command, toy_id=toy_id,
            guild_scope=row.get("guild_scope", "clown-guild"),
            heavy=bool(row.get("heavy", False)),
            keyword=bool(surface.get("keyword", True)),
            slash_path=slash_path, slash_top_level=top_level,
            slash_desc=row.get("slash_desc"),
            param_extras=extras, raw=row))
    groups = tuple({"path": tuple(g["path"]), "desc": g["desc"]}
                   for g in manifest.get("slash_groups", []))
    return Toy(
        id=toy_id, version=manifest["version"], kind=manifest["kind"],
        manifest=manifest, manifest_hash=manifest_hash(effective),
        commands=tuple(commands),
        listeners=tuple(manifest.get("listeners", [])),
        slash_groups=groups,
        base_url=manifest.get("base_url"),
        base_url_env=manifest.get("base_url_env"),
        auth=dict(manifest.get("auth") or {}),
        timeout_s=manifest.get("timeout_s"), source=source,
        handlers=dict(handlers or {}), register_slash=register_slash,
        message_hooks=tuple(message_hooks))


def load_manifest_file(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


# -- merged registry ----------------------------------------------------

class Registry:
    """the merged verb registry. registration is atomic: a refused
    manifest (validation or collision) leaves the registry exactly
    as it was, and other toys are unaffected (§3)."""

    def __init__(self):
        self.toys = {}              # toy id -> Toy, registration order
        self.by_name = {}           # verb name -> ToyCommand
        self.aliases = {}           # alias -> canonical verb name
        self.slash_paths = {}       # slash_key -> ToyCommand
        self.refused = []           # [(source, reason)] from load_dir

    # -- registration ---------------------------------------------------

    def register_toy(self, manifest, handlers=None, register_slash=None,
                     message_hooks=(), source=None):
        """register one toy in-process. manifest is a dict or a path
        to a toys.d json file. handlers maps canonical verb name ->
        callable(ctx, params) -> Reply-like (dispatch convention);
        register_slash and message_hooks are stored verbatim for the
        coordinator to invoke (surface wiring is its lane). returns
        the Toy. raises ManifestError on refusal, registry unchanged.
        """
        if isinstance(manifest, (str, os.PathLike)):
            source = source or str(manifest)
            try:
                manifest = load_manifest_file(manifest)
            except (OSError, ValueError) as exc:
                raise ManifestError(
                    f"manifest {source!r} refused: unreadable: {exc}")
        effective = validate_manifest(manifest)
        toy = _build_toy(manifest, effective, source=source,
                         handlers=handlers,
                         register_slash=register_slash,
                         message_hooks=message_hooks)
        self._check_merge(toy)
        for verb, handler in toy.handlers.items():
            if verb not in toy.verb_names:
                raise ManifestError(
                    f"toy {toy.id!r} refused: handler for "
                    f"undeclared verb {verb!r}")
            if not callable(handler):
                raise ManifestError(
                    f"toy {toy.id!r} refused: handler for {verb!r} "
                    "is not callable")
        for hook in toy.message_hooks:
            if not callable(hook):
                raise ManifestError(
                    f"toy {toy.id!r} refused: message hook is not "
                    "callable")
        # merge (only reached when every check passed)
        self.toys[toy.id] = toy
        for tcommand in toy.commands:
            self.by_name[tcommand.name] = tcommand
            for alias in tcommand.aliases:
                self.aliases[alias] = tcommand.name
            key = tcommand.slash_key()
            if key:
                self.slash_paths[key] = tcommand
        return toy

    def _check_merge(self, toy):
        problems = []
        if toy.id in self.toys:
            problems.append(f"toy id {toy.id!r} already registered")
        # verb/alias namespace: every declared name, slash-only
        # included — help/autocomplete share the namespace (§3)
        claimed = {}
        for name, tcommand in self.by_name.items():
            claimed[name] = tcommand.toy_id
        for alias, canonical in self.aliases.items():
            claimed[alias] = self.by_name[canonical].toy_id
        for tcommand in toy.commands:
            for name in (tcommand.name,) + tcommand.aliases:
                if name in claimed:
                    problems.append(
                        f"verb/alias {name!r} collides with toy "
                        f"{claimed[name]!r} (refusing the later "
                        "manifest, never shadowing)")
                claimed[name] = toy.id
        # slash tree: exact paths, leaf-vs-group at every level,
        # /mu 25-child cap, subgroup caps
        existing_keys = set(self.slash_paths)
        new_keys = []
        for tcommand in toy.commands:
            key = tcommand.slash_key()
            if not key:
                continue
            if key in existing_keys or key in new_keys:
                problems.append(
                    f"slash path {tcommand.slash_display} collides "
                    "with an existing command")
            new_keys.append(key)
        all_keys = existing_keys | set(new_keys)
        for key in new_keys:
            # a leaf at ("library",) and a group ("library", "add")
            # cannot coexist; same under /mu
            for other in all_keys:
                if other == key:
                    continue
                if len(other) > len(key) and other[:len(key)] == key:
                    problems.append(
                        f"slash path /{' '.join(key)} is both a "
                        "command and a group")
                    break
        for group in toy.slash_groups:
            gkey = group["path"]
            if gkey in all_keys:
                problems.append(
                    f"slash group /{' '.join(gkey)} collides with "
                    "a command of the same name")
            if not any(len(k) > len(gkey) and k[:len(gkey)] == gkey
                       for k in new_keys):
                problems.append(
                    f"slash group /{' '.join(gkey)} has no commands "
                    "under it in this manifest")
        mu_children = {k[1] for k in all_keys
                       if len(k) > 1 and k[0] == "mu"}
        if len(mu_children) > MU_CHILD_CAP:
            problems.append(
                f"/mu would have {len(mu_children)} children, over "
                f"discord's {MU_CHILD_CAP} cap — new toy verbs go "
                "top-level or under a toy group (§3/§8.5)")
        parents = {}
        for key in all_keys:
            if len(key) > 1:
                parents.setdefault(key[:-1], set()).add(key[-1])
        for parent, children in parents.items():
            if parent == ("mu",):
                continue  # counted above
            if len(children) > SLASH_GROUP_CAP:
                problems.append(
                    f"slash group /{' '.join(parent)} would have "
                    f"{len(children)} children, over the "
                    f"{SLASH_GROUP_CAP} cap")
        if problems:
            raise ManifestError(
                f"manifest {toy.id!r} refused: "
                + "; ".join(problems))

    @classmethod
    def load_dir(cls, directory):
        """load every toys.d/*.json in filename order. a refused
        manifest is recorded in .refused [(source, reason)] and
        skipped; the rest still register (§3)."""
        registry = cls()
        for filename in sorted(os.listdir(directory)):
            if not filename.endswith(".json"):
                continue
            path = os.path.join(directory, filename)
            try:
                registry.register_toy(path)
            except ManifestError as exc:
                registry.refused.append((path, str(exc)))
        return registry

    # -- lookup -----------------------------------------------------------

    def resolve(self, name):
        """ToyCommand for a verb or alias, or None."""
        return self.by_name.get(self.aliases.get(name, name))

    def handler_for(self, name):
        """in-process handler for a verb/alias, or None (service and
        native toys have none here; the router invokes them)."""
        tcommand = self.resolve(name)
        if tcommand is None:
            return None
        return self.toys[tcommand.toy_id].handlers.get(tcommand.name)

    def ordered_toys(self):
        """clown core first, then registration order (§4.4 help)."""
        toys = list(self.toys.values())
        toys.sort(key=lambda t: 0 if t.id == "clown-core" else 1)
        return toys

    def commands(self):
        return [c for toy in self.ordered_toys()
                for c in toy.commands]

    def help_names(self):
        """[(toy_id, [verb names in manifest order]), ...], core
        first — the grouping :help / /mu help render from (§4.4)."""
        return [(toy.id, toy.verb_names)
                for toy in self.ordered_toys()]

    def verb_names(self, include_aliases=False):
        names = []
        for tcommand in self.commands():
            names.append(tcommand.name)
            if include_aliases:
                names.extend(tcommand.aliases)
        return names

    def keyword_names(self, include_aliases=False):
        """names reachable on the keyword surface — the did-you-mean
        candidate set (suggesting :glitch would be a lie)."""
        names = []
        for tcommand in self.commands():
            if not tcommand.keyword:
                continue
            names.append(tcommand.name)
            if include_aliases:
                names.extend(tcommand.aliases)
        return names

    def autocomplete_names(self, query=""):
        """verb autocomplete source over the merged registry (help
        <verb> works for toy verbs too): prefix matches first, then
        substring, capped like discord (§4.2)."""
        query = (query or "").lower()
        names = self.verb_names(include_aliases=True)
        prefix = [n for n in names if n.lower().startswith(query)]
        rest = [n for n in names if n not in prefix
                and query in n.lower()]
        return [n[:DESC_CAP] for n in (prefix + rest)][:AUTOCOMPLETE_CAP]

    def autocomplete_sources(self):
        """{source name: [toy ids declaring it]} — the router calls
        the owning toy for its sources (§4.2); the same source name
        on two toys is fine because routing is per-verb."""
        sources = {}
        for tcommand in self.commands():
            for param in tcommand.params:
                if param.autocomplete:
                    owners = sources.setdefault(param.autocomplete, [])
                    if tcommand.toy_id not in owners:
                        owners.append(tcommand.toy_id)
        return sources

    def mu_child_count(self):
        return len({k[1] for k in self.slash_paths
                    if len(k) > 1 and k[0] == "mu"})

    def slash_tree(self):
        """[{display, toy, verb}] for every slash command, sorted —
        the surface snapshot golden tests compare (§10)."""
        rows = [{"display": c.slash_display, "toy": c.toy_id,
                 "verb": c.name}
                for c in self.commands() if c.slash_path]
        return sorted(rows, key=lambda r: r["display"])

    def surface_hash(self):
        """hash of the whole advertised surface (verbs, aliases,
        slash paths, params) — slash re-sync only when this changes
        (§5 reload)."""
        shape = []
        for tcommand in self.commands():
            shape.append({
                "toy": tcommand.toy_id, "name": tcommand.name,
                "aliases": list(tcommand.aliases),
                "keyword": tcommand.keyword,
                "slash": tcommand.slash_display,
                "params": [{"name": p.name, "type": p.type,
                            "required": p.required,
                            "choices": list(p.choices)}
                           for p in tcommand.params]})
        return manifest_hash({"surface": shape})


def register_toy(registry, manifest, handlers=None, register_slash=None,
                 message_hooks=(), source=None):
    """module-level spelling of Registry.register_toy."""
    return registry.register_toy(
        manifest, handlers=handlers, register_slash=register_slash,
        message_hooks=message_hooks, source=source)


def default_toys_dir():
    return os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "toys.d")


# -- reply envelope (§4.2) ----------------------------------------------

@dataclass
class EnvelopeFile:
    name: str
    content_type: str | None
    data: bytes


@dataclass
class EnvelopeVoice:
    data: bytes
    duration_s: float
    waveform: bytes | None = None


@dataclass
class Envelope:
    text: str = ""
    ephemeral: bool = False
    silent: bool = False
    files: list = field(default_factory=list)       # EnvelopeFile
    voice: EnvelopeVoice | None = None
    followups: list = field(default_factory=list)   # Envelope (1 level)
    flavor: str | None = None                       # success|excuse


def _decode_b64(value, where, max_bytes):
    if not isinstance(value, str):
        raise ToyDownError("malformed", f"{where}: data_b64 not a string")
    # refuse before decoding anything huge (b64 inflates ~4/3)
    if len(value) > (max_bytes * 4 // 3) + 8:
        raise ToyDownError("malformed", f"{where}: over the "
                           f"{max_bytes}-byte cap")
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        raise ToyDownError("malformed", f"{where}: bad base64")
    if len(data) > max_bytes:
        raise ToyDownError("malformed", f"{where}: over the "
                           f"{max_bytes}-byte cap")
    return data


def validate_envelope(obj, *, max_files=MAX_FILES,
                      max_file_bytes=MAX_FILE_BYTES,
                      max_total_bytes=MAX_TOTAL_BYTES,
                      _depth=0, _budget=None):
    """reply-envelope validation + caps (§4.2/§7). text truncates to
    2000; file caps are hard — an over-cap or malformed envelope is
    a toy error (ToyDownError malformed), never a discord api error.
    caps are parameters only so tests don't allocate 24mb; defaults
    are the spec. returns an Envelope with decoded file bytes."""
    if _budget is None:
        _budget = {"files": 0, "bytes": 0}
    if not isinstance(obj, dict):
        raise ToyDownError("malformed", "envelope is not an object")
    text = obj.get("text", "")
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise ToyDownError("malformed", "envelope text not a string")
    flavor = obj.get("flavor")
    if flavor is not None and flavor not in ("success", "excuse"):
        raise ToyDownError("malformed", f"bad flavor {flavor!r}")
    files = []
    raw_files = obj.get("files") or []
    if not isinstance(raw_files, list):
        raise ToyDownError("malformed", "envelope files not a list")
    for raw in raw_files:
        if not isinstance(raw, dict) or not isinstance(
                raw.get("name"), str) or not raw["name"]:
            raise ToyDownError("malformed", "envelope file needs a name")
        data = _decode_b64(raw.get("data_b64"),
                           f"file {raw['name']!r}", max_file_bytes)
        _budget["files"] += 1
        _budget["bytes"] += len(data)
        if _budget["files"] > max_files:
            raise ToyDownError("malformed",
                               f"over {max_files} files")
        if _budget["bytes"] > max_total_bytes:
            raise ToyDownError("malformed",
                               f"files over {max_total_bytes} total")
        content_type = raw.get("content_type")
        files.append(EnvelopeFile(
            name=raw["name"],
            content_type=content_type if isinstance(
                content_type, str) else None,
            data=data))
    voice = None
    raw_voice = obj.get("voice")
    if raw_voice is not None:
        if not isinstance(raw_voice, dict):
            raise ToyDownError("malformed", "voice is not an object")
        data = _decode_b64(raw_voice.get("data_b64"), "voice",
                           max_file_bytes)
        duration = raw_voice.get("duration_s")
        if not _is_number(duration) or duration < 0:
            raise ToyDownError("malformed", "voice duration_s bad")
        waveform = None
        if raw_voice.get("waveform_b64") is not None:
            waveform = _decode_b64(raw_voice["waveform_b64"],
                                   "voice waveform", 1024 * 1024)
        _budget["bytes"] += len(data)
        if _budget["bytes"] > max_total_bytes:
            raise ToyDownError("malformed",
                               f"files over {max_total_bytes} total")
        voice = EnvelopeVoice(data=data, duration_s=float(duration),
                              waveform=waveform)
    followups = []
    raw_followups = obj.get("followups") or []
    if not isinstance(raw_followups, list):
        raise ToyDownError("malformed", "followups not a list")
    if raw_followups and _depth >= 1:
        raise ToyDownError("malformed", "followups nest too deep")
    for raw in raw_followups:
        followups.append(validate_envelope(
            raw, max_files=max_files, max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes, _depth=_depth + 1,
            _budget=_budget))
    return Envelope(
        text=text[:TEXT_CAP], ephemeral=bool(obj.get("ephemeral")),
        silent=bool(obj.get("silent")), files=files, voice=voice,
        followups=followups, flavor=flavor)


def envelope_to_reply(envelope):
    """Envelope -> dispatch.Reply for the parts Reply can carry
    (text, files, ephemeral). silent/voice/followups/flavor stay on
    the Envelope for the surface layer. lazy import: dispatch must
    never import registry at module level in a cycle."""
    from .dispatch import Reply
    if envelope.silent:
        return None
    files = [(f.name, f.data) for f in envelope.files]
    # files only, never the legacy file_bytes twin: the surface
    # attaches both fields, so setting both duplicated every
    # single-file service-toy reply (/dl facebook reel, oz
    # 2026-12-27 — header said 1 file, message carried two).
    return Reply(envelope.text, files=files,
                 ephemeral=envelope.ephemeral)


def ctx_to_dict(ctx):
    """dispatch Ctx (or a plain dict) -> the §4.2 wire shape. the
    toy does not re-derive gates/cooldowns; exempt rides along for
    toys with internal caps."""
    if isinstance(ctx, dict):
        return dict(ctx)
    return {
        "user_id": getattr(ctx, "user_id", None),
        "user_name": getattr(ctx, "user_name", None),
        "channel_id": getattr(ctx, "channel_id", None),
        "channel_name": getattr(ctx, "channel_name", None),
        "guild_id": getattr(ctx, "guild_id", None),
        "roles": sorted(getattr(ctx, "roles", None) or ()),
        "is_owner": bool(getattr(ctx, "is_owner", False)),
        "exempt": bool(getattr(ctx, "exempt", False)),
        "is_member": bool(getattr(ctx, "is_member", False)),
        "is_mod": bool(getattr(ctx, "is_mod", False)),
    }


# -- hmac signing (§6, seam scheme) --------------------------------------

def sign_request(secret, method, path, body=b"", ts=None, nonce=None):
    """headers for one clown->toy call, seam.sign scheme verbatim:
    signature over timestamp.nonce.method.path.body. path is the
    url path only (no query), matching seam verify."""
    ts = str(int(time.time()) if ts is None else ts)
    nonce = nonce or _secrets.token_hex(16)
    return {
        "x-casu-timestamp": ts,
        "x-casu-nonce": nonce,
        "x-casu-signature": seam.sign(secret, ts, nonce, method,
                                      path, body),
    }


def verify_signature(secret, headers, method, path, body=b"",
                     now=None, nonce_cache=None):
    """toy-side verification mirror of seam.Seam.verify (300s
    window, constant-time compare, optional replay cache dict of
    nonce -> expiry). for toy services and tests; the clown seam
    itself keeps using seam.Seam."""
    if not secret:
        return False
    headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    ts = headers.get("x-casu-timestamp", "")
    nonce = headers.get("x-casu-nonce", "")
    sig = headers.get("x-casu-signature", "")
    if not ts or not nonce or not sig or len(nonce) > 128:
        return False
    try:
        ts_int = int(ts)
    except (TypeError, ValueError):
        return False
    now = int(time.time()) if now is None else now
    if ts_int < now - 300 or ts_int > now + 300:
        return False
    want = seam.sign(secret, ts, nonce, method, path, body)
    if not hmac.compare_digest(want, sig):
        return False
    if nonce_cache is not None:
        for old in [n for n, e in nonce_cache.items() if e < now]:
            del nonce_cache[old]
        if nonce in nonce_cache:
            return False
        nonce_cache[nonce] = now + 600
    return True


# -- generic invoke client (§4.2) ----------------------------------------

def _urllib_transport(method, url, headers, body, timeout):
    request = urllib.request.Request(url, data=body or None,
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()


class ToyClient:
    """generic protocol client for one service toy. sync; run via
    asyncio.to_thread from the gateway. transport is injectable:
    callable(method, url, headers, body_bytes, timeout_s) ->
    (status, headers, body_bytes); it may raise TimeoutError/OSError
    for unreachable toys, which map to ToyDownError here."""

    def __init__(self, base_url, secret, timeout_s=30.0,
                 transport=None, toy_id="toy"):
        self.base_url = (base_url or "").rstrip("/")
        self.secret = secret or ""
        self.timeout_s = timeout_s
        self.transport = transport or _urllib_transport
        self.toy_id = toy_id

    @classmethod
    def from_toy(cls, toy, environ=None, transport=None):
        env = os.environ if environ is None else environ
        secret_env = (toy.auth or {}).get("secret_env")
        return cls(toy.resolved_base_url(env),
                   env.get(secret_env, "") if secret_env else "",
                   timeout_s=toy.timeout_s or 30.0,
                   transport=transport, toy_id=toy.id)

    def _call(self, method, path, payload=None, query=None,
              timeout_s=None):
        if not self.base_url:
            raise ToyDownError("down", f"{self.toy_id}: no base_url")
        if not self.secret:
            # fail closed (§6): an unsigned call is never sent
            raise ToyDownError("down",
                               f"{self.toy_id}: secret unset")
        body = json.dumps(payload).encode("utf-8") \
            if payload is not None else b""
        headers = sign_request(self.secret, method, path, body)
        headers["content-type"] = "application/json"
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        try:
            status, _resp_headers, raw = self.transport(
                method, url, headers, body,
                self.timeout_s if timeout_s is None else timeout_s)
        except TimeoutError as exc:
            raise ToyDownError("timeout", f"{self.toy_id}: {exc!r}")
        except OSError as exc:
            # urllib timeouts surface as URLError wrapping a timeout;
            # connection refused etc. is plain down
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError):
                raise ToyDownError("timeout",
                                   f"{self.toy_id}: {exc!r}")
            raise ToyDownError("down", f"{self.toy_id}: {exc!r}")
        return status, raw

    @staticmethod
    def _json_or_none(raw):
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, AttributeError):
            return None

    def invoke(self, verb, params, ctx, request_id=None):
        """POST /toy/invoke -> Envelope. ToyDeclaredError for the
        toy's own {error} failures, ToyDownError for everything
        else (§4.2: the distinction is load-bearing)."""
        payload = {"request_id": request_id
                   or _secrets.token_hex(8),
                   "verb": verb, "params": params or {},
                   "ctx": ctx_to_dict(ctx)}
        try:
            json.dumps(payload)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"params not json-serializable: {exc}")
        status, raw = self._call("POST", "/toy/invoke", payload)
        obj = self._json_or_none(raw)
        if status != 200:
            if isinstance(obj, dict) \
                    and isinstance(obj.get("error"), str) \
                    and obj["error"].strip():
                raise ToyDeclaredError(obj["error"])
            raise ToyDownError(
                "down", f"{self.toy_id}: http {status} without "
                "{error} shape")
        if obj is None:
            raise ToyDownError("malformed",
                               f"{self.toy_id}: invoke reply not json")
        return validate_envelope(obj)

    def healthz(self):
        """GET /toy/healthz -> dict. ToyDownError when unreachable
        or malformed (§5 health polling feeds the circuit breaker)."""
        status, raw = self._call("GET", "/toy/healthz", timeout_s=3.0)
        obj = self._json_or_none(raw)
        if status != 200 or not isinstance(obj, dict):
            raise ToyDownError("down",
                               f"{self.toy_id}: healthz http {status}")
        return obj

    def manifest(self):
        """GET /toy/manifest -> the toy's own manifest dict, for
        drift comparison against the manifest on disk (§5)."""
        status, raw = self._call("GET", "/toy/manifest", timeout_s=3.0)
        obj = self._json_or_none(raw)
        if status != 200 or not isinstance(obj, dict):
            raise ToyDownError("down",
                               f"{self.toy_id}: manifest http {status}")
        return obj

    def autocomplete(self, source, query="",
                     timeout_s=AUTOCOMPLETE_TIMEOUT_S):
        """GET /toy/autocomplete -> [values], ≤25, each ≤100 chars.
        any failure is an empty list, never an interaction error."""
        try:
            status, raw = self._call(
                "GET", "/toy/autocomplete",
                query={"source": source, "q": query or ""},
                timeout_s=timeout_s)
        except ToyDownError:
            return []
        obj = self._json_or_none(raw)
        if status != 200 or not isinstance(obj, dict) \
                or not isinstance(obj.get("values"), list):
            return []
        return [v[:DESC_CAP] for v in obj["values"]
                if isinstance(v, str)][:AUTOCOMPLETE_CAP]
