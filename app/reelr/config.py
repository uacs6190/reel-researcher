"""Settings and folders. Everything lives next to the program unless config.json says otherwise."""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR = Path(os.environ.get("REELR_HOME") or Path(__file__).resolve().parent.parent)
CONFIG_FILE = APP_DIR / "config.json"
START_CATEGORIES = ["AI projects", "Business ideas", "Trading"]


@dataclass
class Config:
    library: str = ""                 # the Research folder
    page_port: int = 8765             # the web page, this PC only
    phone_port: int = 8766            # the phone's door, needs the pairing code
    phone_address: str = ""           # filled in by setup (Tailscale address)
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    small_model: str = "haiku"        # comparing with what is stored
    main_model: str = "sonnet"        # understanding and research
    effort: str = "low"               # how long Claude thinks about a video: low, medium or high
    long_effort: str = "medium"       # the same for videos of ten minutes and more, where more can be mixed up
    research_effort: str = "low"      # and about its research
    whisper_model: str = "small"
    max_frames: int = 20              # safety limit for a single video
    keep_words_days: int = 0          # after this many days the words of a video are deleted, 0 keeps them
    max_research: int = 2             # discoveries researched per video
    deeper_for: list = field(default_factory=list)      # verdicts of the light check that get the deeper look: "use", "watch"

    @property
    def root(self) -> Path:
        return Path(self.library) if self.library else APP_DIR / "Research"

    @property
    def db_path(self) -> Path:
        return self.root / "library.db"

    @property
    def about_me(self) -> str:
        """Optional notes on what the user works on, so verdicts can be personal."""
        path = APP_DIR / "about-me.md"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return "\n".join(line for line in text.splitlines() if not line.startswith("<!--")).strip()


def load() -> Config:
    known = Config.__dataclass_fields__
    data = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    config = Config(**{k: v for k, v in data.items() if k in known})
    try:
        config.keep_words_days = min(max(int(config.keep_words_days), 0), 36500)
    except (TypeError, ValueError, OverflowError):
        config.keep_words_days = 0
    if not CONFIG_FILE.exists():
        save(config)
    config.root.mkdir(parents=True, exist_ok=True)
    return config


def save(config: Config) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(asdict(config), indent=2), encoding="utf-8")
