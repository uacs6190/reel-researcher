#!/usr/bin/env python3
"""Stands in for Claude Code in tests: checks the call and answers in the requested form."""
import json, os, sys, pathlib
args = sys.argv[1:]
if args[:2] == ["-p", "/usage"]:
    print(json.dumps({"type": "result", "result": """You are currently using your subscription
Current session: 10% used \u00b7 resets Jan 5, 1:00am (UTC)
Current week (all models): 20% used \u00b7 resets Jan 9, 2030, 6pm (UTC)

What's contributing to your limits usage?""", "usage": {}})); sys.exit(0)
get = lambda name: args[args.index(name) + 1]
log = pathlib.Path(os.environ["FAKE_LOG"])
mode = (log.parent / "mode").read_text() if (log.parent / "mode").exists() else ""
message = json.loads(sys.stdin.readline())["message"]["content"]
schema, text = json.loads(get("--system-prompt").rsplit("JSON Schema:\n", 1)[1])["properties"], message[-1]["text"]
words = "First the summary" in get("--system-prompt")
kind = "summary" if words else "look" if "edits" in schema else next(k for k in ("matches", "results", "pages", "proof") if k in schema)
with log.open("a") as f:
    f.write(json.dumps({"kind": kind, "tools": get("--tools"), "images": len(message) - 1, "text": text, "system": get("--system-prompt"), "model": get("--model"),
                        "cwd_empty": not os.listdir("."), "key": "ANTHROPIC_API_KEY" in os.environ, "effort": get("--effort") if "--effort" in args else "",
                        "denied": get("--disallowedTools") if "--disallowedTools" in args else ""}) + "\n")
def say(**event): print(json.dumps({"type": "result", "usage": {"input_tokens": 100, "output_tokens": 50}, "duration_ms": 10, **event}))
if mode == "limit": say(is_error=True, result="You've hit your session limit · resets 5pm"); sys.exit(1)
if mode == "login": say(is_error=True, result="Authentication error"); sys.exit(1)
def opens(url, said, bad=False):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": url, "name": "WebFetch", "input": {"url": url}}]}}))
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": url, "is_error": bad, "content": said}]}}))
if kind == "results" and mode != "search only": opens("https://www.flowkit.dev/", "FlowKit builds agents")
blocked = log.parent / "blocked"
if kind == "results" and blocked.exists(): opens(blocked.read_text(), "read ECONNRESET", True)
answers = json.loads((log.parent / "answers.json").read_text())
answer = answers[kind]
if isinstance(answer, list): 
    answer = answer.pop(0) if len(answer) > 1 else answer[0]
    if len(answers[kind]) >= 1: (log.parent / "answers.json").write_text(json.dumps(answers))
if mode == "garbled": (log.parent / "mode").write_text(""); say(is_error=False, result="Sorry, here it is: {"); sys.exit(0)
answer = dict(answer) if isinstance(answer, dict) else answer
said = f"<summary>\n{answer.pop('summary')}\n</summary>\n" if words else ""
say(is_error=False, result=said + "```json\n" + json.dumps(answer) + "\n```")
