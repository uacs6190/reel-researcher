"""A program, not the AI, checks that links and repositories exist."""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit

# A virus scanner that blocks a dangerous page cuts the connection or puts its own certificate in front. Both ends show it in
# their own words: the first group is what Claude's page reader says, the second what Python says.
CUT = re.compile(r"econnreset|econnaborted|socket hang up|before secure tls|certificate|bitdefender|phishing|malware|"
                 r"\bssl|eof occurred|unexpected_eof|connection reset|forcibly closed|connection aborted|winerror 1005[34]", re.I)
# A short network fault on these must not put them on the list of sites to avoid.
KNOWN = ("github.com", "githubusercontent.com", "github.io", "gitlab.com", "youtube.com", "google.com", "huggingface.co", "pypi.org", "npmjs.com",
         "arxiv.org", "wikipedia.org", "reddit.com", "medium.com", "anthropic.com", "claude.com", "openai.com", "microsoft.com", "instagram.com")

AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) reel-researcher"


def _public(host: str) -> bool:
    """Links come from videos and web pages, so they must never lead into the home network."""
    try:
        return all(ipaddress.ip_address(a[4][0]).is_global for a in socket.getaddrinfo(host, 443))
    except (OSError, ValueError):
        return False


def site(url: str) -> str:
    try:
        return (urlsplit(url if "//" in url else f"//{url}").hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def within(host: str, sites) -> str:
    """The entry of `sites` this host belongs to, or nothing."""
    return next((s for s in sites if host and (host == s or host.endswith(f".{s}"))), "")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme not in ("http", "https") or not _public(urlsplit(newurl).hostname or ""):
            raise urllib.error.URLError("redirect to a private address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_open = urllib.request.build_opener(_SafeRedirect).open


def check(url: str) -> str:
    """'ok', 'missing', 'unconfirmed' (the site answered but turns programs away), 'unreachable' (no answer),
    or 'blocked' when the connection was cut the way a virus scanner does it."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "missing"
    try:
        socket.getaddrinfo(parts.hostname, 443)
    except socket.gaierror:
        return "missing"
    except (OSError, UnicodeError):
        return "unconfirmed"
    if not _public(parts.hostname):
        return "missing"
    try:
        with _open(urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html,*/*"}), timeout=15) as answer:
            return "ok" if answer.status < 400 else "unconfirmed"
    except urllib.error.HTTPError as error:
        return "missing" if error.code in (404, 410) else "unconfirmed"
    except (OSError, ValueError, http.client.HTTPException) as error:
        cut = CUT.search(f"{type(error).__name__} {error}") and not within(site(url), KNOWN)
        return "blocked" if cut else "unreachable"


def check_all(urls: list[str], avoid=()) -> dict[str, str]:
    """Opens each site for the first time with one address only, so a blocked site is not tried once per link."""
    by_site: dict[str, list[str]] = {}
    for url in dict.fromkeys(u for u in urls if u):
        by_site.setdefault(site(url), []).append(url)

    def one_site(host: str) -> dict[str, str]:
        if within(host, avoid):
            return dict.fromkeys(by_site[host], "blocked")
        found: dict[str, str] = {}
        for url in by_site[host]:
            found[url] = "blocked" if "blocked" in found.values() else check(url)
        return found

    with ThreadPoolExecutor(8) as pool:
        return {url: status for found in pool.map(one_site, by_site) for url, status in found.items()}


def page(url: str, length: int = 2500) -> tuple[str, str]:
    """The start of a page's text, and why it could not be read. Lets Claude judge a site without opening it."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not _public(parts.hostname or ""):
        return "", "not a public address"
    try:
        with _open(urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html"}), timeout=15) as answer:
            if "html" not in (answer.headers.get("Content-Type") or "html"):
                return "", "not a page"
            text = answer.read(600_000).decode(answer.headers.get_content_charset() or "utf-8", "replace")
    except (OSError, ValueError, LookupError, http.client.HTTPException) as error:
        return "", f"{type(error).__name__} {error}"
    about = re.search(r"""<meta[^>]+(?:name|property)=["'](?:og:)?description["'][^>]+content=["']([^"']+)""", text, re.I)
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    body = re.sub(r"<(script|style|noscript|svg|title|nav|footer)\b.*?</\1>|<!--.*?-->", " ", text, flags=re.I | re.S)
    whole = "\n".join([title[1] if title else "", about[1] if about else "", re.sub(r"<[^>]+>", " ", body)])
    return re.sub(r"\s+", " ", html.unescape(whole)).strip()[:length], ""


COPY = re.compile(r"\b(mirror|fork|copy|clone|port|reupload)( |-)?(of|from)\b|\b(standalone|unofficial) (mirror|fork|copy|port)\b", re.I)


def find_repository(name: str, about: str = "") -> str:
    """The address of a well-known repository with exactly this name, if GitHub's own search has one whose description fits
    what the video says. Copies of somebody else's project do not count."""
    request = urllib.request.Request("https://api.github.com/search/repositories?per_page=5&q=" + quote(f"{name} in:name"),
                                     headers={"User-Agent": AGENT, "Accept": "application/vnd.github+json"})
    try:
        with _open(request, timeout=15) as answer:
            found = json.load(answer).get("items") or []
    except (OSError, ValueError):
        return ""
    plain = lambda text: re.sub(r"[^\w]+", "", text.lower())
    said = {w for w in re.findall(r"\w{4,}", about.lower())}
    for r in found:
        if plain(r["name"]) == plain(name) and r["stargazers_count"] >= 100 and not r.get("fork"):
            text = f"{r.get('description') or ''}\n{readme(r['html_url'])}"
            if not COPY.search(text) and len(said & set(re.findall(r"\w{4,}", text.lower()))) >= 3:
                return r["html_url"]
    return ""


def readme(url: str, name: str = "", length: int = 2500) -> str:
    """The start of a repository's own description, without pictures and badges, and what it says further down about `name`,
    which may be only one part of the repository. So Claude need not open the page."""
    match = re.match(r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)", url or "")
    if not match:
        return ""
    request = urllib.request.Request(f"https://api.github.com/repos/{match[1]}/{match[2].removesuffix('.git')}/readme",
                                     headers={"User-Agent": AGENT, "Accept": "application/vnd.github.raw+json"})
    try:
        with _open(request, timeout=15) as answer:
            text = answer.read(200_000).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    text = re.sub(r"<!--.*?-->|</?(?:p|div|a|img|br|hr|h\d|span|b|i|em|strong|code|pre|sub|sup|table|t[rdh]|thead|tbody|ul|ol|li|picture|source|video|details|summary|center|kbd)\b[^>]*>|!\[[^\]]*\]\([^)]*\)", "", text, flags=re.S | re.I)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    start, rest = text[:length].rsplit("\n", 1)[0] if len(text) > length else text, text
    wanted = [w for w in re.findall(r"\w{4,}", name.lower()) if w not in start.lower()]
    lines = [line[:400] for line in rest.splitlines() if any(w in line.lower() for w in wanted)][:5]
    return start + ("\nFurther down it says:\n" + "\n".join(lines) if lines else "")


def github(url: str) -> dict:
    """Facts straight from GitHub: does it exist, is it alive, what licence. Empty if GitHub cannot be asked."""
    match = re.match(r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)", url or "")
    if not match:
        return {}
    name = f"{match[1]}/{match[2].removesuffix('.git')}"
    try:
        request = urllib.request.Request(f"https://api.github.com/repos/{name}", headers={"User-Agent": AGENT, "Accept": "application/vnd.github+json"})
        with _open(request, timeout=15) as answer:
            data = json.load(answer)
    except urllib.error.HTTPError as error:
        return {"exists": False} if error.code == 404 else {}
    except (OSError, ValueError):
        return {}
    return {"exists": True, "name": data["full_name"], "stars": data["stargazers_count"], "updated": (data.get("pushed_at") or "")[:10],
            "licence": (data.get("license") or {}).get("spdx_id") or "none", "archived": data["archived"], "about": data.get("description") or "",
            "homepage": data.get("homepage") or ""}
