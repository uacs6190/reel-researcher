"""Local speech recognition. The sound is read straight from the file or stream and kept in memory only."""
from __future__ import annotations

import av
import numpy as np

from .config import APP_DIR

RATE = 16000
CHUNK = 600          # seconds per part, so an hours-long video never sits in memory at once


def chunks(source: str, options: dict | None = None, seconds: int = CHUNK):
    """Yields (start time, samples) parts of the sound."""
    with av.open(source, options=options or {}, timeout=60) as media:
        if not media.streams.audio:
            return
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        parts, size, start = [], 0, 0.0
        def pieces():
            for frame in media.decode(media.streams.audio[0]):
                frame.pts = None
                yield from resampler.resample(frame)
            yield from resampler.resample(None)
        for piece in pieces():
            samples = piece.to_ndarray().reshape(-1)
            parts.append(samples)
            size += len(samples)
            if size >= seconds * RATE:
                yield start, np.concatenate(parts).astype(np.float32) / 32768
                start += size / RATE
                parts, size = [], 0
        if size:
            yield start, np.concatenate(parts).astype(np.float32) / 32768


class Listener:
    def __init__(self, model: str):
        self.name = model
        self._model = None

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self.name, device="cpu", compute_type="int8", download_root=str(APP_DIR / "models"))
        return self._model

    def __call__(self, source: str, options: dict | None = None) -> list[dict]:
        """Words with their times. Empty when there is no speech."""
        words = []
        for start, samples in chunks(source, options):
            if float(np.abs(samples).max(initial=0)) < 0.003:
                continue
            segments, _ = self._load().transcribe(samples, vad_filter=True, word_timestamps=True, beam_size=5,
                                                  condition_on_previous_text=False)
            for segment in segments:
                if segment.no_speech_prob > 0.8 and segment.avg_logprob < -1:
                    continue
                words += [{"t": round(start + w.start, 2), "end": round(start + w.end, 2), "text": w.word.strip()} for w in segment.words or []]
        return words


def lines(words: list[dict], longest: float = 8.0) -> list[dict]:
    """Joins words into readable lines with one time each."""
    out: list[dict] = []
    for word in words:
        last = out[-1] if out else None
        if last and word["t"] - last["t"] < longest and not last["text"].endswith((".", "?", "!")) and word["t"] - last["end"] < 1.5:
            last["text"] += " " + word["text"]
            last["end"] = word["end"]
        else:
            out.append({"t": round(word["t"], 1), "end": word["end"], "text": word["text"]})
    return [{"t": line["t"], "text": line["text"]} for line in out]
