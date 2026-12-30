"""Works through the backlog, one video at a time."""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from PIL import Image

from . import brain, caption, claude, deeper, files, links, sources, speech, verify, visual, watch
from .config import Config
from .db import STOP, Library, norm_name, now
from .sources import Meta, Unavailable

log = logging.getLogger("reelr")
RETRY_MINUTES = [10, 60, 360, 1440]
WAITING = "_waiting"


@dataclass
class Content:
    """Everything taken out of a video. After this the video itself is no longer needed."""
    meta: Meta
    lines: list[dict] = field(default_factory=list)
    captions: str = ""
    screen: list[dict] = field(default_factory=list)
    frames: list[watch.Frame] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    draft: dict | None = None         # Claude's understanding, if that step was already done
    watched: bool = False             # the pictures were gone through; a reel whose words are enough is only listened to
    post: bool = False                # a post of pictures: the frames are its slides, and their t is the slide number


class Worker:
    def __init__(self, config: Config, library: Library):
        self.config, self.library = config, library
        self.listener, self.reader = speech.Listener(config.whisper_model), watch.Reader()
        self.eye = visual.Eye()
        self.current: dict | None = None
        self.paused_until: datetime | None = None
        self.pause_reason = ""
        self._wake, self._stop = threading.Event(), False
        self._temporary = config.root / WAITING

    # ---------------------------------------------------------------- loop

    def start(self) -> None:
        self.library.recover()
        for old in config_temp().glob("reelr-video-*"):
            shutil.rmtree(old, ignore_errors=True)
        threading.Thread(target=self._loop, name="worker", daemon=True).start()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    def wake(self, unpause: bool = False) -> None:
        if unpause:
            self.paused_until = None
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop:
            self._wake.clear()
            try:
                if self.config.keep_words_days > 0:
                    self.library.forget_words(self.config.keep_words_days)
                if not (self.paused_until and datetime.now(timezone.utc) < self.paused_until):
                    self.paused_until, self.pause_reason = None, ""
                    item = self.library.next_item()
                    if item:
                        self.run(item)
                        continue
                    find = deeper.waiting(self.config, self.library)      # only when no video waits
                    if find:
                        self._deeper(find)
                        continue
            except Exception:
                log.exception("The worker hit an unexpected problem")
                self._wake.wait(30)
            self._wake.wait(30)

    def _deeper(self, find: dict) -> None:
        self.current = {"id": None, "step": f"Looking deeper into {find['name']}"[:120], "since": time.time()}
        try:
            deeper.run(self.config, self.library, find)
        except (claude.LimitReached, claude.NeedsLogin) as error:
            self._pause(error)
        except Exception as error:
            log.exception("The deeper look at %s failed", find["name"])
            self.library.update("discoveries", find["id"], deeper={"failed": str(error)[:200], "danger": "", "proof": "", "simpler": "", "sources": []})
        finally:
            self.current = None

    def _pause(self, error: Exception) -> None:
        limit = isinstance(error, claude.LimitReached)
        self.paused_until = datetime.now(timezone.utc) + timedelta(minutes=30 if limit else 10)
        self.pause_reason = f"Claude's limit is reached; trying again every 30 minutes. ({error})" if limit else str(error)

    def _step(self, text: str) -> None:
        """Progress is kept in memory, not written to disk."""
        if self.current:
            self.current["step"] = text

    def run(self, item: dict) -> None:
        self.current = {"id": item["id"], "step": "Starting", "since": time.time()}
        usage = claude.Usage(item["usage"])
        calls = usage.calls
        self.library.update("items", item["id"], status="working", error="")
        holder: dict = {}
        try:
            self._process(item, usage, holder)
        except Unavailable as error:
            self._again(item, str(error), error.retry)
        except (claude.LimitReached, claude.NeedsLogin) as error:
            self._pause(error)
            self._keep(item, holder.get("content"))
            self.library.update("items", item["id"], status="queued", error=self.pause_reason)
        except Exception as error:
            log.exception("Item %s failed", item["id"])
            self._keep(item, holder.get("content"))
            self._again(item, str(error) or type(error).__name__, True)
        finally:
            if usage.calls > calls and not holder.get("filed"):
                self.library.update("items", item["id"], usage=usage.as_dict())   # an attempt that failed used Claude too
            self.current = None

    def _again(self, item: dict, error: str, retry: bool) -> None:
        tries = item["tries"] + 1
        if retry and tries <= len(RETRY_MINUTES):
            at = (datetime.now(timezone.utc) + timedelta(minutes=RETRY_MINUTES[tries - 1])).isoformat(timespec="seconds")
            self.library.update("items", item["id"], status="queued", tries=tries, retry_at=at, error=error)
        else:
            self.library.update("items", item["id"], status="failed", tries=tries, retry_at=None, error=error)

    # ---------------------------------------------------------------- content

    def _keep(self, item: dict, content: Content | None) -> None:
        """Stores what was extracted when Claude is unavailable, so nothing is fetched or watched twice."""
        if content is None or (content.draft is None and not content.watched and item["kind"] != "youtube"):
            return          # only the words are known yet, and the video would be needed again anyway
        folder = self._temporary / str(item["id"])
        folder.mkdir(parents=True, exist_ok=True)
        saved, taken = [], set()
        for frame in content.frames:
            name = files.frame_name(frame.t, taken)
            if not (folder / name).exists():
                (folder / name).write_bytes(frame.jpeg(85))
            saved.append({"t": frame.t, "file": name, "reasons": frame.reasons, "text": frame.text, "keep": frame.keep})
        if item["kind"] == "file":
            for upload in self._temporary.glob(f"{item['key'].removeprefix('file:')}.*"):
                upload.unlink(missing_ok=True)
        self.library.update("items", item["id"], extracted={
            "meta": vars(content.meta), "lines": content.lines, "captions": content.captions, "screen": content.screen,
            "notes": content.notes, "draft": content.draft, "watched": content.watched, "post": content.post, "frames": saved})

    def _restore(self, item: dict) -> Content | None:
        saved = item["extracted"]
        if not saved:
            return None
        frames = []
        for f in saved["frames"]:
            path = self._temporary / str(item["id"]) / f["file"]
            if path.exists():
                with Image.open(path) as image:
                    frames.append(watch.Frame(f["t"], image.convert("RGB"), f["reasons"], f["text"], keep=f.get("keep", True)))
        if saved.get("post") and saved["draft"] is None and not frames:
            return None          # the kept slides are gone, so they are fetched again
        return Content(Meta(**saved["meta"]), saved["lines"], saved["captions"], saved["screen"], frames, saved["notes"], saved["draft"],
                       saved.get("watched", True), saved.get("post", False))

    def _listen(self, path: Path, meta: Meta) -> tuple[Content, list[dict]]:
        self._step("Listening")
        words = self.listener(str(path))
        meta.duration = meta.duration or watch.length(str(path))
        return Content(meta, speech.lines(words), notes=[] if words else ["No speech was found."]), words

    def _watch(self, content: Content, path: Path, words: list[dict], silent: bool) -> None:
        self._step("Watching for diagrams, apps and text")
        content.frames, content.screen, duration = watch.watch(str(path), words, self.reader, self.eye, self.config.max_frames, silent)
        content.meta.duration = content.meta.duration or duration
        content.watched = True

    def _slides(self, item: dict, meta: Meta) -> Content:
        """A post of pictures: every slide is fetched and the text on it read."""
        self._step("Reading the slides")
        slides, meta.slides = meta.slides, []
        pictures, missing = sources.fetch_slides(slides)
        item.update(kind="post", url=item["url"].replace("/reel/", "/p/"))
        self.library.update("items", item["id"], kind=item["kind"], url=item["url"])
        frames = [watch.Frame(n, watch.fit(p, watch.KEEP_SIDE), ["slide"], self.reader(p)) for n, p in pictures]
        notes = []
        if missing:
            notes.append(f"These slides could not be fetched: {', '.join(map(str, missing))}.")
        if len(slides) > sources.MAX_SLIDES:
            notes.append(f"Only the first {sources.MAX_SLIDES} slides were read.")
        if any(slide["video"] for slide in slides):
            notes.append("The videos in this post were not watched.")
        lines = [{"t": f.t, "text": " / ".join(f.text)} for f in frames if f.text]
        return Content(meta, lines, frames=frames, notes=notes, watched=True, post=True)

    def _youtube(self, video: sources.YouTube) -> Content:
        content = Content(video.meta, video.words, f"{video.captions} captions" if video.captions else "")
        if not video.words:
            self._step("No captions, listening to the sound")
            source, options = sources.sound(video)
            content.lines = speech.lines(self.listener(source, options))
            if not content.lines:
                content.notes.append("The video has no captions and no speech was found.")
        return content

    def _pick(self, content: Content, wanted: list[dict], path: Path | None, video, previews) -> list[tuple[watch.Frame, bool]]:
        """The pictures Claude chose, and whether it has to see them itself. Only these are stored."""
        end = (content.meta.duration or 1e9) - 0.1
        asked = {round(max(0.0, min(float(w["t"]), end)), 1): w for w in wanted}
        chosen, missing = {}, {}
        for t, want in asked.items():
            near = min(content.frames, key=lambda f: abs(f.t - t), default=None)
            if near and abs(near.t - t) <= (1.1 if path or video else 1e9):
                if near.reasons != ["scene"]:      # a plain scene helps to understand, but is not worth storing
                    near.reasons, near.keep = [want["why"]], True
                chosen[id(near)] = (near, want["look"] or chosen.get(id(near), (0, False))[1])
            else:
                missing[t] = want["why"]
        new = []
        try:
            if missing and path:
                new = [watch.Frame(t, watch.fit(p, watch.KEEP_SIDE), [missing[round(t, 1)]], self.reader(p)) for t, p in watch.grab(str(path), list(missing))]
            elif missing and video:
                new = [watch.Frame(t, watch.fit(p, watch.KEEP_SIDE), [missing[at]], self.reader(p)) for at, t, p in matching(video, list(missing), previews)]
        except (Unavailable, OSError, ValueError) as error:
            log.warning("Frames failed: %s", error)
            if previews:
                new = [watch.Frame(t, min(previews, key=lambda p: abs(p[0] - t))[1], [why]) for t, why in missing.items()]
                content.notes.append("Sharp frames could not be fetched, so small preview pictures were used.")
        # A picture that turns out to show no diagram, chart, app or code is not what was chosen.
        new = [f for f in new if self.eye(f.image, self.reader.read(f.image)[1]).graphic]
        content.frames = sorted([*content.frames, *new], key=lambda f: f.t)
        looks = {t: want["look"] for t, want in asked.items()}
        out = [*chosen.values(), *((f, looks[min(looks, key=lambda t: abs(t - f.t))]) for f in new)]
        return sorted(out, key=lambda pair: pair[0].t)

    # ---------------------------------------------------------------- one item

    def _process(self, item: dict, usage: claude.Usage, holder: dict) -> None:
        if item["kind"] == "instagram-share":
            self._step("Opening the share link")
            item = self._resolve(item)
            if item is None:
                return
        content, video = self._restore(item), None
        with tempfile.TemporaryDirectory(prefix="reelr-video-", ignore_cleanup_errors=True) as temporary:
            path, words = None, []
            if content is None:
                if item["kind"] == "youtube":
                    self._step("Fetching the captions")
                    video = sources.open_youtube(item["url"])
                    content = self._youtube(video)
                else:
                    if item["kind"] == "file":
                        path = next(self._temporary.glob(f"{item['key'].removeprefix('file:')}.*"), None)
                        if path is None:
                            raise Unavailable("The shared video file is gone. Share it again.")
                        meta = Meta(title="Shared video", caption=item["shared_text"])
                    else:
                        self._step(f"Downloading the {'post' if item['kind'] == 'post' else 'reel'}")
                        path, meta = sources.download_reel(shared_address(item), Path(temporary))
                        if path is not None and item["kind"] == "post":      # it turned out to be a video after all
                            item["kind"] = "instagram"
                            self.library.update("items", item["id"], kind=item["kind"])
                    if path is None:
                        content = self._slides(item, meta)
                    else:
                        content, words = self._listen(path, meta)
                said = " ".join(line["text"] for line in content.lines)
                content.meta.caption = caption.clean(content.meta.caption, said, bool(content.meta.chapters))
            holder["content"] = content
            if content.draft is None or content.draft["pictures"]:
                if item["kind"] == "youtube" and video is None:
                    self._step("Opening the video again")
                    video = sources.open_youtube(item["url"])
                self._understand(content, path, words, video, usage)
        # The reel is deleted here: the temporary folder is gone.
        if item["kind"] == "file":
            self._keep(item, content)
        self._finish(item, content, usage)
        holder["filed"] = True

    def _resolve(self, item: dict) -> dict | None:
        link = sources.resolve_share(item["url"])
        known = self.library.one("SELECT * FROM items WHERE key = ?", link.key)
        with self.library.write() as db:
            if known:
                db.execute("UPDATE submissions SET item_id = ? WHERE item_id = ?", (known["id"], item["id"]))
                db.execute("DELETE FROM items WHERE id = ?", (item["id"],))
                return None
            self.library.update("items", item["id"], key=link.key, url=link.url, kind=link.kind)
        return self.library.one("SELECT * FROM items WHERE id = ?", item["id"])

    def _understand(self, content: Content, path: Path | None, words: list[dict], video, usage: claude.Usage) -> None:
        previews, names = [], [c["name"] for c in self.library.categories()]
        ask = lambda stage, *more: brain.understand(self.config, content, names, usage, stage, *more)
        if video:
            self._step("Looking through the previews")
            previews = sources.previews(video)
        if content.draft is None and content.post:
            self._step("Understanding the post")
            content.draft = ask("slides", slide_sheets(content.frames), 4)
        elif content.draft is None and video:
            # One sheet of small previews is enough to see where diagrams, charts and screens are.
            useful = [(t, p) for t, p in distinct(previews, 60) if self.eye.share(p) >= 0.4]
            limit = min(6, round(3 + (content.meta.duration or 0) / 900)) if useful else 0
            self._step("Understanding the video")
            content.draft = ask("youtube", watch.sheets([(brain.short_time(t), p) for t, p in useful], 250)[:1], limit)
        elif content.draft is None:
            silent = says_little(content.lines, content.meta.duration)
            listed = not (content.watched or silent) and watch.numbered_titles(str(path), content.meta.duration or 0, self.reader) >= 3
            if not (content.watched or silent or listed):
                self._step("Understanding what is said")
                draft = ask("words")
                if draft["enough"]:
                    content.draft = draft
            if content.draft is None:
                if not content.watched:
                    self._watch(content, path, words, silent)
                self._step("Understanding the video")
                content.draft = ask("scenes", overview(content.frames), 4) if silent else ask("watched", (), 6)
        for frame in content.frames:
            frame.keep = False
        if content.draft["pictures"]:
            self._step("Getting the pictures that matter")
            picked = self._pick(content, content.draft["pictures"], path, video, previews)
            unclear = [frame for frame, look in picked if look and not content.post]     # Claude has seen every slide
            if unclear:
                try:
                    content.draft = brain.look(self.config, content, content.draft, unclear, overview(unclear, large=True), usage)
                except (claude.LimitReached, claude.NeedsLogin):
                    raise
                except claude.ClaudeError as error:
                    log.warning("The closer look failed: %s", error)
                    content.notes.append("Claude could not look at the pictures it had asked for.")
            content.draft["pictures"] = []
        # A picture whose text the summary already tells is not needed next to it.
        for frame in content.frames:
            if frame.keep and brain.says(content.draft["summary"], " ".join(frame.text), 0.7):
                frame.keep = False

    def _finish(self, item: dict, content: Content, usage: claude.Usage) -> None:
        draft, config, library = content.draft, self.config, self.library
        found = list(enumerate(draft["discoveries"], 1))
        self._step("Checking what you already have")
        assign_repositories([d for _, d in found], content.meta.caption)
        matched, waiting = self._match(found, usage)
        fresh = [(i, d) for i, d in found if i not in matched]
        chosen = [(i, d) for i, d in fresh if d["research"] and d.get("verdict") != "skip" and findable(d)][:config.max_research] if draft["useful"] else []
        results: dict[int, dict] = {}
        if chosen:
            self._step(f"Researching {', '.join(d['name'] for _, d in chosen)}"[:120])
            pages: dict[str, str] = {}
            results = brain.research(config, content, draft["summary"], chosen, usage, library.avoided(), pages, look_up(chosen, pages, library.avoided()))
            confirm(results, pages, library.avoided())
            self._step("Checking every link")
            for host in check_links(results, library.avoided(), pages):
                log.warning("The connection to %s was cut off; it is not opened again. %s", host,
                            next((why[:200] for url, why in pages.items() if why and verify.site(url) == host), ""))
                if not any(host in r["warning"] for r in results.values()):
                    content.notes.append(f"Research came across {host}, but the connection was cut off, the way a virus scanner does it with "
                                         "a dangerous page. It is not opened again.")
                avoid_site(config, library, host)
        self._step("Filing")
        self._file(item, content, found, matched, waiting, results, usage)

    def _match(self, found: list[tuple[int, dict]], usage: claude.Usage) -> tuple[dict[int, dict], dict[int, int]]:
        """Which discoveries are already stored, Skipped included, and which stored ones still lack research."""
        matched, unsure = {}, []
        for index, new in found:
            new["links"] = list(dict.fromkeys(links.repository(link) for link in [*new["links"], *([new["name"]] if "/" in new["name"] else [])]))
            new["research"] = new["research"] and findable(new)
            keys = [k for k in map(links.project_key, new["links"]) if k and k.startswith("repo:")]
            known = self.library.find_by_keys(keys)
            if known:
                matched[index] = {"id": known["id"], "new_info": ""}
                continue
            # Asking Claude costs little next to repeated research, but nothing in common needs no question.
            # The question costs nearly as much as the research it may save, so it is asked only in doubtful cases.
            similar = [d for d in self.library.similar(new["name"], new["what"]) if alike(new, d) >= 0.45 and not other_project(new, d)]
            same = [d for d in similar if len(norm_name(new["name"])) >= 5 and norm_name(new["name"]) == norm_name(d["name"])]
            if same or similar and not new["research"] and alike(new, similar[0]) >= 0.85:
                matched[index] = {"id": (same or similar)[0]["id"], "new_info": ""}
            elif similar and new["research"]:
                unsure.append((index, new, similar))
        if unsure:
            for index, match in brain.compare(self.config, unsure, usage).items():
                matched[index] = {"id": match["stored_id"], "new_info": ""}
        waiting = {i: m["id"] for i, m in matched.items() if dict(found)[i]["research"]
                   and not self.library.one("SELECT researched FROM discoveries WHERE id = ?", m["id"])["researched"]}
        return {i: m for i, m in matched.items() if i not in waiting}, waiting

    def _file(self, item: dict, content: Content, found, matched: dict, waiting: dict, results: dict, usage: claude.Usage) -> None:
        draft, config, library = content.draft, self.config, self.library
        root = config.root
        names = [c["name"] for c in library.categories()]
        category = files.category_name(draft["category"], [*names, *brain.START_CATEGORIES])
        with library.write():
            ids = []
            for index, new in found:
                if index in matched:
                    row_id = matched[index]["id"]
                    library.link(item["id"], row_id, new["evidence"], matched[index]["new_info"])
                else:
                    row_id, is_new = self._store(new, results.get(index), category, waiting.get(index), "post" if content.post else "video")
                    library.link(item["id"], row_id, new["evidence"], "", first=is_new)
                if row_id not in ids:
                    ids.append(row_id)
            discoveries = [library.one("SELECT * FROM discoveries WHERE id = ?", i) for i in ids]
            skipped, reason = verdict(draft, discoveries)
            # After "Analyse again" an item finds its own earlier discoveries, which is no repetition.
            others = {r["discovery_id"] for r in library.all("SELECT discovery_id FROM item_discoveries WHERE item_id != ?", item["id"])}
            repeat = bool(found) and len(matched) == len(found) and all(m["id"] in others for m in matched.values())
            old = root / item["folder"] if item["folder"] else None
            aside = old.with_name(old.name + ".old") if old and old.is_dir() else None
            if aside:
                old.rename(aside)
            day = datetime.now().strftime("%Y-%m-%d")
            folder = files.item_folder(root, files.SKIPPED if skipped else category, day, draft["title"])
            post = caption.beyond(content.meta.caption, " ".join([draft["summary"], *(f"{d['name']} {d['what']} {' '.join(d['links'])}" for d in draft["discoveries"])]))
            taken: set[str] = set()
            pictures = [] if skipped else [(f"slide-{int(f.t):02d}.jpg" if content.post else files.frame_name(f.t, taken), f)
                                           for f in content.frames if f.keep]
            # A skipped item keeps its words so they can be read later, the whole caption too because its summary is short.
            library.update("items", item["id"], status="done", step="", error="", retry_at=None, finished=now(), title=draft["title"],
                           author=content.meta.author, caption=content.meta.caption if skipped else post, duration=content.meta.duration, category=category,
                           folder=folder.relative_to(root).as_posix(), skipped=int(skipped), reason=reason, repeat=int(repeat),
                           summary=draft["summary"], points=draft["points"], transcript=content.lines, screen_text=[],
                           frames=[{"t": f.t, "file": name, "why": ", ".join(f.reasons)} for name, f in pictures],
                           notes=content.notes, usage=usage.as_dict(), extracted=None)
            with library.write() as db:
                db.execute("DELETE FROM tags WHERE item_id = ?", (item["id"],))
                db.executemany("INSERT OR IGNORE INTO tags VALUES (?, ?)", [(item["id"], t.strip().lower()) for t in draft["tags"] if t.strip()])
            stored = library.one("SELECT * FROM items WHERE id = ?", item["id"])
            library.index("item", item["id"], draft["title"], "\n".join([
                draft["summary"], " ".join(draft["tags"]), category, content.meta.author,
                *([] if skipped else [content.meta.caption, " ".join(line["text"] for line in content.lines)])]))
            # Files are written last, and once. If that fails, the database is rolled back too.
            try:
                folder.mkdir(parents=True)
                for name, frame in pictures:
                    (folder / name).write_bytes(frame.jpeg())
                (folder / "summary.md").write_text(files.summary_markdown(stored, discoveries), encoding="utf-8")
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                if aside:
                    aside.rename(old)
                raise
            library.forget_unused()
        if aside:
            shutil.rmtree(aside, ignore_errors=True)
            if aside.parent.is_dir() and not any(aside.parent.iterdir()):
                aside.parent.rmdir()
        shutil.rmtree(self._temporary / str(item["id"]), ignore_errors=True)
        if self._temporary.exists() and not any(self._temporary.iterdir()):
            self._temporary.rmdir()

    def _store(self, new: dict, result: dict | None, category: str, stored: int | None, source: str) -> tuple[int, bool]:
        """Adds a discovery, or fills in the stored one if research shows it is the same project."""
        library = self.library
        if result is None:
            if stored:
                return stored, False
            values = {"kind": new["kind"], "category": category, "description": new["what"], "repo_url": new.get("repo", ""), "repo_facts": new.get("facts") or {},
                      "decision": new.get("verdict", ""), "decision_reason": f"{new.get('verdict_reason') or ''} (Judged from the {source} only.)", "identification": "unknown"}
            row_id = library.add_discovery(new["name"], [k for k in map(links.project_key, new["links"]) if k and k.startswith("repo:")], **values)
        else:
            keys = [k for k in (links.project_key(result["repo_url"]), links.project_key(result["official_url"])) if k] \
                if result["identification"] == "verified" else []
            known = library.find_by_keys(keys)
            if known and known["researched"]:
                return known["id"], False
            if known is None and stored:
                known = {"id": stored}
            values = {k: result[k] for k in ("identification", "identification_reason", "description", "why", "how", "pricing", "official_url",
                                              "repo_url", "docs_url", "decision", "decision_reason", "checks", "findings", "alternatives", "warning")}
            values |= {"kind": new["kind"], "category": category, "repo_facts": result.get("repo_facts") or {}, "researched": 1}
            if known:
                row_id = known["id"]
                library.update("discoveries", row_id, name=result["name"], **values)
            else:
                row_id = library.add_discovery(result["name"], keys, **values)
            with library.write() as db:
                for url, status in result["sources"].items():
                    db.execute("INSERT OR REPLACE INTO sources (discovery_id, url, status, checked) VALUES (?, ?, ?, ?)", (row_id, url, status, now()))
        row = library.one("SELECT * FROM discoveries WHERE id = ?", row_id)
        library.index("discovery", row_id, row["name"], " ".join([row["kind"], row["description"], row["why"], row["how"], category]))
        return row_id, True


# ---------------------------------------------------------------- helpers

def says_little(lines: list[dict], duration: float | None) -> bool:
    """A reel with music only or a few words has to be watched. Otherwise its words and screen text come first."""
    words = sum(len(line["text"].split()) for line in lines)
    return words < 25 or words / max(0.25, (duration or lines[-1]["t"] + 3) / 60) < 60


def shared_address(item: dict) -> str:
    """The link as it was shared. It tells a reel from a post, which the stored address of older items does not."""
    return next((link.url for link in links.find(item["shared_text"])[0] if link.key == item["key"]), item["url"])


def slide_sheets(frames: list[watch.Frame]) -> list[bytes]:
    """A sheet gives every picture the shape of its first, so slides of another shape would turn out tiny on it."""
    shapes: dict[float, list] = {}
    for f in frames:
        shapes.setdefault(round(f.image.width / f.image.height, 1), []).append((f"Slide {int(f.t)}", f.image))
    return [sheet for group in shapes.values() for sheet in watch.sheets(group, 500)]


def overview(frames: list[watch.Frame], large: bool = False) -> list[bytes]:
    if not frames:
        return []
    tall = frames[0].image.height > frames[0].image.width
    width = (370 if tall else 740) if large else (250 if tall else 370)
    return watch.sheets([(brain.short_time(f.t), f.image) for f in frames], width)


def alike(new: dict, stored: dict) -> float:
    """How much of a new finding's wording is in a stored one, 0 to 1."""
    a, b = norm_name(new["name"]), norm_name(stored["name"])
    if a and b and (a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a)) or SequenceMatcher(None, a, b).ratio() >= 0.8):
        return 1.0
    words = lambda text: {w for w in re.findall(r"\w{3,}", text.lower()) if w not in STOP}
    mine = words(f"{new['name']} {new['what']}")
    return len(mine & words(f"{stored['name']} {stored['description']} {stored['how']}")) / max(1, len(mine))


def assign_repositories(found: list[dict], text: str) -> None:
    """Gives each find the repository that the caption names for it. Claude leaves such addresses out now and then."""
    words = lambda s: {w for w in re.findall(r"\w{4,}", s.lower()) if w not in STOP}
    pairs = []
    for url, sentence in links.repositories(text)[:8]:
        own, near = norm_name(url.split("github.com/")[1]), words(sentence)
        for new in found:
            name = norm_name(re.sub(r"\(.*?\)", "", new["name"]))
            score = 100 * (len(name) >= 4 and name in own) + 50 * (len(name) >= 4 and name in norm_name(sentence)) + len(near & words(new["what"]))
            if score >= 2:
                pairs.append((score, url, new))
    taken = set()
    for _, url, new in sorted(pairs, key=lambda p: -p[0]):
        if url in taken or "repo" in new:
            continue
        facts = verify.github(url)
        if facts.get("exists"):
            taken.add(url)
            new["repo"], new["facts"] = url, facts
            new["links"] = list(dict.fromkeys([url, *new["links"]]))


def other_project(new: dict, stored: dict) -> bool:
    """Both name their repository, and it is not the same one."""
    keys = {k for k in map(links.project_key, new["links"]) if k and k.startswith("repo:")}
    return bool(keys and stored["repo_url"]) and links.project_key(stored["repo_url"]) not in keys


def findable(new: dict) -> bool:
    """Whether looking it up can bring something new. A general technique or concept without an address costs as much as a
    project and only confirms what the video said."""
    return bool(new["links"]) or (bool(new["named"] or new["clues"]) and (not brain.GENERAL.search(new["kind"]) or bool(brain.OWN_KIND.search(new["kind"]))))


def look_up(chosen: list[tuple[int, dict]], pages: dict[str, str], avoid: list[str]) -> dict[int, str]:
    """What this PC finds out by itself: GitHub's facts and the README, or the start of the site. Costs no tokens, and what is
    found here Claude need not search for. Such a page counts as opened."""
    out = {}
    for index, new in chosen:
        addresses = [url if "://" in url else f"https://{url}" for url in new["links"]]
        if new["named"] and not addresses and not brain.OWN_KIND.search(new["kind"]):
            addresses = [url for url in [verify.find_repository(new["name"], f"{new['what']} {new['evidence']}")] if url]
        for url in addresses[:3]:
            if verify.within(verify.site(url), avoid):
                continue
            facts = verify.github(url)
            if facts.get("exists"):
                pages[url] = ""
                out[index] = f"{url}\n{json.dumps(facts, ensure_ascii=False)}\nIts README begins:\n{verify.readme(url, new['name'])}"
            elif not facts:
                text, pages[url] = verify.page(url)
                if len(text) >= 200:
                    out[index] = f"{url}\nThe page begins:\n{text}"
            if index in out:
                break
    return out


def confirm(results: dict[int, dict], pages: dict[str, str], avoid: list[str]) -> None:
    """Opens the address Claude found in a search and looks for the name on it, so Claude need not read the page."""
    for r in results.values():
        for url in dict.fromkeys(u for u in (r["repo_url"], r["official_url"]) if u):
            if url in pages or verify.within(verify.site(url), avoid):
                continue
            text, why = verify.page(url, 200_000)
            if why:
                pages[url] = why
            elif norm_name(r["name"]) in norm_name(text):
                pages[url] = ""


def config_temp() -> Path:
    return Path(tempfile.gettempdir())


def distinct(pictures: list[tuple[float, Image.Image]], most: int = 72) -> list[tuple[float, Image.Image]]:
    """Preview pictures that look different from all earlier ones. Returning camera angles drop out."""
    chosen: list[tuple[float, Image.Image, object]] = []
    limit = 0.06
    small = [(t, p, watch.thumb(p)) for t, p in pictures]
    while True:
        chosen = []
        for t, picture, tiny in small:
            if all(watch.difference(tiny, other)[0] >= limit for _, _, other in chosen):
                chosen.append((t, picture, tiny))
        if len(chosen) <= most:
            return [(t, p) for t, p, _ in chosen]
        limit *= 1.25


def matching(video, times: list[float], previews: list[tuple[float, Image.Image]]) -> list[tuple[float, float, Image.Image]]:
    """Sharp frames that show what the chosen preview showed, as (wanted time, real time, picture). A preview can
    come from a slightly different moment than its label, so a frame that looks different is looked for nearby."""
    step = previews[1][0] - previews[0][0] if len(previews) > 1 else 0.0
    end = video.meta.duration or 1e9
    out = []
    for wanted, image in sources.frames_at(video, times):
        expected = watch.thumb(min(previews, key=lambda p: abs(p[0] - wanted))[1])
        apart = lambda picture: watch.difference(watch.thumb(picture), expected)[0]
        best = (apart(image), wanted, image)
        if best[0] > 0.1 and step:
            near = [wanted + step * k for k in (-1, -0.5, 0.5, 1) if 0 <= wanted + step * k < end - 0.5]
            try:
                best = min([best, *((apart(p), t, p) for t, p in sources.frames_at(video, near))], key=lambda b: b[0])
            except (Unavailable, OSError, ValueError) as error:
                log.warning("Nearby frames failed: %s", error)
        out.append((wanted, best[1], best[2]))
    return sorted(out, key=lambda f: f[1])


def check_links(results: dict[int, dict], avoid: list[str] = (), pages: dict[str, str] | None = None) -> list[str]:
    """Removes links that do not exist or are not safe, and lowers the certainty of what they supported.
    Returns the sites found to be blocked."""
    same = lambda url: re.sub(r"^https?://(www\.)?|[#?].*$|/+$", "", url).lower().rstrip("/")
    opened = {same(url) for url, why in (pages or {}).items() if not why} if pages is not None else None
    failed = {url: why for url, why in (pages or {}).items() if why and not verify.within(verify.site(url), verify.KNOWN)}
    every = []
    for r in results.values():
        every += [r["official_url"], r["repo_url"], r["docs_url"], *(f["source"] for f in r["findings"]), *(a["url"] for a in r["alternatives"])]
    cut = {verify.site(url) for url, why in failed.items() if verify.CUT.search(why)}
    status = verify.check_all(every, [*avoid, *cut])
    tried = [s for url, s in status.items() if not verify.within(verify.site(url), [*avoid, *cut])]
    if len(tried) > 1 and all(s in ("blocked", "unreachable") for s in tried):
        cut = set()              # Nothing at all could be opened: that is the internet connection, not one bad site.
        status = {url: "unreachable" if s == "blocked" and not verify.within(verify.site(url), avoid) else s
                  for url, s in status.items()}
    else:
        cut |= {verify.site(url) for url, s in status.items() if s == "blocked"}
    unsafe = sorted({*avoid, *cut} - {""})
    for r in results.values():
        r["warning"] = ""
        remove_site(r, unsafe)
        facts = verify.github(r["repo_url"])
        if facts.get("exists") is False:
            status[r["repo_url"]] = "missing"
        r["repo_facts"] = facts if facts.get("exists") else {}
        gone = ("missing", "blocked")
        lost = [k for k in ("official_url", "repo_url", "docs_url") if status.get(r[k]) in gone]
        for key in lost:
            r[key] = ""
        if r["identification"] == "verified" and not (r["official_url"] or r["repo_url"] or r["docs_url"]
                                                      or any(status.get(f["source"]) == "ok" for f in r["findings"])):
            r["identification"] = "possible"
            r["identification_reason"] += " No link that supports this could be opened."
        for f in r["findings"]:
            if f["source"] and status.get(f["source"]) in gone:
                f["source"] = ""
            if f["label"] == "verified" and not f["source"]:
                f["label"] = "claim"
            # Claude read about it in a search result only, which proves less than the page itself.
            if opened is not None and f["label"] == "verified" and same(f["source"]) not in opened:
                f["label"] = "search"
        proof = [r["official_url"], r["repo_url"], r["docs_url"], *(f["source"] for f in r["findings"])]
        if opened is not None and r["identification"] == "verified" and not r["repo_facts"] and not any(u and same(u) in opened for u in proof):
            r["identification"] = "possible"
            r["identification_reason"] += " Judged from search results only; no page about it was opened."
        # An alternative is a recommendation, so its site must at least have answered.
        r["alternatives"] = [{**a, "url": a["url"] if status.get(a["url"]) in ("ok", "unconfirmed") else ""} for a in r["alternatives"]]
        used = [r["official_url"], r["repo_url"], r["docs_url"], *(f["source"] for f in r["findings"])]
        r["sources"] = {u: status[u] for u in used if u}
    cut -= set(avoid)
    return sorted(s for s in cut if not verify.within(s, cut - {s}))


def remove_site(row: dict, sites: list[str]) -> bool:
    """Takes every link to these sites out of a discovery and puts a warning in their place."""
    met = set()

    def bad(url: str) -> bool:
        hit = verify.within(verify.site(url), sites) if url else ""
        met.update([hit] if hit else [])
        return bool(hit)

    for key in ("official_url", "repo_url", "docs_url"):
        if bad(row[key]):
            row[key] = ""
            if row["identification"] == "verified":
                row["identification"] = "possible"
            if row["decision"] == "use":
                row["decision"] = "watch"
    for finding in row["findings"] or []:
        if bad(finding["source"]):
            finding["source"] = ""
            finding["label"] = "claim" if finding["label"] == "verified" else finding["label"]
    row["alternatives"] = [a for a in row["alternatives"] or [] if not bad(a["url"])]
    if row.get("deeper"):
        row["deeper"]["sources"] = [u for u in row["deeper"]["sources"] if not bad(u)]
        for key in ("danger", "proof", "simpler"):
            row["deeper"][key] = unlink(row["deeper"][key], sites)
    for key in ("identification_reason", "description", "why", "how", "pricing", "decision_reason"):
        row[key] = unlink(row[key], sites)
    for part in [*(row["findings"] or []), *(row["checks"] or [])]:
        for key in ("text", "answer"):
            if key in part:
                part[key] = unlink(part[key], sites)
    for name in sorted(met):
        if f"{name}:" not in row["warning"]:
            row["warning"] = (row["warning"] + f" {name}: the connection was cut off, the way a virus scanner does it with a dangerous page. "
                              "The link was removed and the site is not opened again. Better not to visit it.").strip()
    return bool(met)


def unlink(text: str, sites: list[str]) -> str:
    """An address of an unsafe site stays readable but is no longer a link."""
    return re.sub(r"https?://([^\s/)\]<>\"']+)", lambda m: m[1] if verify.within(verify.site(m[0]), sites) else m[0], text or "")


def avoid_site(config: Config, library: Library, address: str) -> int:
    """Never open this site again, and take it out of results that are already stored."""
    host, changed = verify.site(address), 0
    if "." not in host:
        raise ValueError("This is not the address of a site.")
    with library.write() as db:
        library.avoid([host])
        db.executemany("DELETE FROM sources WHERE id = ?", [(s["id"],) for s in library.all("SELECT id, url FROM sources")
                                                             if verify.within(verify.site(s["url"]), [host])])
        items = set()
        for row in library.all("SELECT * FROM discoveries"):
            old = json.dumps(row, sort_keys=True)
            remove_site(row, [host])
            if json.dumps(row, sort_keys=True) != old:
                changed += 1
                library.update("discoveries", row["id"], **{k: row[k] for k in (
                    "official_url", "repo_url", "docs_url", "identification", "identification_reason", "decision", "decision_reason", "description",
                    "why", "how", "pricing", "findings", "checks", "alternatives", "deeper", "warning")})
                items |= {i["item_id"] for i in library.all("SELECT item_id FROM item_discoveries WHERE discovery_id = ?", row["id"])}
        for item in library.all("SELECT id, summary FROM items WHERE summary LIKE ?", f"%{host}%"):
            summary = unlink(item["summary"], [host])
            if summary != item["summary"]:
                library.update("items", item["id"], summary=summary)
                items.add(item["id"])
        files.rewrite(config.root, library, items)
    return changed


def verdict(draft: dict, discoveries: list[dict]) -> tuple[bool, str]:
    """An item goes to Skipped when there is nothing in it to keep."""
    if not draft["useful"]:
        return True, draft["useful_reason"]
    if any(d["researched"] for d in discoveries) and all(d["decision"] == "skip" for d in discoveries):
        return True, " ".join(f"{d['name']}: {d['decision_reason']}" if len(discoveries) > 1 else d["decision_reason"] for d in discoveries)
    return False, ""
