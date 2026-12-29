"""The folders a person sees: one per category, one per item, plus Skipped."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from .watch import clock

SKIPPED = "Skipped"
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(name: str, longest: int = 70) -> str:
    """A name that works as a Windows folder."""
    clean = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)).strip(" .")
    clean = clean[:longest].rstrip(" .")
    if not clean or clean.lower().split(".")[0] in RESERVED:
        clean = f"{clean} item".strip()
    return clean


def category_name(wanted: str, existing: list[str]) -> str:
    """Reuses a folder that differs only in capitals or small wording."""
    clean = safe_name(wanted, 40)
    if clean.startswith("_") or clean.lower() in (SKIPPED.lower(), "item"):
        clean = "Other"
    simple = lambda s: re.sub(r"[^a-z0-9]", "", s.lower().replace("&", "and")).rstrip("s")
    return next((e for e in existing if simple(e) == simple(clean)), clean)


def item_folder(root: Path, category: str, day: str, title: str, current: Path | None = None) -> Path:
    base = root / category / f"{day} {safe_name(title)}"
    folder, number = base, 2
    while folder.exists() and folder != current:
        folder = base.with_name(f"{base.name} ({number})")
        number += 1
    return folder


def frame_name(t: float, taken: set[str]) -> str:
    name = f"{int(t) // 60:02d}m{t % 60:04.1f}s".replace(".", "-") + ".jpg"
    while name in taken:
        name = name.replace("s.jpg", "s+.jpg").replace("+", "x")
    taken.add(name)
    return name


def move(root: Path, folder: str, category: str) -> str:
    """Moves an item's folder to another category and returns the new relative path."""
    source = (root / folder).resolve()
    if root.resolve() not in source.parents:
        raise ValueError("Not a library folder")
    target, number = root / category / source.name, 2
    while target.exists():
        target = root / category / f"{source.name} ({number})"
        number += 1
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.exists():
        shutil.move(source, target)
        if not any(source.parent.iterdir()):
            source.parent.rmdir()
    return target.relative_to(root).as_posix()


LABELS = {"seen": "seen", "heard": "heard", "claim": "creator's claim", "inference": "AI's inference", "verified": "verified", "search": "from a search result"}
DECISIONS = {"use": "Worth trying", "watch": "Keep an eye on", "skip": "Skip", "": "Not researched"}


DEEPER = (("Danger", "danger"), ("Tested by others", "proof"), ("Simpler way", "simpler"))


def rewrite(root: Path, library, item_ids) -> None:
    """Writes summary.md again after something about its discoveries changed."""
    for item_id in item_ids:
        item = library.one("SELECT * FROM items WHERE id = ?", item_id)
        path = root / (item["folder"] or "") / "summary.md"
        if item["folder"] and path.is_file():
            found = library.all("SELECT d.* FROM discoveries d JOIN item_discoveries l ON l.discovery_id = d.id WHERE l.item_id = ? ORDER BY d.id", item_id)
            path.write_text(summary_markdown(item, found), encoding="utf-8")


def moment(kind: str, t: float) -> str:
    """A place in a video is a time, one in a post of pictures a slide."""
    return f"Slide {int(t)}" if kind == "post" else clock(t)


def summary_markdown(item: dict, discoveries: list[dict]) -> str:
    length = "Post" if item["kind"] == "post" else clock(item["duration"] or 0)
    out = [f"# {item['title']}", "",
           f"{item['author'] or 'Unknown creator'} · {length} · [original]({item['url']})" if item["url"]
           else f"Shared video file · {length}", ""]
    if item["skipped"]:
        out += [f"**Skipped:** {item['reason']}", ""]
    if item["notes"]:
        out += ["**Incomplete:** " + " ".join(item["notes"]), ""]
    out += [item["summary"], ""]
    if item["points"]:
        out += ["## Key statements", ""] + [f"- {moment(item['kind'], p['t'])} · *{LABELS.get(p['label'], p['label'])}* · {p['text']}" for p in item["points"]] + [""]
    for d in discoveries:
        out += [f"## {d['name']}", "", f"**{DECISIONS.get(d['decision'], d['decision'])}.** {d['decision_reason']}", ""]
        if d["warning"]:
            out += [f"**Warning.** {d['warning']}", ""]
        if d["researched"] and d["identification"] != "verified":
            out += [f"Identification: **{d['identification']}**. {d['identification_reason']}", ""]
        out += [d["description"], ""]
        if d.get("deeper"):
            out += [f"- {label}: {d['deeper'][key]}" for label, key in DEEPER if d["deeper"][key]]
            out += [f"- Read for this: {', '.join(d['deeper']['sources'])}"] if d["deeper"]["sources"] else []
        out += [f"- {label}: {d[key]}" for label, key in (("Price", "pricing"), ("Site", "official_url"), ("Repository", "repo_url")) if d[key]]
        out += [f"- *{LABELS.get(f['label'], f['label'])}*: {f['text']}" + (f" ([source]({f['source']}))" if f["source"] else "") for f in (d["findings"] or [])[:2]]
        out += [""]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"
