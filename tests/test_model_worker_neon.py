"""Smoke tests for the Antigravity CLI (agy) / Gemini 4 Neon 3D model worker."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import stat
import sys

from click.testing import CliRunner
import pytest

from panther_journal import model_workflow, neon


def _write_stub_agy(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.mark.parametrize("bad_model", ["gpt-5", "gemini-2.5-pro", "gemini-4-neon-ultra", ""])
def test_allowlist_refuses_non_neon_agent_model(monkeypatch, bad_model):
    monkeypatch.setenv("AGENT_MODEL", bad_model)
    with pytest.raises(neon.InvalidModel):
        neon.model()


def test_quota_below_floor_raises_deferred_and_never_runs_agy_prompt(tmp_path, monkeypatch):
    called_prompt = tmp_path / "prompt-called.txt"
    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    print("Signed in")
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 20%")
    sys.exit(0)
if "-p" in args:
    open({str(called_prompt)!r}, "w").write("called")
sys.exit(1)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    with pytest.raises(model_workflow.Deferred, match="20%"):
        model_workflow.agent(tmp_path, [], "Build model", lambda: None, "build")

    assert not called_prompt.exists()


def test_child_env_strips_api_keys_cloud_and_webhook_vars(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gm-secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "gg-secret")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAFAKE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/hook")
    monkeypatch.setenv("SITE_OUTAGE_WEBHOOK_KEY", "valkyrie-secret")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/run/credentials")
    monkeypatch.setenv("PANTHER_SESSION_CREDENTIAL_FILE", "/tmp/session.cred")
    monkeypatch.setenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", "/tmp/webhook.env")

    env = neon.child_env()
    for forbidden in (
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "DISCORD_WEBHOOK_URL",
        "SITE_OUTAGE_WEBHOOK_KEY",
        "CREDENTIALS_DIRECTORY",
        "PANTHER_SESSION_CREDENTIAL_FILE",
        "PANTHER_WEBHOOK_CREDENTIAL_FILE",
    ):
        assert forbidden not in env
    assert "PATH" in env


def test_agent_stage_handoff_runs_agy_and_returns_report(tmp_path, monkeypatch):
    record_file = tmp_path / "captured.json"
    refs = tmp_path / "references"
    refs.mkdir()
    front = refs / "front.png"
    front.write_bytes(b"png")

    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import json, os, pathlib, sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    print("Signed in")
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 80%")
    sys.exit(0)
pathlib.Path({str(record_file)!r}).write_text(
    json.dumps({{"argv": args, "cwd": os.getcwd(), "has_openai": "OPENAI_API_KEY" in os.environ}}),
    encoding="utf-8",
)
pathlib.Path("build-result.json").write_text(
    json.dumps({{"passed": True, "assessment": "Looks faithful", "issues": []}}),
    encoding="utf-8",
)
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
sys.exit(0)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.setenv("OPENAI_API_KEY", "should-be-stripped")
    monkeypatch.delenv("AGENT_TIMEOUT", raising=False)
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    report = model_workflow.agent(tmp_path, [front], "Build character", lambda: None, "build")

    assert report == {"passed": True, "assessment": "Looks faithful", "issues": []}
    captured = json.loads(record_file.read_text(encoding="utf-8"))
    argv = captured["argv"]
    assert captured["cwd"] == str(tmp_path.resolve())
    assert captured["has_openai"] is False
    assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-4-neon-medium"
    assert "--sandbox" in argv
    assert "--print-timeout" in argv and argv[argv.index("--print-timeout") + 1] == "45m"
    assert "--output-format" in argv and argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--dangerously-skip-permissions" in argv
    assert "--add-dir" in argv and argv[argv.index("--add-dir") + 1] == str(tmp_path.resolve())
    prompt_arg = argv[argv.index("-p") + 1]
    assert "references/front.png" in prompt_arg
    assert "build-result.json" in prompt_arg
    assert (tmp_path / "build.jsonl").is_file()


def test_worker_startup_exit_codes_for_auth_and_quota(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".agents/skills/panther-blender-local").mkdir(parents=True)
    (repo / ".agents/skills/panther-blender-local/SKILL.md").write_text("# skill\n")
    work = tmp_path / "work"
    runner = CliRunner()

    monkeypatch.setattr(neon, "check_quota", lambda _env=None: (_ for _ in ()).throw(neon.NotSignedIn("not signed in")))
    res_auth = runner.invoke(
        model_workflow.model,
        ["worker", "--repo", str(repo), "--work-dir", str(work), "--once", "--allow-unsandboxed-blender"],
    )
    assert res_auth.exit_code == 3
    assert "not signed in" in res_auth.output

    monkeypatch.setattr(neon, "check_quota", lambda _env=None: (_ for _ in ()).throw(neon.QuotaBelowFloor("quota low")))
    res_quota = runner.invoke(
        model_workflow.model,
        ["worker", "--repo", str(repo), "--work-dir", str(work), "--once", "--allow-unsandboxed-blender"],
    )
    assert res_quota.exit_code == 4
    assert "quota low" in res_quota.output


def test_alert_test_and_unit_failure_recovery(tmp_path, monkeypatch):
    cred = tmp_path / "site-outage-webhook.env"
    cred.write_text(
        "SITE_OUTAGE_WEBHOOK_URL=https://valkyrie.example/hook\n"
        "SITE_OUTAGE_WEBHOOK_KEY=super-secret-key\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", str(cred))

    sent = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=20):
        sent.append(
            {
                "url": req.full_url,
                "auth": req.headers.get("Authorization"),
                "payload": json.loads(req.data.decode("utf-8")),
            }
        )
        return FakeResponse()

    monkeypatch.setattr(model_workflow.urllib.request, "urlopen", fake_urlopen)
    runner = CliRunner()

    res_test = runner.invoke(model_workflow.model, ["alert", "--test"])
    assert res_test.exit_code == 0
    assert sent[-1]["auth"] == "Bearer super-secret-key"
    assert sent[-1]["payload"]["check"] == "panther-model-worker"
    assert sent[-1]["payload"]["details"]["test"] is True

    work = tmp_path / "jobs"
    res_fail = runner.invoke(model_workflow.model, ["alert", "--unit-failure", "--work-dir", str(work)])
    assert res_fail.exit_code == 0
    marker = work / model_workflow.UNIT_FAILURE_MARKER
    assert marker.is_file()
    assert sent[-1]["payload"]["status"] == "down"
    assert sent[-1]["payload"]["severity"] == "critical"

    assert model_workflow.recover_unit_failure(work) is True
    assert not marker.exists()
    assert sent[-1]["payload"]["status"] == "up"
    assert sent[-1]["payload"]["severity"] == "info"
    assert model_workflow.recover_unit_failure(work) is False


def test_kiwi_install_model_units_include_alert_and_exit_codes(tmp_path):
    install_path = Path(__file__).resolve().parents[1] / "ops/kiwi-workers/install.py"
    spec = importlib.util.spec_from_file_location("kiwi_install", install_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    release = tmp_path / "model-worker" / "releases" / "abc123"
    svc = mod.service_text("model", release)
    alert_svc = mod.alert_service_text(release)

    assert "OnFailure=panther-model-alert.service" in svc
    assert "EnvironmentFile=%h/.config/panther/model-worker.env" in svc
    assert (
        "LoadCredential=site-outage-webhook.env:%h/.local/share/panther-creds/site-outage-webhook.env"
        in svc
    )
    assert "SuccessExitStatus=3 4" in svc
    assert "Type=oneshot" in alert_svc
    assert (
        "LoadCredential=site-outage-webhook.env:%h/.local/share/panther-creds/site-outage-webhook.env"
        in alert_svc
    )
    assert f"ExecStart={release / 'venv/bin/panther'} model alert --unit-failure --work-dir {tmp_path / 'model-worker' / 'jobs'}" in alert_svc
