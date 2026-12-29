"""Recognises on this PC whether a picture shows something worth a screenshot: a diagram, chart, app, website, code or table.
A person talking, subtitles and text lists do not count. It uses CLIP, a small model that compares a picture with descriptions."""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from .config import APP_DIR

REPO, FILE = "Xenova/clip-vit-base-patch32", "onnx/vision_model_quantized.onnx"
VERSION = "6b7c523703ae26e39be4b03774966f8571c7f523"
MODELS = APP_DIR / "models" / "visual"
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)


@dataclass
class Sight:
    graphic: bool        # worth a screenshot
    person: bool         # nothing but someone in front of the camera
    share: float         # 0 to 1, how much it looks like a graphic


def download() -> Path:
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(REPO, FILE, revision=VERSION, local_dir=MODELS))


def _parts(image: Image.Image) -> list[Image.Image]:
    """The whole picture and three squares of it, because a chart often fills only the upper half above the speaker."""
    w, h = image.size
    side = min(w, h)
    if h > w:
        return [image, *(image.crop((0, y, side, y + side)) for y in (0, (h - side) // 2, h - side))]
    return [image, *(image.crop((x, 0, x + side, side)) for x in (0, (w - side) // 2, w - side))]


def _details(image: Image.Image) -> list[Image.Image]:
    """Smaller overlapping squares, for an example card that covers only a little of someone talking."""
    w, h = image.size
    side = round(min(w, h) * 0.6)
    along = lambda length, count: np.linspace(0, length - side, count).astype(int).tolist()
    return [image.crop((x, y, x + side, y + side)) for y in along(h, 4 if h > w else 2) for x in along(w, 3 if h > w else 4)]


def without_text(image: Image.Image, boxes) -> Image.Image:
    """The picture as it would be without the words on it. A list over a speaker turns into a speaker, a chart stays a chart."""
    import cv2
    pixels = np.asarray(image.convert("RGB"))
    scale = min(1.0, 480 / max(pixels.shape[:2]))
    small = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    mask = np.zeros(small.shape[:2], np.uint8)
    for box in boxes:
        cv2.fillPoly(mask, [np.round(np.asarray(box, np.float32) * scale).astype(np.int32)], 255)
    return Image.fromarray(cv2.inpaint(small, cv2.dilate(mask, np.ones((5, 5), np.uint8)), 3, cv2.INPAINT_TELEA))


class Eye:
    """Loaded only when needed. Without the model, only pictures full of text count as graphics."""
    def __init__(self):
        self._session = self._words = None
        self._missing = False

    def _load(self) -> bool:
        if self._session is None and not self._missing:
            path = MODELS / FILE
            if not path.is_file():
                self._missing = True
                return False
            import onnxruntime
            options = onnxruntime.SessionOptions()
            options.log_severity_level = 3
            self._session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
            self._input = self._session.get_inputs()[0].name
            self._output = next(o.name for o in self._session.get_outputs() if len(o.shape) == 2 and o.shape[-1] == 512)
            # The descriptions pictures are compared with, already turned into numbers: graphics first, then everything else.
            stored = json.loads(Path(__file__).with_name("visual.json").read_text(encoding="utf-8"))
            words = np.frombuffer(base64.b64decode(stored["numbers"]), np.int8).reshape(-1, 512).astype(np.float32)
            self._words = words / np.linalg.norm(words, axis=1, keepdims=True)
            self._graphics, self._people = stored["graphics"], {i for i, d in enumerate(stored["descriptions"]) if d in stored["people"]}
        return self._session is not None

    def _compare(self, pictures: list[Image.Image]) -> np.ndarray:
        """For each picture how well each description fits; every row adds up to 1."""
        ready = [((np.asarray(p.convert("RGB").resize((224, 224), Image.BICUBIC), np.float32) / 255 - MEAN) / STD).transpose(2, 0, 1) for p in pictures]
        found = self._session.run([self._output], {self._input: np.stack(ready)})[0]
        fit = found / np.linalg.norm(found, axis=1, keepdims=True) @ self._words.T * 100
        fit = np.exp(fit - fit.max(1, keepdims=True))
        return fit / fit.sum(1, keepdims=True)

    def share(self, image: Image.Image) -> float:
        """A quick estimate for small previews, without looking at text separately."""
        return float(self._compare(_parts(image))[:, :self._graphics].sum(1).max()) if self._load() else 1.0

    def __call__(self, image: Image.Image, boxes=()) -> Sight:
        if not self._load():
            return Sight(len(boxes) >= 12, False, 0.5)
        fit = self._compare(_parts(image))
        graphic = lambda rows: float(rows[:, :self._graphics].sum(1).max())
        share = graphic(fit)
        person = share < 0.3 and all(int(k) in self._people for k in fit.argmax(1))
        if len(boxes) >= 18 and share >= 0.9:
            return Sight(True, False, share)         # code, a table or a page full of text
        bare = without_text(image, boxes) if len(boxes) else image
        if share >= 0.75 and (rest := graphic(self._compare(_parts(bare))) if len(boxes) else share) >= 0.4:
            return Sight(True, False, rest)
        close = graphic(self._compare(_details(image)))
        if close >= 0.9 and (rest := graphic(self._compare(_details(bare))) if len(boxes) else close) >= 0.55:
            return Sight(True, False, rest)
        return Sight(False, person, min(share, 0.5))
