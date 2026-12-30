"""The library: one SQLite file with every item, discovery, source and tag."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, url TEXT, kind TEXT NOT NULL, shared_text TEXT DEFAULT '',
  added TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', step TEXT DEFAULT '', error TEXT DEFAULT '',
  tries INTEGER NOT NULL DEFAULT 0, retry_at TEXT, finished TEXT,
  title TEXT DEFAULT '', author TEXT DEFAULT '', caption TEXT DEFAULT '', duration REAL,
  category TEXT, folder TEXT, skipped INTEGER NOT NULL DEFAULT 0, reason TEXT DEFAULT '', repeat INTEGER NOT NULL DEFAULT 0,
  summary TEXT DEFAULT '', points TEXT DEFAULT '[]', transcript TEXT DEFAULT '[]', screen_text TEXT DEFAULT '[]',
  frames TEXT DEFAULT '[]', notes TEXT DEFAULT '[]', usage TEXT DEFAULT '{}', extracted TEXT);
CREATE TABLE IF NOT EXISTS submissions (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE, at TEXT NOT NULL, text TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS discoveries (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT DEFAULT '', category TEXT DEFAULT '', added TEXT NOT NULL,
  identification TEXT NOT NULL DEFAULT 'unknown', identification_reason TEXT DEFAULT '',
  description TEXT DEFAULT '', why TEXT DEFAULT '', how TEXT DEFAULT '', pricing TEXT DEFAULT '',
  official_url TEXT DEFAULT '', repo_url TEXT DEFAULT '', docs_url TEXT DEFAULT '', repo_facts TEXT DEFAULT '{}',
  decision TEXT DEFAULT '', decision_reason TEXT DEFAULT '', checks TEXT DEFAULT '[]', findings TEXT DEFAULT '[]',
  alternatives TEXT DEFAULT '[]', researched INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS discovery_keys (key TEXT PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discoveries(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS item_discoveries (
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE, discovery_id INTEGER NOT NULL REFERENCES discoveries(id) ON DELETE CASCADE,
  evidence TEXT DEFAULT '', new_info TEXT DEFAULT '', first INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (item_id, discovery_id));
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discoveries(id) ON DELETE CASCADE,
  url TEXT NOT NULL, title TEXT DEFAULT '', status TEXT DEFAULT '', checked TEXT, UNIQUE (discovery_id, url));
CREATE TABLE IF NOT EXISTS tags (item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE, tag TEXT NOT NULL, PRIMARY KEY (item_id, tag));
CREATE TABLE IF NOT EXISTS avoided (site TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(kind UNINDEXED, ref UNINDEXED, title, body, tokenize='porter unicode61');
"""
JSON_FIELDS = {"points", "transcript", "screen_text", "frames", "notes", "usage", "extracted", "repo_facts", "checks",
               "findings", "alternatives", "deeper"}
STOP = set("a an and are as at be by for from how in into is it its of on or that the this to with you your app tool ai using use".split())


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def norm_name(name: str) -> str:
    return re.sub(r"[^\w]+", "", name.lower())


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    for key in JSON_FIELDS & out.keys():
        out[key] = json.loads(out[key]) if out[key] else None
    return out


class Library:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        self._depth = 0
        columns = {c["name"] for c in self.all("PRAGMA table_info(discoveries)")}
        for name, form in (("warning", "TEXT DEFAULT ''"), ("deeper", "TEXT")):
            if name not in columns:
                self._db.execute(f"ALTER TABLE discoveries ADD COLUMN {name} {form}")

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def write(self):
        """One transaction, so finishing an item is a single write to disk."""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._db
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")

    def all(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [_row(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        with self._lock:
            return _row(self._db.execute(sql, args).fetchone())

    def update(self, table: str, row_id: int, **values) -> None:
        packed = {k: json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v for k, v in values.items()}
        with self.write() as db:
            db.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in packed)} WHERE id = ?", (*packed.values(), row_id))

    # ---------------------------------------------------------------- queue

    def submit(self, key: str, url: str | None, kind: str, text: str = "") -> tuple[dict, bool]:
        """Add a link once. Sharing it again is only noted."""
        with self.write() as db:
            item = self.one("SELECT * FROM items WHERE key = ?", key)
            fresh = item is None
            if fresh:
                db.execute("INSERT INTO items (key, url, kind, shared_text, added) VALUES (?, ?, ?, ?, ?)", (key, url, kind, text, now()))
                item = self.one("SELECT * FROM items WHERE key = ?", key)
            db.execute("INSERT INTO submissions (item_id, at, text) VALUES (?, ?, ?)", (item["id"], now(), text))
            return item, fresh

    def next_item(self) -> dict | None:
        return self.one("SELECT * FROM items WHERE status = 'queued' AND (retry_at IS NULL OR retry_at <= ?) ORDER BY id LIMIT 1", now())

    def recover(self) -> int:
        """Anything interrupted by a shutdown goes back in the queue."""
        with self.write() as db:
            return db.execute("UPDATE items SET status = 'queued', step = '' WHERE status = 'working'").rowcount

    def again(self, item_id: int) -> None:
        """Puts a finished item back in the queue. What was researched stays, so it is not researched twice."""
        with self.write() as db:
            db.execute("DELETE FROM item_discoveries WHERE item_id = ?", (item_id,))
            db.execute("DELETE FROM discoveries WHERE researched = 0 AND id NOT IN (SELECT discovery_id FROM item_discoveries)")
            self.update("items", item_id, status="queued", tries=0, retry_at=None, error="", extracted=None)

    def forget_unused(self) -> None:
        """Discoveries no video leads to any more. What was researched stays, so it is recognised if it ever comes back."""
        with self.write() as db:
            waiting = db.execute("SELECT 1 FROM items WHERE status != 'done' AND finished IS NOT NULL").fetchone()
            if not waiting:      # an item being analysed again may still need its own
                db.execute("DELETE FROM discoveries WHERE researched = 0 AND id NOT IN (SELECT discovery_id FROM item_discoveries)")
            db.execute("DELETE FROM search WHERE kind = 'discovery' AND ref NOT IN (SELECT id FROM discoveries)")

    # ---------------------------------------------------------------- discoveries

    def find_by_keys(self, keys: list[str]) -> dict | None:
        for key in keys:
            hit = self.one("SELECT d.* FROM discoveries d JOIN discovery_keys k ON k.discovery_id = d.id WHERE k.key = ?", key)
            if hit:
                return hit
        return None

    def similar(self, name: str, text: str, limit: int = 5) -> list[dict]:
        """The closest stored discoveries, found locally."""
        found: dict[int, dict] = {}
        exact = norm_name(name)
        for row in self.all("SELECT d.* FROM discoveries d JOIN discovery_keys k ON k.discovery_id = d.id WHERE k.key = ?", f"name:{exact}"):
            found[row["id"]] = row
        words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", f"{name} {text}".lower())) if w not in STOP][:24]
        if words:
            query = " OR ".join(f'"{w}"' for w in words)
            for hit in self.all("SELECT ref FROM search WHERE search MATCH ? AND kind = 'discovery' ORDER BY bm25(search, 0, 0, 4, 1) LIMIT ?", query, limit):
                row = self.one("SELECT * FROM discoveries WHERE id = ?", hit["ref"])
                if row:
                    found.setdefault(row["id"], row)
        return list(found.values())[:limit]

    def add_discovery(self, name: str, keys: list[str], **values) -> int:
        with self.write() as db:
            row_id = db.execute("INSERT INTO discoveries (name, added) VALUES (?, ?)", (name, now())).lastrowid
            if values:
                self.update("discoveries", row_id, **values)
            for key in [f"name:{norm_name(name)}", *keys]:
                db.execute("INSERT OR IGNORE INTO discovery_keys VALUES (?, ?)", (key, row_id))
            return row_id

    def link(self, item_id: int, discovery_id: int, evidence: str = "", new_info: str = "", first: bool = False) -> None:
        with self.write() as db:
            db.execute("INSERT OR REPLACE INTO item_discoveries VALUES (?, ?, ?, ?, ?)", (item_id, discovery_id, evidence, new_info, int(first)))

    # ---------------------------------------------------------------- sites to avoid

    def avoided(self) -> list[str]:
        return [r["site"] for r in self.all("SELECT site FROM avoided ORDER BY site")]

    def avoid(self, sites) -> None:
        with self.write() as db:
            db.executemany("INSERT OR IGNORE INTO avoided VALUES (?, ?)", [(s, now()) for s in sites])

    # ---------------------------------------------------------------- search

    def index(self, kind: str, ref: int, title: str, body: str) -> None:
        with self.write() as db:
            db.execute("DELETE FROM search WHERE kind = ? AND ref = ?", (kind, ref))
            db.execute("INSERT INTO search VALUES (?, ?, ?, ?)", (kind, ref, title, body))

    def forget_words(self, days: int) -> int:
        """Deletes what was said in videos that were finished longer ago, here and in the search. Summaries stay."""
        before = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.write() as db:
            # Words that still wait for Claude belong to a video that failed.
            failed = db.execute("UPDATE items SET extracted = NULL WHERE status = 'failed' AND extracted IS NOT NULL AND added <= ?", (before,)).rowcount
            old = self.all("SELECT * FROM items WHERE transcript NOT IN ('', '[]') AND finished <= ?", before)
            for item in old:
                note = f"The words were deleted after {days} day{'s' if days > 1 else ''}."
                self.update("items", item["id"], transcript=[], notes=[*item["notes"], note])
                # The words are the last line of what the search holds. A skipped video has none there.
                words = "\n" + " ".join(line["text"] for line in item["transcript"])
                for row in self.all("SELECT title, body FROM search WHERE kind = 'item' AND ref = ?", item["id"]):
                    self.index("item", item["id"], row["title"], row["body"].removesuffix(words))
        if old or failed:
            # Without this the deleted words could still be read in the file itself.
            with self._lock:
                self._db.execute("INSERT INTO search(search) VALUES ('optimize')")
                self._db.execute("VACUUM")
        return len(old)

    def search(self, text: str, limit: int = 60) -> list[dict]:
        words = re.findall(r"\w+", text)
        if not words:
            return []
        query = " ".join(f'"{w}"*' for w in words)
        return self.all("SELECT kind, ref, title, snippet(search, 3, '\u2039', '\u203a', '…', 18) AS snippet, "
                        "CASE WHEN kind = 'item' THEN (SELECT i.kind FROM items i WHERE i.id = search.ref) END AS item_kind FROM search "
                        "WHERE search MATCH ? AND (kind = 'item' OR ref IN (SELECT discovery_id FROM item_discoveries)) ORDER BY bm25(search, 0, 0, 5, 1) LIMIT ?", query, limit)

    def categories(self) -> list[dict]:
        return self.all("SELECT category AS name, COUNT(*) AS count FROM items WHERE status = 'done' AND skipped = 0 GROUP BY category ORDER BY count DESC, name")
