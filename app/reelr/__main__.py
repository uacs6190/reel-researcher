"""python -m reelr [run | setup | avoid SITE | allow SITE | deeper NUMBER]"""
from __future__ import annotations

import json
import logging
import logging.handlers
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

from . import claude, config as settings


def _tailscale() -> str | None:
    installed = Path(r"C:\Program Files\Tailscale\tailscale.exe")
    return shutil.which("tailscale") or (str(installed) if installed.exists() else None)


def setup() -> int:
    config, problems = settings.load(), []
    print("Speech recognition: downloading the model once (about 500 MB)...")
    try:
        from faster_whisper import WhisperModel
        WhisperModel(config.whisper_model, device="cpu", compute_type="int8", download_root=str(settings.APP_DIR / "models"))
        print("  ready")
    except Exception as error:
        problems.append(f"The speech model could not be loaded: {error}")
    print("Picture recognition: downloading the model once (about 90 MB)...")
    try:
        from . import visual
        visual.download()
        print("  ready")
    except Exception as error:
        problems.append(f"The picture model could not be loaded: {error}")
    print("Claude Code: asking one short question...")
    try:
        claude.ask("check", "Answer briefly.", "Say ok.", {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]},
                   config.small_model, claude.Usage(), timeout=120)
        print("  ready")
    except claude.ClaudeError as error:
        problems.append(str(error))
    print("Phone connection...")
    program = _tailscale()
    if not program:
        problems.append("Tailscale is not installed. Get it from https://tailscale.com/download on this PC and on your phone, sign in with the "
                        "same account on both, then run setup.cmd again.")
    else:
        address = subprocess.run([program, "ip", "-4"], capture_output=True, text=True).stdout.strip().splitlines()
        if not address or not re.fullmatch(r"100(\.\d+){3}", address[0]):
            problems.append("Tailscale is installed but not signed in. Open it, sign in, then run setup.cmd again.")
        else:
            config.phone_address = address[0]
            settings.save(config)
            # Only devices in the user's own Tailscale network reach this port.
            done = subprocess.run([program, "serve", "--bg", f"--tcp={config.phone_port}", f"tcp://127.0.0.1:{config.phone_port}"],
                                  capture_output=True, text=True, timeout=60)
            if done.returncode:
                problems.append(f"Tailscale could not open the connection for the phone: {(done.stderr or done.stdout).strip()[:300]}")
            else:
                print(f"  ready at {address[0]}")
    for problem in problems:
        print(f"\nSTILL TO DO: {problem}")
    print("\nEverything is ready." if not problems else "\nThe rest is ready. You can run setup.cmd again at any time.")
    return 1 if problems else 0


def run() -> int:
    from .db import Library
    from .server import App, serve
    from .worker import Worker
    config = settings.load()
    handler = logging.handlers.RotatingFileHandler(settings.APP_DIR / "reelr.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{config.page_port}/api/state", timeout=2):
            return 0        # already running
    except OSError:
        pass
    library = Library(config.db_path)
    worker = Worker(config, library)
    serve(App(config, library, worker))
    worker.start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        worker.stop()
    return 0


def avoid(address: str) -> int:
    """Take a site out of all results and never open it again. "allow" only lifts the ban for future videos."""
    from .db import Library
    from .worker import avoid_site
    config = settings.load()
    library = Library(config.db_path)
    print(f"{avoid_site(config, library, address)} stored results changed.")
    library.close()
    return 0


def allow(address: str) -> int:
    from .db import Library
    from .verify import site
    library = Library(settings.load().db_path)
    with library.write() as db:
        print("Allowed again." if db.execute("DELETE FROM avoided WHERE site = ?", (site(address),)).rowcount else "This site was not on the list.")
    library.close()
    return 0


def look_deeper(number: str) -> int:
    """The deeper look at one find, by the number in its address on the page. Stop the program first."""
    from . import deeper
    from .db import Library
    config = settings.load()
    library = Library(config.db_path)
    row = library.one("SELECT * FROM discoveries WHERE id = ?", int(number))
    print(json.dumps(deeper.run(config, library, row), ensure_ascii=False, indent=1) if row else "There is no find with this number.")
    library.close()
    return 0 if row else 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "deeper" and sys.argv[2].isdigit():
        sys.exit(look_deeper(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] in ("avoid", "allow"):
        sys.exit({"avoid": avoid, "allow": allow}[sys.argv[1]](sys.argv[2]))
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    sys.exit({"run": run, "setup": setup}.get(command, run)())
