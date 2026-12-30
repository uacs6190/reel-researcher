import copy, http.client, io, json, os, stat, sys, threading, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import av, numpy as np, pytest
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent.parent))
from reelr import brain, caption, claude, config, deeper, files, links, server, sources, speech, verify, visual, watch, worker
from reelr.db import Library

HERE = Path(__file__).parent

# ------------------------------------------------ fakes

DISCOVERY = dict(name="FlowKit", named=True, kind="open-source project", what="Workflow builder for agents", evidence="Repo shown at 0:04",
                 links=["https://github.com/acme/flowkit"], clues=[], research=True, verdict="watch", verdict_reason="Looks handy.")
UNDERSTOOD = dict(title="FlowKit: build agents", summary="- Install **FlowKit**\n- Costs 9 dollars", category="AI project", tags=["Agents"],
                  points=[dict(t=4, label="claim", text="Saves 10 hours")], discoveries=[DISCOVERY], useful=True, useful_reason="", pictures=[dict(t=5, why="repo page", look=False)])
LOOKED = dict(edits=[dict(old="9 dollars", new="19 dollars"), dict(old="not there", new="x")], additions=["Runs locally"],
              points=[dict(number=0, t="0:02", label="seen", text="Shown at work")], discoveries=[], useful_reason="")
RESULT = dict(index=1, name="FlowKit", identification="verified", identification_reason="Same repo", description="A workflow builder", why="Useful",
              how="Python", pricing="Free", official_url="https://flowkit.dev", repo_url="https://github.com/acme/flowkit", docs_url="https://flowkit.dev/gone",
              findings=[dict(text="Has 12 tools", label="verified", source="https://flowkit.dev"), dict(text="Fast", label="verified", source="https://flowkit.dev/gone")],
              checks=[dict(question="Real?", answer="Yes")], alternatives=[], decision="use", decision_reason="Free and maintained")


def picture(texts=(), color=(244, 244, 240), size=(360, 640)):
    image = Image.new("RGB", size, color)
    draw, font = ImageDraw.Draw(image), ImageFont.load_default(size=26)
    for i, text in enumerate(texts):
        draw.text((20, 80 + 60 * i), text, fill=(20, 20, 20), font=font)
    return image


def video(path, scenes, fps=15, sound=True):
    """scenes: list of (seconds, image)."""
    with av.open(str(path), "w") as out:
        v = out.add_stream("libx264", rate=fps); v.width, v.height, v.pix_fmt = 360, 640, "yuv420p"
        a = out.add_stream("aac", rate=16000) if sound else None
        for seconds, image in scenes:
            for _ in range(int(seconds * fps)):
                out.mux(v.encode(av.VideoFrame.from_image(image)))
        if a:
            total = int(sum(s for s, _ in scenes) * 16000)
            tone = (np.sin(np.arange(total) / 20) * 9000).astype(np.int16)
            for i in range(0, total, 1024):
                f = av.AudioFrame.from_ndarray(tone[None, i:i + 1024], format="s16", layout="mono"); f.rate, f.pts = 16000, i
                out.mux(a.encode(f))
            out.mux(a.encode(None))
        out.mux(v.encode(None))
    return path


SCENES = [(4, picture(["Welcome"])), (4, picture(["Welcome", "github.com/acme/flowkit"])), (4, picture(["Pricing page"], (40, 60, 90)))]


class Eyes:
    """Stands in for the picture recogniser with a fixed opinion."""
    def __init__(self, graphic, person=False): self.sight = visual.Sight(graphic, person, float(graphic))
    def __call__(self, image, boxes=()): return self.sight
    def share(self, image): return self.sight.share
ALL, NONE = Eyes(True), Eyes(False)


@pytest.fixture(scope="session")
def clip(tmp_path_factory):
    return video(tmp_path_factory.mktemp("clip") / "reel.mp4", SCENES)


@pytest.fixture(scope="session")
def reader():
    return watch.Reader()


@pytest.fixture
def lab(tmp_path, monkeypatch, clip, reader):
    """A library with a fake Claude, a fake Instagram and a fake web."""
    class Lab: pass
    lab = Lab()
    lab.dir = tmp_path / "fake"; lab.dir.mkdir()
    monkeypatch.setenv("FAKE_LOG", str(lab.dir / "log")); monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    # Started through Python, because Windows cannot run a script file by itself.
    monkeypatch.setattr(claude, "executable", lambda: "claude")
    monkeypatch.setattr(claude, "launcher", lambda program: [sys.executable, "-I", "-X", "utf8", str(HERE / "fake_claude.py")])
    lab.answers = lambda **a: (lab.dir / "answers.json").write_text(json.dumps(a))
    lab.mode = lambda m: (lab.dir / "mode").write_text(m)
    lab.calls = lambda: [json.loads(l) for l in (lab.dir / "log").read_text().splitlines()] if (lab.dir / "log").exists() else []
    lab.downloads = []
    def download(url, folder):
        lab.downloads.append(url); lab.folder = folder
        (folder / "reel.mp4").write_bytes(clip.read_bytes())
        return folder / "reel.mp4", sources.Meta("Video by acme", "acme", "caption text", None, url)
    monkeypatch.setattr(sources, "download_reel", download)
    monkeypatch.setattr(verify, "check_all", lambda urls, avoid=(): {u: "blocked" if verify.within(verify.site(u), avoid) or "cut" in u else "missing" if "gone" in u else "ok" for u in urls if u})
    monkeypatch.setattr(verify, "github", lambda url: dict(exists=True, name="acme/flowkit", stars=1200, updated="2026-12-01", licence="MIT", archived=False) if "acme" in url else {})
    monkeypatch.setattr(verify, "page", lambda url, length=0: ("FlowKit builds agents " * 20, ""))
    monkeypatch.setattr(verify, "find_repository", lambda name, about="": "")
    monkeypatch.setattr(verify, "readme", lambda url, name="": "FlowKit builds agents from blocks" if "acme" in url else "")
    lab.config = config.Config(library=str(tmp_path / "Research"), page_port=0, phone_port=0, token="secret", phone_address="100.64.0.1")
    lab.library = Library(lab.config.db_path)
    lab.worker = worker.Worker(lab.config, lab.library)
    lab.worker.listener = lambda source, options=None: [dict(t=5.0, end=5.4, text="Look"), dict(t=5.4, end=5.8, text="here")]
    lab.worker.reader, lab.worker.eye = reader, ALL
    lab.app = server.App(lab.config, lab.library, lab.worker)
    lab.add = lambda url: lab.app.add_text(url)["items"][0]
    def go(url=None):
        if url: lab.add(url)
        item = lab.library.next_item(); lab.worker.run(item); return lab.app.item(item["id"]) if lab.library.one("SELECT 1 FROM items WHERE id=?", item["id"]) else None
    lab.go = go
    lab.answers(summary=UNDERSTOOD, results=dict(results=[RESULT]), matches=dict(matches=[]))
    yield lab
    lab.library.close()

# ------------------------------------------------ links

@pytest.mark.parametrize("url,key", [
    ("https://www.instagram.com/reel/AbCdEfGhIj1/?x=abc", "ig:AbCdEfGhIj1"), ("https://instagram.com/reels/AbC_-1/", "ig:AbC_-1"),
    ("https://www.instagram.com/p/AbC/", "ig:AbC"), ("https://www.instagram.com/someone/reel/AbC/", "ig:AbC"),
    ("https://www.instagram.com/share/reel/BAx9/", "ig-share:BAx9"), ("https://www.instagram.com/share/BAx9", "ig-share:BAx9"),
    ("https://youtu.be/AbCdEfGhIjk?si=abc", "yt:AbCdEfGhIjk"), ("https://m.youtube.com/watch?app=desktop&v=AbCdEfGhIjk&t=9", "yt:AbCdEfGhIjk"),
    ("https://www.youtube.com/shorts/AbCdEfGhIjk", "yt:AbCdEfGhIjk"), ("https://www.youtube.com/live/AbCdEfGhIjk?x=1", "yt:AbCdEfGhIjk"),
    ("https://www.youtube.com/@channel", None), ("https://instagram.com/someone/", None), ("https://evil.com/reel/AbC", None), ("https://notinstagram.com/reel/AbC/", None)])
def test_link(url, key):
    found = links.parse(url)
    assert (found.key if found else None) == key

def test_links_in_shared_text():
    found, other = links.find("Look (https://youtu.be/AbCdEfGhIjk), and https://www.instagram.com/reel/A1/?x=1 https://example.com/a. https://youtu.be/AbCdEfGhIjk")
    assert [l.key for l in found] == ["yt:AbCdEfGhIjk", "ig:A1"] and other == ["https://example.com/a"]

def test_project_keys():
    assert links.project_key("https://www.github.com/Acme/FlowKit.git") == links.project_key("https://github.com/acme/flowkit/tree/main") == "repo:github.com/acme/flowkit"
    assert links.project_key("https://github.com/acme") is None and links.project_key("https://www.youtube.com/") is None
    assert links.project_key("https://flowkit.dev/") == "site:flowkit.dev" and links.project_key("") is None

# ------------------------------------------------ watching

def test_only_moments_that_matter(clip, reader):
    frames, screen, duration = watch.watch(str(clip), [], reader, ALL, 48)
    assert abs(duration - 12) < 0.2 and len(frames) == 2
    # The start fills up into the state with the repository name, then the new scene.
    assert 4 < frames[0].t < 8 and any("flowkit" in t for t in frames[0].text)
    assert 8 < frames[1].t < 12 and any("Pricing" in t for t in frames[1].text)
    assert any("flowkit" in s["text"] for s in screen)

def test_the_finished_state_is_captured(tmp_path, reader):
    """An example that builds up in small steps is captured when it is complete."""
    steps = [(2, picture(["Before"]))] + [(0.4, picture(["Before", "After example"[:n]])) for n in (3, 6, 9)] + [(2, picture(["Before", "After example", "aligned"]))]
    frames, _, _ = watch.watch(str(video(tmp_path / "b.mp4", steps)), [], reader, ALL, 48)
    assert any("aligned" in " ".join(f.text) for f in frames) and len(frames) <= 2

def test_small_print_read_differently_is_not_new():
    seen = watch.SeenText(["Loading 000 / 000", "17 garden tips alignment"])
    assert seen.new(["000000", "16", "alignmemt"]) == [] and seen.new(["2499 dollars"]) == ["2499", "dollars"]

def test_static_video_gives_one_frame(tmp_path, reader):
    frames, _, _ = watch.watch(str(video(tmp_path / "s.mp4", [(20, picture(["Hello there"]))])), [], reader, ALL, 48)
    assert len(frames) == 1

def test_text_alone_is_no_reason_for_a_picture(clip, reader):
    frames, screen, _ = watch.watch(str(clip), [], reader, NONE, 48)
    assert frames == [] and any("flowkit" in s["text"] for s in screen)
    frames, _, _ = watch.watch(str(clip), [], reader, NONE, 48, silent=True)
    assert frames and not any(f.keep for f in frames)

def _chart():
    image = picture((), (17, 17, 17)); draw, high = ImageDraw.Draw(image), 300
    for i in range(30):
        up = i % 3 != 0; low = high - 14 if up else high + 9
        draw.rectangle((20 + i * 11, min(low, high), 27 + i * 11, max(low, high)), fill=(40, 170, 90) if up else (200, 60, 50)); high = low
        draw.line((23 + i * 11, min(low, high) - 25, 23 + i * 11, max(low, high) + 9), fill=(150, 150, 150))
    return image

@pytest.mark.skipif(not (visual.MODELS / visual.FILE).is_file(), reason="needs the picture model")
def test_recogniser(tmp_path, reader):
    scenes = [(3, picture(["5 tips", "you need"], (12, 12, 14))), (3, _chart()), (3, picture(["1. Add space", "2. Fix contrast", "3."]))]
    frames, _, _ = watch.watch(str(video(tmp_path / "c.mp4", scenes)), [], reader, visual.Eye(), 48)
    assert [3 < f.t < 6 for f in frames] == [True]

def test_subtitles_do_not_trigger():
    assert watch.without_subtitles(["Hey Claudde", "3.", "$9"], {"hey", "claude"}) == ["$9"]
    spoken = {"this", "tool", "saves", "time"}
    assert watch.without_subtitles(["this tool saves time", "flowkit.dev"], spoken) == ["flowkit.dev"]

def test_cues():
    words = [dict(t=i, end=i + .5, text=w) for i, w in enumerate("so take a look at this website now".split())]
    assert [round(t, 1) for t, _ in watch.cue_times(words)] == [5.5] or watch.cue_times(words)[0][0] >= 5
    assert watch.cue_times([]) == []

def test_grab_exact(clip):
    got = watch.grab(str(clip), [1.0, 9.0, 5.0])
    assert [t for t, _ in got] == [1.0, 5.0, 9.0]
    assert got[2][1].getpixel((5, 5))[2] > got[2][1].getpixel((5, 5))[0] and got[0][1].getpixel((5, 5))[0] > 200

def test_limit(clip, reader):
    assert len(watch.watch(str(clip), [], reader, ALL, 1)[0]) == 1

def test_sheets():
    sheets = watch.sheets([(f"{i}", picture()) for i in range(20)])
    assert all(max(Image.open(io.BytesIO(s)).size) <= 1568 for s in sheets) and len(sheets) >= 2

def test_sound_in_chunks(clip):
    parts = list(speech.chunks(str(clip), seconds=5))
    assert [round(s) for s, _ in parts] == [0, 5, 10] and abs(sum(len(p) for _, p in parts) / 16000 - 12) < 0.3

def test_no_sound(tmp_path):
    assert list(speech.chunks(str(video(tmp_path / "q.mp4", [(1, picture())], sound=False)))) == []

def test_lines():
    out = speech.lines([dict(t=0, end=1, text="Hello"), dict(t=1, end=2, text="world."), dict(t=2.1, end=3, text="Next")])
    assert [l["text"] for l in out] == ["Hello world.", "Next"]

# ------------------------------------------------ YouTube parts

def test_captions_choice():
    f = [dict(ext="json3", url="u")]
    assert sources.pick_captions(dict(language="de", subtitles=dict(en=f, de=f, live_chat=f), automatic_captions={}))[1] == "creator"
    info = dict(language="de", subtitles={}, automatic_captions={"en": ["wrong"], "de-orig": f, "de": ["x"]})
    assert sources.pick_captions(info) == (f, "automatic")
    assert sources.pick_captions(dict(subtitles=dict(live_chat=f))) == ([], "")

def test_json3():
    out = sources.parse_json3(dict(events=[dict(tStartMs=0, dDurationMs=5000, segs=[dict(utf8="hi "), dict(utf8="you")]), dict(tStartMs=2000, dDurationMs=1000, segs=[dict(utf8="\n")]),
                                           dict(tStartMs=3000, dDurationMs=1000, segs=[dict(utf8="there")])]))
    assert [(o["t"], o["end"], o["text"]) for o in out] == [(0, 3, "hi you"), (3, 4, "there")]

def test_stream_choice():
    v = lambda h, p="https", **k: dict(vcodec="avc1", acodec="none", height=h, protocol=p, url=f"v{h}{p}", **k)
    info = dict(formats=[v(360), v(720), v(1080), v(2160), v(720, "m3u8_native"), dict(vcodec="none", acodec="opus", abr=50, protocol="https", url="a50"),
                         dict(vcodec="none", acodec="opus", abr=130, protocol="https", url="a130"), dict(format_note="storyboard", vcodec="none", acodec="none", protocol="mhtml")])
    y = sources.YouTube(sources.Meta(), info, [], "")
    assert sources._stream(y, True)[0] == "v720https" and sources._stream(y, False)[0] == "a50"
    with pytest.raises(sources.Unavailable): sources._stream(sources.YouTube(sources.Meta(), {}, [], ""), True)

def test_previews(monkeypatch):
    colors = [(200, 0, 0), (0, 200, 0), (0, 0, 200), (0, 0, 0)]
    sheet = Image.new("RGB", (80, 90))
    for i, c in enumerate(colors): sheet.paste(c, (i % 2 * 40, i // 2 * 45, i % 2 * 40 + 40, i // 2 * 45 + 45))
    data = io.BytesIO(); sheet.save(data, "PNG")
    class Y:
        def __init__(s, *a): pass
        def __enter__(s): return s
        def __exit__(s, *a): pass
        def urlopen(s, u): return io.BytesIO(data.getvalue())
    monkeypatch.setattr(sources.yt_dlp, "YoutubeDL", Y)
    board = dict(format_note="storyboard", width=40, height=45, columns=2, rows=2, fps=0.1, fragments=[dict(url="x")])
    out = sources.previews(sources.YouTube(sources.Meta(duration=30), dict(formats=[board]), [], ""))
    assert [t for t, _ in out] == [0, 10, 20] and out[1][1].getpixel((5, 5)) == (0, 200, 0)

@pytest.mark.parametrize("text,retry", [("ERROR: [Instagram] login required", True), ("HTTP Error 404: Not Found", False), ("Video unavailable", False), ("Read timed out", True)])
def test_errors(text, retry): assert sources._explain(Exception(text)).retry is retry

# ------------------------------------------------ the whole way

def test_reel(lab):
    item = lab.go("https://www.instagram.com/reel/A1/?x=1")
    assert item["status"] == "done", item["error"]
    assert item["category"] == "AI projects" and not item["skipped"]      # "AI project" reuses the folder
    folder = lab.config.root / item["folder"]
    names = sorted(p.name for p in folder.iterdir())
    assert "summary.md" in names and len(names) == 1 + len(item["frames"]) and not any(n.endswith(".mp4") for n in names)
    assert not lab.folder.exists() and not list(lab.config.root.rglob("*.mp4")) and not (lab.config.root / "_waiting").exists()
    d = item["discoveries"][0]
    assert d["identification"] == "verified" and d["docs_url"] == "" and d["repo_facts"]["stars"] == 1200
    assert [f["label"] for f in d["findings"]] == ["verified", "claim"]    # the dead source loses its label
    calls = lab.calls()
    assert [c["kind"] for c in calls] == ["summary", "results"] and [c["tools"] for c in calls] == ["", ""]      # GitHub was asked by the program, so nothing is left to search
    assert all(c["cwd_empty"] and not c["key"] for c in calls) and calls[0]["images"] >= 1      # hardly any words, so pictures go along
    assert [c["effort"] for c in calls] == ["low", "low"] and "FACTS" in calls[1]["text"]
    text = (folder / "summary.md").read_text()
    assert "creator's claim" in text and "FlowKit" in text
    assert item["usage"]["calls"] == 2

def test_same_video_twice(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    again = lab.add("https://www.instagram.com/reels/A1/?other=1")
    assert not again["new"] and lab.library.next_item() is None and lab.app.item(again["id"])["shared"] == 2

def test_same_project_is_not_researched_again(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    item = lab.go("https://www.instagram.com/reel/A2/")
    assert item["repeat"] and [c["kind"] for c in lab.calls()] == ["summary", "results", "summary"]
    assert len(lab.library.all("SELECT * FROM discoveries")) == 1 and len(lab.app.discovery(1)["items"]) == 2

def test_same_concept_by_comparison(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    other = copy.deepcopy(UNDERSTOOD); other["discoveries"][0].update(name="Flow Kit agents", links=[], what="Builder of workflow agents")
    lab.answers(summary=other, results=dict(results=[RESULT]), matches=dict(matches=[dict(index=1, stored_id=1)]))
    item = lab.go("https://www.instagram.com/reel/A2/")
    assert item["repeat"] and [d["id"] for d in item["discoveries"]] == [1]
    assert [c["kind"] for c in lab.calls()][-1] == "matches"

def test_invented_match_is_ignored(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    other = copy.deepcopy(UNDERSTOOD); other["discoveries"][0].update(name="Agent workflow thing", links=[])
    result = {**RESULT, "name": "Thing", "repo_url": "", "official_url": "https://thing.dev"}
    lab.answers(summary=other, results=dict(results=[result]), matches=dict(matches=[dict(index=1, stored_id=99, reason="", new_info="")]))
    assert not lab.go("https://www.instagram.com/reel/A2/")["repeat"] and len(lab.library.all("SELECT * FROM discoveries")) == 2

def test_research_reveals_same_project(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    other = copy.deepcopy(UNDERSTOOD); other["discoveries"][0].update(name="Zzz", what="qqq", links=[])
    lab.answers(summary=other, results=dict(results=[RESULT]), matches=dict(matches=[]))
    lab.go("https://www.instagram.com/reel/A2/")
    assert len(lab.library.all("SELECT * FROM discoveries")) == 1

def test_skipped(lab):
    lab.answers(summary={**UNDERSTOOD, "discoveries": [], "useful": False, "useful_reason": "Empty hype."}, results=[], matches=[])
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["skipped"] and item["folder"].startswith("Skipped/") and item["reason"] == "Empty hype." and len(lab.calls()) == 1

def test_skipped_project_stays_skipped(lab):
    lab.answers(summary=UNDERSTOOD, results=dict(results=[{**RESULT, "decision": "skip", "decision_reason": "Abandoned."}]), matches=dict(matches=[]))
    assert lab.go("https://www.instagram.com/reel/A1/")["skipped"]
    item = lab.go("https://www.instagram.com/reel/A2/")
    assert item["skipped"] and item["repeat"] and item["reason"] == "Abandoned." and [c["kind"] for c in lab.calls()].count("results") == 1

def test_move(lab):
    item = lab.go("https://www.instagram.com/reel/A1/")
    moved = lab.app.move(item["id"], "Skipped")
    assert moved["skipped"] and (lab.config.root / moved["folder"] / "summary.md").exists() and not (lab.config.root / "AI projects").exists()
    back = lab.app.move(item["id"], "../../evil")
    assert not back["skipped"] and (lab.config.root / back["folder"]).resolve().is_relative_to(lab.config.root.resolve())

def test_claude_limit_keeps_the_work(lab):
    lab.mode("limit")
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["status"] == "queued" and lab.worker.paused_until and not lab.folder.exists()
    lab.mode("")
    item = lab.go()
    assert item["status"] == "done" and lab.downloads == ["https://www.instagram.com/reel/A1/"] and item["frames"]
    assert not (lab.config.root / "_waiting").exists()

def test_limit_during_research_does_not_repeat_understanding(lab, monkeypatch):
    real = brain.research
    monkeypatch.setattr(brain, "research", lambda *a: (_ for _ in ()).throw(claude.LimitReached("limit")))
    lab.go("https://www.instagram.com/reel/A1/")
    monkeypatch.setattr(brain, "research", real)
    assert lab.go()["status"] == "done" and [c["kind"] for c in lab.calls()] == ["summary", "results"]

def test_login(lab):
    lab.mode("login"); item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["status"] == "queued" and "sign in" in item["error"]

def test_download_failures(lab, monkeypatch):
    monkeypatch.setattr(sources, "download_reel", lambda *a: (_ for _ in ()).throw(sources.Unavailable("later", retry=True)))
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["status"] == "queued" and item["retry_at"] and lab.library.next_item() is None
    lab.app.retry(item["id"]); assert lab.library.next_item()
    monkeypatch.setattr(sources, "download_reel", lambda *a: (_ for _ in ()).throw(sources.Unavailable("gone")))
    assert lab.go()["status"] == "failed"
    lab.app.remove(item["id"]); assert lab.library.all("SELECT * FROM items") == []

def talk(lab, words=80):
    lab.worker.listener = lambda source, options=None: [dict(t=i * 7 / words, end=i * 7 / words + 0.05, text=f"word{i}") for i in range(words)]

def test_a_reel_whose_words_are_enough_is_only_listened_to(lab, monkeypatch):
    talk(lab); monkeypatch.setattr(watch, "watch", lambda *a: pytest.fail("watched"))
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["status"] == "done" and lab.calls()[0]["images"] == 0 and "SCREEN" not in lab.calls()[0]["text"] and item["frames"] == []

def test_only_chosen_pictures_are_stored(lab):
    talk(lab); lab.answers(summary={**UNDERSTOOD, "enough": False}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert "PICTURES AVAILABLE" in lab.calls()[1]["text"] and len(item["frames"]) == 1 and abs(item["frames"][0]["t"] - 5) < 1.2

def test_a_skipped_video_keeps_only_the_reason(lab):
    lab.answers(summary={**UNDERSTOOD, "useful": False, "useful_reason": "No rules given.", "summary": "- One idea"}, results=[], matches=dict(matches=[]))
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["skipped"] and item["reason"] == "No rules given." and item["summary"] == "- One idea"
    assert item["frames"] == item["points"] == item["screen_text"] == [] and [c["kind"] for c in lab.calls()] == ["summary"]
    assert [l["text"] for l in item["transcript"]] == ["Look here"]

LONG_CAPTION = "Water tomatoes early in the morning. Cut the lower leaves in July. Full list at example.com/garden"

def test_the_words_of_a_skipped_video_can_be_read_later(web, monkeypatch):
    lab = web
    real = sources.download_reel
    def download(url, folder):
        path, meta = real(url, folder)
        meta.caption = LONG_CAPTION + "\nFollow me for more! #garden"
        return path, meta
    monkeypatch.setattr(sources, "download_reel", download)
    lab.worker.listener = lambda source, options=None: [dict(t=1.0, end=2.0, text="zucchini joke")]
    lab.answers(summary={**UNDERSTOOD, "useful": False, "useful_reason": "A joke.", "summary": "", "discoveries": []}, results=[], matches=[])
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["skipped"] and item["frames"] == [] and len(lab.calls()) == 1
    status, body = lab.page("GET", f"/api/items/{item['id']}", Host="127.0.0.1")
    stored = json.loads(body)
    assert status == 200 and stored["caption"] == LONG_CAPTION and stored["transcript"][0]["text"] == "zucchini joke"
    assert lab.library.search("zucchini") == [] and lab.library.search("tomatoes") == []
    back = lab.app.move(item["id"], "Gardening")
    assert not back["skipped"] and back["transcript"] == stored["transcript"] and back["caption"] == LONG_CAPTION

def test_a_skipped_video_keeps_its_notes(lab):
    lab.worker.listener = lambda source, options=None: []
    lab.answers(summary={**UNDERSTOOD, "useful": False, "useful_reason": "Music only.", "discoveries": []}, results=[], matches=[])
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["skipped"] and item["notes"] == ["No speech was found."] and item["transcript"] == []

def test_everyday_guides_count_and_their_look_is_told(lab, monkeypatch):
    talk(lab)
    lab.go("https://www.instagram.com/reel/A1/")
    system = lab.calls()[0]["system"]
    assert "Everyday subjects count as much as work" in system and "navy trousers with a cream knit and brown shoes" in system
    assert "the outfits, colours or steps of a guide" in system
    assert "advice everyone knows" in system and "entertainment, hype, an advert" in system
    post(lab, monkeypatch, THREE)
    lab.go("https://www.instagram.com/p/A2/")
    system = next(c["system"] for c in lab.calls() if "post of pictures" in c["system"])
    assert "Colours, outfits or steps that only the pictures show belong in the summary" in system

def test_caption_keeps_explanations_and_drops_filler():
    text = """I built this in one weekend. Comment "LIST" and I will send you the code!
How it works: the scanner reads the price list every hour and ranks the ten largest changes.
Repo: https://github.com/acme/flowkit
Tools like this one need a free trial key from acme.dev

Follow me for more \N{ROCKET}
Save this for later
Join my Discord: https://discord.gg/abc
Use code TRADE20 for 20% off
#trading #ai #acmepartner
\N{FIRE}\N{FIRE}"""
    out = caption.clean(text, "so I built this thing in one weekend")
    assert out.splitlines() == ["How it works: the scanner reads the price list every hour and ranks the ten largest changes.",
                                "Repo: https://github.com/acme/flowkit", "Tools like this one need a free trial key from acme.dev", "(Marked as a paid partnership)"]
    assert caption.clean("Wait for it... \N{FIRE} #fyp") == "" and caption.clean("0:00 Intro\n1:20 Setup of the agent", chapters=True) == ""

def test_only_screen_text_that_the_speech_lacks_is_passed_on():
    said = [dict(t=1, text="This scanner ranks the largest changes for you.")]
    content = worker.Content(sources.Meta(duration=30), said, screen=[dict(t=2, text="largest changes / ChartTool Pro / github.com/acme/x / the"), dict(t=3, text="Stop: 12 ticks")])
    assert brain._timeline(content).splitlines()[1:] == ["[0:02] SCREEN: ChartTool Pro / github.com/acme/x", "[0:03] SCREEN: Stop: 12 ticks"]

def test_only_the_finished_state_of_a_graphic_is_kept(reader):
    black = (0, 0, 0)
    def cards(n):
        image = Image.new("RGB", (360, 640), black); draw = ImageDraw.Draw(image)
        for i in range(n):
            draw.rectangle((40, 60 + 110 * i, 320, 150 + 110 * i), fill=(240, 240, 240))
            draw.text((60, 85 + 110 * i), ["alpha repo", "beta repo", "gamma skills", "delta tools"][i], fill=black, font=ImageFont.load_default(size=24))
        return image
    kept, _ = watch.choose([(20 + i, cards(i + 1), ["change"]) for i in range(4)], [], reader, ALL, 20)
    assert [f.t for f in kept] == [23]
    def slide(lit):
        image = Image.new("RGB", (640, 360), (5, 8, 25)); draw = ImageDraw.Draw(image)
        for i, text in enumerate(["Plan less time", "Cook best meal", "Serve beyond table", "Clean other rooms"]):
            draw.rectangle((30, 40 + 70 * i, 330, 95 + 70 * i), fill=(50, 120, 240) if lit else (20, 35, 80))
            draw.text((50, 52 + 70 * i), text, fill=(255, 255, 255) if lit else (150, 160, 190), font=ImageFont.load_default(size=24))
        return image
    kept, _ = watch.choose([(20, slide(False), ["change"]), (31, slide(True), ["change"])], [], reader, ALL, 20)
    assert [f.t for f in kept] == [31]

def test_music_only_reel_is_watched_but_only_graphics_are_stored(lab):
    lab.worker.eye = NONE; lab.worker.listener = lambda source, options=None: []
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert lab.calls()[0]["images"] == 1 and item["frames"] == [] and [p.name for p in (lab.config.root / item["folder"]).iterdir()] == ["summary.md"]

def test_youtube_with_only_talking_sends_no_pictures(lab, monkeypatch):
    lab.worker.eye = NONE
    monkeypatch.setattr(sources, "open_youtube", lambda url: sources.YouTube(sources.Meta("Talk", "acme", "", 600, url), {}, [dict(t=1, end=2, text="hello")], "creator"))
    monkeypatch.setattr(sources, "previews", lambda y: [(0, picture()), (300, picture(["Diagram"], (30, 60, 200)))])
    lab.answers(summary={**UNDERSTOOD, "pictures": [dict(t=300, why="x", look=True)]}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    lab.go("https://youtu.be/AbCdEfGhIjk")
    assert [(c["kind"], c["images"]) for c in lab.calls()] == [("summary", 0), ("results", 0)]

def test_closer_look(lab):
    talk(lab)
    lab.answers(summary={**UNDERSTOOD, "enough": False, "pictures": [dict(t=2.0, why="unnamed app", look=True)]}, look=LOOKED,
                results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://www.instagram.com/reel/A1/")
    calls = lab.calls()
    assert [c["kind"] for c in calls] == ["summary", "summary", "look", "results"] and [c["images"] for c in calls] == [0, 0, 1, 0] and item["summary"] == "- Install **FlowKit**\n- Costs 19 dollars\n\n- Runs locally" and [p["text"] for p in item["points"]] == ["Shown at work", "Saves 10 hours"]
    assert "unnamed app" in calls[2]["text"] and any(abs(f["t"] - 2.0) <= 0.6 for f in item["frames"])

def test_limit_during_closer_look_does_not_repeat_understanding(lab, monkeypatch):
    talk(lab); real = brain.look
    lab.answers(summary={**UNDERSTOOD, "enough": False, "pictures": [dict(t=2.0, why="app", look=True)]}, look=LOOKED, results=dict(results=[RESULT]), matches=dict(matches=[]))
    monkeypatch.setattr(brain, "look", lambda *a: (_ for _ in ()).throw(claude.LimitReached("limit")))
    lab.go("https://www.instagram.com/reel/A1/"); monkeypatch.setattr(brain, "look", real)
    assert "19 dollars" in lab.go()["summary"] and [c["kind"] for c in lab.calls()] == ["summary", "summary", "look", "results"]

def test_search_results_alone_verify_nothing(lab, monkeypatch):
    lab.mode("search only"); monkeypatch.setattr(verify, "page", lambda url, length=0: ("Something else entirely", ""))
    lab.answers(summary={**UNDERSTOOD, "discoveries": [{**DISCOVERY, "links": []}]}, results=dict(results=[{**RESULT, "repo_url": ""}]), matches=dict(matches=[]))
    d = lab.go("https://www.instagram.com/reel/A1/")["discoveries"][0]
    assert d["findings"][0]["label"] == "search" and d["identification"] == "possible" and "search results only" in d["identification_reason"]
    assert lab.calls()[1]["tools"] == "WebSearch" and "at most 2 searches" in lab.calls()[1]["system"]

def test_a_page_with_the_name_confirms_a_search_result(lab):
    lab.mode("search only")
    lab.answers(summary={**UNDERSTOOD, "discoveries": [{**DISCOVERY, "links": []}]}, results=dict(results=[{**RESULT, "repo_url": ""}]), matches=dict(matches=[]))
    d = lab.go("https://www.instagram.com/reel/A1/")["discoveries"][0]
    assert d["identification"] == "verified" and d["alternatives"] == [] and len(d["findings"]) <= 2

def test_the_program_reads_a_site_itself(monkeypatch):
    class Answer(io.BytesIO):
        headers = __import__("email.message").message.Message()
    page = b"<title>FlowKit &amp; co</title><script>bad()</script><body>Build   agents <b>fast</b></body>"
    monkeypatch.setattr(verify, "_public", lambda host: True); monkeypatch.setattr(verify, "_open", lambda request, timeout: Answer(page))
    assert verify.page("https://flowkit.dev") == ("FlowKit & co Build agents fast", "")
    monkeypatch.setattr(verify, "_open", lambda request, timeout: (_ for _ in ()).throw(ConnectionResetError("forcibly closed")))
    assert verify.CUT.search(verify.page("https://flowkit.dev")[1]) and verify.page("file:///etc/passwd")[0] == ""
    monkeypatch.setattr(verify, "_open", lambda request, timeout: Answer(json.dumps(dict(items=[
        dict(name="flowkit-old", html_url="a", stargazers_count=900), dict(name="Flow-Kit", html_url="b", stargazers_count=5), dict(name="FlowKit", html_url="d", stargazers_count=950, description="Standalone mirror of acme/flowkit, build agents fast"),
        dict(name="FlowKit", html_url="c", stargazers_count=900, description="Build agents fast")])).encode()))
    assert verify.find_repository("Flow Kit", "lets you build agents very fast") == "c" and verify.find_repository("Flow Kit", "a wiki for notes") == ""
    long = "# Plugins\n" + "about many things\n" * 300 + "tidykit | Jane Doe | helps you write less code\n"
    monkeypatch.setattr(verify, "_open", lambda request, timeout: Answer(long.encode()))
    text = verify.readme("https://github.com/acme/plugins", "TidyKit (acme/plugins)")
    assert text.endswith("Further down it says:\ntidykit | Jane Doe | helps you write less code") and len(text) < 2700
    assert "Further" not in verify.readme("https://github.com/acme/plugins", "Plugins")

def test_spoken_titles_mark_where_a_tip_begins(reader):
    pages = [(1.0, picture(["1. Blue paint"]), ["start"]), (3.0, picture(["1. Blue paint", "2. Wide doors"]), ["change"])]
    words = [dict(t=1, text="blue paint"), dict(t=3, text="wide doors")]
    _, screen = watch.choose(pages, words, reader, NONE, 9)
    assert [s["t"] for s in screen] == [1.0, 3.0] and "2. Wide doors" in screen[1]["text"]

def test_timeline_keeps_words_and_screen_together():
    content = worker.Content(sources.Meta(duration=40), [dict(t=1, text="Tip one."), dict(t=5, text="Tip two."), dict(t=6, text="Space.")],
                             screen=[dict(t=t, text=f"example / {x}") for t, x in ((2, "Before"), (5.5, "After"), (7, "after."), (9, "8px"))])
    assert brain._timeline(content).splitlines() == ["[0:01] Tip one.", "[0:02] SCREEN: example / Before", "[0:05] Tip two. Space.",
                                                     "[0:05] SCREEN: After", "[0:09] SCREEN: 8px"]

def test_running_counter_counts_once():
    content = worker.Content(sources.Meta(duration=40), [], screen=[dict(t=t, text=x) for t, x in (
        (1, "$12 billion / Evergreen"), (2, "$25 billion / Evergreen"), (3, "$40 billion"), (9, "$5 billion"), (10, "1. Tip one"), (11, "2. Tip one"))])
    assert brain._timeline(content).splitlines() == ["[0:01] SCREEN: Evergreen", "[0:03] SCREEN: $40 billion", "[0:09] SCREEN: $5 billion",
                                                     "[0:10] SCREEN: 1. Tip one", "[0:11] SCREEN: 2. Tip one"]

@pytest.mark.parametrize("text,value", [("5:48", 348), ("1:02:03", 3723), ("0:16-0:19", 16), ("0:16.5", 16.5), (12.5, 12.5), ("", 0)])
def test_times(text, value): assert brain.seconds(text) == value

def test_answers_are_repaired_not_repeated():
    said = '<summary>A "quoted"\nline</summary> {"title": "T", "points": [{"t": "0:04", "label": "Claim", "text": 5}, "junk"], "category": "AI",' \
           '"tags": "x", "discoveries": null, "useful": "true", "useful_reason": null, "pictures": [], "extra": 1}'
    answer = claude.parse(said, brain.UNDERSTANDING)
    assert answer["summary"] == 'A "quoted"\nline' and answer["points"] == [dict(t="0:04", label="claim", text="5")] and answer["useful"] is True
    assert answer["tags"] == ["x"] and answer["discoveries"] == [] and "extra" not in answer
    for bad in ("nothing", '<summary>x</summary> {"title": "T"}', '<summary>x</summary> {"title": '):
        with pytest.raises(claude.BadAnswer): claude.parse(bad, brain.UNDERSTANDING)

def test_unreadable_answer_is_asked_again_once(lab):
    lab.mode("garbled"); item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["status"] == "done" and [c["kind"] for c in lab.calls()] == ["summary", "summary", "results"] and item["usage"]["calls"] == 3

def test_unlike_things_are_not_compared(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    other = copy.deepcopy(UNDERSTOOD); other["discoveries"][0].update(name="Sourdough starter", what="Feeding schedule with rye flour for a python snake cafe", links=[], verdict="skip")
    lab.answers(summary=other, results=[], matches=[]); lab.go("https://www.instagram.com/reel/A2/")
    assert [c["kind"] for c in lab.calls()][2:] == ["summary"]      # nothing alike, and a clear skip needs no research

def test_analyse_again_replaces_the_result_without_new_research(web):
    lab = web; first = lab.go("https://www.instagram.com/reel/A1/")
    lab.answers(summary={**UNDERSTOOD, "summary": "- Second"}, results=dict(results=[]), matches=dict(matches=[]))
    status, _ = lab.page("POST", f"/api/items/{first['id']}/again", "{}", Host="127.0.0.1", X_Reelr="1")
    assert status == 200
    for _ in range(100):
        if lab.library.next_item() is None: break
        lab.go()
    second = lab.app.item(first["id"])
    assert second["summary"] == "- Second" and second["folder"] == first["folder"] and not second["repeat"]
    assert [c["kind"] for c in lab.calls()] == ["summary", "results", "summary"] and len(second["discoveries"]) == 1
    assert [p.name for p in (lab.config.root / second["folder"]).parent.iterdir()] == [Path(second["folder"]).name]

@pytest.mark.parametrize("research", [True, False])
def test_things_no_longer_found_disappear_but_paid_research_stays(lab, research):
    found = {**DISCOVERY, "research": research}
    lab.answers(summary={**UNDERSTOOD, "discoveries": [found]}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://www.instagram.com/reel/A1/")
    lab.answers(summary={**UNDERSTOOD, "discoveries": []}, results=[], matches=[]); lab.library.again(item["id"]); lab.go()
    assert lab.app.discoveries({}) == [] and lab.app.state()["discoveries"] == 0 and all(r["kind"] == "item" for r in lab.library.search("flowkit"))
    assert len(lab.library.all("SELECT * FROM discoveries")) == research
    lab.answers(summary=UNDERSTOOD, results=[], matches=dict(matches=[])); again = lab.go("https://www.instagram.com/reel/A2/")
    assert [d["researched"] for d in again["discoveries"]] == [1] if research else True

def test_a_general_technique_is_not_researched(lab):
    lab.answers(summary={**UNDERSTOOD, "discoveries": [{**DISCOVERY, "name": "Idea Garden", "kind": "technique", "links": []}]}, results=[], matches=[])
    lab.go("https://www.instagram.com/reel/A1/")
    assert [c["kind"] for c in lab.calls()] == ["summary"]
    assert worker.findable(dict(kind="trading strategy concept", links=[], named=True, clues=[])) and worker.findable(dict(kind="technique", links=["x.com"]))
    assert worker.findable(dict(kind="AI tool", links=[], named=True, clues=[])) and not worker.findable(dict(kind="AI tool", links=[], named=False, clues=[]))

def test_remarks_about_the_video_are_dropped():
    text = """- Boasting about win rate, no evidence shown; mostly promo for the next part.
- Gyms earn when members stay away.
- He waters the plants early in the morning \N{EM DASH} but no fixed amount is given as a rule.
- No install command, name, or link was actually given in the material.
- Make sure the API key is not shown in logs, and promote the build to production."""
    assert brain.without_remarks(text).splitlines() == ["- Gyms earn when members stay away.", "- He waters the plants early in the morning.",
                                                        "- Make sure the API key is not shown in logs, and promote the build to production."]

def test_the_useful_half_of_a_remark_stays():
    text = """- Self-promotion for a company, offering a tool that sorts invoices.
- Combine two newsletters with one issue a week each (his opinion, not proven on screen).
- No mechanics, rules, or performance details are given.
- Note: the spoken names conflict with the written description, so check them.
- It asks viewers to comment to get the link, so there's nothing concrete to act on yet."""
    assert brain.without_remarks(text).splitlines() == ["- A company, offering a tool that sorts invoices.", "- Combine two newsletters with one issue a week each (his opinion)."]

def test_brackets_never_cost_the_sentence():
    text = """- Gyms earn when members stay away, so remind them to come (his opinion/strategy, no concrete rules given).
- An open-source tool converts 500 pages in 2.5 seconds (creator's claim, no evidence shown).
- The creator also sends a "recipe file" in exchange for commenting "recipe"."""
    assert brain.without_remarks(text).splitlines() == ["- Gyms earn when members stay away, so remind them to come (his opinion/strategy).",
                                                        "- An open-source tool converts 500 pages in 2.5 seconds (creator's claim)."]

def test_a_kept_video_never_loses_its_whole_summary(lab):
    lab.answers(summary={**UNDERSTOOD, "summary": "- No steps are given."}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    assert lab.go("https://www.instagram.com/reel/A1/")["summary"] == "- No steps are given."
    lab.answers(summary={**UNDERSTOOD, "discoveries": [{**DISCOVERY, "name": "Review code", "named": False, "links": [], "kind": "best practice"}]}, results=[], matches=dict(matches=[]))
    assert lab.go("https://www.instagram.com/reel/A2/")["discoveries"] == []

HOLDS = dict(proof="Jane measured 2x on real sites, not 4x.", danger="", simpler="A plain script.", decision="watch", decision_reason="Only for large jobs.",
             sources=["https://jane.dev/test", "https://made-up.dev/x"])

def test_the_deeper_look_opens_the_pages_itself_and_happens_once(lab, monkeypatch):
    opened = []
    def page(url, length=0):
        opened.append(url)
        return ("", "ConnectionResetError forcibly closed") if "bad" in url else ("Intro. " * 300 + "I ran FlowKit on 50 sites and got 2x. " + "More. " * 300, "")
    pages = [dict(url=u, about="test") for u in ("https://jane.dev/test", "https://github.com/acme/flowkit", "https://bad-site.dev/x")]
    lab.answers(summary=UNDERSTOOD, results=dict(results=[{**RESULT, "decision": "use"}]), matches=dict(matches=[]), pages=dict(pages=pages), proof=HOLDS)
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert deeper.waiting(lab.config, lab.library) is None      # off until it is turned on
    monkeypatch.setattr(verify, "page", page); lab.config.deeper_for = ["use"]
    find = deeper.waiting(lab.config, lab.library); lab.worker._deeper(find)
    d = lab.app.item(item["id"])["discoveries"][0]
    assert d["decision"] == "watch" and d["deeper"]["sources"] == ["https://jane.dev/test"] and d["deeper"]["before"]["decision"] == "use"
    assert opened == ["https://jane.dev/test", "https://bad-site.dev/x"] and lab.library.avoided() == ["bad-site.dev"]
    search, judge = lab.calls()[-2:]
    assert (search["tools"], judge["tools"], search["model"]) == ("WebSearch", "", "haiku") and "got 2x" in judge["text"] and len(judge["text"]) < 4000
    assert "Tested by others: Jane" in next(lab.config.root.rglob("summary.md")).read_text() and lab.app.item(item["id"])["usage"]["calls"] == 4
    lab.config.deeper_for = ["use", "watch"]; assert deeper.waiting(lab.config, lab.library) is None

def test_without_outside_pages_nothing_becomes_better(lab):
    lab.answers(summary=UNDERSTOOD, results=dict(results=[{**RESULT, "decision": "use"}]), matches=dict(matches=[]), pages=dict(pages=[]), proof={**HOLDS, "decision": "use"})
    lab.go("https://www.instagram.com/reel/A1/")
    answer = deeper.run(lab.config, lab.library, lab.library.one("SELECT * FROM discoveries"))
    assert answer["proof"].startswith("Nobody") and answer["decision"] == "watch" and answer["sources"] == []

def test_excerpt_takes_the_passages_about_the_find():
    text = "x " * 2000 + "Sample Browser is new. " + "y " * 2000 + "Sample Browser took 3 seconds on 9 sites. " + "z " * 2000
    part = deeper.excerpt(text, "Sample Browser")
    assert "is new" in part and "3 seconds" in part and len(part) <= 2400 and deeper.excerpt(text, "Flow Kit") == ""

def test_repositories_in_the_caption_reach_their_finds(monkeypatch):
    text = ("Install jane/teamkit so Claude Code works like a team, with review and/or QA. Add tidykit from acme/plugins to keep AI slop out.\n"
            "Load joe/skills, a library of skills built on decades of engineering experience. Open 24/7, see https://acme.dev/a/b")
    monkeypatch.setattr(verify, "github", lambda url: dict(exists="and/or" not in url))
    found = [dict(name=n, what=w, links=[]) for n, w in (("TeamKit", "an engineering team"), ("TidyKit", "keeps slop out"), ("JStack", "A library of skills with habits of experienced engineers"), ("NoteKit", "a notebook for plans"))]
    worker.assign_repositories(found, text)
    assert [d.get("repo", "").removeprefix("https://github.com/") for d in found] == ["jane/teamkit", "acme/plugins", "joe/skills", ""]

def test_leftovers_of_a_caption_are_not_stored():
    assert caption.beyond("One good meal proves nothing.\nHere is what spoiled the rest of them all.\n(Marked as a paid partnership)", "Four tests") == ""
    long = "The scanner reads the price list every hour and ranks the ten largest changes by how long they stay. " * 2 + "It ignores changes that vanish within a day because shops make them only to be seen by others."
    assert "vanish" in caption.beyond(long, "A scanner")

def test_a_list_with_numbered_titles_is_watched_at_once(lab, tmp_path):
    talk(lab); reel = video(tmp_path / "tips.mp4", [(3, picture([f"{i}. Blue paint"])) for i in range(1, 5)])
    monkey = sources.download_reel
    sources.download_reel = lambda url, folder: (reel, sources.Meta("Tips", "acme", "", None, url))
    try: item = lab.go("https://www.instagram.com/reel/A1/")
    finally: sources.download_reel = monkey
    assert "SCREEN: 1. Blue paint" in lab.calls()[0]["text"] and "LENGTH: 0:12" in lab.calls()[0]["text"] and item["status"] == "done"

def test_matches_count_even_with_wrong_finding_numbers(monkeypatch):
    stored = lambda i: dict(id=i, name=f"S{i}", kind="tool", description="", repo_url="", official_url="")
    new = dict(name="N", kind="tool", what="", evidence="")
    monkeypatch.setattr(brain, "ask", lambda *a, **k: dict(matches=[dict(index=0, stored_id=7, new_info=""), dict(index=1, stored_id=8, new_info=""), dict(index=2, stored_id=99, new_info="")]))
    out = brain.compare(config.Config(), [(2, new, [stored(7), stored(5)]), (3, new, [stored(8), stored(5)]), (4, new, [stored(5)])], claude.Usage())
    assert {i: m["stored_id"] for i, m in out.items()} == {2: 7, 3: 8}
    routines = {**stored(31), "name": "Acme Cloud Routines"}
    monkeypatch.setattr(brain, "ask", lambda *a, **k: dict(matches=[dict(index=0, stored_id=31, new_info="")]))
    out = brain.compare(config.Config(), [(5, {**new, "name": "Zephyr"}, [routines]), (6, {**new, "name": "Acme Cloud routines"}, [routines])], claude.Usage())
    assert list(out) == [6]

def test_github_readme_replaces_opening_the_page(lab):
    lab.go("https://www.instagram.com/reel/A1/")
    assert "Its README begins".lower() in lab.calls()[1]["text"].lower() and "builds agents from blocks" in lab.calls()[1]["text"]
    assert links.repository("joe/skills") == "https://github.com/joe/skills" and links.repository("24/7") == "24/7" and links.repository("https://a.b/c") == "https://a.b/c"

def test_repeats_of_the_summary_are_dropped(lab):
    talk(lab)
    lab.answers(summary={**UNDERSTOOD, "enough": False, "summary": "- Open the github page of acme flowkit. Welcome", "points": [dict(t=1, label="heard", text="Open the flowkit page")]},
                results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["points"] == [] and item["frames"] == []
    assert caption.beyond("Open the flowkit page.\nDocs: https://acme.dev/x", item["summary"]) == "Docs: https://acme.dev/x"

def test_same_page_again():
    page = ["Model Accuracy Price", "Alpha seventy cheap", "Beta eighty costly 1200"]
    assert watch.same_page(page, ["Alpha seventy cheap", "Beta eighty costly 1350", "Gamma"]) and not watch.same_page(["1. Blue paint", "Before", "After"], ["2. Wide doors", "Before", "After"])

def test_share_link_to_known_reel(lab, monkeypatch):
    lab.go("https://www.instagram.com/reel/A1/")
    monkeypatch.setattr(sources, "resolve_share", lambda url: links.parse("https://www.instagram.com/reel/A1/"))
    assert lab.go("https://www.instagram.com/share/reel/ZZ/") is None and lab.app.item(1)["shared"] == 2

def test_shutdown_recovers(lab):
    item = lab.add("https://www.instagram.com/reel/A1/")
    lab.library.update("items", item["id"], status="working")
    assert lab.library.recover() == 1 and lab.library.next_item()["id"] == item["id"]

@pytest.mark.parametrize("captions", [True, False])
def test_youtube(lab, monkeypatch, captions):
    words = [dict(t=1, end=2, text="hello")] if captions else []
    monkeypatch.setattr(sources, "open_youtube", lambda url: sources.YouTube(sources.Meta("Talk", "acme", "", 600, url), {}, words, "creator" if captions else ""))
    monkeypatch.setattr(sources, "previews", lambda y: [(0, picture()), (5, picture()), (300, picture(["Diagram"], (30, 60, 200)))])
    monkeypatch.setattr(sources, "sound", lambda y: ("stream", {}))
    monkeypatch.setattr(sources, "frames_at", lambda y, times: [(t, picture(["Architecture"])) for t in times])
    lab.answers(look={**LOOKED, "additions": ["Diagram: A to B"]}, summary={**UNDERSTOOD, "pictures": [dict(t=300, why="diagram", look=True)]}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://youtu.be/AbCdEfGhIjk")
    assert item["status"] == "done", item["error"]
    assert [f["t"] for f in item["frames"]] == [300] and item["transcript"] and not lab.downloads
    assert [c["kind"] for c in lab.calls()] == ["summary", "look", "results"] and item["summary"].endswith("- Diagram: A to B")
    assert "Architecture" in lab.calls()[1]["text"] and lab.calls()[0]["images"] == 1

def test_youtube_without_sharp_frames(lab, monkeypatch):
    monkeypatch.setattr(sources, "open_youtube", lambda url: sources.YouTube(sources.Meta("Talk", "acme", "", 600, url), {}, [dict(t=1, end=2, text="hello")], "creator"))
    monkeypatch.setattr(sources, "previews", lambda y: [(300, picture())])
    monkeypatch.setattr(sources, "frames_at", lambda *a: (_ for _ in ()).throw(OSError("403")))
    lab.answers(look=LOOKED, summary={**UNDERSTOOD, "pictures": [dict(t=301, why="diagram", look=True)]}, results=dict(results=[RESULT]), matches=dict(matches=[]))
    item = lab.go("https://youtu.be/AbCdEfGhIjk")
    assert item["status"] == "done" and "preview" in item["notes"][0]

def test_preview_from_another_moment(monkeypatch):
    slide, face = picture(["Slide"], (30, 60, 200)), picture((), (200, 180, 160))
    y = sources.YouTube(sources.Meta(duration=100), {}, [], "")
    monkeypatch.setattr(sources, "frames_at", lambda y, times: [(t, slide if t >= 55 else face) for t in sorted(times)])
    [(wanted, t, image)] = worker.matching(y, [50], [(40, face), (50, slide), (60, slide)])
    assert (wanted, t) == (50, 55) and image is slide

def test_unresearched_technique_has_a_verdict(lab):
    lab.answers(summary={**UNDERSTOOD, "discoveries": [{**DISCOVERY, "research": False, "verdict": "skip"}]}, results=[], matches=[])
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert item["discoveries"][0]["decision"] == "skip" and "video only" in item["discoveries"][0]["decision_reason"] and not item["skipped"]

# ------------------------------------------------ servers

@pytest.fixture
def web(lab):
    lab.config.page_port = lab.config.phone_port = 0
    page, phone = server.serve(lab.app)
    def call(which, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", which.server_port, timeout=10)
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse(); data = r.read(); c.close()
        return r.status, data
    lab.page = lambda *a, **k: call(page, *a, **k); lab.phone = lambda *a, **k: call(phone, *a, **k)
    yield lab
    page.shutdown(); phone.shutdown(); page.server_close(); phone.server_close()

def test_phone(web, clip):
    text = json.dumps(dict(text="https://www.instagram.com/reel/A1/"))
    assert web.phone("POST", "/share", text)[0] == 401 and web.phone("POST", "/share", text, Authorization="Bearer wrong")[0] == 401
    ok = dict(Authorization="Bearer secret")
    assert web.phone("POST", "/share", text, **ok)[0] == 200 and web.phone("GET", "/ping", **ok)[0] == 200
    assert web.phone("POST", "/share", json.dumps(dict(text="https://example.com")), **ok)[0] == 422
    assert web.phone("GET", "/api/state", **ok)[0] == 404 and web.phone("GET", "/pair")[0] == 401 and web.phone("GET", "/pair?t=secret")[0] == 200
    status, data = web.phone("POST", "/upload", clip.read_bytes(), X_Name="..%2F..%2Fx.exe", X_Text="note", **ok)
    assert status == 200 and [p.suffix for p in (web.config.root / "_waiting").iterdir()] == [".mp4"]
    assert not json.loads(web.phone("POST", "/upload", clip.read_bytes(), **ok)[1])["items"][0]["new"]
    web.library.update("items", 1, status="failed")
    item = web.go()
    assert item["status"] == "done" and item["kind"] == "file" and not list(web.config.root.rglob("*.mp4"))

def test_page(web):
    web.go("https://www.instagram.com/reel/A1/")
    item = web.app.item(1)
    for path in ("/", "/web/app.js", "/web/style.css", "/api/state", "/api/items", "/api/items?view=skipped", "/api/items/1", "/api/discoveries", "/api/discoveries/1", "/api/pairing",
                 f"/frames/1/{item['frames'][0]['file']}"):
        assert web.page("GET", path)[0] == 200, path
    assert len(json.loads(web.page("GET", "/api/search?q=flowk")[1])) == 2 and web.page("GET", "/api/search?q=%22%27*(")[0] == 200
    assert web.page("GET", "/", Host="evil.com")[0] == 403
    assert web.page("POST", "/api/add", json.dumps(dict(text="https://youtu.be/AbCdEfGhIjk")))[0] == 403
    assert web.page("POST", "/api/add", json.dumps(dict(text="https://youtu.be/AbCdEfGhIjk")), X_Reelr="1")[0] == 200
    for bad in ("/frames/1/..%2Flibrary.db", "/web/..%2Fconfig.py", "/web/index.html", "/api/items/99", "/frames/1/summary.md"):
        assert web.page("GET", bad)[0] == 404, bad

# ------------------------------------------------ small things

def test_names():
    assert files.safe_name('a/b:c*?"<>|. ') == "a b c" and files.safe_name("CON") != "CON" and files.safe_name("...") and len(files.safe_name("x" * 300)) <= 70
    assert files.category_name("ai project", ["AI projects"]) == "AI projects" and files.category_name("Skipped", []) == "Other" and files.category_name("_waiting", []) == "Other"

def test_private_addresses_are_not_opened():
    for url in ("http://127.0.0.1:8765/", "http://192.168.1.1/", "http://localhost/", "file:///etc/passwd", "http://100.100.1.1/"):
        assert verify.check(url) == "missing", url

def test_windows_wrapper(tmp_path):
    native = tmp_path / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"; native.parent.mkdir(parents=True); native.touch()
    assert claude.launcher(str(tmp_path / "claude.cmd")) == [str(native)] and claude.launcher("/x/claude") == ["/x/claude"]


# ------------------------------------------------ unsafe sites

def test_blocked_site_becomes_a_warning(lab):
    (lab.dir / "blocked").write_text("https://www.bad-example.com/")
    result = {**RESULT, "findings": [dict(text="See https://bad-example.com/x", label="verified", source="https://bad-example.com/x")],
              "alternatives": [dict(name="Bad", url="https://app.bad-example.com/", difference="Worth checking"), dict(name="Good", url="https://good.dev", difference="")]}
    lab.answers(summary=UNDERSTOOD, results=dict(results=[result]), matches=dict(matches=[]))
    d = lab.go("https://www.instagram.com/reel/A1/")["discoveries"][0]
    assert "bad-example.com" in d["warning"]
    assert d["findings"][0] == dict(text="See bad-example.com/x", label="claim", source="") and lab.library.avoided() == ["bad-example.com"]
    summary = next(lab.config.root.rglob("summary.md")).read_text()
    assert "**Warning.**" in summary and "https://bad" not in summary and "https://www.bad" not in summary
    other = copy.deepcopy(UNDERSTOOD); other["discoveries"][0].update(name="Zzz", what="qqq", links=[])
    lab.answers(summary=other, results=dict(results=[{**result, "name": "Zzz", "repo_url": "", "official_url": "https://bad-example.com", "decision": "use"}]), matches=dict(matches=[]))
    (lab.dir / "blocked").unlink()
    d = lab.go("https://www.instagram.com/reel/A2/")["discoveries"][-1]
    assert "WebFetch(domain:bad-example.com)" in lab.calls()[-1]["denied"]
    assert (d["official_url"], d["decision"]) == ("", "watch") and d["warning"].count("bad-example.com") == 1

def test_blocked_site_without_a_place_is_noted(lab):
    (lab.dir / "blocked").write_text("https://elsewhere.com/")
    item = lab.go("https://www.instagram.com/reel/A1/")
    assert "elsewhere.com" in item["notes"][-1] and not item["discoveries"][0]["warning"]

def test_avoid_cleans_stored_results(lab):
    lab.answers(summary=UNDERSTOOD, results=dict(results=[{**RESULT, "findings": [dict(text="Compare Example", label="claim", source="https://shop.example/")]}]), matches=dict(matches=[]))
    lab.go("https://www.instagram.com/reel/A1/")
    assert "shop.example" in next(lab.config.root.rglob("summary.md")).read_text()
    assert worker.avoid_site(lab.config, lab.library, "https://shop.example/") == 1
    d = lab.app.discovery(1)
    assert d["findings"][0]["source"] == "" and "shop.example" in d["warning"]
    assert "https://shop.example" not in next(lab.config.root.rglob("summary.md")).read_text()
    assert worker.avoid_site(lab.config, lab.library, "shop.example") == 0

def test_blocked_site_is_opened_once(monkeypatch):
    opened = []
    monkeypatch.setattr(verify, "check", lambda url: opened.append(url) or "blocked")
    assert set(verify.check_all(["https://a.com/1", "https://www.a.com/2", "https://b.com/"], ["b.com"]).values()) == {"blocked"} and opened == ["https://a.com/1"]

@pytest.mark.parametrize("error,url,status", [
    (ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host"), "https://x.dev", "blocked"),
    (ConnectionResetError(10054, "forcibly closed"), "https://github.com/a/b", "unreachable"), (TimeoutError("timed out"), "https://x.dev", "unreachable")])
def test_cut_connection(monkeypatch, error, url, status):
    def fail(*a, **k): raise error
    monkeypatch.setattr(verify.socket, "getaddrinfo", lambda *a: []); monkeypatch.setattr(verify, "_public", lambda h: True); monkeypatch.setattr(verify, "_open", fail)
    assert verify.check(url) == status

def test_no_internet_blames_no_site(monkeypatch):
    monkeypatch.setattr(verify, "check", lambda url: "blocked"); monkeypatch.setattr(verify, "github", lambda url: {})
    result = {**copy.deepcopy(RESULT), "official_url": "https://a.dev", "repo_url": "https://b.dev", "docs_url": "", "findings": [], "alternatives": []}
    assert worker.check_links({1: result}) == [] and result["official_url"] == "https://a.dev" and not result["warning"]

# ------------------------------------------------ usage

def test_usage_counts_failed_attempts_and_helper_models():
    use = claude.Usage()
    use.add("research", {"duration_ms": 1000, "total_cost_usd": 0.1, "usage": {"input_tokens": 1}, "modelUsage": {
        "a": dict(inputTokens=10, cacheCreationInputTokens=20, cacheReadInputTokens=30, outputTokens=5), "b": dict(inputTokens=100, outputTokens=1)}})
    again = claude.Usage(json.loads(json.dumps(use.as_dict())))
    again.add("research", {"usage": {"input_tokens": 4, "output_tokens": 2}})
    assert again.as_dict() == {"calls": 2, "in": 164, "cached": 30, "out": 8, "cost": 0.1, "seconds": 1.0,
                               "steps": {"research": {"in": 164, "cached": 30, "out": 8, "cost": 0.1, "seconds": 1.0}}, "limits": {}}

def test_limits_seen_during_a_video():
    use = claude.Usage(); say = lambda share, resets=5: use.window({"unifiedWindows": {"five_hour": {"utilization": share, "resetsAt": resets}}})
    say(.13); say(.15)
    assert use.as_dict()["limits"] == {"five_hour": {"from": .13, "to": .15, "resets": 5}}
    say(.01, 9); assert use.as_dict()["limits"]["five_hour"]["from"] == .01

def test_plan_limits(web):
    lab = web; lab.go("https://www.instagram.com/reel/A1/")
    found = json.loads(lab.page("GET", "/api/usage", Host="127.0.0.1")[1])
    assert found["limits"] == [dict(name="Current session", used=10.0, resets="Jan 5, 1:00am"), dict(name="Current week (all models)", used=20.0, resets="Jan 9, 2030, 6pm")]
    assert len(found["items"]) == 1 and found["items"][0]["usage"]["calls"] == 2

def test_remarks_behind_addresses(lab):
    lab.answers(summary=UNDERSTOOD, results=dict(results=[{**RESULT, "official_url": "https://flowkit.dev (via search snippet; 403)", "docs_url": "none"}]), matches=dict(matches=[]))
    d = lab.go("https://www.instagram.com/reel/A1/")["discoveries"][0]
    assert (d["official_url"], d["docs_url"]) == ("https://flowkit.dev", "")

def test_failed_attempt_is_counted(lab):
    lab.add("https://www.instagram.com/reel/A1/")
    lab.mode("limit"); lab.worker.run(lab.library.next_item()); lab.mode("")
    assert lab.library.one("SELECT usage FROM items")["usage"]["calls"] == 1
    lab.worker.run(lab.library.next_item())
    assert lab.library.one("SELECT usage FROM items")["usage"]["calls"] == 3

def test_original_language_of_dubbed_videos():
    info = dict(language=None, formats=[dict(language="ar", language_preference=-1), dict(language="en-US", language_preference=10)],
                automatic_captions={"ar": [1], "en": [2]})
    assert sources.pick_captions(info) == ([2], "automatic")

# ------------------------------------------------ posts with pictures

SERVER = "https://scontent.cdninstagram.com/v/1.jpg"
FULL, SMALLER, SQUARE = "dst-jpg_e35_tt6", "dst-jpg_e35_p1080x1080_tt6", "c0.174.1440.1440a_dst-jpg_e35_s1080x1080_tt6"

def thumbs(*kinds):
    return [dict(url=f"{SERVER}?stp={k}" if k else SERVER) for k in kinds]

def test_a_post_keeps_its_address():
    post, reel = links.parse("https://www.instagram.com/p/AbC/?img_index=2"), links.parse("https://www.instagram.com/reel/AbC/")
    assert post.key == reel.key == "ig:AbC" and post.kind == "instagram"
    assert post.url == "https://www.instagram.com/p/AbC/" and reel.url == "https://www.instagram.com/reel/AbC/"

@pytest.mark.parametrize("kinds,best", [
    ((SQUARE, "dst-jpg_e35_p240x240_tt6", FULL, SMALLER), FULL), ((FULL, SQUARE, SMALLER), FULL),
    ((SQUARE, "dst-jpg_e35_p640x640_sh2.08_tt6", SMALLER), SMALLER), (("c0.174.1440.1440a_dst-jpg_e35_s150x150_tt6", SQUARE), SQUARE),
    ((SQUARE, ""), ""), (("something_new", SQUARE), "something_new")])
def test_the_whole_picture_is_chosen(kinds, best):
    assert sources.best_picture(dict(thumbnails=thumbs(*kinds))) == thumbs(best)[0]["url"]

def test_the_best_picture_without_any_list():
    assert sources.best_picture(dict(thumbnail="https://a.fbcdn.net/x.jpg", thumbnails=[])) == "https://a.fbcdn.net/x.jpg"
    assert sources.best_picture({}) == ""

def instagram(monkeypatch, info):
    """Stands in for yt-dlp and tells what was asked of it."""
    asked = []
    class Y:
        def __init__(s, options): s.params = dict(options)
        def __enter__(s): return s
        def __exit__(s, *a): pass
        def extract_info(s, url, download=True, process=True):
            asked.append(("look", download, process, s.params["ignore_no_formats_error"]))
            return copy.deepcopy(info)
        def process_ie_result(s, found, download=True):
            asked.append(("download", download, s.params["ignore_no_formats_error"]))
            Path(s.params["outtmpl"].replace("%(ext)s", "mp4")).write_bytes(b"film")
            return found
    monkeypatch.setattr(sources.yt_dlp, "YoutubeDL", Y)
    return asked

SLIDE = dict(formats=[], duration=None, thumbnails=thumbs(SQUARE, FULL))
FILM = dict(formats=[dict(url="v")], duration=8.0, thumbnails=thumbs(SQUARE, SMALLER))
ABOUT = dict(channel="acme", uploader="Acme Inc", description="The caption", timestamp=1735689600)

@pytest.mark.parametrize("info,videos", [
    (dict(_type="playlist", entries=[SLIDE, SLIDE], **ABOUT), [False, False]), ({**SLIDE, **ABOUT, "title": "Video by acme"}, [False]),
    (dict(_type="playlist", entries=[FILM, SLIDE], **ABOUT), [True, False])])
def test_a_post_with_pictures_is_not_downloaded(monkeypatch, tmp_path, info, videos):
    asked = instagram(monkeypatch, info)
    path, meta = sources.download_reel("https://www.instagram.com/p/A1/", tmp_path)
    assert path is None and asked == [("look", False, False, True)] and [s["video"] for s in meta.slides] == videos
    assert (meta.title, meta.author, meta.caption, meta.duration, meta.published) == ("Post by acme", "acme", "The caption", None, "20250101")
    assert meta.slides[-1]["url"].endswith(FULL)

@pytest.mark.parametrize("info", [{**FILM, **ABOUT}, dict(_type="playlist", entries=[FILM, FILM], **ABOUT)])
def test_videos_are_downloaded_from_one_answer(monkeypatch, tmp_path, info):
    asked = instagram(monkeypatch, info)
    path, meta = sources.download_reel("https://www.instagram.com/reel/A1/", tmp_path)
    assert path == tmp_path / "reel.mp4" and asked == [("look", False, False, True), ("download", True, False)]
    assert meta.caption == "The caption" and meta.slides == []

def test_a_refused_post_can_be_tried_again(monkeypatch, tmp_path):
    instagram(monkeypatch, None)
    monkeypatch.setattr(sources.yt_dlp.YoutubeDL, "extract_info",
                        lambda *a, **k: (_ for _ in ()).throw(sources.yt_dlp.utils.DownloadError("login required")))
    with pytest.raises(sources.Unavailable) as error: sources.download_reel("https://www.instagram.com/p/A1/", tmp_path)
    assert error.value.retry

def served(monkeypatch, data):
    monkeypatch.setattr(sources, "_open", lambda url: io.BytesIO(data))

def as_jpeg(image):
    out = io.BytesIO(); image.save(out, "JPEG"); return out.getvalue()

def test_only_instagrams_pictures_are_fetched(monkeypatch):
    served(monkeypatch, as_jpeg(picture(size=(1440, 1788))))
    assert sources.fetch_picture(SERVER).size == (1440, 1788) and sources.fetch_picture("https://x.fbcdn.net/a.jpg")
    for url in ("http://scontent.cdninstagram.com/a.jpg", "https://evil.com/a.jpg", "https://cdninstagram.com.evil.com/a.jpg",
                "https://evilfbcdn.net/a.jpg", "file:///c:/a.jpg", ""):
        with pytest.raises(ValueError): sources.fetch_picture(url)
    with pytest.raises(ValueError): sources._Redirects().redirect_request(None, None, 302, "", {}, "https://evil.com/a.jpg")

def test_broken_and_gigantic_pictures_are_refused(monkeypatch):
    for data in (b"not a picture", as_jpeg(picture())[:200], as_jpeg(Image.new("RGB", (2000, 40))), as_jpeg(Image.new("RGB", (10, 10)))):
        served(monkeypatch, data)
        with pytest.raises((OSError, ValueError)): sources.fetch_picture(SERVER)
    served(monkeypatch, as_jpeg(picture()))
    monkeypatch.setattr(sources, "MAX_PIXELS", 1000)
    with pytest.raises(ValueError): sources.fetch_picture(SERVER)
    monkeypatch.setattr(sources, "MAX_PICTURE", 100)
    with pytest.raises(ValueError): sources.fetch_picture(SERVER)

def test_at_most_twenty_slides(monkeypatch):
    monkeypatch.setattr(sources, "fetch_picture", lambda url: picture())
    pictures, missing = sources.fetch_slides([dict(url=str(i), video=False) for i in range(25)])
    assert [n for n, _ in pictures] == list(range(1, 21)) and missing == []

TOLD = {**UNDERSTOOD, "points": [dict(t="2", label="claim", text="Saves 10 hours")], "pictures": [dict(t="2", why="the steps", look=True)]}

def post(lab, monkeypatch, slides, videos=(), broken=(), answer=TOLD):
    """A fake Instagram post. `slides`: the lines of text on each picture."""
    lab.fetched = []
    def download(url, folder):
        lab.downloads.append(url)
        found = [dict(url=str(i), video=i in videos) for i in range(1, len(slides) + 1)]
        return None, sources.Meta("Post by acme", "acme", "The pruning tool costs 9 dollars a month for small gardens.", None, url, slides=found)
    def fetch(url):
        lab.fetched.append(url)
        if int(url) in broken: raise OSError("no connection")
        return picture(slides[int(url) - 1], size=(720, 900))
    monkeypatch.setattr(sources, "download_reel", download)
    monkeypatch.setattr(sources, "fetch_picture", fetch)
    lab.answers(summary=answer, results=dict(results=[RESULT]), matches=dict(matches=[]))

THREE = [["Grow tomatoes"], ["Water every morning"], ["Prune in summer"]]

def test_post(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["status"] == "done", item["error"]
    assert item["kind"] == "post" and item["url"] == "https://www.instagram.com/p/A1/" and item["duration"] is None
    assert [f["t"] for f in item["frames"]] == [2] and item["frames"][0]["file"] == "slide-02.jpg" and item["notes"] == []
    assert [l["t"] for l in item["transcript"]] == [1, 2, 3] and "morning" in item["transcript"][1]["text"]
    folder = lab.config.root / item["folder"]
    assert sorted(p.name for p in folder.iterdir()) == ["slide-02.jpg", "summary.md"]
    assert Image.open(folder / "slide-02.jpg").size == (720, 900)      # uncropped
    text = (folder / "summary.md").read_text(encoding="utf-8")
    assert "acme \u00b7 Post \u00b7 [original]" in text and "- Slide 2 \u00b7" in text and "0:0" not in text
    assert item["discoveries"][0]["identification"] == "verified" and item["category"] == "AI projects"
    assert [c["kind"] for c in lab.calls()] == ["summary", "results"]
    asked = lab.calls()[0]
    assert asked["images"] == 1 and "SLIDE 1: Grow tomatoes" in asked["text"] and "SLIDE 3: Prune" in asked["text"]
    assert "LENGTH" not in asked["text"] and "TIMELINE" not in asked["text"] and "small gardens" in asked["text"]
    assert "post of pictures" in asked["system"] and "Choose at most 4 pictures" in asked["system"]
    assert lab.library.search("tomatoes")[0]["ref"] == item["id"]
    assert not (lab.config.root / "_waiting").exists()

def test_slides_without_text(lab, monkeypatch):
    post(lab, monkeypatch, [[], []])
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["status"] == "done", item["error"]
    assert "SLIDE 2: (no text)" in lab.calls()[0]["text"] and lab.calls()[0]["images"] == 1
    assert item["transcript"] == [] and item["frames"][0]["file"] == "slide-02.jpg"

def test_a_slide_that_does_not_exist_is_not_kept(lab, monkeypatch):
    post(lab, monkeypatch, THREE, answer={**TOLD, "pictures": [dict(t="9", why="x", look=False)]})
    assert lab.go("https://www.instagram.com/p/A1/")["frames"] == []

def test_missing_slides_and_videos_are_noted(lab, monkeypatch):
    post(lab, monkeypatch, THREE, videos=(2,), broken=(3,))
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["status"] == "done" and "could not be fetched: 3." in item["notes"][0] and "videos in this post were not watched" in item["notes"][1]
    assert "KNOWN GAPS" in lab.calls()[0]["text"] and "SLIDE 3" not in lab.calls()[0]["text"]

def test_a_post_without_any_picture_is_tried_again(lab, monkeypatch):
    post(lab, monkeypatch, THREE, broken=(1, 2, 3))
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["status"] == "queued" and item["retry_at"] and item["kind"] == "instagram" and lab.calls() == []
    post(lab, monkeypatch, THREE)
    lab.app.retry(item["id"])
    assert lab.go()["status"] == "done"

def test_an_old_failed_post_works_on_retry(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    item = lab.add("https://www.instagram.com/p/A1/")
    lab.library.update("items", item["id"], url="https://www.instagram.com/reel/A1/")      # as it was stored before
    done = lab.go()
    assert done["status"] == "done" and done["url"] == "https://www.instagram.com/p/A1/"

def test_a_skipped_post_keeps_only_the_reason(lab, monkeypatch):
    post(lab, monkeypatch, THREE, answer={**TOLD, "useful": False, "useful_reason": "Empty hype.", "discoveries": []})
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["skipped"] and item["frames"] == item["points"] == []
    assert [l["t"] for l in item["transcript"]] == [1, 2, 3]

def test_claude_limit_keeps_the_slides(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    lab.mode("limit")
    item = lab.go("https://www.instagram.com/p/A1/")
    assert item["status"] == "queued" and item["kind"] == "post" and len(lab.fetched) == 3
    lab.mode("")
    item = lab.go()
    assert item["status"] == "done", item["error"]
    assert len(lab.downloads) == 1 and len(lab.fetched) == 3 and item["frames"][0]["file"] == "slide-02.jpg"
    assert "SLIDE 3: Prune" in lab.calls()[-2]["text"] and not (lab.config.root / "_waiting").exists()

def test_limit_during_research_keeps_the_chosen_slides(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    real = brain.research
    monkeypatch.setattr(brain, "research", lambda *a: (_ for _ in ()).throw(claude.LimitReached("limit")))
    lab.go("https://www.instagram.com/p/A1/")
    monkeypatch.setattr(brain, "research", real)
    item = lab.go()
    assert [f["file"] for f in item["frames"]] == ["slide-02.jpg"] and len(lab.fetched) == 3
    assert [c["kind"] for c in lab.calls()] == ["summary", "results"]

def test_work_saved_before_posts_still_restores(lab):
    item = lab.add("https://www.instagram.com/reel/A1/")
    meta = {k: v for k, v in vars(sources.Meta("T")).items() if k != "slides"}
    lab.library.update("items", item["id"], extracted=dict(meta=meta, lines=[], captions="", screen=[], notes=[], draft=None, frames=[]))
    content = lab.worker._restore(lab.library.one("SELECT * FROM items WHERE id = ?", item["id"]))
    assert content.post is False and content.watched is True and content.meta.slides == []

NOTHING = dict(formats=[], duration=None, thumbnails=thumbs(FULL))
LENGTH_ONLY = dict(formats=[], duration=8.0, thumbnails=thumbs(FULL))

@pytest.mark.parametrize("link,info", [
    ("p", dict(_type="playlist", entries=[LENGTH_ONLY, FILM], **ABOUT)), ("p", dict(_type="playlist", entries=[LENGTH_ONLY, LENGTH_ONLY], **ABOUT)),
    ("p", {**LENGTH_ONLY, **ABOUT}), ("reel", {**NOTHING, **ABOUT}), ("reels", {**NOTHING, **ABOUT}), ("tv", {**NOTHING, **ABOUT})])
def test_a_video_without_its_file_is_tried_again(monkeypatch, tmp_path, link, info):
    asked = instagram(monkeypatch, info)
    with pytest.raises(sources.Unavailable) as error: sources.download_reel(f"https://www.instagram.com/{link}/A1/", tmp_path)
    assert error.value.retry and "no video file" in str(error.value) and len(asked) == 1

def test_a_video_without_its_file_in_a_mixed_post_counts_as_video(monkeypatch, tmp_path):
    instagram(monkeypatch, dict(_type="playlist", entries=[LENGTH_ONLY, NOTHING], **ABOUT))
    _, meta = sources.download_reel("https://www.instagram.com/p/A1/", tmp_path)
    assert [s["video"] for s in meta.slides] == [True, False]

@pytest.mark.parametrize("shared", ["https://www.instagram.com/p/A1/", "https://www.instagram.com/reels/A1/"])
def test_the_address_as_shared_is_asked(lab, monkeypatch, shared):
    post(lab, monkeypatch, THREE)
    item = lab.add(shared)
    lab.library.update("items", item["id"], url="https://www.instagram.com/reel/A1/")      # as older items were stored
    lab.go()
    assert lab.downloads == [shared.replace("/reels/", "/reel/")]

@pytest.mark.parametrize("time,number", [("2", 2), ("Slide 2", 2), ("slide2", 2), ("0:02", 2), ("2:00", 2), ("0:02.0", 2), (2.0, 2), ("(Slide 12)", 12),
                                         ("-1", None), ("2.5", None), ("2:30", None), ("1:02", None), ("", None), ("the last one", None)])
def test_slide_numbers(time, number): assert brain.slide_number(time) == number

def test_points_of_slides_that_do_not_exist_are_dropped(lab, monkeypatch):
    points = [dict(t="9", label="claim", text="Saves 10 hours"), dict(t="2:00", label="claim", text="Water at dawn")]
    post(lab, monkeypatch, THREE, answer={**TOLD, "points": points})
    item = lab.go("https://www.instagram.com/p/A1/")
    assert [(p["t"], p["text"]) for p in item["points"]] == [(2, "Water at dawn")]

def test_slides_of_different_shapes_get_their_own_sheets():
    frames = [watch.Frame(n, picture(size=size), []) for n, size in enumerate([(1280, 720), (720, 900), (1280, 720)], 1)]
    wide, tall = (Image.open(io.BytesIO(s)).size for s in worker.slide_sheets(frames))
    assert wide == (1000, 281) and tall == (500, 625)

def test_a_long_slide_is_marked_as_cut(lab, monkeypatch):
    post(lab, monkeypatch, [["a"], ["b"]])
    lab.worker.reader = lambda image: ["x" * 5000]
    lab.go("https://www.instagram.com/p/A1/")
    assert f"SLIDE 1: {'x' * 3000} ...\nSLIDE 2:" in lab.calls()[0]["text"]

def test_a_post_is_not_called_a_video(lab, monkeypatch):
    post(lab, monkeypatch, THREE, answer={**TOLD, "discoveries": [{**DISCOVERY, "research": False}]})
    item = lab.go("https://www.instagram.com/p/A1/")
    assert "Judged from the post only." in item["discoveries"][0]["decision_reason"]
    assert next(r for r in lab.library.search("tomatoes") if r["kind"] == "item")["item_kind"] == "post"


# ---------------------------------------------------------------- words that are kept for some days only

POST = "https://www.instagram.com/p/A1/"

def finished_days_ago(lab, item_id, days):
    then = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    lab.library.update("items", item_id, finished=then, added=then)


def test_words_are_deleted_after_the_days_and_the_summary_stays(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    item = lab.go(POST)
    word = item["transcript"][0]["text"].split()[0]
    lab.library.update("items", item["id"], transcript=[{"t": 1, "text": "zebracrossing"}], notes=["Kept."])
    lab.library.index("item", item["id"], item["title"], "captionword\nzebracrossing")
    assert word and lab.library.search("zebracrossing")
    finished_days_ago(lab, item["id"], 0.9)
    assert lab.library.forget_words(1) == 0 and lab.library.search("zebracrossing")
    finished_days_ago(lab, item["id"], 1.1)
    assert lab.library.forget_words(1) == 1 and lab.library.forget_words(1) == 0
    after = lab.library.one("SELECT * FROM items WHERE id = ?", item["id"])
    assert after["transcript"] == [] and after["summary"] == item["summary"] and after["status"] == "done"
    assert after["notes"] == ["Kept.", "The words were deleted after 1 day."]
    assert not lab.library.search("zebracrossing") and lab.library.search("captionword") and lab.library.search(item["title"].split()[0])
    assert b"zebracrossing" not in lab.library.path.read_bytes()


@pytest.mark.parametrize("value, days", [("1", 1), (None, 0), ("x", 0), (-3, 0), (10**9, 36500), (1, 1)])
def test_a_wrong_number_of_days_does_not_stop_the_program(tmp_path, monkeypatch, value, days):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"library": str(tmp_path / "Research"), "keep_words_days": value}))
    monkeypatch.setattr(config, "CONFIG_FILE", path)
    assert config.load().keep_words_days == days


def test_a_failed_shared_file_can_be_shared_again(lab):
    data = b"a video"
    first = lab.app.add_video(io.BytesIO(data), len(data), "a.mp4", "")["items"][0]
    waiting = lab.config.root / worker.WAITING
    (upload,) = waiting.glob("*.mp4")
    upload.unlink()
    lab.library.update("items", first["id"], status="failed")
    assert lab.app.add_video(io.BytesIO(data), len(data), "a.mp4", "")["items"][0]["id"] == first["id"]
    assert upload.read_bytes() == data


def test_words_waiting_in_a_failed_video_are_deleted_too(lab, monkeypatch):
    post(lab, monkeypatch, THREE)
    lab.mode("limit")
    item = lab.go(POST)
    assert lab.library.one("SELECT * FROM items WHERE id = ?", item["id"])["extracted"]
    finished_days_ago(lab, item["id"], 2)
    lab.library.forget_words(1)
    assert lab.library.one("SELECT * FROM items WHERE id = ?", item["id"])["extracted"]      # it still waits for Claude
    lab.library.update("items", item["id"], status="failed")
    lab.library.forget_words(1)
    assert lab.library.one("SELECT * FROM items WHERE id = ?", item["id"])["extracted"] is None
    lab.mode("")
    lab.app.retry(item["id"])
    assert lab.go()["status"] == "done"


@pytest.mark.parametrize("days, left", [(0, True), (1, False)])
def test_the_program_deletes_old_words_by_itself_only_when_asked(lab, monkeypatch, days, left):
    post(lab, monkeypatch, THREE)
    item = lab.go(POST)
    finished_days_ago(lab, item["id"], 400)
    lab.config.keep_words_days = days
    lab.worker._stop = False
    monkeypatch.setattr(lab.worker._wake, "wait", lambda *a: lab.worker.stop())
    lab.worker._loop()
    assert bool(lab.library.one("SELECT * FROM items WHERE id = ?", item["id"])["transcript"]) == left
