"""Runs Claude Code on this PC, so it uses the normal Claude plan. Each call is one closed question:
no commands, no file changes, no plugins, no settings of the user, and an answer in a fixed form."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile


class ClaudeError(Exception):
    pass


class BadAnswer(ClaudeError):
    pass


class NeedsLogin(ClaudeError):
    pass


class LimitReached(ClaudeError):
    pass


class Usage:
    """What Claude used for one video, all attempts together. "in" counts everything Claude read; "cached" is the part
    it had read just before, which weighs much less. "cost" is Claude Code's own figure at API prices: nobody pays it
    on a plan, but it weighs reading, cached reading, writing and models the way they really differ."""

    def __init__(self, before: dict | None = None):
        before = before or {}
        self.calls, self.seconds = before.get("calls", 0), before.get("seconds", 0)
        self.total = {k: before.get(k, 0) for k in ("in", "cached", "out", "cost")}
        self.steps = {name: dict(step) for name, step in (before.get("steps") or {}).items()}
        self.limits = {name: dict(window) for name, window in (before.get("limits") or {}).items()}

    def window(self, info: dict) -> None:
        """How full the plan's limits were when Claude answered, 0 to 1. This counts everything the person does with Claude."""
        for name, now in (info.get("unifiedWindows") or {}).items():
            if not isinstance(now, dict) or not isinstance(now.get("utilization"), (int, float)):
                continue
            old = self.limits.get(name)
            if old and old["resets"] == now.get("resetsAt"):
                old["to"] = max(old["to"], now["utilization"])
            else:
                self.limits[name] = {"from": now["utilization"], "to": now["utilization"], "resets": now.get("resetsAt")}

    def add(self, step: str, answer: dict) -> None:
        used = self._read(answer)
        seconds = (answer.get("duration_ms") or 0) / 1000
        self.calls += 1
        self.seconds += seconds
        row = self.steps.setdefault(step, {})
        for key, value in used.items():
            self.total[key] += value
            row[key] = round(row.get(key, 0) + value, 5)
        row["seconds"] = round(row.get("seconds", 0) + seconds, 1)

    @staticmethod
    def _read(answer: dict) -> dict:
        # modelUsage also holds what helper models did, such as reading a web page. "usage" leaves that out.
        models = [m for m in (answer.get("modelUsage") or {}).values() if isinstance(m, dict)]
        if models:
            number = lambda key: sum(m.get(key) or 0 for m in models)
            fresh, cached = number("inputTokens") + number("cacheCreationInputTokens"), number("cacheReadInputTokens")
            out = number("outputTokens")
        else:
            use = answer.get("usage") or {}
            fresh = (use.get("input_tokens") or 0) + (use.get("cache_creation_input_tokens") or 0)
            cached, out = use.get("cache_read_input_tokens") or 0, use.get("output_tokens") or 0
        return {"in": fresh + cached, "cached": cached, "out": out, "cost": answer.get("total_cost_usd") or 0}

    def as_dict(self) -> dict:
        return {"calls": self.calls, **{k: round(v, 5) for k, v in self.total.items()}, "seconds": round(self.seconds, 1), "steps": self.steps,
                "limits": self.limits}


def plan_limits(timeout: int = 30) -> list[dict]:
    """How full the plan's limits are right now, as Claude Code's own /usage says. This costs no tokens."""
    program = executable()
    if not program:
        return []
    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    with tempfile.TemporaryDirectory(prefix="reelr-", ignore_cleanup_errors=True) as empty:
        try:
            done = subprocess.run([*launcher(program), "-p", "/usage", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config",
                                   "--no-session-persistence"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", cwd=empty, env=environment(), timeout=timeout, **hidden)
            said = str(json.loads(done.stdout).get("result") or "")
        except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError):
            return []
    return [{"name": name.strip(), "used": float(used), "resets": resets.strip()} for name, used, resets in
            re.findall(r"^\s*(Current [^:\n]+): *([\d.]+)% used(?: *· *resets ([^\n(]+))?", said, re.M)]


def environment() -> dict:
    """An API key in the environment would bill per use instead of using the plan. Without the second setting, Claude Code
    has a helper model read every question once more, only to find a title for the session."""
    kept = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE")}
    return {**kept, "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}


def executable() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    home = os.path.expanduser("~")
    for path in (os.path.join(home, ".local", "bin", "claude.exe"), os.path.join(home, ".local", "bin", "claude"),
                 os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")):
        if os.path.isfile(path):
            return path
    return None


def launcher(program: str) -> list[str]:
    """npm installs a .cmd wrapper on Windows, which cuts off long arguments, so its target is started directly."""
    if not program.lower().endswith((".cmd", ".bat", ".ps1")):
        return [program]
    package = os.path.join(os.path.dirname(program), "node_modules", "@anthropic-ai", "claude-code")
    native, script = os.path.join(package, "bin", "claude.exe"), os.path.join(package, "cli.js")
    if os.path.isfile(native):
        return [native]
    node = shutil.which("node")
    if os.path.isfile(script) and node:
        return [node, script]
    return [program]


def ask(step: str, system: str, text: str, schema: dict, model: str, usage: Usage, images: list[bytes] = (), web: bool = False,
        timeout: int = 900, effort: str = "",
        avoid: list[str] = (), pages: dict | None = None) -> dict:
    """`avoid`: sites that must not be opened. `pages` collects what Claude opened: the address, and why it failed or nothing."""
    program = executable()
    if not program:
        raise NeedsLogin("Claude Code is not installed on this PC.")
    # Whole pages are read by this PC. Claude only searches, because it reads everything it opened again with every further step.
    tools = "WebSearch" if web else ""
    command = [*launcher(program), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--model", model,
               "--tools", tools, "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
               "--system-prompt", system + form(schema)]
    if web:
        command += ["--allowedTools", tools]
        if avoid:
            command += ["--disallowedTools", ",".join(f"WebFetch(domain:{s})" for a in avoid for s in (a, f"*.{a}"))]
    if effort:
        command += ["--effort", effort]
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(i).decode()}} for i in images]
    message = {"type": "user", "message": {"role": "user", "content": [*content, {"type": "text", "text": text}]}}
    for again in (False, True):
        try:
            return _run(command, message, step, usage, schema, timeout, pages)
        except BadAnswer:
            if again:
                raise


def _run(command: list[str], message: dict, step: str, usage: Usage, schema: dict, timeout: int, pages: dict | None) -> dict:
    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    with tempfile.TemporaryDirectory(prefix="reelr-", ignore_cleanup_errors=True) as empty:
        try:
            done = subprocess.run(command, input=json.dumps(message) + "\n", capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", cwd=empty, env=environment(), timeout=timeout, **hidden)
        except subprocess.TimeoutExpired:
            raise ClaudeError(f"Claude took longer than {timeout // 60} minutes.")
    return read_answer(done.stdout, done.stderr, step, usage, schema, pages)


def read_answer(stdout: str, stderr: str, step: str, usage: Usage, schema: dict, pages: dict | None = None) -> dict:
    result, opened = None, {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            usage.window(event.get("rate_limit_info") or {})
        if pages is not None and isinstance(event, dict):
            _pages(event, opened, pages)
    if result is None:
        raise ClaudeError(f"Claude gave no answer. {stderr.strip()[-300:]}")
    usage.add(step, result)
    said = str(result.get("result") or "")
    if result.get("is_error"):
        low = said.lower()
        if any(s in low for s in ("authentication", "log in", "login", "not signed in", "oauth", "invalid api key")):
            raise NeedsLogin("Claude Code is not signed in on this PC. Open a terminal, run “claude” and sign in.")
        if re.search(r"(usage|session|weekly|5-hour|rate|hit your).{0,20}limit|limit (reached|resets)|429|overloaded|529", low):
            raise LimitReached(said[:200] or "Claude limit reached.")
        raise ClaudeError(f"Claude could not finish: {(said or result.get('subtype') or 'no reason given')[:300]}")
    return parse(said, schema)


# ---------------------------------------------------------------- the form of an answer
# Claude Code can enforce a form itself, but then rejects small slips and has the whole answer written again. So the form is
# only described here, and slips are repaired on this PC. Long text comes outside the JSON, where nothing has to be escaped.

def form(schema: dict) -> str:
    rest = {**schema, "properties": {k: v for k, v in schema["properties"].items() if k != "summary"},
            "required": [k for k in schema.get("required", []) if k != "summary"]}
    summary = schema["properties"].get("summary")
    first = f"First the summary between <summary> and </summary> ({summary.get('description', '')}). Then one" if summary else "Only one"
    return (f"\n\nForm of your final answer: {first} JSON object, without any other words, that fits this JSON Schema:\n"
            + json.dumps(rest, ensure_ascii=False, separators=(",", ":")))


def parse(said: str, schema: dict) -> dict:
    answer, text = {}, said
    if "summary" in schema["properties"]:
        found = re.search(r"<summary>(.*?)</summary>", said, re.S)
        if found:
            answer["summary"], text = found[1].strip(), said[:found.start()] + said[found.end():]
    start = text.find("{")
    try:
        value, _ = json.JSONDecoder(strict=False).raw_decode(text[start:]) if start >= 0 else ({}, 0)
    except ValueError as error:
        raise BadAnswer(f"Claude's answer could not be read: {error}")
    answer = {**value, **answer} if isinstance(value, dict) else answer
    lost = [k for k in schema.get("required", []) if k not in answer]
    if "summary" in lost or len(lost) > 2:
        raise BadAnswer(f"Claude's answer is incomplete: {', '.join(lost)}")
    return repair(answer, schema)


def repair(value, schema: dict):
    """Fills small gaps in an answer, so one forgotten or misspelled field does not cost a second answer."""
    kinds = schema.get("type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if value is None and "null" in kinds:
        return None
    kind = kinds[0]
    if kind == "object":
        value = value if isinstance(value, dict) else {}
        return {k: repair(value.get(k), s) for k, s in schema["properties"].items()}
    if kind == "array":
        value = value if isinstance(value, list) else [] if value in (None, "") else [value]
        whole = [v for v in value if isinstance(v, dict)] if schema["items"].get("type") == "object" else value
        return [repair(v, schema["items"]) for v in whole]
    if kind == "boolean":
        return value if isinstance(value, bool) else schema.get("default", False) if value is None else str(value).lower() == "true"
    if kind in ("integer", "number"):
        try:
            return int(value) if kind == "integer" else float(value)
        except (TypeError, ValueError):
            return 0
    value = "" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if "enum" in schema and value not in schema["enum"]:
        return next((e for e in schema["enum"] if e == value.strip().lower()), schema.get("default", schema["enum"][0]))
    return value


def _pages(event: dict, opened: dict, pages: dict) -> None:
    """Notes which pages were opened, and which could not be and why."""
    content = (event.get("message") or {}).get("content") if isinstance(event.get("message"), dict) else None
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "tool_use" and part.get("name") == "WebFetch":
            opened[part.get("id")] = str((part.get("input") or {}).get("url") or "")
        elif part.get("type") == "tool_result" and opened.get(part.get("tool_use_id")):
            said = part.get("content")
            said = said if isinstance(said, str) else json.dumps(said, ensure_ascii=False)
            pages[opened[part["tool_use_id"]]] = (said or "failed") if part.get("is_error") else ""
