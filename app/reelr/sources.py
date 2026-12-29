"""Getting content from Instagram and YouTube without an account.

Reels are downloaded once into a temporary folder. Of a post with pictures, the pictures are fetched.
YouTube videos are never downloaded: captions and preview pictures are fetched, then single frames
straight from the online stream."""
from __future__ import annotations

import io
import json
import logging
import re
import shutil
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yt_dlp
from PIL import Image

from . import links

log = logging.getLogger("reelr")
PICTURE_HOSTS = (".cdninstagram.com", ".fbcdn.net")
MAX_PICTURE = 15 * 1024 * 1024       # bytes
MAX_PIXELS = 40_000_000
MAX_SLIDES = 20
PICTURE_SECONDS = 60


class Unavailable(Exception):
    """The video cannot be fetched. `retry` says whether waiting can help."""
    def __init__(self, message: str, retry: bool = False):
        super().__init__(message)
        self.retry = retry


@dataclass
class Meta:
    title: str = ""
    author: str = ""
    caption: str = ""
    duration: float | None = None
    url: str = ""
    published: str = ""
    chapters: list[dict] = field(default_factory=list)
    slides: list[dict] = field(default_factory=list)      # of a post with pictures: {url, video} per slide


def _options(**extra) -> dict:
    options = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "cachedir": False,
               "socket_timeout": 30, "retries": 2, "extractor_retries": 1}
    # YouTube needs a JavaScript runtime; setup installs Deno next to Python.
    try:
        import deno
        options["js_runtimes"] = {"deno": {"path": str(deno.find_deno_bin())}}
    except Exception:
        found = shutil.which("deno") or shutil.which("node")
        if found:
            options["js_runtimes"] = {Path(found).stem: {"path": found}}
    return {**options, **extra}


def _explain(error: Exception) -> Unavailable:
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error)).removeprefix("ERROR: ")
    low = text.lower()
    if any(s in low for s in ("timed out", "timeout", "getaddrinfo", "connection", "temporarily", "http error 5", "unable to connect", "resolve")):
        return Unavailable(f"No connection to the site: {text[:200]}", retry=True)
    if any(s in low for s in ("rate-limit", "rate limit", "http error 429", "login required", "empty media response", "not granting access")):
        return Unavailable("Instagram did not hand out this reel or post without a login. It may work later. You can also save a "
                           "video in Instagram and share the saved file.", retry=True)
    if any(s in low for s in ("private", "not available", "unavailable", "removed", "deleted", "404")):
        return Unavailable("This video is private, removed or not available.")
    return Unavailable(text[:300], retry=True)


def _extract(ydl: yt_dlp.YoutubeDL, url: str, download: bool) -> dict:
    try:
        info = ydl.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as error:
        raise _explain(error) from error
    return _first(info)


def _first(info: dict | None) -> dict:
    """Of several videos behind one link, the first."""
    if info and info.get("entries") is not None:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise Unavailable("Nothing was found behind this link.")
        info = {**entries[0], "description": info.get("description") or entries[0].get("description")}
    if not info:
        raise Unavailable("Nothing was found behind this link.")
    return info


def _meta(info: dict, url: str) -> Meta:
    return Meta(title=info.get("title") or "", author=info.get("channel") or info.get("uploader") or info.get("uploader_id") or "",
                caption=info.get("description") or "", duration=info.get("duration"), url=url, published=info.get("upload_date") or "",
                chapters=[{"t": c.get("start_time", 0), "title": c.get("title", "")} for c in info.get("chapters") or []])


# ---------------------------------------------------------------- Instagram

def resolve_share(url: str) -> links.Link:
    """Follows Instagram's short share links to the reel or post itself."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as answer:
            final = answer.geturl()
    except OSError as error:
        raise _explain(error) from error
    found = links.parse(final)
    if not found and "/accounts/login" in final:
        target = urllib.parse.parse_qs(urllib.parse.urlsplit(final).query).get("next", [""])[0]
        found = links.parse(urllib.parse.urljoin("https://www.instagram.com/", target))
    if not found or found.kind != "instagram":
        raise Unavailable("This share link did not lead to a reel or post. Share the reel or post itself instead.")
    return found


def download_reel(url: str, folder: Path) -> tuple[Path | None, Meta]:
    """The video of a reel. A post with pictures gives no file, and the addresses of its slides in the Meta."""
    import imageio_ffmpeg
    options = _options(outtmpl=str(folder / "reel.%(ext)s"), max_filesize=400 * 1024 * 1024,
                       format="b[ext=mp4]/b/bv*[height<=1280]+ba/bv*+ba", ffmpeg_location=imageio_ffmpeg.get_ffmpeg_exe())
    with yt_dlp.YoutubeDL(options) as ydl:
        try:
            # Looked up first and downloaded second, from one answer, so pictures are noticed before anything is loaded.
            ydl.params["ignore_no_formats_error"] = True
            info = ydl.extract_info(url, download=False, process=False)
            ydl.params["ignore_no_formats_error"] = False
            if not info:
                raise Unavailable("Nothing was found behind this link.")
            several = info.get("entries") is not None
            entries = [e for e in info["entries"] if e] if several else [info]
            if several:
                info["entries"] = entries
            videos = [_is_video(e) for e in entries]
            # A single entry with nothing of a video is a picture, unless the link names a video.
            lost = len(entries) == 1 and not videos[0] and re.search(r"/(reels?|tv)/", urllib.parse.urlsplit(url).path)
            if not (all(videos) or lost):
                return None, _post(info, entries, url)
            if not all(_has_file(e) for e in entries):
                raise Unavailable("Instagram gave no video file for this link.", retry=True)
            info = ydl.process_ie_result(info, download=True)
        except yt_dlp.utils.YoutubeDLError as error:
            raise _explain(error) from error
    info = _first(info)
    files = [p for p in folder.glob("reel.*") if p.suffix in (".mp4", ".webm", ".mkv", ".mov")]
    if not files:
        raise Unavailable("Instagram gave no video file for this link.", retry=True)
    return files[0], _meta(info, url)


# ---------------------------------------------------------------- posts with pictures

def _has_file(entry: dict) -> bool:
    return bool(entry.get("formats") or entry.get("url"))


def _is_video(entry: dict) -> bool:
    """Instagram sometimes leaves the file of a video out. Its length still tells it from a picture."""
    return _has_file(entry) or bool(entry.get("duration"))


def _post(info: dict, entries: list[dict], url: str) -> Meta:
    meta = _meta(info, url)
    meta.title = f"Post by {info.get('channel') or meta.author or 'unknown'}"
    meta.caption = meta.caption or entries[0].get("description") or ""
    meta.duration = None
    # The date is only filled in by yt-dlp's later processing, which a post does not go through.
    if not meta.published and info.get("timestamp"):
        meta.published = datetime.fromtimestamp(info["timestamp"], timezone.utc).strftime("%Y%m%d")
    # A video in a post is not watched; its cover stands for it.
    meta.slides = [{"url": best_picture(e), "video": _is_video(e)} for e in entries]
    return meta


def best_picture(entry: dict) -> str:
    """The address of the whole picture in the best size. yt-dlp's list is not ordered by quality, but the `stp` part of
    an address says how the picture was changed: "c0.174.1440.1440a" is a crop, "p1080x1080" a smaller copy."""
    def quality(picture: dict) -> tuple:
        stp = urllib.parse.parse_qs(urllib.parse.urlsplit(picture["url"]).query).get("stp", [""])[0]
        cropped = bool(re.search(r"(^|_)c\d+(\.\d+){3}", stp))
        width, height = picture.get("width") or 0, picture.get("height") or 0
        scaled = re.search(r"(^|_)[sp](\d+)x(\d+)", stp)
        if scaled:
            side = max(int(scaled[2]), int(scaled[3]))
        else:
            side = max(width, height) or float("inf")      # nothing says it was made smaller
        return not cropped, side, width * height

    pictures = [t for t in entry.get("thumbnails") or [] if t.get("url")]
    return max(pictures, key=quality)["url"] if pictures else entry.get("thumbnail") or ""


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").endswith(PICTURE_HOSTS)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, address):
        if not _allowed(address):
            raise ValueError("The picture was moved to an address that is not Instagram's")
        return super().redirect_request(request, fp, code, message, headers, address)


def _open(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return urllib.request.build_opener(_Redirects).open(request, timeout=30)


def fetch_picture(url: str) -> Image.Image:
    """One slide, only from Instagram's picture servers and not of any size."""
    if not _allowed(url):
        raise ValueError("Not an address of Instagram's pictures")
    data, stop = bytearray(), time.monotonic() + PICTURE_SECONDS
    with _open(url) as answer:
        while block := answer.read(1 << 16):
            data += block
            if len(data) > MAX_PICTURE or time.monotonic() > stop:
                raise ValueError("The picture is too large or takes too long")
    image = Image.open(io.BytesIO(bytes(data)), formats=("JPEG", "PNG", "WEBP"))
    if image.width * image.height > MAX_PIXELS or min(image.size) < 32 or max(image.size) > 10 * min(image.size):
        raise ValueError(f"The picture has an unusable size: {image.width} x {image.height}")
    return image.convert("RGB")


def fetch_slides(slides: list[dict]) -> tuple[list[tuple[int, Image.Image]], list[int]]:
    """The pictures with their slide numbers, and the numbers of those that could not be fetched."""
    pictures, missing = [], []
    for number, slide in enumerate(slides[:MAX_SLIDES], 1):
        try:
            pictures.append((number, fetch_picture(slide["url"])))
        except Exception as error:      # a broken picture can fail in many ways, and the others are still worth reading
            log.warning("Slide %s could not be fetched: %s", number, error)
            missing.append(number)
    if not pictures:
        raise Unavailable("The pictures of this post could not be fetched.", retry=True)
    return pictures, missing


# ---------------------------------------------------------------- YouTube

@dataclass
class YouTube:
    meta: Meta
    info: dict
    words: list[dict]            # captions as {t, end, text}
    captions: str                # "creator", "automatic" or ""


def open_youtube(url: str) -> YouTube:
    with yt_dlp.YoutubeDL(_options(skip_download=True, ignore_no_formats_error=True)) as ydl:
        info = _extract(ydl, url, download=False)
        if info.get("is_live"):
            raise Unavailable("This video is still live. It will be tried again later.", retry=True)
        words, kind = _captions(ydl, info)
    return YouTube(_meta(info, url), info, words, kind)


def pick_captions(info: dict) -> tuple[list[dict], str]:
    """The creator's own captions first, then automatic ones in the spoken language."""
    # Dubbed videos list many languages; YouTube marks the original sound with the highest preference.
    sound = max((f for f in info.get("formats") or [] if f.get("language")), key=lambda f: f.get("language_preference") or -1, default={})
    marked = sound.get("language") if (sound.get("language_preference") or -1) > 0 else None
    language = (marked or info.get("language") or "").split("-")[0]
    own = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    def order(available: dict, spoken: list[str]) -> str | None:
        for want in spoken:
            for name in available:
                if want and (name == want or name.split("-")[0] == want):
                    return name
        return None
    name = order(own, [language, "en"]) or next(iter(own), None)
    if name:
        return own[name], "creator"
    spoken = {k: v for k, v in auto.items() if k.endswith("-orig")}
    original = order(spoken, [language]) or next(iter(spoken), None) or order(auto, [language, "en"])
    return (auto[original], "automatic") if original else ([], "")


def _captions(ydl: yt_dlp.YoutubeDL, info: dict) -> tuple[list[dict], str]:
    formats, kind = pick_captions(info)
    choice = next((f for f in formats if f.get("ext") == "json3"), None)
    if not choice:
        return [], ""
    try:
        data = json.loads(ydl.urlopen(choice["url"]).read())
    except Exception:
        return [], ""
    words = parse_json3(data)
    return (words, kind) if words else ([], "")


def parse_json3(data: dict) -> list[dict]:
    lines = []
    for event in data.get("events", []):
        text = re.sub(r"\s+", " ", "".join(s.get("utf8", "") for s in event.get("segs") or [])).strip()
        if text:
            start = event.get("tStartMs", 0) / 1000
            lines.append({"t": start, "end": start + event.get("dDurationMs", 0) / 1000, "text": text})
    for a, b in zip(lines, lines[1:]):
        a["end"] = min(a["end"], b["t"]) if b["t"] > a["t"] else a["end"]
    return lines


def previews(youtube: YouTube) -> list[tuple[float, Image.Image]]:
    """YouTube's own small preview pictures, the ones shown when dragging the progress bar."""
    boards = [f for f in youtube.info.get("formats") or [] if f.get("format_note") == "storyboard" and f.get("fragments")]
    if not boards or not youtube.meta.duration:
        return []
    board = max(boards, key=lambda f: (f.get("width") or 0))
    w, h, columns, rows = (int(board[k]) for k in ("width", "height", "columns", "rows"))
    pictures, step = [], 1 / board["fps"] if board.get("fps") else 5.0
    with yt_dlp.YoutubeDL(_options()) as ydl:
        for fragment in board["fragments"]:
            try:
                sheet = Image.open(io.BytesIO(ydl.urlopen(fragment["url"]).read())).convert("RGB")
            except Exception:
                pictures += [None] * (columns * rows)
                continue
            for i in range(columns * rows):
                x, y = i % columns * w, i // columns * h
                pictures.append(sheet.crop((x, y, x + w, y + h)) if y + h <= sheet.height and x + w <= sheet.width else None)
    return [(i * step, p) for i, p in enumerate(pictures) if p is not None and i * step < youtube.meta.duration]


def _stream(youtube: YouTube, video: bool) -> tuple[str, dict]:
    found = []
    for f in youtube.info.get("formats") or []:
        has_picture, has_sound = f.get("vcodec") not in (None, "none"), f.get("acodec") not in (None, "none")
        if f.get("format_note") == "storyboard" or not str(f.get("protocol", "")).startswith(("http", "m3u8")) or f.get("has_drm"):
            continue
        direct = str(f["protocol"]).startswith("http")
        if video and has_picture and (f.get("height") or 0) <= 1080:
            height = f.get("height") or 0
            # 720p is sharp enough to read a screen and keeps the transferred part small.
            found.append(((direct, height >= 720, -height if height >= 720 else height, str(f.get("vcodec")).startswith("avc")), f))
        elif not video and has_sound and not has_picture:
            found.append(((direct, "original" in str(f.get("format_note")), -(f.get("abr") or 999)), f))
    if not found:
        raise Unavailable("YouTube offered no readable stream for this video.", retry=True)
    best = max(found, key=lambda pair: pair[0])[1]
    headers = "".join(f"{k}: {v}\r\n" for k, v in (best.get("http_headers") or {}).items())
    return best["url"], {"headers": headers, "reconnect": "1", "reconnect_streamed": "1"}


def frames_at(youtube: YouTube, times: list[float]) -> list[tuple[float, Image.Image]]:
    from .watch import grab
    url, options = _stream(youtube, video=True)
    return grab(url, times, options)


def sound(youtube: YouTube) -> tuple[str, dict]:
    return _stream(youtube, video=False)
