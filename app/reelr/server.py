"""Two small web servers. The page is reachable from this PC only. The phone's door accepts nothing
except new links and videos, and only with the pairing code."""
from __future__ import annotations

import hashlib
import hmac
import html
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import claude, files, links
from .config import APP_DIR, Config
from .db import Library
from .worker import WAITING, Worker

log = logging.getLogger("reelr")
WEB = Path(__file__).parent / "web"
MAX_TEXT, MAX_VIDEO = 64 * 1024, 500 * 1024 * 1024
LIST_FIELDS = ("id, url, kind, added, status, error, retry_at, tries, finished, title, author, duration, category, skipped, reason, "
               "repeat, summary, frames, folder, shared_text")


class Problem(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class App:
    def __init__(self, config: Config, library: Library, worker: Worker):
        self.config, self.library, self.worker = config, library, worker
        self._limits: tuple[float, list[dict]] = (0.0, [])

    # ---------------------------------------------------------------- adding

    def add_text(self, text: str) -> dict:
        found, other = links.find(text)
        if not found:
            raise Problem(422, "Only Instagram and YouTube links can be added." if other else "No link was found in this text.")
        added = []
        for link in found:
            item, fresh = self.library.submit(link.key, link.url, link.kind, text)
            added.append({"id": item["id"], "new": fresh, "title": item["title"], "status": item["status"]})
        self.worker.wake()
        return {"items": added}

    def add_video(self, stream, size: int, name: str, text: str) -> dict:
        if not 0 < size <= MAX_VIDEO:
            raise Problem(413, "The video is too large (500 MB at most).")
        suffix = Path(name).suffix.lower()
        suffix = suffix if suffix in (".mp4", ".mov", ".webm", ".mkv", ".3gp") else ".mp4"
        folder = self.config.root / WAITING
        folder.mkdir(parents=True, exist_ok=True)
        partial, digest, left = folder / f"upload-{threading.get_ident()}.part", hashlib.sha256(), size
        try:
            with partial.open("wb") as out:
                while left:
                    block = stream.read(min(1 << 20, left))
                    if not block:
                        raise Problem(400, "The transfer was interrupted.")
                    digest.update(block)
                    out.write(block)
                    left -= len(block)
            key = f"file:{digest.hexdigest()[:32]}"
            known = self.library.one("SELECT status FROM items WHERE key = ?", key)
            if not known or known["status"] == "failed":          # a failed one may need its file again
                partial.replace(folder / f"{key.removeprefix('file:')}{suffix}")
            item, fresh = self.library.submit(key, None, "file", text)
        finally:
            partial.unlink(missing_ok=True)
        self.worker.wake()
        return {"items": [{"id": item["id"], "new": fresh, "title": item["title"], "status": item["status"]}]}

    # ---------------------------------------------------------------- reading

    def state(self) -> dict:
        one, worker = self.library.one, self.worker
        return {"categories": self.library.categories(),
                "all": one("SELECT COUNT(*) AS n FROM items WHERE status = 'done' AND skipped = 0")["n"],
                "skipped": one("SELECT COUNT(*) AS n FROM items WHERE status = 'done' AND skipped = 1")["n"],
                "discoveries": one("SELECT COUNT(DISTINCT discovery_id) AS n FROM item_discoveries")["n"],
                "waiting": one("SELECT COUNT(*) AS n FROM items WHERE status IN ('queued', 'working')")["n"],
                "failed": one("SELECT COUNT(*) AS n FROM items WHERE status = 'failed'")["n"],
                "current": worker.current, "paused": worker.pause_reason if worker.paused_until else ""}

    def items(self, query: dict) -> list[dict]:
        where, args = "status = 'done'", []
        if query.get("view") == "queue":
            where = "status != 'done'"
        elif query.get("view") == "skipped":
            where += " AND skipped = 1"
        else:
            where += " AND skipped = 0"
            if query.get("category"):
                where, args = where + " AND category = ?", [query["category"]]
        order = "CASE status WHEN 'working' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, id" if query.get("view") == "queue" else "finished DESC, id DESC"
        rows = self.library.all(f"SELECT {LIST_FIELDS} FROM items WHERE {where} ORDER BY {order} LIMIT 500", *args)
        return [self._short(r) for r in rows]

    @staticmethod
    def _short(row: dict) -> dict:
        plain = re.sub(r"[#*`_>]|^\s*[-\d.]+\s", "", row.pop("summary") or "", flags=re.M)
        frames = row.pop("frames") or []
        return {**row, "excerpt": " ".join(plain.split())[:220], "picture": frames[0]["file"] if frames else None}

    def item(self, item_id: int) -> dict:
        row = self.library.one("SELECT * FROM items WHERE id = ?", item_id)
        if not row:
            raise Problem(404, "This item does not exist.")
        row.pop("extracted")
        row["tags"] = [t["tag"] for t in self.library.all("SELECT tag FROM tags WHERE item_id = ? ORDER BY tag", item_id)]
        row["shared"] = self.library.one("SELECT COUNT(*) AS n FROM submissions WHERE item_id = ?", item_id)["n"]
        row["discoveries"] = [self._discovery(d) for d in self.library.all(
            "SELECT d.*, l.evidence, l.new_info, l.first FROM discoveries d JOIN item_discoveries l ON l.discovery_id = d.id WHERE l.item_id = ? ORDER BY d.id", item_id)]
        return row

    def _discovery(self, row: dict) -> dict:
        row["items"] = self.library.all("SELECT i.id, i.title, i.skipped, i.finished, l.evidence, l.new_info FROM items i JOIN item_discoveries l "
                                        "ON l.item_id = i.id WHERE l.discovery_id = ? ORDER BY i.id", row["id"])
        row["sources"] = self.library.all("SELECT url, status, checked FROM sources WHERE discovery_id = ? ORDER BY id", row["id"])
        return row

    def discovery(self, row_id: int) -> dict:
        row = self.library.one("SELECT * FROM discoveries WHERE id = ?", row_id)
        if not row:
            raise Problem(404, "This discovery does not exist.")
        row = self._discovery(row)
        row["related"] = [{"id": d["id"], "name": d["name"], "description": d["description"]}
                          for d in self.library.similar(row["name"], row["description"], 6) if d["id"] != row_id]
        return row

    def discoveries(self, query: dict) -> list[dict]:
        where, args = "d.id IN (SELECT discovery_id FROM item_discoveries)", []
        if query.get("decision"):
            where, args = where + " AND decision = ?", [query["decision"]]
        return self.library.all("SELECT id, name, kind, category, description, identification, decision, decision_reason, added, researched, "
                                f"(SELECT COUNT(*) FROM item_discoveries WHERE discovery_id = d.id) AS videos FROM discoveries d WHERE {where} "
                                "ORDER BY id DESC LIMIT 500", *args)

    # ---------------------------------------------------------------- changing

    def move(self, item_id: int, category: str) -> dict:
        row = self.item(item_id)
        if row["status"] != "done":
            raise Problem(409, "This item is not finished yet.")
        skip = category == files.SKIPPED
        name = row["category"] if skip else files.category_name(category, [c["name"] for c in self.library.categories()])
        folder = files.move(self.config.root, row["folder"], files.SKIPPED if skip else name)
        self.library.update("items", item_id, category=name, folder=folder, skipped=int(skip),
                            reason=(row["reason"] or "You moved this to Skipped.") if skip else "")
        return self.item(item_id)

    def retry(self, item_id: int) -> dict:
        row = self.item(item_id)
        if row["status"] not in ("failed", "queued"):
            raise Problem(409, "This item is not waiting.")
        self.library.update("items", item_id, status="queued", retry_at=None, tries=0, error="")
        self.worker.wake(unpause=True)
        return {"ok": True}

    def again(self, item_id: int) -> dict:
        row = self.item(item_id)
        if row["status"] != "done" or not row["url"]:
            raise Problem(409, "Only finished links can be analysed again. A shared video file was deleted after it was read.")
        self.library.again(item_id)
        self.worker.wake()
        return {"ok": True}

    def remove(self, item_id: int) -> dict:
        """Only for links that never produced a result."""
        row = self.item(item_id)
        if row["status"] not in ("failed", "queued") or row["finished"]:
            raise Problem(409, "Only links without a result can be removed.")
        with self.library.write() as db:
            db.execute("DELETE FROM items WHERE id = ?", (item_id,))
        shutil.rmtree(self.config.root / WAITING / str(item_id), ignore_errors=True)
        if row["kind"] == "file":
            for path in (self.config.root / WAITING).glob(f"{row['key'].removeprefix('file:')}.*"):
                path.unlink(missing_ok=True)
        return {"ok": True}

    def open_folder(self, item_id: int) -> dict:
        folder = self.config.root / self.item(item_id)["folder"]
        if hasattr(os, "startfile") and folder.is_dir():
            os.startfile(folder)
        return {"folder": str(folder)}

    def usage(self) -> dict:
        """What Claude used per video. The plan's limits are asked for at most every two minutes."""
        if time.time() - self._limits[0] > 120:
            self._limits = (time.time(), claude.plan_limits())
        rows = self.library.all("SELECT id, title, url, kind, status, skipped, duration, COALESCE(finished, added) AS at, usage FROM items "
                                "WHERE usage IS NOT NULL AND usage != '{}' ORDER BY at DESC, id DESC")
        return {"limits": self._limits[1], "items": [r for r in rows if r["usage"].get("calls")]}

    def pairing(self) -> dict:
        if not self.config.phone_address:
            return {"ready": False}
        import segno
        address = f"http://{self.config.phone_address}:{self.config.phone_port}"
        out = io.BytesIO()
        segno.make(f"{address}/pair?t={self.config.token}", error="m").save(out, kind="svg", scale=5, border=2, xmldecl=False)
        return {"ready": True, "address": address, "qr": out.getvalue().decode()}


# ---------------------------------------------------------------- plumbing

class Handler(BaseHTTPRequestHandler):
    app: App
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, *args) -> None:
        pass

    def send(self, status: int, body: bytes, kind: str, **headers) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", headers.pop("cache", "no-store"))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, value, status: int = 200) -> None:
        self.send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def body(self, limit: int = MAX_TEXT) -> dict:
        size = int(self.headers.get("Content-Length") or 0)
        if size > limit:
            self.close_connection = True
            raise Problem(413, "Too much text.")
        try:
            value = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise Problem(400, "This request could not be read.")
        if not isinstance(value, dict):
            raise Problem(400, "This request could not be read.")
        return value

    def handle_method(self) -> None:
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            self.route(unquote(parts.path), query)
        except Problem as problem:
            self.json({"error": str(problem)}, problem.status)
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:
            log.exception("Request failed: %s", parts.path)
            self.close_connection = True
            self.json({"error": "Something went wrong. Details are in the log."}, 500)

    do_GET = do_POST = do_HEAD = handle_method


class PageHandler(Handler):
    def route(self, path: str, query: dict) -> None:
        # Other websites open in the browser must not be able to use this page.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            raise Problem(403, "Open this page on the PC itself.")
        app, parts = self.app, [p for p in path.split("/") if p]
        if self.command == "POST":
            if self.headers.get("X-Reelr") != "1":
                raise Problem(403, "This request did not come from the page.")
            data = self.body()
            match parts:
                case ["api", "add"]:
                    return self.json(app.add_text(str(data.get("text", ""))))
                case ["api", "items", number, action] if number.isdigit():
                    number = int(number)
                    actions = {"retry": app.retry, "remove": app.remove, "again": app.again, "open": app.open_folder,
                               "move": lambda i: app.move(i, str(data.get("category", "")))}
                    if action in actions:
                        return self.json(actions[action](number))
            raise Problem(404, "Not found.")
        match parts:
            case []:
                return self.send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8", Content_Security_Policy=(
                    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"))
            case ["web", ("app.js" | "style.css" | "icon.svg") as name]:
                return self.send(200, (WEB / name).read_bytes(), (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8"
                                 if name != "app.js" else "text/javascript; charset=utf-8")
            case ["api", "state"]:
                return self.json(app.state())
            case ["api", "items"]:
                return self.json(app.items(query))
            case ["api", "items", number] if number.isdigit():
                return self.json(app.item(int(number)))
            case ["api", "discoveries"]:
                return self.json(app.discoveries(query))
            case ["api", "discoveries", number] if number.isdigit():
                return self.json(app.discovery(int(number)))
            case ["api", "search"]:
                return self.json(app.library.search(query.get("q", "")))
            case ["api", "usage"]:
                return self.json(app.usage())
            case ["api", "pairing"]:
                return self.json(app.pairing())
            case ["frames", number, name] if number.isdigit():
                row = app.library.one("SELECT folder, frames FROM items WHERE id = ?", int(number))
                if row and row["folder"] and name in {f["file"] for f in row["frames"]}:
                    file = app.config.root / row["folder"] / name
                    if file.is_file():
                        return self.send(200, file.read_bytes(), "image/jpeg", cache="private, max-age=86400")
        raise Problem(404, "Not found.")


class PhoneHandler(Handler):
    def allowed(self, given: str) -> None:
        if not hmac.compare_digest(given.encode(), self.app.config.token.encode()):
            self.close_connection = True
            raise Problem(401, "This phone is not paired. Scan the code on the PC again.")

    def route(self, path: str, query: dict) -> None:
        app = self.app
        if self.command == "GET" and path in ("/pair", "/app.apk"):
            self.allowed(query.get("t", ""))
            if path == "/pair":
                return self.send(200, self.pair_page().encode(), "text/html; charset=utf-8")
            apk = APP_DIR / "reel-researcher.apk"
            if not apk.is_file():
                raise Problem(404, "The Android app file is missing on the PC.")
            return self.send(200, apk.read_bytes(), "application/vnd.android.package-archive",
                             Content_Disposition='attachment; filename="reel-researcher.apk"')
        self.allowed((self.headers.get("Authorization") or "").removeprefix("Bearer "))
        if self.command == "GET" and path == "/ping":
            return self.json({"ok": True, "waiting": app.state()["waiting"]})
        if self.command == "POST" and path == "/share":
            return self.json(app.add_text(str(self.body().get("text", ""))))
        if self.command == "POST" and path == "/upload":
            size = int(self.headers.get("Content-Length") or 0)
            try:
                return self.json(app.add_video(self.rfile, size, unquote(self.headers.get("X-Name") or ""), unquote(self.headers.get("X-Text") or "")))
            except Problem:
                self.close_connection = True
                raise
        raise Problem(404, "Not found.")

    def pair_page(self) -> str:
        config = self.app.config
        token = html.escape(config.token, quote=True)
        link = f"reelresearcher://pair?host={html.escape(config.phone_address, quote=True)}&port={config.phone_port}&token={token}"
        return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Connect your phone</title>
<style>body{{font:17px/1.5 system-ui;margin:0;padding:32px 24px;color:#16181d;background:#f5f6f7}}h1{{font-size:24px;margin:0 0 24px}}
a{{display:block;background:#16181d;color:#fff;text-decoration:none;padding:16px;border-radius:10px;text-align:center;margin:8px 0 28px;font-weight:600}}
p{{margin:0}}small{{color:#5b616b}}@media(prefers-color-scheme:dark){{body{{background:#131517;color:#e9ebee}}a{{background:#e9ebee;color:#16181d}}small{{color:#9aa1ab}}}}</style>
<h1>Connect your phone</h1><p>1. Install the app</p><a href="/app.apk?t={token}">Download the app</a>
<p>2. Connect it to this PC</p><a href="{link}">Connect</a>
<small>Android will ask whether you allow your browser to install apps. That is normal for an app that does not come from the Play Store.</small>"""


def serve(app: App) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer]:
    """Both listen on this PC only. Tailscale forwards the phone's port to the second one."""
    servers = []
    for base, port in ((PageHandler, app.config.page_port), (PhoneHandler, app.config.phone_port)):
        handler = type(base.__name__, (base,), {"app": app})
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, name=base.__name__, daemon=True).start()
        servers.append(server)
    return servers[0], servers[1]
