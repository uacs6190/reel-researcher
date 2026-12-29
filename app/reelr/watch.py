"""Watching a video locally. There is no timer: when the scene, the text or an interface changes, or the speaker
points at something, the picture is looked at, and kept only if it explains something itself. Cut detection by local spikes is adapted from Claude Eyes (MIT,
Moritz Kremb); the pointing phrases with a short wait are an idea from Clipy."""
from __future__ import annotations

import difflib
import io
import math
import re
from dataclasses import dataclass, field
from statistics import median

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .visual import Eye

SCAN_SIDE = 384        # long side of the small picture used for scanning
SCAN_FPS = 15          # enough to notice short changes; nothing is saved at this rate
TILE = 16
KEEP_SIDE = 1280       # long side of a saved frame
TITLE = re.compile(r"\s*\d{1,2}[.)]\s*[^\W\d]")      # "7. Use blue paint"
CUES = re.compile(
    r"\b(look at (this|that|the)|look here|as you can see|you can see|right here|over here|this (website|site|tool|app|page|repo|chart|"
    r"graph|diagram|screen|dashboard|button|prompt|setup|pattern|line|indicator)|on (the|my|your) screen|shown here|"
    r"let me show|i'?ll show you|here'?s (the|what|how)|check this out|watch this|click (on )?(this|here)|link in)\b", re.I)


@dataclass
class Frame:
    t: float
    image: Image.Image
    reasons: list[str]
    text: list[str] = field(default_factory=list)
    thumb: np.ndarray | None = None
    keep: bool = True               # False: only shown to Claude because the reel has hardly any words, not stored

    def jpeg(self, quality: int = 72) -> bytes:
        out = io.BytesIO()
        self.image.save(out, "JPEG", quality=quality)
        return out.getvalue()


def clock(t: float) -> str:
    t = max(0, t)
    whole = int(t)
    if whole >= 3600:
        return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"
    return f"{whole // 60}:{t % 60:04.1f}"


def fit(image: Image.Image, side: int) -> Image.Image:
    scale = side / max(image.size)
    if scale >= 1:
        return image
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)


# ---------------------------------------------------------------- scanning

@dataclass
class Scan:
    times: np.ndarray      # seconds of each scanned picture
    change: np.ndarray     # how much the whole picture changed since the one before, 0 to 1
    light: np.ndarray      # brightness per tile
    edges: np.ndarray      # amount of fine detail per tile; letters add a lot of it
    duration: float


def scan(path: str) -> Scan:
    times, change, light, edges = [], [], [], []
    before = None
    with av.open(path) as media:
        stream = media.streams.video[0]
        stream.cctx.thread_type = "AUTO"
        scale = min(1.0, SCAN_SIDE / max(stream.cctx.width, stream.cctx.height))
        w, h = (max(TILE * 2, round(side * scale) // TILE * TILE) for side in (stream.cctx.width, stream.cctx.height))
        last = -1.0
        for picture in media.decode(stream):
            t = picture.time
            if t is None or t - last < 1 / SCAN_FPS - 0.004:
                continue
            last = t
            gray = picture.reformat(width=w, height=h, format="gray").to_ndarray().astype(np.int16)
            detail = np.zeros_like(gray)
            detail[:, 1:] = np.abs(np.diff(gray, axis=1))
            detail[1:, :] += np.abs(np.diff(gray, axis=0))
            tiles = (h // TILE, TILE, w // TILE, TILE)
            times.append(t)
            change.append(0.0 if before is None else float(np.abs(gray - before).mean()) / 255)
            light.append(gray.reshape(tiles).mean((1, 3)) / 255)
            edges.append(detail.reshape(tiles).mean((1, 3)) / 255)
            before = gray
    if not times:
        raise ValueError("The video has no readable pictures")
    step = times[-1] - times[-2] if len(times) > 1 else 0
    return Scan(np.array(times), np.array(change), np.array(light, np.float32), np.array(edges, np.float32), times[-1] + step)


def find_cuts(s: Scan, hard: float = 0.18, soft: float = 0.025, spike: float = 5.0, window: float = 0.4) -> list[int]:
    """A cut is a big change, or a sudden one compared with the moments around it."""
    w = max(3, round(SCAN_FPS * window))
    values, cuts = s.change.tolist(), []
    for i, score in enumerate(values):
        if i == 0 or score < soft:
            continue
        near = values[max(1, i - w):i] + values[i + 1:i + w + 1]
        sudden = near and score >= max(near) and score >= spike * max(median(near), 0.003)
        if (score >= hard and score >= max(near, default=0)) or sudden:
            if not cuts or s.times[i] - s.times[cuts[-1]] >= 0.2:
                cuts.append(i)
    return cuts


def find_local_changes(s: Scan, cuts: list[int], detail: float = 0.022, brightness: float = 0.07) -> list[int]:
    """Moments where a small part of the picture changes and stays changed: new text, menus, results."""
    n, w = len(s.times), max(3, round(SCAN_FPS * 0.3))
    if n < 2 * w:
        return []
    score = np.zeros(n)
    borders = [0, *cuts, n]
    for a, b in zip(borders, borders[1:]):
        for i in range(a + w, b - w + 1):
            before, after = slice(i - w, i), slice(i, i + w)
            d_edges = np.abs(np.median(s.edges[after], 0) - np.median(s.edges[before], 0)).max() / detail
            d_light = np.abs(np.median(s.light[after], 0) - np.median(s.light[before], 0)).max() / brightness
            score[i] = max(d_edges, d_light)
    found, gap = [], round(SCAN_FPS * 0.35)
    for i in np.flatnonzero(score >= 1):
        if score[i] >= score[max(0, i - gap):i + gap + 1].max():
            if not found or i - found[-1] > gap:
                found.append(int(i))
    return found


def settle(s: Scan, start: int, stop: int, longest: float = 1.0) -> float:
    """The first calm moment after a change, so animations and blur are not captured."""
    first = min(start + 2, stop - 1)
    last = min(stop - 1, first + round(SCAN_FPS * longest))
    if first >= last:
        return float(s.times[max(start, min(first, stop - 1))])
    calm = [max(s.change[i], s.change[min(i + 1, len(s.change) - 1)]) for i in range(first, last + 1)]
    limit = max(0.004, min(calm) * 1.5)
    return float(s.times[first + next(k for k, value in enumerate(calm) if value <= limit)])


def finished(s: Scan, start: int, stop: int) -> float:
    """The calmest moment shortly before the next change, when an example or list is complete."""
    last = max(start, stop - 3)
    first = max(min(start + 2, last), last - round(SCAN_FPS * 0.5))
    return float(s.times[min(range(first, last + 1), key=lambda i: (round(float(s.change[i]), 3), -i))])


def cue_times(words: list[dict]) -> list[tuple[float, str]]:
    """When the speaker points at something. `words` holds {t, end, text} per word or per segment."""
    text, spans = "", []
    for word in words:
        spans.append((len(text), word))
        text += word["text"].strip() + " "
    cues = []
    for match in CUES.finditer(text):
        word = next(w for start, w in reversed(spans) if start < match.end())
        t = word.get("end", word["t"])
        if not cues or t - cues[-1][0] > 1.5:
            cues.append((t, match.group(0)))
    return cues


def moments(s: Scan, words: list[dict]) -> list[tuple[float, str]]:
    """Every moment worth a look, with the reason."""
    cuts, total = find_cuts(s), len(s.times)
    changes = [(0, "start"), *((i, "scene") for i in cuts)]
    for i in find_local_changes(s, cuts):
        start, stop = max(b for b in [0, *cuts] if b <= i), next(b for b in [*cuts, total] if b > i)
        around = [*s.change[max(start + 1, i - 6):max(start + 1, i - 1)], *s.change[i + 4:min(i + 10, stop)]]
        calm = bool(around) and float(np.median(around)) < 0.003
        changes.append((i, "calm change" if calm else "change"))
    changes.sort()
    found = []
    for (i, reason), stop in zip(changes, [*(i for i, _ in changes[1:]), total]):
        found.append((finished(s, i, stop), reason))
    borders = [*cuts, total]
    for t, phrase in cue_times(words):
        at = int(np.searchsorted(s.times, min(t + 1.2, s.times[-1])))
        at = min(at, len(s.times) - 1)
        stop = next(b for b in borders if b > at)
        found.append((settle(s, at, stop, 0.6), f"speaker: “{phrase}”"))
    found.sort()
    return found


# ---------------------------------------------------------------- frames

def grab(path: str, times: list[float], options: dict | None = None) -> list[tuple[float, Image.Image]]:
    """Exact frames at the given times. Works on a file and on an online stream, where only the
    part around each moment is transferred."""
    out = []
    with av.open(path, options=options or {}, timeout=60) as media:
        stream = media.streams.video[0]
        stream.cctx.thread_type = "AUTO"
        ahead: tuple[float, object] | None = None
        for t in sorted(set(times)):
            if ahead is None or not 0 <= t - ahead[0] < 1.0:
                media.seek(max(0, int(t / stream.time_base)), stream=stream, backward=True)
            best = ahead[1] if ahead and ahead[0] <= t + 0.01 else None
            for again in (False, True):
                if again:       # near the end the decoder may already be finished, so go back once
                    media.seek(max(0, int(t / stream.time_base)), stream=stream, backward=True)
                try:
                    for picture in media.decode(stream):
                        if picture.time is None:
                            continue
                        ahead = (picture.time, picture)
                        best = picture if best is None or picture.time <= t + 0.01 else best
                        if picture.time >= t - 0.01:
                            break
                    break
                except av.error.EOFError:
                    continue
            if best is not None:
                out.append((t, best.to_image()))
    return out


def thumb(image: Image.Image) -> np.ndarray:
    size = (36, 64) if image.height >= image.width else (64, 36)
    return np.asarray(image.convert("RGB").resize(size, Image.BOX), np.float32) / 255


def difference(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """Average difference, and the share of the picture that clearly differs."""
    if a.shape != b.shape:
        return 1.0, 1.0
    d = np.abs(a - b).mean(2)
    return float(d.mean()), float((d > 0.07).mean())


# ---------------------------------------------------------------- text on screen

class Reader:
    """RapidOCR, loaded only when needed."""
    def __init__(self):
        self._engine = None

    def __call__(self, image: Image.Image) -> list[str]:
        return self.read(image)[0]

    def read(self, image: Image.Image) -> tuple[list[str], list]:
        """The lines from top to bottom, and where all text is in the picture."""
        if self._engine is None:
            import logging
            from rapidocr import RapidOCR
            self._engine = RapidOCR(params={"Global.log_level": "error"})
            logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        small = fit(image, 1280)
        result = self._engine(np.asarray(small.convert("RGB"))[:, :, ::-1])
        if result.boxes is None:
            return [], []
        rows = [(float(min(p[1] for p in box)), text) for box, text, sure in zip(result.boxes, result.txts, result.scores) if sure >= 0.75]
        return [text.strip() for _, text in sorted(rows) if text.strip()], [np.asarray(box, np.float32) * image.width / small.width for box in result.boxes]


def words_of(text: str) -> list[str]:
    return re.findall(r"[^\W_]{2,}", text.lower())


class SeenText:
    """Words already seen. Text recognition reads small print a little differently each time, so
    near matches count as seen, and short numbers, such as list numbers, are ignored."""
    def __init__(self, lines: list[str] = ()):
        self.words: set[str] = set()
        self.digits = ""
        self.add(lines)

    def add(self, lines: list[str]) -> None:
        for word in (w for line in lines for w in words_of(line)):
            self.words.add(word)
            if word.isdigit():
                self.digits += word

    def has(self, word: str) -> bool:
        if word in self.words or (word.isdigit() and (len(word) <= 2 or word in self.digits)):
            return True
        return len(word) >= 5 and bool(difflib.get_close_matches(word, [w for w in self.words if abs(len(w) - len(word)) <= 1], 1, 0.8))

    def new(self, lines: list[str]) -> list[str]:
        return [w for w in dict.fromkeys(w for line in lines for w in words_of(line)) if not self.has(w)]


def same_page(a: list[str], b: list[str]) -> bool:
    """The same app, table or page again, even if it is scrolled, partly covered or shows newer numbers."""
    one, two = ({w for line in lines if not TITLE.match(line) for w in words_of(line) if not w.isdigit()} for lines in (a, b))
    return min(len(one), len(two)) >= 6 and len(one & two) >= 0.75 * min(len(one), len(two))


def without_subtitles(lines: list[str], spoken: set[str]) -> list[str]:
    """Drops lines that only repeat what is being said around that moment, and empty list numbers such as "3."."""
    said, kept = SeenText([" ".join(spoken)]), []
    for line in lines:
        words = words_of(line)
        if words and spoken and sum(w in spoken or (len(w) >= 5 and said.has(w)) for w in words) >= 0.7 * len(words):
            continue
        if not words and not re.search(r"[%$€£]\s*\d|\d\s*[%$€£]", line):
            continue
        kept.append(line)
    return kept


# ---------------------------------------------------------------- putting it together

def watch(path: str, words: list[dict], read: Reader, eye: Eye, limit: int, silent: bool = False) -> tuple[list[Frame], list[dict], float]:
    """The frames that explain something, all text seen on screen, and the length of the video."""
    s = scan(path)
    reasons: dict[float, list[str]] = {}
    for t, reason in moments(s, words):
        near = next((k for k in reasons if abs(k - t) < 0.12), t)
        reasons.setdefault(near, [])
        if reason not in reasons[near]:
            reasons[near].append(reason)
    return *choose(((t, image, reasons[t]) for t, image in grab(path, list(reasons))), words, read, eye, limit, silent), s.duration


def length(path: str) -> float:
    with av.open(path) as media:
        return media.duration / av.time_base if media.duration else 0.0


def numbered_titles(path: str, duration: float, read: Reader, looks: int = 10) -> int:
    """How many different numbered titles ("7. Use blue paint") a few glances at a reel find. Such a list shows an example
    for each point, which the speech alone does not tell."""
    times = [duration * (i + 0.5) / looks for i in range(looks)] if duration else []
    return len({int(re.match(r"\s*(\d+)", line)[1]) for _, picture in grab(path, times) for line in read(picture) if TITLE.match(line)})


def builds_on(a: Frame, b: Frame) -> bool:
    """Whether b is the same graphic as a with more in it: what changed was empty background before."""
    first, second = (np.asarray(f.image.convert("RGB").resize((72, 128) if f.image.height >= f.image.width else (128, 72), Image.BOX), np.float32) / 255 for f in (a, b))
    if first.shape != second.shape:
        return False
    colours, counts = np.unique((first.reshape(-1, 3) * 15.99).astype(int), axis=0, return_counts=True)
    empty = np.abs(first - (colours[counts.argmax()] + 0.5) / 16).max(2) < 0.09
    changed = np.abs(first - second).mean(2) > 0.07
    return bool(empty.mean() >= 0.25 and changed.any() and (changed & empty).sum() >= 0.6 * changed.sum()
                and (changed & ~empty).sum() <= 0.35 * (~empty).sum())


def same_words(a: Frame, b: Frame) -> bool:
    """The same text twice, for example first dim and then lit."""
    one, two = ({w for line in f.text for w in words_of(line) if not w.isdigit()} for f in (a, b))
    x, y = SeenText([" ".join(one)]), SeenText([" ".join(two)])
    return min(len(one), len(two)) >= 4 and sum(not y.has(w) for w in one) + sum(not x.has(w) for w in two) <= 1


def contrast(frame: Frame) -> float:
    return float(np.asarray(frame.image.convert("L").resize((90, 90)), np.float32).std())


def finished_only(frames: list[Frame]) -> list[Frame]:
    """Of a graphic that fills up or lights up step by step, only the finished one."""
    kept: list[Frame] = []
    for frame in frames:
        twin = next((f for f in kept if frame.t - f.t < 60 and same_words(f, frame)), None)
        if twin:
            if contrast(frame) >= contrast(twin) * 0.98:
                kept[kept.index(twin)] = frame
            continue
        if kept and frame.t - kept[-1].t < 15 and builds_on(kept[-1], frame):
            kept.pop()
        kept.append(frame)
    return sorted(kept, key=lambda f: f.t)


def choose(pictures, words: list[dict], read: Reader, eye: Eye, limit: int, silent: bool = False) -> tuple[list[Frame], list[dict]]:
    """Text on screen is always kept as text. A picture is kept only if it shows a diagram, chart, app, website, code or table.
    `silent`: a reel with hardly any words also gets its different scenes, for Claude only, because nothing else explains it."""
    kept: list[Frame] = []
    seen, titled, screen = SeenText(), SeenText(), []
    others: list[Frame] = []
    value: dict[int, float] = {}
    for t, image, why in pictures:
        small = thumb(image)
        if kept and difference(small, kept[-1].thumb)[0] < 0.004:
            # The same picture still counts if small text appeared, so compare the real pixels too.
            a, b = (np.asarray(fit(x, 640).convert("L"), np.int16) for x in (image, kept[-1].image))
            if a.shape == b.shape and (np.abs(a - b) > 40).mean() < 0.0004:
                continue
        lines, boxes = read.read(image)
        spoken = {w for word in words if t - 6 <= word["t"] <= t + 5 for w in words_of(word["text"])}
        own = without_subtitles(lines, spoken)
        fresh = seen.new(own)
        seen.add(own)
        # The title of a tip or step counts even while it is read out, because it shows where the next one begins.
        titles = [line for line in lines if TITLE.match(line) and len(words_of(line)) >= 2 and line not in own]
        begun = titled.new(titles)
        titled.add(titles)
        if (fresh and sum(len(w) for w in fresh) >= 4) or begun:
            screen.append({"t": round(t, 1), "text": " / ".join([line for line in lines if line in own or line in titles])})
        sight = eye(image, boxes)
        if not sight.graphic:
            if silent and len(others) < 8 and all(difference(small, f.thumb)[0] >= 0.1 for f in others):
                others.append(Frame(t, fit(image, KEEP_SIDE), ["scene"], own, small, keep=False))
            continue
        average, area = min((difference(small, f.thumb) for f in kept), default=(1.0, 1.0))
        said = next((r for r in why if r.startswith("speaker")), "")
        frame = Frame(t, fit(image, KEEP_SIDE), [r for r in ("graphic" + (": " + " ".join(fresh[:8]) if fresh else ""), said) if r], own, small)
        # A drawing, list or example that is being completed needs only its last state. When a large part changed, it is another one.
        # Without new words it is the same example a moment later, even if the speaker next to it moved.
        completes, worth = False, sight.share + min(sum(len(w) for w in fresh), 60) / 60 + min(average * 2, 0.5)
        moved = difference(small, kept[-1].thumb)[1] if kept else 1.0
        if kept and (t - kept[-1].t < 6 and moved < 0.08 or t - kept[-1].t < 2.5 and moved < 0.25 and len(fresh) < 2 and kept[-1].text):
            earlier, present = {w for line in kept[-1].text for w in words_of(line)}, SeenText(own)
            completes = sum(present.has(w) for w in earlier) >= 0.85 * len(earlier)
        if completes:
            worth = max(worth, value.pop(id(kept.pop())))
        elif kept and (len(fresh) < 2 and area < 0.04
                       or sum(not w.isdigit() for w in fresh) < 2 and any(same_page(own, f.text) for f in kept)):
            # Nothing new next to a picture that is already there, unless that one was still dim.
            twin = next((f for f in kept if t - f.t < 60 and same_words(f, frame) and contrast(frame) > contrast(f) * 1.1), None)
            if twin:
                value[id(frame)] = value.pop(id(twin))
                kept.remove(twin)
                kept.append(frame)
            continue
        kept.append(frame)
        value[id(frame)] = worth
    kept = finished_only(kept)
    if len(kept) > limit:
        # The clearest graphics with the most new information stay.
        kept = sorted(kept, key=lambda f: value[id(f)], reverse=True)[:limit]
    return sorted([*kept, *others], key=lambda f: f.t), screen


# ---------------------------------------------------------------- contact sheets

def _font(size: int):
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def sheets(pictures: list[tuple[str, Image.Image]], tile_w: int | None = None) -> list[bytes]:
    """Several labelled frames on one picture, which costs Claude far less than separate ones."""
    if not pictures:
        return []
    first = pictures[0][1]
    tall = first.height > first.width
    width = tile_w or (360 if tall else 500)
    columns = max(1, 1500 // width)
    height = round(width * first.height / first.width)
    rows = max(1, 1500 // height)
    font, out = _font(22), []
    for start in range(0, len(pictures), columns * rows):
        part = pictures[start:start + columns * rows]
        used_rows, used_columns = math.ceil(len(part) / columns), min(columns, len(part))
        sheet = Image.new("RGB", (used_columns * width, used_rows * height), (0, 0, 0))
        draw = ImageDraw.Draw(sheet)
        for i, (label, image) in enumerate(part):
            x, y = i % columns * width, i // columns * height
            small = image.convert("RGB")
            small.thumbnail((width - 4, height - 4))
            sheet.paste(small, (x + 2, y + 2))
            box = draw.textbbox((x + 8, y + 8), label, font=font)
            draw.rectangle((box[0] - 5, box[1] - 4, box[2] + 5, box[3] + 4), fill=(0, 0, 0))
            draw.text((x + 8, y + 8), label, font=font, fill=(255, 224, 80))
        data = io.BytesIO()
        sheet.save(data, "JPEG", quality=80)
        out.append(data.getvalue())
    return out
