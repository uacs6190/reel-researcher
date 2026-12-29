"""Turning shared text into one stable key per video, so the same video is never processed twice."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

URL = re.compile(r"https?://[^\s<>\"']+")
YOUTUBE_ID = re.compile(r"^[\w-]{11}$")


@dataclass(frozen=True)
class Link:
    key: str
    url: str
    kind: str            # "instagram", "youtube" or "instagram-share" (a short link that must be resolved)


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for prefix in ("www.", "m.", "music."):
        host = host.removeprefix(prefix)
    return host


def parse(url: str) -> Link | None:
    """The canonical form of an Instagram or YouTube link, or None for anything else."""
    parts = urlsplit(url)
    host, path = _host(url), [p for p in parts.path.split("/") if p]
    if host in ("instagram.com", "instagr.am"):
        if len(path) >= 3 and path[0] == "share":
            return Link(f"ig-share:{path[-1]}", f"https://www.instagram.com/{'/'.join(path)}/", "instagram-share")
        for i, part in enumerate(path[:-1]):
            if part in ("reel", "reels", "p", "tv"):
                code, page = path[i + 1], "p" if part == "p" else "reel"
                return Link(f"ig:{code}", f"https://www.instagram.com/{page}/{code}/", "instagram")
        if len(path) == 2 and path[0] == "share":
            return Link(f"ig-share:{path[1]}", f"https://www.instagram.com/share/{path[1]}/", "instagram-share")
        return None
    video = None
    if host == "youtu.be" and path:
        video = path[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if path[:1] == ["watch"]:
            video = (parse_qs(parts.query).get("v") or [None])[0]
        elif len(path) >= 2 and path[0] in ("shorts", "live", "embed", "v"):
            video = path[1]
    if video and YOUTUBE_ID.match(video):
        return Link(f"yt:{video}", f"https://www.youtube.com/watch?v={video}", "youtube")
    return None


def find(text: str) -> tuple[list[Link], list[str]]:
    """All supported links in a shared text, and the links that are not supported."""
    links: dict[str, Link] = {}
    other: list[str] = []
    for raw in URL.findall(text or ""):
        url = raw.rstrip(").,;!?]}")
        link = parse(url)
        if link:
            links.setdefault(link.key, link)
        else:
            other.append(url)
    return list(links.values()), other


COMMON_HOSTS = {"github.com", "gitlab.com", "huggingface.co", "npmjs.com", "pypi.org", "apps.apple.com",
                "play.google.com", "chromewebstore.google.com", "youtube.com", "x.com", "twitter.com",
                "instagram.com", "linkedin.com", "medium.com", "reddit.com", "arxiv.org", "producthunt.com"}


def repository(text: str) -> str:
    """"owner/name", as people write repositories, as a full address. Anything else stays."""
    text = text.strip()
    if re.fullmatch(r"(www\.)?github\.com/\S+", text, re.I):
        return "https://" + text
    return f"https://github.com/{text}" if re.fullmatch(r"[A-Za-z0-9][\w-]*/[\w.-]*[A-Za-z][\w.-]*", text) else text


def repositories(text: str) -> list[tuple[str, str]]:
    """Every repository a caption names, as address and the sentence it stands in. "and/or" looks the same, so GitHub has to be asked."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        for sentence in re.split(r"(?<=[.!?])\s+(?=\S)", line):
            plain = re.sub(r"https?://(?!(?:www\.)?github\.com/)\S+", " ", sentence)
            for owner, name in re.findall(r"(?<![\w./@-])(?:https?://)?(?:www\.)?(?:github\.com/)?([A-Za-z0-9][\w-]+)/([\w.-]*\w)(?![\w/])", plain):
                if not (owner.isdigit() or name.isdigit() or "." in owner):
                    out.setdefault(f"https://github.com/{owner}/{name.removesuffix('.git')}", sentence)
    return list(out.items())


def project_key(url: str) -> str | None:
    """A key that identifies a project by its repository or site. Shared hosts need a specific path."""
    if not url or not url.startswith("http"):
        return None
    host, path = _host(url), [p.lower() for p in urlsplit(url).path.split("/") if p]
    if host in ("github.com", "gitlab.com"):
        return f"repo:{host}/{path[0]}/{path[1].removesuffix('.git')}" if len(path) >= 2 else None
    if host in COMMON_HOSTS:
        query = urlsplit(url).query if host == "play.google.com" else ""
        return f"site:{host}/{'/'.join(path)}{'?' + query if query else ''}" if len(path) >= 2 or query else None
    return f"site:{host}" + (f"/{'/'.join(path)}" if path and path not in (["en"], ["home"]) else "")
