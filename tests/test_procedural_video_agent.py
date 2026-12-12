"""Smoke tests for the staged procedural video agent: Neon only, plan quota only, spool states."""

import http.server
import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import stat
import sys
import threading

import pytest

AGENT = Path(__file__).resolve().parents[1] / "tools/procedural-video/tools/agent.py"
spec = importlib.util.spec_from_file_location("pv_agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def sample_tokens(did="a", name="Direction A"):
    return {
        "id": did,
        "name": name,
        "colors": {
            "background": "#0b0e14",
            "key": "#f2c48d",
            "fill": "#4b6b8a",
            "rim": "#8cb8e8",
            "fog": "#172030",
            "accent": "#d48844",
            "text": "#efe6d2",
            "caption": "#ece6d8",
        },
        "fonts": {
            "title": "Georgia, serif",
            "caption": "Baskerville, Georgia, serif",
            "slug": "Optima, sans-serif",
        },
        "spacing": {"margin": 120, "captionBottom": 48, "titleTop": 380, "lineGap": 14},
        "timings": {"cutMin": 2.0, "dissolve": 0.9, "dip": 0.32, "captionFade": 0.25, "titleHold": 3.0},
        "grade": {"exposure": 1.0, "bloom": 0.55, "fogDensity": 0.04, "grain": 0.03, "vignette": 0.7},
    }


FAKE_HELPER = r"""
import json, os, re, sys
from pathlib import Path

args = sys.argv[1:]
prompt = ""
session = None
conv_in = None
i = 0
while i < len(args):
    if args[i] == "-p" and i + 1 < len(args):
        prompt = args[i + 1]
        i += 2
    elif args[i] == "--add-dir" and i + 1 < len(args):
        session = Path(args[i + 1])
        i += 2
    elif args[i] == "--conversation" and i + 1 < len(args):
        conv_in = args[i + 1]
        i += 2
    else:
        i += 1

counter_file = Path(os.environ["FAKE_LOG"] + ".seq")
n = int(counter_file.read_text()) + 1 if counter_file.exists() else 1
counter_file.write_text(str(n))
conv_id = conv_in or f"c{n}"

status = os.environ.get("FAKE_STATUS", "SUCCESS")
if status == "SUCCESS" and session:
    if "plan only" in prompt:
        shots = [
            {"name": "open", "set": "main", "duration": 4.0, "min": 2.0, "transition": "fade-in", "slug": "OPEN", "camera": "wide", "beats": [{"name": "b1", "at": 1.5}]}
        ]
        (session / "timeline.json").write_text(json.dumps({
            "title": "Test", "subtitle": "Sub", "output": "test.mp4",
            "fps": 30, "width": 1920, "height": 1080, "letterbox": 2.39,
            "total_range": [3, 10], "shots": shots,
        }))
        (session / "lines.json").write_text(json.dumps([
            {"id": "l1", "speaker": "narrator", "text": "Hello world.", "source": "narration", "start": 0.5, "target_duration": 2.0, "shot": "open"}
        ]))
        (session / "voices.json").write_text(json.dumps({"_default": {"voice": "v1", "instructions": "calm"}}))
        ddir = session / "style" / "directions"
        ddir.mkdir(parents=True, exist_ok=True)
        for did, dname in (("a", "Warm"), ("b", "Cool"), ("c", "Stark")):
            tok = {
                "id": did, "name": dname,
                "colors": {
                    "background": "#0b0e14", "key": "#f2c48d", "fill": "#4b6b8a",
                    "rim": "#8cb8e8", "fog": "#172030", "accent": "#d48844",
                    "text": "#efe6d2", "caption": "#ece6d8",
                },
                "fonts": {"title": "Georgia, serif", "caption": "Baskerville, Georgia, serif", "slug": "Optima, sans-serif"},
                "spacing": {"margin": 120, "captionBottom": 48, "titleTop": 380, "lineGap": 14},
                "timings": {"cutMin": 2.0, "dissolve": 0.9, "dip": 0.32, "captionFade": 0.25, "titleHold": 3.0},
                "grade": {"exposure": 1.0, "bloom": 0.55, "fogDensity": 0.04, "grain": 0.03, "vignette": 0.7},
            }
            (ddir / f"{did}.json").write_text(json.dumps(tok))
    elif "implementing or refining ONE shot" in prompt:
        sdir = session / "scene"
        sdir.mkdir(parents=True, exist_ok=True)
        extra = "const bad = '#123456';\n" if os.environ.get("FAKE_BAD_COLOR") == "1" else ""
        (sdir / "index.js").write_text(
            "export function buildSets(renderer, style) {\n"
            f"  {extra}"
            "  return { main: { scene: null, shots: { open(t, d, ctx) { return { color: ctx.style.colors.key }; } } } };\n"
            "}\n"
        )
    elif "independent visual self-check" in prompt:
        m = re.search(r"Write your verdict as valid JSON to `([^`]+)`", prompt)
        if m:
            vp = Path(m.group(1))
            vp.parent.mkdir(parents=True, exist_ok=True)
            if os.environ.get("FAKE_CHECK_FAIL") == "1":
                vp.write_text(json.dumps({"pass": False, "issues": [{"kind": "spacing", "t": 1.2, "note": "caption too low"}]}))
            else:
                vp.write_text(json.dumps({"pass": True, "issues": []}))
    elif "final whole-video review" in prompt:
        m1 = re.search(r"1\. `([^`]+)`", prompt)
        m2 = re.search(r"2\. `([^`]+)`", prompt)
        if m1:
            fp = Path(m1.group(1))
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(json.dumps([
                {"t": "00:02.0", "seconds": 2.0, "shot": "open", "severity": "low", "finding": "minor pacing pause"}
            ]))
        if m2:
            mp = Path(m2.group(1))
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_text("# Review Findings\n\n- 00:02.0 minor pacing pause\n")

print(json.dumps({"event": "init", "conversation_id": conv_id}))
print(json.dumps({"event": "result", "result": {"conversation_id": conv_id, "status": status, "usage": {"total_tokens": 5}}}))
"""

FAKE = """#!/bin/sh
echo "$@" >> "$FAKE_LOG"
env | grep -E '^(GEMINI_API_KEY|OPENROUTER_API_KEY|AWS_[A-Z_]+|DISCORD_[A-Z_]+|PANTHER_DISCORD_WEBHOOK_FILE)=' >> "$FAKE_LOG.env"
case "$1" in
  login) exit ${FAKE_LOGIN:-0} ;;
  usage) echo "Gemini Models	Weekly Limit Remaining	${FAKE_LEFT:-80}%	x"; echo "Gemini Models	Five Hour Limit Remaining	90%	x" ;;
  -p) exec "$FAKE_PYTHON" "$FAKE_HELPER" "$@" ;;
esac
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    helper = tmp_path / "fake_agy_helper.py"
    helper.write_text(FAKE_HELPER)
    exe = tmp_path / "agy"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "agy.log"
    monkeypatch.setenv("AGY", str(exe))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_HELPER", str(helper))
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.invalid/secret")
    monkeypatch.setenv("PANTHER_DISCORD_WEBHOOK_FILE", str(tmp_path / "no-discord.url"))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    monkeypatch.delenv("AGENT_REVIEW_MODEL", raising=False)
    monkeypatch.delenv("FAKE_CHECK_FAIL", raising=False)
    monkeypatch.delenv("FAKE_BAD_COLOR", raising=False)
    monkeypatch.delenv("FAKE_STATUS", raising=False)
    monkeypatch.delenv("FAKE_LOGIN", raising=False)
    monkeypatch.delenv("FAKE_LEFT", raising=False)
    monkeypatch.setattr(agent, "LOCK", tmp_path / "workers.lock")
    monkeypatch.setattr(agent, "memory_ok", lambda: True)
    return log


@pytest.fixture
def stub_media(monkeypatch):
    """Stub local node/puppeteer/ffmpeg helpers so no node/ffmpeg/chrome runs in tests."""
    calls = {"styleboard": [], "render_shot": [], "render": [], "review_stills": []}

    def _styleboard(ses):
        ses = Path(ses)
        out = ses / "out" / "style"
        out.mkdir(parents=True, exist_ok=True)
        files = [out / f"direction-{d}.png" for d in ("a", "b", "c")] + [out / "directions.png"]
        for f in files:
            f.write_bytes(b"png")
        calls["styleboard"].append(ses.name)
        return files

    def _render_shot(ses, shot_name):
        ses = Path(ses)
        vid = ses / "out" / f"check-{shot_name}.mp4"
        vid.parent.mkdir(parents=True, exist_ok=True)
        vid.write_bytes(b"mp4")
        calls["render_shot"].append((ses.name, shot_name))
        timing = {
            "fps": 30,
            "total": 4.0,
            "frames": 120,
            "shots": [{"name": shot_name, "start": 0.0, "end": 4.0}],
            "beats": [{"name": "b1", "shot": shot_name, "t": 1.5}],
        }
        return vid, timing

    def _extract_shot_stills(ses, shot_name, video_path, timing, pass_dir):
        pass_dir = Path(pass_dir)
        pass_dir.mkdir(parents=True, exist_ok=True)
        png = pass_dir / "t-001.50s.png"
        png.write_bytes(b"png")
        return [png]

    def _render(ses):
        ses = Path(ses)
        (ses / "out").mkdir(parents=True, exist_ok=True)
        (ses / "out" / "test.mp4").write_bytes(b"mp4")
        calls["render"].append(ses.name)

    def _extract_review_stills(ses):
        ses = Path(ses)
        sdir = ses / "out" / "review" / "stills"
        sdir.mkdir(parents=True, exist_ok=True)
        pngs = [sdir / "t-000.00s.png", sdir / "t-002.00s.png"]
        for p in pngs:
            p.write_bytes(b"png")
        calls["review_stills"].append(ses.name)
        return pngs

    monkeypatch.setattr(agent, "render_styleboard", _styleboard)
    monkeypatch.setattr(agent, "render_shot", _render_shot)
    monkeypatch.setattr(agent, "extract_shot_stills", _extract_shot_stills)
    monkeypatch.setattr(agent, "render", _render)
    monkeypatch.setattr(agent, "extract_review_stills", _extract_review_stills)
    return calls


def session(root, name="s1"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "brief.md").write_text("a one-shot test brief")
    return folder


def drive_job_to_done(spool, job_name):
    """Advance a freshly queued job all the way through approval to done/."""
    assert agent.worker_tick(spool) == agent.OK  # plan -> directions
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    req = json.loads((spool / "awaiting-approval" / job_name / "out" / "approval-request.json").read_text())
    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                job_name,
                "--direction",
                "a",
                "--revision",
                req["storyboardRevision"],
            ]
        )
        == agent.OK
    )
    assert agent.worker_tick(spool) == agent.OK  # shots -> render
    assert agent.worker_tick(spool) == agent.OK  # render -> review
    assert agent.worker_tick(spool) == agent.OK  # review -> done


# --- Core staged pipeline tests -----------------------------------------------------------


def test_full_staged_handoffs_and_review_artifact(tmp_path, fake, stub_media):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job1")

    # 1. plan -> back to inbox at stage directions
    assert agent.worker_tick(spool) == agent.OK
    job = spool / "inbox" / "job1"
    assert job.is_dir()
    st = json.loads((job / "out/state.json").read_text())
    assert st["stage"] == "directions"
    assert st["plan"]["conversation_id"] == "c1"
    assert (job / "out/agent/conversation.json").is_file()
    assert not (job / "scene/index.js").exists()

    # 2. directions -> awaiting-approval
    assert agent.worker_tick(spool) == agent.OK
    awaiting = spool / "awaiting-approval" / "job1"
    assert awaiting.is_dir()
    st = json.loads((awaiting / "out/state.json").read_text())
    assert st["stage"] == "awaiting-approval"
    req = json.loads((awaiting / "out/approval-request.json").read_text())
    assert req["storyboardRevision"] == st["storyboardRevision"]
    assert [d["id"] for d in req["directions"]] == ["a", "b", "c"]
    assert (awaiting / "out/approval.md").is_file()

    # 3. approve -> copies direction to style.json, moves back to inbox
    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                "job1",
                "--direction",
                "b",
                "--revision",
                req["storyboardRevision"],
            ]
        )
        == agent.OK
    )
    job = spool / "inbox" / "job1"
    assert job.is_dir()
    assert json.loads((job / "style.json").read_text())["id"] == "b"
    assert json.loads((job / "out/approval.json").read_text())["direction"] == "b"

    # 4. shots -> build + check passes -> stage render
    assert agent.worker_tick(spool) == agent.OK
    st = json.loads((job / "out/state.json").read_text())
    assert st["stage"] == "render"
    assert st["shots"]["open"]["status"] == "passed"

    # 5. render -> stage review
    assert agent.worker_tick(spool) == agent.OK
    st = json.loads((job / "out/state.json").read_text())
    assert st["stage"] == "review"
    assert stub_media["render"] == ["job1"]

    # 6. review -> done/ with out/review/findings.json
    assert agent.worker_tick(spool) == agent.OK
    done = spool / "done" / "job1"
    assert done.is_dir()
    st = json.loads((done / "out/state.json").read_text())
    assert st["stage"] == "done"
    assert st["review"]["model"] == "gemini-4-neon-xhigh"
    findings = json.loads((done / "out/review/findings.json").read_text())
    assert isinstance(findings, list) and len(findings) == 1
    assert not Path(str(fake) + ".env").read_text().strip()  # no API/AWS key reached agy


def test_fix_pass_cap_flags_shot_and_reports_down(tmp_path, fake, stub_media, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "capjob")
    monkeypatch.setenv("FAKE_CHECK_FAIL", "1")
    reports = []
    monkeypatch.setattr(agent, "report", lambda sp, st, sm, details=None, reason=None: reports.append((st, reason, details)))

    assert agent.worker_tick(spool) == agent.OK  # plan
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    req = json.loads((spool / "awaiting-approval/capjob/out/approval-request.json").read_text())
    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                "capjob",
                "--direction",
                "a",
                "--revision",
                req["storyboardRevision"],
            ]
        )
        == agent.OK
    )

    # 1 build pass + 3 fix passes: ticks 1..3 return OK (requeued), tick 4 flags & fails
    assert agent.worker_tick(spool) == agent.OK  # build (pass 0) -> fixPasses=1
    assert agent.worker_tick(spool) == agent.OK  # fix 1 (pass 1) -> fixPasses=2
    assert agent.worker_tick(spool) == agent.OK  # fix 2 (pass 2) -> fixPasses=3
    assert agent.worker_tick(spool) == agent.FAILED  # fix 3 (pass 3) -> flagged

    failed_job = spool / "failed" / "capjob"
    assert failed_job.is_dir()
    st = json.loads((failed_job / "out/state.json").read_text())
    assert st["stage"] == "flagged"
    assert st["shots"]["open"]["status"] == "flagged"
    assert st["shots"]["open"]["fixPasses"] == 3
    assert stub_media["render"] == []  # never rendered a flagged shot
    assert len(stub_media["render_shot"]) == 4  # exactly 1 build + 3 fix passes
    assert len(reports) == 1
    assert reports[0][0] == "down" and reports[0][1] == "job-failed"
    assert reports[0][2]["flaggedShot"] == "open"
    assert reports[0][2]["issues"]


def test_quota_floor_checked_before_every_agy_call(tmp_path, fake, stub_media, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "qjob")

    # Below floor: no -p runs and job stays in inbox with no state mutation
    monkeypatch.setenv("FAKE_LEFT", "10")
    assert agent.worker_tick(spool) == agent.QUOTA
    assert (spool / "inbox/qjob").is_dir()
    assert not (spool / "inbox/qjob/out/state.json").exists()
    lines = fake.read_text().splitlines()
    assert not any(line.startswith("-p ") for line in lines)

    # Above floor: drive full run and assert 'usage' precedes EVERY '-p'
    fake.unlink()
    monkeypatch.setenv("FAKE_LEFT", "80")
    drive_job_to_done(spool, "qjob")
    log_lines = fake.read_text().splitlines()
    p_indices = [i for i, line in enumerate(log_lines) if line.startswith("-p ")]
    assert len(p_indices) >= 4  # plan + shot build + check + review
    for idx in p_indices:
        assert idx >= 2
        assert log_lines[idx - 1] == "usage"
        assert log_lines[idx - 2] == "login --status"


@pytest.mark.parametrize("bad_name", ["claude-opus-5-5-high", "gemini-4-carbon-medium", "gpt-6"])
def test_refuses_non_neon_model_and_review_model(tmp_path, fake, stub_media, monkeypatch, bad_name):
    # AGENT_MODEL allowlist
    monkeypatch.setenv("AGENT_MODEL", bad_name)
    with pytest.raises(agent.Stop) as stop:
        agent.run_session(session(tmp_path, f"m_{bad_name}"))
    assert stop.value.code == agent.FAILED and not fake.exists()

    # AGENT_REVIEW_MODEL allowlist
    monkeypatch.delenv("AGENT_MODEL")
    spool = tmp_path / f"spool_{bad_name}"
    session(spool / "inbox", "rjob")
    assert agent.worker_tick(spool) == agent.OK  # plan
    assert agent.worker_tick(spool) == agent.OK  # directions
    req = json.loads((spool / "awaiting-approval/rjob/out/approval-request.json").read_text())
    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                "rjob",
                "--direction",
                "a",
                "--revision",
                req["storyboardRevision"],
            ]
        )
        == agent.OK
    )
    assert agent.worker_tick(spool) == agent.OK  # shots
    assert agent.worker_tick(spool) == agent.OK  # render -> stage review
    calls_before = len(fake.read_text().splitlines())
    monkeypatch.setenv("AGENT_REVIEW_MODEL", bad_name)
    assert agent.worker_tick(spool) == agent.FAILED
    assert (spool / "failed/rjob").is_dir()
    assert len(fake.read_text().splitlines()) == calls_before  # agy was never called for review


def test_review_uses_xhigh_model(tmp_path, fake, stub_media):
    spool = tmp_path / "spool"
    session(spool / "inbox", "xjob")
    drive_job_to_done(spool, "xjob")
    model_lines = [line for line in fake.read_text().splitlines() if "--model " in line]
    assert len(model_lines) >= 4
    assert all("--model gemini-4-neon-medium" in line for line in model_lines[:-1])
    assert "--model gemini-4-neon-xhigh" in model_lines[-1]


def test_approve_refuses_stale_revision_and_allows_changes(tmp_path, fake, stub_media):
    spool = tmp_path / "spool"
    session(spool / "inbox", "revjob")
    assert agent.worker_tick(spool) == agent.OK  # plan
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    awaiting = spool / "awaiting-approval/revjob"
    old_rev = json.loads((awaiting / "out/approval-request.json").read_text())["storyboardRevision"]

    # Mutate timeline.json so old_rev is now stale
    tl_path = awaiting / "timeline.json"
    tl = json.loads(tl_path.read_text())
    tl["subtitle"] = "Edited"
    tl_path.write_text(json.dumps(tl))

    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                "revjob",
                "--direction",
                "a",
                "--revision",
                old_rev,
            ]
        )
        == agent.FAILED
    )
    assert awaiting.is_dir() and not (awaiting / "out/approval.json").exists()

    # --changes sends back to plan in inbox with out/review.md
    assert (
        agent.main(
            [
                "approve",
                "--spool",
                str(spool),
                "--job",
                "revjob",
                "--changes",
                "tighten opening shot",
            ]
        )
        == agent.OK
    )
    back = spool / "inbox/revjob"
    assert back.is_dir()
    assert json.loads((back / "out/state.json").read_text())["stage"] == "plan"
    assert "tighten opening shot" in (back / "out/review.md").read_text()


def test_lint_tokens_rejects_invented_colors_and_accepts_tokens(tmp_path):
    ses = tmp_path / "lint_ses"
    (ses / "scene").mkdir(parents=True)
    (ses / "style.json").write_text(json.dumps(sample_tokens()))

    # Clean token use (comments with hex are ignored)
    (ses / "scene/index.js").write_text(
        "// comment with #123456 and 0xabcdef\n"
        "/* block #999999 */\n"
        "export function buildSets(r, style) {\n"
        "  return { s: { shots: { open(t, d, ctx) { return { c: ctx.style.colors.key, bg: '#0B0E14' }; } } } };\n"
        "}\n"
    )
    assert agent.lint_tokens(ses) == []

    # Invented hex, 0x, rgb(), and font-family
    (ses / "scene/index.js").write_text(
        "export function buildSets() {\n"
        "  const a = '#ff00aa';\n"
        "  const b = 0x112233;\n"
        "  const c = 'rgb(1, 2, 3)';\n"
        "  const d = 'font-family: Comic Sans MS;';\n"
        "  return { a, b, c, d, s: ctx.style.colors.key };\n"
        "}\n"
    )
    issues = agent.lint_tokens(ses)
    assert any("#ff00aa" in m for m in issues)
    assert any("0x112233" in m for m in issues)
    assert any("rgb(1, 2, 3)" in m for m in issues)
    assert any("Comic Sans MS" in m for m in issues)

    # Missing token reference in scene/index.js
    (ses / "scene/index.js").write_text("export function buildSets() { return {}; }\n")
    issues = agent.lint_tokens(ses)
    assert any("reference style tokens" in m for m in issues)


def test_quota_floor_and_sign_in_keep_the_job(tmp_path, fake, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "10")
    assert agent.worker_tick(spool) == agent.QUOTA
    assert (spool / "inbox/job").is_dir()
    monkeypatch.setenv("FAKE_LOGIN", "1")
    reports = []
    monkeypatch.setattr(agent, "report", lambda *a, **k: reports.append(a[1]))
    assert agent.worker_tick(spool) == agent.AUTH
    assert agent.worker_tick(spool) == agent.AUTH
    assert (spool / "inbox/job").is_dir() and reports == ["degraded"] * 2


def test_usage_parser():
    assert (
        agent.remaining(
            "Gemini Models\tWeekly Limit Remaining\t56%\nClaude and GPT models\tWeekly Limit Remaining\t100%"
        )
        == 56
    )
    assert agent.remaining("nothing") is None
    assert os.environ.get("PYTEST_CURRENT_TEST")


# --- ops webhook alerts -------------------------------------------------------------------


KEY_SECRET = "key-secret-value"


class Hook(http.server.BaseHTTPRequestHandler):
    received = []
    code = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Hook.received.append({"auth": self.headers.get("Authorization"), "body": json.loads(body)})
        self.send_response(Hook.code)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def hook(tmp_path, monkeypatch):
    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Hook.received, Hook.code = [], 200
    creds = tmp_path / "creds"
    creds.mkdir()
    url = f"http://127.0.0.1:{server.server_port}/site-outage/url-secret-path"
    (creds / "site-outage-webhook.env").write_text(
        f'# comment\nSITE_OUTAGE_WEBHOOK_URL="{url}"\nSITE_OUTAGE_WEBHOOK_KEY={KEY_SECRET}\n'
    )
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    monkeypatch.delenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", raising=False)
    yield Hook
    server.shutdown()


def statuses(hook):
    return [(r["body"]["status"], r["body"]["severity"]) for r in hook.received]


def test_failure_degraded_dedupe_and_recovery(tmp_path, fake, stub_media, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    assert agent.worker_tick(spool) == agent.FAILED
    assert statuses(hook) == [("down", "critical")]
    body = hook.received[0]["body"]
    assert hook.received[0]["auth"] == f"Bearer {KEY_SECRET}"
    assert set(body) == {"source", "check", "status", "severity", "summary", "timestamp", "details"}
    assert body["source"] == "kiwi" and body["check"] == "panther-video-worker"
    assert body["timestamp"].endswith("Z") and body["details"]["job"] == "bad"
    # Unit failure while already down: suppressed.
    assert agent.main(["alert", "--unit-failure", "--spool", str(spool)]) == 0
    assert len(hook.received) == 1
    # Sign-in wait: degraded once.
    session(spool / "inbox", "later")
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    assert agent.worker_tick(spool) == agent.AUTH
    assert statuses(hook)[1:] == [("degraded", "warning")]
    # Recovery: one up once the later job finishes, then nothing while healthy.
    monkeypatch.setenv("FAKE_LOGIN", "0")
    monkeypatch.setenv("FAKE_STATUS", "SUCCESS")
    drive_job_to_done(spool, "later")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook)[2:] == [("up", "info")]
    assert json.loads((spool / "alert-state.json").read_text())["status"] == "up"


def test_failed_post_is_retried_and_quota_is_degraded(tmp_path, fake, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "5")
    hook.code = 500
    assert agent.worker_tick(spool) == agent.QUOTA
    assert not (spool / "alert-state.json").exists()
    hook.code = 200
    assert agent.worker_tick(spool) == agent.QUOTA
    assert statuses(hook) == [("degraded", "warning")] * 2


def test_alert_test_flag_does_not_touch_state(tmp_path, hook):
    spool = tmp_path / "spool"
    assert agent.main(["alert", "--test", "--spool", str(spool)]) == 0
    body = hook.received[0]["body"]
    assert body["details"]["test"] is True and body["severity"] == "info"
    assert not (spool / "alert-state.json").exists()


def test_no_secret_in_output_or_state(tmp_path, fake, hook, monkeypatch, capsys):
    spool = tmp_path / "spool"
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    agent.worker_tick(spool)
    # Unreachable webhook: the error path must not echo the URL either.
    (spool / "alert-state.json").unlink()
    creds = Path(os.environ["CREDENTIALS_DIRECTORY"])
    (creds / "site-outage-webhook.env").write_text(
        f"SITE_OUTAGE_WEBHOOK_URL=http://127.0.0.1:9/url-secret-path\nSITE_OUTAGE_WEBHOOK_KEY={KEY_SECRET}\n"
    )
    session(spool / "inbox", "bad2")
    agent.worker_tick(spool)
    out = capsys.readouterr()
    text = out.out + out.err + "".join(p.read_text() for p in spool.glob("alert-state*"))
    for secret in ("url-secret-path", KEY_SECRET):
        assert secret not in text


def test_credential_parsing_and_fallback(tmp_path, monkeypatch):
    assert agent.parse_env_file("export A=1\n# c\nB='two'\nbroken\n") == {"A": "1", "B": "two"}
    f = tmp_path / "c.env"
    f.write_text("WEBHOOK_URL=https://x.invalid\nVALKYRIE_WEBHOOK_SECRET=k\n")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", str(f))
    assert agent.webhook_config() == ("https://x.invalid", "k")


def state(spool):
    return json.loads((spool / "alert-state.json").read_text())["status"]


def test_job_failure_waits_for_a_later_success(tmp_path, fake, stub_media, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    assert agent.worker_tick(spool) == agent.FAILED
    assert agent.worker_tick(spool) == agent.OK  # empty inbox
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical")] and state(spool) == "down"
    # A unit failure afterwards does not turn it into a unit-failure recovery.
    agent.main(["alert", "--unit-failure", "--spool", str(spool)])
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical")]
    # A sign-in wait, then the condition clearing with an empty inbox, still does not recover.
    session(spool / "inbox", "waiting")
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    monkeypatch.setenv("FAKE_LOGIN", "0")
    (spool / "inbox/waiting").rename(spool / "parked")
    assert agent.worker_tick(spool) == agent.OK
    assert ("up", "info") not in statuses(hook)
    (spool / "parked").rename(spool / "inbox/waiting")
    # A later job succeeds: one recovery.
    monkeypatch.setenv("FAKE_STATUS", "SUCCESS")
    drive_job_to_done(spool, "waiting")
    assert statuses(hook)[-1] == ("up", "info") and state(spool) == "up"
    assert statuses(hook).count(("up", "info")) == 1


def test_unit_failure_recovers_on_next_clean_tick(tmp_path, fake, hook):
    spool = tmp_path / "spool"
    spool.mkdir()
    assert agent.main(["alert", "--unit-failure", "--spool", str(spool)]) == 0
    assert statuses(hook) == [("down", "critical")]
    assert agent.worker_tick(spool) == agent.OK  # empty inbox, clean
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical"), ("up", "info")]


def test_degraded_recovers_when_condition_clears(tmp_path, fake, stub_media, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "5")
    assert agent.worker_tick(spool) == agent.QUOTA
    assert statuses(hook) == [("degraded", "warning")]
    # Job withdrawn while quota is still low: stays degraded.
    (spool / "inbox/job").rename(spool / "parked")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("degraded", "warning")]
    # Quota recovers, inbox empty, a pass could proceed: up once.
    monkeypatch.setenv("FAKE_LEFT", "80")
    assert agent.worker_tick(spool) == agent.OK
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("degraded", "warning"), ("up", "info")]
    # Sign-in: recovers as soon as the sign-in is back and the job proceeds.
    (spool / "parked").rename(spool / "inbox/job")
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    monkeypatch.setenv("FAKE_LOGIN", "0")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook)[2:] == [("degraded", "warning"), ("up", "info")]


# --- Discord approval alerts --------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status=204):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def discord_stub(tmp_path, monkeypatch):
    sent = []
    creds = tmp_path / "discord-creds"
    creds.mkdir()
    secret_url = "https://discord.invalid/api/webhooks/000/discord-secret-token"
    (creds / "discord-webhook.url").write_text(secret_url + "\n", encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    monkeypatch.delenv("PANTHER_DISCORD_WEBHOOK_FILE", raising=False)

    def _urlopen(req, timeout=20):
        sent.append(
            {
                "url": req.full_url,
                "body": json.loads(req.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        return _FakeResponse(204)

    monkeypatch.setattr(agent.urllib.request, "urlopen", _urlopen)
    return sent, secret_url


def test_discord_approval_alert_once_on_entry_and_deduped(
    tmp_path, fake, stub_media, discord_stub
):
    sent, secret_url = discord_stub
    spool = tmp_path / "spool"
    session(spool / "inbox", "job-approve-1")

    assert agent.worker_tick(spool) == agent.OK  # plan -> directions
    assert sent == []
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    assert len(sent) == 1
    assert sent[0]["url"] == secret_url
    content = sent[0]["body"]["content"]
    rev = json.loads(
        (spool / "awaiting-approval/job-approve-1/out/approval-request.json").read_text()
    )["storyboardRevision"]
    assert "job-approve-1" in content
    assert f"approve --spool {spool.resolve()} --job job-approve-1 --direction a|b|c --revision {rev}" in content
    assert not (spool / "alert-state.json").exists()  # Valkyrie state machine untouched

    # Second tick (empty inbox): does not repost
    assert agent.worker_tick(spool) == agent.OK
    assert len(sent) == 1
    tracked = json.loads((spool / "approval-alerts.json").read_text())
    assert tracked["job-approve-1"]["revision"] == rev
    assert tracked["job-approve-1"]["reminders"] == 0

    # Revision change while waiting: treated as a new request (alerts again)
    req_path = spool / "awaiting-approval/job-approve-1/out/approval-request.json"
    req_data = json.loads(req_path.read_text())
    req_data["storyboardRevision"] = "b" * 64
    req_path.write_text(json.dumps(req_data))
    assert agent.worker_tick(spool) == agent.OK
    assert len(sent) == 2
    assert "--revision " + "b" * 64 in sent[1]["body"]["content"]

    # Once job leaves awaiting-approval/, its entry is dropped on next tick
    (spool / "awaiting-approval/job-approve-1").rename(spool / "done/job-approve-1")
    assert agent.worker_tick(spool) == agent.OK
    assert json.loads((spool / "approval-alerts.json").read_text()) == {}


def test_discord_approval_reminder_after_24h(tmp_path, fake, stub_media, discord_stub, monkeypatch):
    sent, _ = discord_stub
    spool = tmp_path / "spool"
    session(spool / "inbox", "job-remind")
    t0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    clock = [t0]
    monkeypatch.setattr(agent, "utc_now", lambda: clock[0])

    assert agent.worker_tick(spool) == agent.OK  # plan
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    assert len(sent) == 1

    # 23 hours later: no reminder yet
    clock[0] = t0 + timedelta(hours=23)
    assert agent.worker_tick(spool) == agent.OK
    assert len(sent) == 1

    # 24 hours later: one reminder, not more
    clock[0] = t0 + timedelta(hours=24, minutes=1)
    assert agent.worker_tick(spool) == agent.OK
    assert len(sent) == 2
    assert "job-remind" in sent[1]["body"]["content"]
    tracked = json.loads((spool / "approval-alerts.json").read_text())
    assert tracked["job-remind"]["reminders"] == 1
    assert tracked["job-remind"]["firstSent"] == "2026-12-01T12:00:00Z"

    # Immediate next tick: no second reminder
    clock[0] = t0 + timedelta(hours=24, minutes=6)
    assert agent.worker_tick(spool) == agent.OK
    assert len(sent) == 2


def test_discord_approval_missing_credential_skips_cleanly(
    tmp_path, fake, stub_media, monkeypatch, capsys
):
    sent = []
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("PANTHER_DISCORD_WEBHOOK_FILE", str(tmp_path / "missing.url"))
    monkeypatch.setattr(agent.urllib.request, "urlopen", lambda *a, **k: sent.append(a))

    spool = tmp_path / "spool"
    session(spool / "inbox", "job-nocred")
    assert agent.worker_tick(spool) == agent.OK  # plan
    assert agent.worker_tick(spool) == agent.OK  # directions -> awaiting-approval
    assert (spool / "awaiting-approval/job-nocred").is_dir()
    assert sent == []
    assert not (spool / "approval-alerts.json").exists()
    err = capsys.readouterr().err
    assert "discord approval alert skipped: no discord credential configured" in err
    assert not Path(str(fake) + ".env").read_text().strip()  # DISCORD_* / PANTHER_DISCORD_WEBHOOK_FILE stripped


def test_alert_test_approval_flag(tmp_path, discord_stub, monkeypatch, capsys):
    sent, secret_url = discord_stub
    spool = tmp_path / "spool"
    assert agent.main(["alert", "--test-approval", "--spool", str(spool)]) == agent.OK
    assert len(sent) == 1
    assert sent[0]["url"] == secret_url
    assert sent[0]["body"] == {"content": "Panther procedural video approval alert test"}
    assert not (spool / "alert-state.json").exists()
    assert not (spool / "approval-alerts.json").exists()

    # Error path must not leak the webhook URL
    def _boom(req, timeout=20):
        raise OSError(f"cannot reach {secret_url}")

    monkeypatch.setattr(agent.urllib.request, "urlopen", _boom)
    assert agent.main(["alert", "--test-approval", "--spool", str(spool)]) == agent.FAILED
    captured = capsys.readouterr()
    assert secret_url not in (captured.out + captured.err)

    # Missing credential returns 1 and posts nothing
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("PANTHER_DISCORD_WEBHOOK_FILE", str(tmp_path / "missing.url"))
    assert agent.main(["alert", "--test-approval", "--spool", str(spool)]) == agent.FAILED
    assert len(sent) == 1
