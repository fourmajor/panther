"""Guards for exclusive stack-deploy.yml and the [skip-panther-deploy] hook on Deploy."""

import os
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]

def workflow(name):
    data = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
    data["triggers"] = data.pop(True, data.get("on"))  # YAML reads a bare `on` key as True
    return data
ALLOWED = {
    "PantherGitHubDeploy",
    "PantherMediaExplorer",
    "PantherWatchdog",
    "PantherDomain",
    "PantherCostAnomalies",
    "PantherStallAlerts",
}


def test_stack_deploy_script_rejects_unknown_stacks_and_accepts_the_allowlist(tmp_path):
    script = ROOT / "ops/stack-deploy.sh"
    assert script.exists() and script.stat().st_mode & stat.S_IXUSR
    denied = subprocess.run(["bash", str(script), "PantherFoundation"], capture_output=True, text=True)
    assert denied.returncode == 2
    assert "PantherFoundation" in denied.stderr
    for name in ALLOWED:
        # Missing identities file should fail after the allowlist check, not on the name.
        env = {**os.environ, "PANTHER_IDENTITIES_FILE": ""}
        env.pop("PANTHER_IDENTITIES_FILE", None)
        r = subprocess.run(["bash", str(script), name], capture_output=True, text=True, env=env)
        assert r.returncode == 1, r.stderr
        assert "PANTHER_IDENTITIES_FILE" in r.stderr


def test_stack_deploy_workflow_is_dispatch_only_on_main_and_assumes_the_deploy_role():
    data = workflow("stack-deploy.yml")
    assert list(data["triggers"]) == ["workflow_dispatch"]
    assert data["concurrency"] == {"group": "panther-main-deploy", "cancel-in-progress": False}
    job = data["jobs"]["stack"]
    first = job["steps"][0]
    assert "refs/heads/main" in first["run"] and "exit 1" in first["run"]
    steps = [s.get("name", s.get("uses", "")) for s in job["steps"]]
    assert steps.index(first["name"]) < steps.index("aws-actions/configure-aws-credentials@v6")
    text = (ROOT / ".github/workflows/stack-deploy.yml").read_text()
    assert "aws-actions/configure-aws-credentials@v6" in text
    assert "role/PantherGitHubDeploy" in text
    assert "ops/stack-deploy.sh" in text
    assert "auth_only" in text
    assert "get-open-id-connect-provider" in text
    assert "get-caller-identity" in text
    # Identities and deploy run only in deploy mode; auth_only stops after the assume.
    deploy_steps = [s for s in job["steps"] if s.get("if") == "inputs.mode == 'deploy'"]
    assert any("stack-deploy.sh" in s.get("run", "") for s in deploy_steps)
    assert all("secrets." not in (s.get("run") or "") or "PANTHER_IDENTITIES" in str(s)
               for s in job["steps"] if s.get("if") != "inputs.mode == 'deploy'")
    inputs = data["triggers"]["workflow_dispatch"]["inputs"]
    assert set(inputs["stack"]["options"]) == ALLOWED
    assert "PantherFoundation" not in inputs["stack"]["options"]


def test_push_deploy_skips_when_the_commit_message_says_so():
    data = workflow("deploy.yml")
    assert data["jobs"]["deploy"]["if"] and "[skip-panther-deploy]" in data["jobs"]["deploy"]["if"]
    # Smoke still runs; only the AWS deploy is skipped.
    assert "[skip-panther-deploy]" not in str(data["jobs"]["smoke"].get("if", ""))
    # Push trigger is unchanged.
    assert data["triggers"] == {"push": {"branches": ["main"]}}
