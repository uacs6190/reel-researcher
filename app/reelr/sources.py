"""Getting content from Instagram and YouTube without an account.

Reels are downloaded once into a temporary folder. YouTube videos are never downloaded: captions
and preview pictures are fetched, then single frames straight from the online stream."""
from __future__ import annotations

import io
import json
import re
import shutil
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import yt_dlp
from PIL import Image

from . import links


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
        return Unavailable("Instagram did not hand out this reel without a login. It may work later. You can also save the video "
                           "in Instagram and share the saved file.", retry=True)
    if any(s in low for s in ("private", "not available", "unavailable", "removed", "deleted", "404")):
        return Unavailable("This video is private, removed or not available.")
    return Unavailable(text[:300], retry=True)


def _extract(ydl: yt_dlp.YoutubeDL, url: str, download: bool) -> dict:
    try:
        info = ydl.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as error:
        raise _explain(error) from error
    if info and info.get("entries") is not None:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise Unavailable("This post has no video. Posts with only pictures are not supported.")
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
    """Follows Instagram's short share links to the reel itself."""
    import urllib.request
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
        raise Unavailable("This share link did not lead to a reel. Share the reel itself instead.")
    return found


def download_reel(url: str, folder: Path) -> tuple[Path, Meta]:
    import imageio_ffmpeg
    options = _options(outtmpl=str(folder / "reel.%(ext)s"), max_filesize=400 * 1024 * 1024,
                       format="b[ext=mp4]/b/bv*[height<=1280]+ba/bv*+ba", ffmpeg_location=imageio_ffmpeg.get_ffmpeg_exe())
    with yt_dlp.YoutubeDL(options) as ydl:
        info = _extract(ydl, url, download=True)
    files = [p for p in folder.glob("reel.*") if p.suffix in (".mp4", ".webm", ".mkv", ".mov")]
    if not files:
        raise Unavailable("Instagram gave no video file for this link.", retry=True)
    return files[0], _meta(info, url)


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
