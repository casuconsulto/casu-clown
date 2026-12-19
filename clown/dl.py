"""mu /dl — send link to web multimedia, receive attachment.

oz, dec 19 2026 ~00:44 cst: "a /dl command that can download
content from facebook, instagram, etc, and present them as an
attachment. take in a url, output a file. support: facebook
images, facebook posts (post as text file ... including metadata
and comments), facebook reels, facebook stories (obviously all
this needs to be public), instagram images, instagram
reels/stories/whatever, etc.... basically, send link to web
multimedia, receieve it as attachment"

public only, no credentials ever: yt-dlp for video/reels/audio,
gallery-dl for images/carousels, yt-dlp metadata + og-tag scrape
for post text. stories are usually login-walled; when the wall
wins the error says so plainly instead of pretending.

ssrf guard: http/https only, no url credentials, host must be a
known platform suffix or a direct-media url whose dns resolves
only to public addresses (redirects re-validated). private /
loopback / link-local / metadata addresses are refused.
"""

import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import urllib.parse

MAX_ATTACH_BYTES = 24 * 1024 * 1024      # discord 25mb, headroom
MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024   # refuse absurd sources
MAX_FILES = 10                           # discord attachment cap
TIMEOUT_S = 150

PLATFORMS = {
    "facebook": ("facebook.com", "fb.watch", "fb.com", "m.facebook.com"),
    "instagram": ("instagram.com", "instagr.am"),
    "youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "tiktok": ("tiktok.com",),
    "twitter": ("twitter.com", "x.com", "t.co"),
    "reddit": ("reddit.com", "redd.it"),
    "vimeo": ("vimeo.com",),
    "soundcloud": ("soundcloud.com",),
    "twitch": ("twitch.tv",),
    "threads": ("threads.net", "threads.com"),
    "pinterest": ("pinterest.com", "pin.it"),
    "tumblr": ("tumblr.com",),
    "bsky": ("bsky.app",),
}
MEDIA_EXTS = {
    ".mp4": "video", ".webm": "video", ".mov": "video",
    ".mkv": "video", ".m4v": "video",
    ".jpg": "image", ".jpeg": "image", ".png": "image",
    ".gif": "image", ".webp": "image",
    ".mp3": "audio", ".ogg": "audio", ".wav": "audio",
    ".m4a": "audio", ".flac": "audio", ".opus": "audio",
}
FORMATS = ("auto", "video", "audio", "image", "text")


class DlError(Exception):
    """user-facing, lowercase, plain."""


def _host_matches(host, suffix):
    return host == suffix or host.endswith("." + suffix)


def classify(url):
    """-> dict(platform, kind, url) or raise DlError.

    kind: reel|story|post|video|image|audio|media|page
    """
    url = (url or "").strip().strip("<>")
    if not url or any(c.isspace() for c in url):
        raise DlError("give me one url, no spaces")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise DlError("http/https urls only")
    if parsed.username or parsed.password:
        raise DlError("urls with credentials in them are refused")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise DlError("that url has no host")
    _refuse_private_host(host)
    path = parsed.path.lower()
    ext = os.path.splitext(path)[1]
    for platform, suffixes in PLATFORMS.items():
        if any(_host_matches(host, s) for s in suffixes):
            return {"platform": platform,
                    "kind": _platform_kind(platform, path),
                    "url": url, "host": host}
    # omnibox (oz dec 19 2026): any public http/https site is
    # fair game — yt-dlp supports ~1800 extractors; ssrf guard
    # is the boundary, not an allowlist.
    _refuse_private_dns(host)
    if ext in MEDIA_EXTS:
        return {"platform": "direct", "kind": MEDIA_EXTS[ext],
                "url": url, "host": host}
    return {"platform": host.removeprefix("www.").split(".")[0],
            "kind": "page", "url": url, "host": host}


def _platform_kind(platform, path):
    if "/stories/" in path or "/story" in path:
        return "story"
    if "/reel" in path or "/shorts/" in path:
        return "reel"
    if platform in ("youtube", "vimeo", "twitch", "tiktok"):
        return "video"
    if platform == "soundcloud":
        return "audio"
    if "/p/" in path or "/posts/" in path or "/photo" in path \
            or "/status/" in path or "/comments/" in path:
        return "post"
    return "page"


def _refuse_private_host(host):
    if host in ("localhost",) or host.endswith(".local") \
            or host.endswith(".internal"):
        raise DlError("local/internal hosts are refused")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if not ip.is_global:
        raise DlError("private/loopback addresses are refused")


def _refuse_private_dns(host):
    """direct-media hosts: every resolved address must be public."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise DlError(f"can't resolve {host}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise DlError(
                f"{host} resolves to a non-public address — refused")


def slugify(text, fallback="dl", limit=60):
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:limit].strip("-") or fallback)


def file_name(platform, title, ext, index=None):
    stem = slugify(f"{platform}-{title}" if title else platform)
    if index is not None:
        stem = f"{stem}-{index}"
    return f"{stem}.{ext.lstrip('.')}"


def post_markdown(info, url):
    """post -> markdown text file: body, metadata, comments."""
    title = info.get("title") or info.get("description", "")[:80] \
        or "post"
    lines = [f"# {title}", ""]
    body = (info.get("description") or "").strip()
    if body and body != title:
        lines += [body, ""]
    meta = []
    for label, key in (("author", "uploader"), ("author id", "uploader_id"),
                       ("posted", "upload_date"), ("platform", "extractor"),
                       ("id", "id"), ("likes", "like_count"),
                       ("views", "view_count"),
                       ("comments", "comment_count")):
        value = info.get(key)
        if value not in (None, ""):
            meta.append(f"- {label}: {value}")
    meta.append(f"- source: {url}")
    lines += ["## metadata", ""] + meta + [""]
    comments = info.get("comments") or []
    if comments:
        lines += [f"## comments ({len(comments)})", ""]
        for comment in comments[:200]:
            author = comment.get("author") or "?"
            text = (comment.get("text") or "").strip()
            likes = comment.get("like_count")
            suffix = f" ({likes} likes)" if likes else ""
            lines.append(f"- **{author}**{suffix}: {text}")
        lines.append("")
    return "\n".join(lines)


def _run(cmd, timeout=TIMEOUT_S):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise DlError("download timed out — too big or too slow")
    except FileNotFoundError:
        raise DlError(f"{cmd[0]} isn't installed on this box")
    return proc


def _ytdlp_base():
    return [sys.executable, "-m", "yt_dlp", "--no-playlist",
            "--no-warnings", "--restrict-filenames",
            "--max-filesize", str(MAX_DOWNLOAD_BYTES),
            "--socket-timeout", "30", "--retries", "2",
            "--extractor-args",
            "youtube:player_client=tv,web_safari,android"]


def _clean_tool_error(stderr, platform):
    tail = [l for l in (stderr or "").splitlines() if l.strip()]
    msg = tail[-1] if tail else "download failed"
    msg = re.sub(r"^ERROR:\s*", "", msg).strip()
    low = msg.lower()
    if any(w in low for w in ("login", "sign in", "cookies",
                              "private", "not available",
                              "requires authentication")):
        return (f"{platform} wants a login for that one — mu only "
                "fetches public stuff, no cookies, no credentials. "
                f"({msg[:160]})")
    return msg[:300]


def fetch_metadata(url, comments=False):
    cmd = _ytdlp_base() + ["--dump-single-json", "--skip-download"]
    if comments:
        cmd += ["--write-comments", "--extractor-args",
                "youtube:max_comments=100,all,all,all"]
    cmd.append(url)
    proc = _run(cmd, timeout=90)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise DlError(_clean_tool_error(proc.stderr, "the platform"))
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise DlError("platform returned unreadable metadata")


def _download_ytdlp(url, workdir, audio=False):
    fmt = ("bestaudio[ext=m4a]/bestaudio" if audio else
           "bestvideo[height<=1080]+bestaudio/"
           "best[height<=1080]/best")
    cmd = _ytdlp_base() + [
        "-f", fmt, "--merge-output-format", "mp4",
        "-o", os.path.join(workdir, "%(id)s.%(ext)s"), url]
    if audio:
        cmd[2:2] = ["-x", "--audio-format", "mp3"]
    proc = _run(cmd)
    files = _workdir_files(workdir)
    if proc.returncode != 0 or not files:
        raise DlError(_clean_tool_error(proc.stderr, "the platform"))
    return files


def _download_gallery(url, workdir):
    cmd = [sys.executable, "-m", "gallery_dl", "--no-mtime",
           "--range", f"1-{MAX_FILES}", "-D", workdir,
           "-f", "{id|filename}.{extension}", url]
    proc = _run(cmd, timeout=120)
    files = _workdir_files(workdir)
    if not files:
        raise DlError(_clean_tool_error(proc.stderr, "the platform"))
    return files


def _workdir_files(workdir):
    out = []
    for root, _dirs, names in os.walk(workdir):
        for name in sorted(names):
            path = os.path.join(root, name)
            if os.path.getsize(path) > 0 \
                    and not name.endswith((".part", ".ytdl", ".json")):
                out.append(path)
    return out


def _download_direct(url, workdir):
    import httpx
    current = url
    for _hop in range(5):
        info = classify(current)  # re-validate every redirect hop
        with httpx.stream("GET", current, timeout=60,
                          follow_redirects=False,
                          headers={"user-agent": "Mozilla/5.0 (compatible; mu-dl/1.0; +https://casuconsulto.click)"}) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                current = urllib.parse.urljoin(
                    current, resp.headers.get("location", ""))
                continue
            if resp.status_code != 200:
                raise DlError(f"direct fetch got http "
                              f"{resp.status_code}")
            ext = os.path.splitext(
                urllib.parse.urlparse(current).path)[1] or ".bin"
            path = os.path.join(workdir, f"direct{ext}")
            size = 0
            with open(path, "wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise DlError("that file is absurdly large")
                    fh.write(chunk)
            return [path]
    raise DlError("too many redirects")


def scrape_post(url):
    """og-tag fallback for post text when extractors refuse."""
    import httpx
    try:
        resp = httpx.get(url, timeout=30, follow_redirects=True,
                         headers={"user-agent":
                                  "Mozilla/5.0 (compatible; mu-dl/1.0)"})
    except Exception:
        raise DlError("couldn't fetch that page at all")
    if resp.status_code != 200:
        raise DlError(f"page fetch got http {resp.status_code}")
    page = resp.text[:2_000_000]
    info = {"extractor": urllib.parse.urlparse(url).hostname}
    for prop, key in (("og:title", "title"),
                      ("og:description", "description")):
        match = re.search(
            rf'<meta[^>]+property="{prop}"[^>]+content="([^"]*)"',
            page) or re.search(
            rf'<meta[^>]+content="([^"]*)"[^>]+property="{prop}"',
            page)
        if match:
            info[key] = html.unescape(match.group(1))
    if not info.get("description") and not info.get("title"):
        raise DlError(
            "no readable post text there (login wall, most likely) "
            "— mu only fetches public stuff")
    return info


def compress_video(path, workdir):
    """ffmpeg downscale/re-encode toward the attachment cap."""
    out = os.path.join(workdir, "compressed.mp4")
    probe = _run(["ffprobe", "-v", "quiet", "-show_entries",
                  "format=duration", "-of", "csv=p=0", path],
                 timeout=30)
    try:
        duration = max(1.0, float(probe.stdout.strip()))
    except ValueError:
        duration = 60.0
    target_kbps = max(200, int(MAX_ATTACH_BYTES * 8 / duration / 1000
                               * 0.92))
    audio_kbps = 96 if target_kbps > 400 else 64
    proc = _run(["ffmpeg", "-y", "-i", path,
                 "-vf", "scale='min(854,iw)':-2",
                 "-c:v", "libx264", "-preset", "veryfast",
                 "-b:v", f"{target_kbps - audio_kbps}k",
                 "-maxrate", f"{target_kbps - audio_kbps}k",
                 "-bufsize", f"{target_kbps * 2}k",
                 "-c:a", "aac", "-b:a", f"{audio_kbps}k",
                 "-movflags", "+faststart", out], timeout=240)
    if proc.returncode != 0 or not os.path.exists(out):
        raise DlError("too big for discord and compression failed")
    return out


def shrink_image(path, workdir):
    from PIL import Image
    out = os.path.join(workdir, "shrunk.jpg")
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((2048, 2048))
        img.save(out, "JPEG", quality=82, optimize=True)
    return out


def _fit(path, workdir):
    """-> path under the cap, or raise DlError with plain reason."""
    if os.path.getsize(path) <= MAX_ATTACH_BYTES:
        return path
    ext = os.path.splitext(path)[1].lower()
    if ext in (".mp4", ".webm", ".mov", ".mkv", ".m4v"):
        fitted = compress_video(path, workdir)
    elif ext in (".jpg", ".jpeg", ".png", ".webp"):
        fitted = shrink_image(path, workdir)
    else:
        raise DlError(
            f"that file is {os.path.getsize(path) // (1024*1024)}mb "
            "— over discord's 25mb attachment cap and not "
            "compressible by mu")
    if os.path.getsize(fitted) > MAX_ATTACH_BYTES:
        raise DlError(
            "still over discord's 25mb cap after compression — "
            "source is too long/large for an attachment")
    return fitted


def download(url, fmt="auto"):
    """-> (caption, [(filename, bytes), ...]) or raise DlError."""
    if fmt not in FORMATS:
        raise DlError(f"format must be one of: {', '.join(FORMATS)}")
    info = classify(url)
    platform, kind = info["platform"], info["kind"]
    with tempfile.TemporaryDirectory(prefix="mu-dl-") as workdir:
        if fmt == "text" or (fmt == "auto" and kind == "post"
                             and platform in ("facebook", "threads",
                                              "bsky", "tumblr")):
            return _post_text(url, platform, workdir)
        if platform == "direct":
            paths = _download_direct(url, workdir)
            title = os.path.splitext(os.path.basename(
                urllib.parse.urlparse(url).path))[0]
            return _package(platform, title, paths, workdir, url)
        errors = []
        # video-ish first via yt-dlp; images/carousels via gallery-dl;
        # each falls through to the other, then to post text.
        order = ["gallery", "ytdlp"] if kind in ("post", "image") \
            and platform in ("instagram", "facebook", "twitter",
                             "pinterest", "tumblr", "bsky") \
            else ["ytdlp", "gallery"]
        if fmt in ("audio", "video"):
            order = ["ytdlp"]
        if fmt == "image":
            order = ["gallery", "ytdlp"]
        for route in order:
            try:
                if route == "ytdlp":
                    paths = _download_ytdlp(
                        url, workdir,
                        audio=(fmt == "audio"
                               or (fmt == "auto" and kind == "audio")))
                else:
                    paths = _download_gallery(url, workdir)
                title = _title_for(url)
                return _package(platform, title, paths, workdir, url)
            except DlError as exc:
                errors.append(str(exc))
                for path in _workdir_files(workdir):
                    os.unlink(path)
        if fmt == "auto":
            try:
                return _post_text(url, platform, workdir)
            except DlError as exc:
                errors.append(str(exc))
        raise DlError(errors[0] if errors else "download failed")


def _title_for(url):
    try:
        meta = fetch_metadata(url)
        return meta.get("title") or meta.get("id") or ""
    except DlError:
        return ""


def _post_text(url, platform, workdir):
    try:
        meta = fetch_metadata(url, comments=True)
    except DlError:
        meta = scrape_post(url)
    text = post_markdown(meta, url)
    title = meta.get("title") or meta.get("id") or "post"
    name = file_name(platform, title, "md")
    caption = f"dl — {platform} post as text · {url}"
    return caption, [(name, text.encode())]


def _package(platform, title, paths, workdir, url):
    files = []
    for index, path in enumerate(paths[:MAX_FILES]):
        fitted = _fit(path, workdir)
        ext = os.path.splitext(fitted)[1].lstrip(".") or "bin"
        name = file_name(platform, title or os.path.splitext(
            os.path.basename(path))[0], ext,
            index=index + 1 if len(paths) > 1 else None)
        with open(fitted, "rb") as fh:
            files.append((name, fh.read()))
    if not files:
        raise DlError("download produced no files")
    total_mb = sum(len(b) for _n, b in files) / (1024 * 1024)
    caption = (f"dl — {platform} · {len(files)} file"
               f"{'s' if len(files) != 1 else ''} · "
               f"{total_mb:.1f}mb · {url}")
    return caption, files
