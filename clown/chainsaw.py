"""chainsaw fetch: ssrf-guarded, capped, html stripped.

spec §8.1: member gate + cooldowns live in dispatch; here: http/
https only, no private/loopback/link-local/reserved targets,
redirects re-validated per hop, 1mb / 10s caps. dns is resolved
and checked before connecting; a rebinding race between check and
connect remains possible in theory — the caps and the member gate
are the practical bound, and the corpus label is 'chainsaw' either
way so poisoned training is attributable and purgeable by source.
"""

import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 1024 * 1024
TIMEOUT_S = 10
MAX_REDIRECTS = 3

_TAG_RE = re.compile(r"</?[^>]+?>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)


class ChainsawError(Exception):
    pass


def validate_url(url):
    """returns parsed url or raises ChainsawError('sus')"""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except ValueError:
        raise ChainsawError("sus")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ChainsawError("sus")
    if parsed.username or parsed.password:
        raise ChainsawError("sus")
    _check_host(parsed.hostname)
    return parsed


def _check_host(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None)
    except (socket.gaierror, UnicodeError):
        raise ChainsawError("sus")
    if not infos:
        raise ChainsawError("sus")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise ChainsawError("sus")


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > MAX_REDIRECTS:
            raise ChainsawError("sus")
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_text(url):
    """fetch + strip html line by line (Markovian chainsaw shape).
    returns list of text lines."""
    validate_url(url)
    opener = urllib.request.build_opener(_RedirectHandler())
    request = urllib.request.Request(
        url, headers={"User-Agent": "mu-chainsaw/1.0 (casuconsulto.click)"})
    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:
            content_type = response.headers.get_content_type()
            if not (content_type.startswith("text/")
                    or content_type in ("application/xhtml+xml",
                                        "application/json")):
                raise ChainsawError("sus")
            body = response.read(MAX_BYTES + 1)
    except ChainsawError:
        raise
    except Exception as exc:  # noqa: BLE001 - any fetch failure is 'sus'
        raise ChainsawError("sus") from exc
    if len(body) > MAX_BYTES:
        body = body[:MAX_BYTES]
    text = body.decode("utf-8", "replace")
    text = _SCRIPT_RE.sub(" ", text)
    lines = []
    for line in text.splitlines():
        stripped = _TAG_RE.sub("", line).strip()
        if stripped:
            lines.append(stripped)
    return lines
