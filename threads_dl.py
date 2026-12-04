#!/usr/bin/env python3
"""Download videos (and images) from Threads and X (Twitter) posts.

Threads: the <video> tag on a post plays a downscaled progressive MP4, often
360p, while the page also embeds a DASH manifest with much better renditions -
usually up to the original upload resolution. This tool reads that manifest and
takes the top rendition instead of whatever the player picked.

X: the public embed payload lists MP4 renditions up to the original upload
(plus HLS as a fallback), so the highest-bitrate MP4 is selected. Image-only
posts are downloaded automatically at original size; --images adds images from
posts that also contain video.

Threads ships VP9, which QuickTime and Safari cannot open, so output is
re-encoded to H.264 at CRF 15 by default (visually lossless; use --copy to keep
the original VP9 bitstream for VLC/IINA). X videos are already H.264 and are
saved as-is unless a trim or --h264 asks for an encode.

Pure standard library. ffmpeg is optional but recommended: it muxes split audio,
handles the H.264 conversion, and downloads HLS-only X videos.

Usage:
    threads-dl https://www.threads.com/share/FFTcRYbBm
    threads-dl https://x.com/user/status/1234567890
    threads-dl URL1 URL2 URL3 -o ~/Videos          # several posts in one run
    threads-dl -f links.txt -o ~/Videos            # one link per line
    pbpaste | threads-dl -f -                      # links from the clipboard
    threads-dl URL --list                 # show renditions, download nothing
    threads-dl URL --video 2              # only the 2nd video in a carousel
    threads-dl URL --max-height 1080      # cap resolution
    threads-dl URL --copy                 # keep original VP9 (VLC/IINA, faster)
    threads-dl URL --no-audio             # video only: skip the audio track
    threads-dl URL --start 00:12 --end 00:34   # trim to a time range
    threads-dl URL --name myclip           # save as myclip.mp4
    threads-dl URL --images               # all images; automatic for image-only posts
    threads-dl URL --images 2,3-4         # only those image positions
    threads-dl URL --cookies-from-browser chrome   # private/login-only posts
    threads-dl URL --force                # re-download even if already saved
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

__version__ = "1.7.0"

DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

CHUNK = 256 * 1024
TIMEOUT = 45


# --------------------------------------------------------------------------- #
# networking
# --------------------------------------------------------------------------- #
def _request(url: str, ua: str, extra: dict | None = None, method: str = "GET",
             page: bool = True):
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.threads.com/",
    }
    if page:
        # Without these Threads serves a JS-only shell with no post data in it.
        headers.update({
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        })
    else:
        headers["Accept"] = "*/*"
        headers["Sec-Fetch-Mode"] = "no-cors"
        headers["Sec-Fetch-Dest"] = "video"
    if extra:
        headers.update(extra)
    return urllib.request.Request(url, headers=headers, method=method)


def fetch(url: str, ua: str = DESKTOP_UA, extra: dict | None = None,
          retries: int = 3) -> tuple[str, bytes]:
    """GET url, follow redirects, return (final_url, body)."""
    last = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(_request(url, ua, extra), timeout=TIMEOUT) as r:
                return r.geturl(), r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 500, 502, 503) and attempt + 1 < retries:
                last = e
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"request failed: {url} ({last})")


def is_x_url(url: str) -> bool:
    """Whether a URL points at x.com or twitter.com."""
    return bool(re.match(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/", url, re.I))


def x_status_id(url: str) -> str | None:
    """The numeric post id from an x.com/twitter.com /status/ URL."""
    match = re.search(r"/(?:status|statuses)/(\d+)", url)
    return match.group(1) if match else None


def post_identity(url: str) -> str:
    """A stable key used to dedupe links before downloading."""
    tweet_id = x_status_id(url)
    if tweet_id:
        return f"x:{tweet_id}"
    code = re.search(r"/(?:post|share)/([A-Za-z0-9_-]+)", url)
    if code:
        return f"threads:{code.group(1)}"
    return f"url:{url}"


def resolve_post_url(url: str, cookie_header: str | None) -> str:
    """Turn a /share/XXXX link into the canonical /@user/post/CODE URL."""
    if is_x_url(url):
        return url.split("?")[0]
    extra = {"Cookie": cookie_header} if cookie_header else None
    if "/share/" not in url:
        return url
    # A mobile UA makes Threads answer with a 302 to the canonical post.
    final_url, _ = fetch(url, ua=MOBILE_UA, extra=extra)
    if "/post/" not in final_url:
        # Some share links need the desktop flow; fall back to it.
        final_url, _ = fetch(url, ua=DESKTOP_UA, extra=extra)
    return final_url.split("?")[0]


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #
def walk(node):
    """Yield every dict nested in a JSON value."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def load_ssr_blocks(html_text: str) -> list:
    blocks = re.findall(
        r'<script type="application/json"[^>]*>(.*?)</script>', html_text, re.S
    )
    parsed = []
    for raw in blocks:
        try:
            parsed.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return parsed


class PostError(Exception):
    """A post could not be read (private, deleted, or login wall)."""


def find_media(blocks: list, code: str | None) -> dict:
    """Locate the post object and merge duplicate fragments by item pk."""
    matches = []
    for block in blocks:
        for node in walk(block):
            has_media = node.get("carousel_media") or node.get("video_versions") \
                or node.get("image_versions2")
            if not has_media:
                continue
            if code and node.get("code") != code:
                continue
            matches.append(node)

    if not matches:
        raise PostError(
            "no media data in the page (private, deleted, or login wall) - "
            "retry with --cookies-from-browser <browser>"
        )

    # The page repeats the post in several payloads, sometimes truncated.
    # Merge all of them, keyed by media pk, keeping the richest entry.
    items: dict[str, dict] = {}
    for node in matches:
        for item in (node.get("carousel_media") or [node]):
            key = str(item.get("pk") or item.get("id") or id(item))
            if key not in items or _richness(item) > _richness(items[key]):
                items[key] = item
    merged = dict(matches[0])
    merged["carousel_media"] = list(items.values())
    return merged


def _richness(item: dict) -> int:
    return (1000 if item.get("video_dash_manifest") else 0) + \
           len(item.get("video_versions") or []) + \
           len(item.get("image_versions2", {}).get("candidates") or [])


def parse_mpd(mpd_text: str) -> dict[str, list[dict]]:
    """Return {'video': [rendition...], 'audio': [rendition...]} from an MPD."""
    out: dict[str, list[dict]] = {"video": [], "audio": []}
    try:
        root = ET.fromstring(mpd_text)
    except ET.ParseError:
        return out

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    for aset in root.iter():
        if local(aset.tag) != "AdaptationSet":
            continue
        content = aset.get("contentType")
        for rep in aset:
            if local(rep.tag) != "Representation":
                continue
            base = None
            for child in rep:
                if local(child.tag) == "BaseURL" and child.text:
                    base = html_mod.unescape(child.text.strip())
                    break
            if not base:
                continue
            kind = content
            if kind is None:
                mime = rep.get("mimeType", "")
                kind = "audio" if mime.startswith("audio") else "video"
            if kind not in out:
                continue
            out[kind].append({
                "url": base,
                "width": int(rep.get("width") or 0),
                "height": int(rep.get("height") or 0),
                "bandwidth": int(rep.get("bandwidth") or 0),
                "codec": rep.get("codecs") or "",
                "size": int(rep.get("FBContentLength") or 0),
            })
    return out


def best_rendition(rends: list[dict], max_height: int | None, by_bandwidth=False) -> dict | None:
    if not rends:
        return None
    pool = [r for r in rends if not max_height or not r["height"] or r["height"] <= max_height]
    if not pool:
        pool = sorted(rends, key=lambda r: r["height"] or 0)[:1]
    if by_bandwidth:
        return max(pool, key=lambda r: (r["bandwidth"], r["width"] * r["height"]))
    return max(pool, key=lambda r: (r["width"] * r["height"], r["bandwidth"]))


def has_video(item: dict) -> bool:
    """Whether a carousel item carries playable video."""
    return bool(item.get("video_versions") or item.get("video_dash_manifest")
                or item.get("hls_url"))


def video_indexes(items: list[dict], selection: set[int] | None = None) -> list[int]:
    """1-based carousel positions of videos, optionally filtered by selection."""
    return [i for i, item in enumerate(items, 1)
            if has_video(item) and (selection is None or i in selection)]


def progressive_url(item: dict) -> str | None:
    """The plain MP4 the web player uses - fallback when there is no manifest."""
    versions = item.get("video_versions") or []
    seen, uniq = set(), []
    for v in versions:  # types 101/102/103 usually point at the same file
        u = v.get("url")
        if u and u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq[0] if uniq else None


def best_image(item: dict) -> dict | None:
    cands = (item.get("image_versions2") or {}).get("candidates") or []
    if not cands:
        return None
    orig_w, orig_h = item.get("original_width"), item.get("original_height")
    if orig_w and orig_h:
        originals = [c for c in cands
                     if c.get("width") == orig_w and c.get("height") == orig_h]
        if originals:
            return max(originals,
                       key=lambda c: c.get("width", 0) * c.get("height", 0))
    return max(cands, key=lambda c: (c.get("width", 0) * c.get("height", 0)))


def image_extension(url: str) -> str:
    """File extension for an image URL, preserving the native format."""
    path = url.split("#", 1)[0].split("?", 1)[0]
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return ".jpg" if ext == ".jpeg" else ext
    query = url.split("?", 1)[1] if "?" in url else ""
    match = re.search(r"(?:^|&)format=([A-Za-z0-9]+)", query)
    if match:
        fmt = match.group(1).lower()
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt in ("jpg", "png", "webp", "gif"):
            return f".{fmt}"
    return ".jpg"


def x_variant_dims(url: str, original: dict | None = None) -> tuple[int, int]:
    """Width/height from a video.twimg.com path, e.g. .../vid/avc1/1280x720/x.mp4."""
    match = re.search(r"/(\d+)x(\d+)/", url)
    if match:
        return int(match.group(1)), int(match.group(2))
    original = original or {}
    return int(original.get("width") or 0), int(original.get("height") or 0)


def x_image_url(url: str) -> str:
    """Ask pbs.twimg.com for the original-size photo."""
    if re.search(r"[?&]name=", url):
        return re.sub(r"([?&])name=[^&]*", r"\1name=orig", url)
    return url + ("&" if "?" in url else "?") + "name=orig"


def x_media_items(tweet: dict) -> list[dict]:
    """Normalize syndication mediaDetails/photos into the internal item shape."""
    items: list[dict] = []
    for media in tweet.get("mediaDetails") or []:
        availability = (media.get("ext_media_availability") or {}).get("status")
        if availability not in (None, "Available"):
            continue
        kind = media.get("type")
        original = media.get("original_info") or {}
        if kind in ("video", "animated_gif"):
            info = media.get("video_info") or {}
            variants = []
            hls_url = None
            for variant in info.get("variants") or []:
                ctype = variant.get("content_type") or variant.get("type") or ""
                url = variant.get("url") or variant.get("src")
                if not url:
                    continue
                if "mpegurl" in ctype.lower():
                    hls_url = hls_url or url
                    continue
                width, height = x_variant_dims(url, original)
                variants.append({
                    "url": url,
                    "width": width,
                    "height": height,
                    "bandwidth": int(variant.get("bitrate") or 0),
                    "codec": "avc1",
                    "size": 0,
                })
            if not variants and not hls_url:
                continue
            items.append({
                "pk": media.get("id_str") or media.get("media_url_https")
                      or str(len(items)),
                "type": kind,
                "video_versions": variants,
                "hls_url": hls_url,
                "original_width": int(original.get("width") or 0),
                "original_height": int(original.get("height") or 0),
            })
        elif kind == "photo":
            url = media.get("media_url_https") or media.get("url")
            if not url:
                continue
            items.append({
                "pk": media.get("id_str") or url,
                "image_versions2": {"candidates": [{
                    "url": x_image_url(url),
                    "width": int(original.get("width") or 0),
                    "height": int(original.get("height") or 0),
                }]},
            })

    if not items:
        for photo in tweet.get("photos") or []:
            url = photo.get("url")
            if not url:
                continue
            items.append({
                "pk": url,
                "image_versions2": {"candidates": [{
                    "url": x_image_url(url),
                    "width": int(photo.get("width") or 0),
                    "height": int(photo.get("height") or 0),
                }]},
            })
    return items


def fetch_x_post(tweet_id: str, cookie_header: str | None) -> dict:
    """Read a public X post from the embed syndication endpoint."""
    extra = {"Accept": "application/json", "Referer": "https://x.com/"}
    if cookie_header:
        extra["Cookie"] = cookie_header
    url = ("https://cdn.syndication.twimg.com/tweet-result"
           f"?id={tweet_id}&lang=en&token=0")
    _, body = fetch(url, ua=DESKTOP_UA, extra=extra)
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        raise PostError("X returned unreadable data")
    if not isinstance(data, dict) or not data.get("id_str"):
        raise PostError("X post not found (deleted, private, or rate-limited)")
    return data


# --------------------------------------------------------------------------- #
# downloading
# --------------------------------------------------------------------------- #
def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def download(url: str, dest: str, label: str = "", cookie_header: str | None = None,
             referer: str = "https://www.threads.com/") -> str:
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    extra = {"Referer": referer}
    if cookie_header:
        extra["Cookie"] = cookie_header
    if have:
        extra["Range"] = f"bytes={have}-"

    req = _request(url, DESKTOP_UA, extra, page=False)
    try:
        resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:  # already complete
            os.replace(part, dest)
            return dest
        raise

    mode = "ab" if have and resp.status == 206 else "wb"
    if mode == "wb":
        have = 0
    total = resp.headers.get("Content-Length")
    total = int(total) + have if total else 0
    done = have
    started = time.time()

    with open(part, mode) as fh:
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 / total
                speed = done / max(time.time() - started, 0.001)
                sys.stderr.write(
                    f"\r    {label} {pct:5.1f}%  {human(done)}/{human(total)}  "
                    f"{human(speed)}/s   "
                )
            else:
                sys.stderr.write(f"\r    {label} {human(done)}   ")
            sys.stderr.flush()
    sys.stderr.write("\n")
    os.replace(part, dest)
    return dest


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr.decode(errors="replace")[-800:] + "\n")
        raise SystemExit(f"command failed: {' '.join(cmd[:3])} ...")


def download_hls(url: str, dest: str, label: str = "") -> str:
    """Fetch an HLS playlist with ffmpeg (used when X offers no direct MP4)."""
    if not shutil.which("ffmpeg"):
        raise PostError(
            "this X video is HLS-only and needs ffmpeg on PATH"
        )
    sys.stderr.write(f"    {label} downloading HLS...\n")
    part = dest + ".part.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", url,
         "-c", "copy", "-movflags", "+faststart", part])
    os.replace(part, dest)
    return dest


def mux(video: str, audio: str | None, out: str) -> str:
    if not shutil.which("ffmpeg"):
        sys.stderr.write("  ! ffmpeg not found - keeping video and audio separate\n")
        return video
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", video]
    if audio:
        cmd += ["-i", audio]
    cmd += ["-c", "copy", "-movflags", "+faststart", out]
    run(cmd)
    for path in (video, audio):
        if path and path != out and os.path.exists(path):
            os.remove(path)
    return out


def _trim_args(start: float | None, end: float | None) -> tuple[list[str], list[str]]:
    """ffmpeg -ss input args and -t output args for a [start, end) cut."""
    before = ["-ss", f"{start:.3f}"] if start else []
    after = ["-t", f"{max(end - (start or 0.0), 0.0):.3f}"] if end is not None else []
    return before, after


def transcode_h264(src: str, out: str, crf: int = 15, preset: str = "slow",
                   delete_src: bool = True, keep_audio: bool = True,
                   start: float | None = None, end: float | None = None) -> str:
    if not shutil.which("ffmpeg"):
        sys.stderr.write(
            "  ! ffmpeg not found - file stays VP9, which QuickTime cannot open.\n"
            "    Install ffmpeg (brew install ffmpeg) or play it in VLC/IINA.\n"
        )
        return src
    before, after = _trim_args(start, end)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *before, "-i", src, *after,
           "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
           "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "copy"] if keep_audio else ["-an"]
    cmd += ["-movflags", "+faststart", out]
    run(cmd)
    if delete_src and os.path.exists(src) and os.path.abspath(src) != os.path.abspath(out):
        os.remove(src)
    return out


def remux(src: str, out: str, start: float | None = None, end: float | None = None,
          drop_audio: bool = False, delete_src: bool = True) -> str:
    """Copy streams, optionally trimming and/or dropping audio (no re-encode)."""
    if not shutil.which("ffmpeg"):
        sys.stderr.write("  ! ffmpeg not found - cannot remux the file\n")
        return src
    before, after = _trim_args(start, end)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *before, "-i", src, *after,
           "-c", "copy"]
    if drop_audio:
        cmd += ["-map", "0:v:0", "-an"]
    cmd += ["-movflags", "+faststart", out]
    run(cmd)
    if delete_src and os.path.exists(src) and os.path.abspath(src) != os.path.abspath(out):
        os.remove(src)
    return out


def strip_audio(src: str, out: str, delete_src: bool = True,
                start: float | None = None, end: float | None = None) -> str:
    """Drop the audio track from a muxed MP4 without re-encoding the video."""
    return remux(src, out, start=start, end=end, drop_audio=True,
                 delete_src=delete_src)


def _replace_file(produced: str, final: str) -> None:
    if produced != final and os.path.exists(produced):
        os.replace(produced, final)


def finish_video(path: str, args, trim_requested: bool, has_audio: bool,
                 force_h264: bool = False) -> None:
    """Apply trim / audio removal / optional H.264 encode to a file in place."""
    if force_h264 or args.h264:
        print("    encoding H.264 (QuickTime-compatible)...")
        produced = transcode_h264(path, path + ".tmp.mp4", crf=args.crf,
                                  preset=args.preset,
                                  keep_audio=not args.no_audio,
                                  start=args.start, end=args.end)
        _replace_file(produced, path)
    elif trim_requested:
        if args.copy:
            print("    trimming (stream copy, cuts land on keyframes)...")
            produced = remux(path, path + ".tmp.mp4", start=args.start,
                             end=args.end, drop_audio=args.no_audio)
        else:
            print("    trimming...")
            produced = transcode_h264(path, path + ".tmp.mp4", crf=args.crf,
                                      preset=args.preset,
                                      keep_audio=not args.no_audio,
                                      start=args.start, end=args.end)
        _replace_file(produced, path)
    elif args.no_audio and has_audio:
        print("    stripping audio...")
        produced = strip_audio(path, path + ".tmp.mp4")
        _replace_file(produced, path)


# --------------------------------------------------------------------------- #
# cookies
# --------------------------------------------------------------------------- #
def cookie_header_from_file(path: str) -> str:
    jar = {}
    with open(path, "r", errors="ignore") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 7:
                jar[parts[5]] = parts[6]
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def cookie_header_from_browser(browser: str) -> str:
    try:
        import browser_cookie3  # type: ignore
    except ImportError:
        raise SystemExit(
            "browser cookie import needs one dependency:\n"
            "    python3 -m pip install --user browser_cookie3\n"
            "Then re-run, or export cookies to a file and use --cookies."
        )
    fn = getattr(browser_cookie3, browser, None)
    if fn is None:
        raise SystemExit(f"unsupported browser: {browser}")
    jar = fn(domain_name="threads.com")
    try:
        jar += fn(domain_name="instagram.com")
    except Exception:
        pass
    return "; ".join(f"{c.name}={c.value}" for c in jar)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")[:60] or "post"


def parse_selection(spec: str | None) -> set[int] | None:
    """Parse a 1-based pick list ('2', '1,3' or '2-4') into a set of ints."""
    if spec is None:
        return None
    chosen: set[int] = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            if not (lo.isdigit() and hi.isdigit()):
                raise ValueError(f"bad range: {part!r}")
            start, end = int(lo), int(hi)
            if start < 1 or end < start:
                raise ValueError(f"bad range: {part!r}")
            chosen.update(range(start, end + 1))
        else:
            if not part.isdigit() or int(part) < 1:
                raise ValueError(f"bad number: {part!r}")
            chosen.add(int(part))
    if not chosen:
        raise ValueError("no numbers given")
    return chosen


def _selection_arg(spec: str) -> set[int]:
    try:
        parsed = parse_selection(spec)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))
    assert parsed is not None
    return parsed


def _images_arg(spec: str):
    """--images value: True for 'all', otherwise a set of item positions."""
    if spec.strip().lower() in ("all", "*"):
        return True
    try:
        return parse_selection(spec)
    except ValueError as exc:
        # With nargs="?" a URL immediately after --images is swallowed as the
        # value; main() moves it back to the positional list.
        if re.search(r"https?://|(?:^|\.)(?:threads|x|twitter)\.com/",
                     spec, re.I):
            return spec
        raise argparse.ArgumentTypeError(str(exc))


def parse_timestamp(spec: str) -> float:
    """Parse 'SS', 'MM:SS' or 'HH:MM:SS[.mmm]' into seconds."""
    parts = spec.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"bad timestamp: {spec!r}")
    total = 0.0
    for i, part in enumerate(parts):
        pattern = r"\d+(?:\.\d+)?" if i == len(parts) - 1 else r"\d+"
        if not re.fullmatch(pattern, part):
            raise ValueError(f"bad timestamp: {spec!r}")
        total = total * 60 + float(part)
    return total


def fmt_timestamp(seconds: float) -> str:
    """Render seconds as MM:SS[.mmm], or H:MM:SS[.mmm] past an hour."""
    ms = int(round(seconds * 1000))
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    secs, ms = divmod(ms, 1000)
    text = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
    if ms:
        text += f".{ms:03d}".rstrip("0")
    return text


def trim_suffix(start: float | None, end: float | None) -> str:
    """Filename-safe marker for a trim window, e.g. '_trim_12s-34.5s'."""
    def number(value: float) -> str:
        return f"{value:.3f}".rstrip("0").rstrip(".") or "0"

    begin = f"{number(start or 0.0)}s"
    end_label = f"{number(end)}s" if end is not None else "end"
    return f"_trim_{begin}-{end_label}"


def output_base(name: str) -> str:
    """Sanitize --name into a filename stem, dropping a trailing .mp4."""
    raw = os.path.basename(name.strip())
    if raw.lower().endswith(".mp4"):
        raw = raw[:-4]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")[:60].strip("._ ")
    if not stem or stem in (".", ".."):
        raise ValueError("name has no usable characters")
    return stem


def announce_items(items: list[dict], args, label: str) -> tuple[set[int], bool]:
    """Print the post summary and return (chosen video indexes, trim requested)."""
    n_video = len(video_indexes(items))
    n_image = sum(1 for it in items
                  if not has_video(it) and it.get("image_versions2"))
    print(f"  post: {label} - {len(items)} item(s): "
          f"{n_video} video, {n_image} image")

    chosen = set(video_indexes(items, args.video))
    if args.video and not chosen:
        available = ", ".join(str(i) for i in video_indexes(items)) or "none"
        print(f"  ! --video matched no video here (videos: {available})")
    elif args.video and not args.list:
        print(f"  selected video(s): {', '.join(str(i) for i in sorted(chosen))}")

    trim_requested = args.start is not None or args.end is not None
    if trim_requested and not args.list:
        end_label = fmt_timestamp(args.end) if args.end is not None else "end"
        print(f"  trim: {fmt_timestamp(args.start or 0.0)} - {end_label}")
    return chosen, trim_requested


def output_stem(args, username: str, shortcode: str, idx: int, dims: str,
                chosen: set[int], trim_requested: bool) -> str:
    """The filename stem for one downloaded item."""
    if args.name:
        base = args.name
        if len(chosen) > 1:
            base = f"{base}_{idx:02d}"
        return base
    base = f"{username}_{shortcode}_{idx:02d}_{dims}"
    if trim_requested:
        base += trim_suffix(args.start, args.end)
    return base


def choose_images(items: list[dict], args) -> set[int]:
    """Image item indexes to download, based on --images and the post content."""
    image_indexes = [i for i, item in enumerate(items, 1)
                     if not has_video(item) and best_image(item)]
    choice = getattr(args, "images", None)
    if args.list and not isinstance(choice, set):
        return set(image_indexes)
    if choice is True or choice == "all":
        return set(image_indexes)
    if isinstance(choice, set):
        chosen = {i for i in image_indexes if i in choice}
        if not chosen:
            available = ", ".join(str(i) for i in image_indexes) or "none"
            print(f"  ! --images matched no image here (images: {available})")
        elif not args.list:
            print(f"  selected image(s): {', '.join(str(i) for i in sorted(chosen))}")
        return chosen
    # Image-only posts download automatically; mixed posts need --images.
    return set(image_indexes) if not video_indexes(items) else set()


def _name_arg(name: str) -> str:
    try:
        return output_base(name)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))


def _timestamp_arg(spec: str) -> float:
    try:
        return parse_timestamp(spec)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))


def collect_urls(args) -> list[str]:
    """Positional URLs + --file lists + stdin, deduped by shortcode."""
    raw: list[str] = list(args.urls)
    for path in args.file or []:
        if path == "-":
            raw.extend(sys.stdin.read().splitlines())
            continue
        with open(path, "r", errors="ignore") as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if line:
                    raw.append(line)

    seen, urls = set(), []
    for url in raw:
        url = url.strip().strip("'\"")
        if not url:
            continue
        if not url.startswith("http"):
            if re.search(r"(?:^|\.)(?:threads|x|twitter)\.com/", url, re.I):
                url = "https://" + url
        key = post_identity(url)
        if key in seen:
            continue
        seen.add(key)
        urls.append(url)
    return urls


def process_threads_post(url: str, args, cookie_header: str | None) -> tuple[int, int]:
    """Download one Threads post. Returns (saved, skipped)."""
    print(f"-> {url}")
    page_url = resolve_post_url(url, cookie_header)
    code_match = re.search(r"/post/([A-Za-z0-9_-]+)", page_url)
    shortcode = code_match.group(1) if code_match else None
    user_match = re.search(r"/@([^/]+)/post/", page_url)
    username = safe(user_match.group(1)) if user_match else "threads"
    print(f"  resolved: {page_url}")

    extra = {"Cookie": cookie_header} if cookie_header else None
    # Reload with a desktop UA: the mobile redirect can land on an app banner
    # page instead of one carrying the SSR post data.
    _, body = fetch(page_url, ua=DESKTOP_UA, extra=extra)
    blocks = load_ssr_blocks(body.decode("utf-8", "replace"))
    media = find_media(blocks, shortcode)
    items = media.get("carousel_media") or [media]

    chosen, trim_requested = announce_items(
        items, args, media.get("code") or shortcode)
    chosen_images = choose_images(items, args)

    saved = skipped = 0

    for idx, item in enumerate(items, 1):
        if not has_video(item):
            if idx not in chosen_images:
                continue
            img = best_image(item)
            if not img:
                continue
            if args.list:
                print(f"  [{idx}] image {img['width']}x{img['height']} "
                      f"{image_extension(img['url'])}")
                continue
            name = (f"{username}_{shortcode}_{idx:02d}"
                    f"{image_extension(img['url'])}")
            dest = os.path.join(args.output_dir, name)
            if os.path.exists(dest) and not args.force:
                print(f"  [{idx}] image exists, skipping")
                skipped += 1
                continue
            print(f"  [{idx}] image {img['width']}x{img['height']}")
            download(img["url"], dest, label=name, cookie_header=cookie_header)
            print(f"    saved {dest}")
            saved += 1
            continue

        if idx not in chosen:
            continue

        plan = {}
        if not args.progressive and item.get("video_dash_manifest"):
            plan = parse_mpd(item["video_dash_manifest"])
        video = best_rendition(plan.get("video", []), args.max_height) if plan else None
        audio = best_rendition(plan.get("audio", []), None, by_bandwidth=True) \
            if plan and not args.no_audio else None

        if video:
            label = f"DASH {video['width']}x{video['height']} @ {video['bandwidth'] // 1000} kb/s"
            src_url = video["url"]
        else:
            src_url = progressive_url(item)
            if not src_url:
                continue
            label = f"progressive {item.get('original_width')}x{item.get('original_height')}"

        if args.list:
            print(f"  [{idx}] video <- {label}")
            for r in (plan.get("video") or []):
                print(f"        {r['width']:>5}x{r['height']:<5} "
                      f"{r['bandwidth'] // 1000:>5} kb/s  {r['codec']}")
            if not video:
                print(f"        (no DASH manifest) {src_url[:80]}...")
            continue

        dims = f"{video['width']}x{video['height']}" if video else "prog"
        base = output_stem(args, username, shortcode, idx, dims,
                           chosen, trim_requested)
        final = os.path.join(args.output_dir, base + ".mp4")
        if os.path.exists(final) and not args.force:
            print(f"  [{idx}] exists, skipping: {base}.mp4")
            skipped += 1
            continue

        print(f"  [{idx}] video <- {label}")
        v_tmp = os.path.join(args.output_dir, base + ".video.mp4")
        download(src_url, v_tmp, label=base, cookie_header=cookie_header)

        a_tmp = None
        if audio:
            a_tmp = os.path.join(args.output_dir, base + ".audio.mp4")
            download(audio["url"], a_tmp, label=base + " audio",
                     cookie_header=cookie_header)

        if audio:
            mux(v_tmp, a_tmp, final)
        else:
            os.replace(v_tmp, final)

        # Threads DASH renditions are VP9-in-MP4, which QuickTime and Safari
        # refuse to open. Re-encode to H.264 unless the user asked for a
        # straight copy (VLC/IINA users, or to keep the original bitstream).
        source_codec = (video or {}).get("codec", "")
        needs_h264 = not args.copy and (source_codec.startswith("vp09")
                                        or trim_requested)
        finish_video(final, args, trim_requested,
                     has_audio=bool(audio) or video is None,
                     force_h264=needs_h264)

        size = os.path.getsize(final)
        print(f"    saved {final} ({human(size)})")
        saved += 1

    print()
    return saved, skipped


def process_x_post(url: str, args, cookie_header: str | None) -> tuple[int, int]:
    """Download one public X (Twitter) post. Returns (saved, skipped)."""
    print(f"-> {url}")
    tweet_id = x_status_id(url)
    if not tweet_id:
        raise PostError("not an X post link - expected .../status/<id>")
    tweet = fetch_x_post(tweet_id, cookie_header)
    screen_name = str((tweet.get("user") or {}).get("screen_name") or "x")
    username = safe(screen_name)
    items = x_media_items(tweet)
    if not items:
        raise PostError("no media in this X post (deleted, private, or text-only)")
    print(f"  resolved: https://x.com/{screen_name}/status/{tweet_id}")

    chosen, trim_requested = announce_items(
        items, args, f"{tweet_id} (@{screen_name})")
    chosen_images = choose_images(items, args)

    saved = skipped = 0

    for idx, item in enumerate(items, 1):
        if not has_video(item):
            if idx not in chosen_images:
                continue
            img = best_image(item)
            if not img:
                continue
            if args.list:
                print(f"  [{idx}] image {img['width']}x{img['height']} "
                      f"{image_extension(img['url'])}")
                continue
            name = (f"{username}_{tweet_id}_{idx:02d}"
                    f"{image_extension(img['url'])}")
            dest = os.path.join(args.output_dir, name)
            if os.path.exists(dest) and not args.force:
                print(f"  [{idx}] image exists, skipping")
                skipped += 1
                continue
            print(f"  [{idx}] image {img['width']}x{img['height']}")
            download(img["url"], dest, label=name,
                     cookie_header=cookie_header, referer="https://x.com/")
            print(f"    saved {dest}")
            saved += 1
            continue

        if idx not in chosen:
            continue

        variants = item.get("video_versions") or []
        video = best_rendition(variants, args.max_height)
        hls_url = item.get("hls_url")
        if video:
            dims = (f"{video['width']}x{video['height']}"
                    if video["width"] and video["height"] else "mp4")
            label = (f"MP4 {video['width']}x{video['height']} "
                     f"@ {video['bandwidth'] // 1000} kb/s")
            src_url = video["url"]
        elif hls_url:
            orig_w = item.get("original_width")
            orig_h = item.get("original_height")
            dims = f"{orig_w}x{orig_h}" if orig_w and orig_h else "hls"
            label = f"HLS {dims}" if dims != "hls" else "HLS"
            src_url = hls_url
        else:
            continue

        if args.list:
            print(f"  [{idx}] video <- {label}")
            for r in variants:
                print(f"        {r['width']:>5}x{r['height']:<5} "
                      f"{r['bandwidth'] // 1000:>5} kb/s  {r['codec']}")
            if hls_url and not variants:
                print(f"        (HLS only) {hls_url[:80]}...")
            continue

        base = output_stem(args, username, tweet_id, idx, dims,
                           chosen, trim_requested)
        final = os.path.join(args.output_dir, base + ".mp4")
        if os.path.exists(final) and not args.force:
            print(f"  [{idx}] exists, skipping: {base}.mp4")
            skipped += 1
            continue

        print(f"  [{idx}] video <- {label}")
        if video:
            v_tmp = os.path.join(args.output_dir, base + ".video.mp4")
            download(src_url, v_tmp, label=base, cookie_header=cookie_header,
                     referer="https://x.com/")
            os.replace(v_tmp, final)
        else:
            download_hls(src_url, final, label=base)

        finish_video(final, args, trim_requested,
                     has_audio=item.get("type") != "animated_gif")

        size = os.path.getsize(final)
        print(f"    saved {final} ({human(size)})")
        saved += 1

    print()
    return saved, skipped


def process_post(url: str, args, cookie_header: str | None) -> tuple[int, int]:
    """Download one post from whichever platform the URL points at."""
    if is_x_url(url):
        return process_x_post(url, args, cookie_header)
    return process_threads_post(url, args, cookie_header)


def _setup_console() -> None:
    """Keep non-ASCII output and Windows code pages from raising on write."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    ap = argparse.ArgumentParser(
        description="Download Threads and X (Twitter) videos in the best "
                    "available quality. Accepts any number of post links.")
    ap.add_argument("urls", nargs="*", help="Threads post/share or X post links")
    ap.add_argument("-f", "--file", action="append", metavar="FILE",
                    help="read links from a file, one per line ('-' for stdin)")
    ap.add_argument("-o", "--output-dir", default=".", help="where to save (default: .)")
    ap.add_argument("--name", type=_name_arg, metavar="NAME",
                    help="save the video under this name (extension added "
                         "automatically; multi-video posts get _01, _02 suffixes)")
    ap.add_argument("--max-height", type=int, default=None,
                    help="cap vertical resolution, e.g. 1080")
    ap.add_argument("--video", type=_selection_arg, metavar="N[,N...]",
                    help="only download these videos, by the [N] number shown "
                         "by --list (e.g. 2, or 1,3-4; default: all)")
    ap.add_argument("--start", type=_timestamp_arg, metavar="TIME",
                    help="trim from this timestamp (SS, MM:SS or HH:MM:SS[.mmm])")
    ap.add_argument("--end", type=_timestamp_arg, metavar="TIME",
                    help="trim to this timestamp (same formats as --start)")
    ap.add_argument("--list", action="store_true",
                    help="only list video/image renditions")
    ap.add_argument("--images", nargs="?", const=True, default=None,
                    type=_images_arg, metavar="N[,N...]",
                    help="download all images, or only the listed [N] positions "
                         "(image-only posts are automatic)")
    ap.add_argument("--force", action="store_true",
                    help="re-download even if the file already exists")
    ap.add_argument("--h264", action="store_true",
                    help="force an H.264 re-encode")
    ap.add_argument("--copy", action="store_true",
                    help="Threads: keep the original VP9 bitstream "
                         "(VLC/IINA only, faster)")
    ap.add_argument("--no-audio", action="store_true",
                    help="video only: skip the audio track (silent, smaller)")
    ap.add_argument("--crf", type=int, default=15,
                    help="H.264 quality, lower is better (default: 15; 0 = lossless, huge)")
    ap.add_argument("--preset", default="slow",
                    help="x264 speed/efficiency preset (default: slow; use veryslow for max)")
    ap.add_argument("--progressive", action="store_true",
                    help="Threads: skip DASH and take the player's MP4 "
                         "(usually lower res)")
    ap.add_argument("--cookies", metavar="FILE",
                    help="Netscape cookies.txt (Threads private posts)")
    ap.add_argument("--cookie", metavar="STRING", help='raw "k=v; k2=v2" header')
    ap.add_argument("--cookies-from-browser", metavar="BROWSER",
                    help="chrome|firefox|safari|edge|brave|arc (needs browser_cookie3)")
    ap.add_argument("-V", "--version", action="version",
                    version=f"threads-dl {__version__}")
    args = ap.parse_args(argv)

    if isinstance(args.images, str):
        if re.search(r"https?://|(?:^|\.)(?:threads|x|twitter)\.com/",
                     args.images, re.I):
            # --images swallowed the next positional URL; put it back.
            args.urls.insert(0, args.images)
            args.images = True
        else:
            ap.error(f"invalid --images value: {args.images!r}")

    if args.start is not None and args.end is not None and args.end <= args.start:
        ap.error("--end must be after --start")
    if args.end is not None and args.end <= 0:
        ap.error("--end must be greater than 0")
    if (args.start is not None or args.end is not None) and not shutil.which("ffmpeg"):
        ap.error("--start/--end need ffmpeg, which was not found on PATH")

    try:
        urls = collect_urls(args)
    except OSError as exc:
        ap.error(f"cannot read link file: {exc}")
    if not urls:
        ap.error("no links given (pass URLs, --file links.txt, or pipe them on stdin)")
    if args.name and len(urls) > 1:
        ap.error("--name works with one post at a time")

    cookie_header = args.cookie
    if args.cookies:
        cookie_header = cookie_header_from_file(args.cookies)
    if args.cookies_from_browser:
        cookie_header = cookie_header_from_browser(args.cookies_from_browser)

    os.makedirs(args.output_dir, exist_ok=True)
    print(f"{len(urls)} post(s) queued\n")

    saved = skipped = 0
    failures: list[tuple[str, str]] = []
    seen_posts: set[str] = set()
    for i, url in enumerate(urls, 1):
        if len(urls) > 1:
            print(f"[{i}/{len(urls)}]")
        try:
            # Resolve first so a /share/ link and the post URL it points to
            # are recognised as the same post.
            page_url = resolve_post_url(url, cookie_header)
            key = post_identity(page_url)
            if key in seen_posts:
                print(f"-> {url}\n  duplicate, skipping\n")
                skipped += 1
                continue
            seen_posts.add(key)

            got, skip = process_post(page_url, args, cookie_header)
            saved += got
            skipped += skip
        except (PostError, urllib.error.HTTPError, urllib.error.URLError,
                TimeoutError, OSError) as exc:
            reason = getattr(exc, "code", None) or str(exc) or type(exc).__name__
            print(f"  ! failed: {reason}\n")
            failures.append((url, str(reason)))
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # keep the batch alive on anything unexpected
            print(f"  ! failed: {type(exc).__name__}: {exc}\n")
            failures.append((url, f"{type(exc).__name__}: {exc}"))

    if args.list:
        print(f"Done - inspected {len(urls)} post(s)")
    else:
        print(f"Done - {saved} file(s) saved, {skipped} skipped, "
              f"{len(failures)}/{len(urls)} post(s) failed")
    if failures:
        for url, reason in failures:
            print(f"  x {url}\n    {reason}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        raise SystemExit(130)
