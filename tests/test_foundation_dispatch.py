"""Guards for the manual PantherFoundation deploy: diff guard, secret deletion script, workflow shape."""

import importlib.util
import os
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
spec = importlib.util.spec_from_file_location("guard", ROOT / "ops/foundation-diff-guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def fixture(name):
    return (FIXTURES / name).read_text()


def test_the_current_in_place_foundation_diff_passes_and_lists_the_budget_deletions():
    problems, notes = guard.check(fixture("foundation-diff-in-place.txt"))
    assert problems == []
    assert notes == ["deletes AWS::Budgets::Budget MonthlyCostBudget", "deletes AWS::Budgets::Budget ForecastCostBudget"]


def test_a_real_replacement_diff_is_blocked():
    problems, _ = guard.check(fixture("foundation-diff-replacement.txt"))
    assert any("replaces AWS::S3::Bucket PrivateAssets" in p for p in problems)
    assert any("requires replacement" in p for p in problems)


@pytest.mark.parametrize("line", [
    "[~] AWS::S3::Bucket Thing ThingAB12 replace",
    "[~] AWS::DynamoDB::Table Thing ThingAB12 may replace",
    " └─ [~] KeySchema (may cause replacement)",
    "     └─ [+] Thing (replaced)",
])
def test_each_replacement_marker_blocks(line):
    problems, _ = guard.check(f"Stack PantherFoundation (aws://ACCOUNT/us-west-2)\nResources\n{line}\n")
    assert problems


@pytest.mark.parametrize("line", [
    "[~] AWS::Organizations::Policy Scp Scp123",
    "[-] AWS::Organizations::Account Member Member1 destroy",
    "[+] AWS::Organizations::OrganizationalUnit Ou Ou1",
])
def test_any_organizations_change_blocks_even_when_not_a_replacement(line):
    problems, _ = guard.check(f"Stack PantherFoundation (aws://ACCOUNT/us-west-2)\nResources\n{line}\n")
    assert any("AWS::Organizations" in p for p in problems)


def test_another_stack_empty_output_and_garbage_are_blocked():
    assert guard.check("Stack PantherFoundation (aws://A/r)\n[~] AWS::S3::Bucket B B1\nStack PantherMediaExplorer (aws://A/r)\n")[0]
    assert guard.check("")[0] and guard.check("  \n")[0]
    assert guard.check("npm ERR! something failed\n")[0]
    assert guard.check("Stack PantherFoundation\nThere were no differences\n")[0] == []
    assert guard.check("There were no differences\n")[0] == []


def test_the_guard_exit_code_is_what_fails_the_job():
    def run(name):
        return subprocess.run(["python3", str(ROOT / "ops/foundation-diff-guard.py"), str(FIXTURES / name)],
                              capture_output=True, text=True)

    assert run("foundation-diff-in-place.txt").returncode == 0
    blocked = run("foundation-diff-replacement.txt")
    assert blocked.returncode == 1 and "BLOCKED" in blocked.stdout


def fake_aws(tmp_path, state):
    """A stub `aws` that answers describe-secret from `state` and records every call."""
    script = tmp_path / "aws"
    log = tmp_path / "calls.log"
    script.write_text(textwrap.dedent(f"""\
        #!/usr/bin/env bash
        echo "$*" >> {log}
        name=""; while [[ $# -gt 0 ]]; do [[ "$1" == --secret-id ]] && name="$2"; shift; done
        if grep -q "describe-secret" <<< "$(tail -1 {log})"; then
          case "$name" in
            panther/viewer-credentials) mode="{state['viewer']}" ;;
            panther/grafana-cloudwatch-readonly) mode="{state['grafana']}" ;;
            *) mode=other ;;
          esac
          case "$mode" in
            live) echo None ;;
            gone) echo "An error occurred (ResourceNotFoundException) when calling the DescribeSecret operation" >&2; exit 254 ;;
            scheduled) echo 2026-12-13T08:00:00-08:00 ;;
            broken) echo "An error occurred (AccessDeniedException)" >&2; exit 254 ;;
            *) exit 99 ;;
          esac
        else
          echo "$name 2026-12-13"
        fi
        """))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return log


def run_delete(tmp_path, **state):
    log = fake_aws(tmp_path, state)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run(["bash", str(ROOT / "ops/delete-retired-secrets.sh")], capture_output=True, text=True, env=env)
    return result, log.read_text().splitlines()


def test_delete_schedules_both_secrets_with_a_seven_day_window_and_no_force(tmp_path):
    result, calls = run_delete(tmp_path, viewer="live", grafana="live")
    assert result.returncode == 0, result.stderr
    deletes = [c for c in calls if " delete-secret " in f" {c} "]
    assert len(deletes) == 2
    for call in deletes:
        assert "--recovery-window-in-days 7" in call and "--region us-west-2" in call
        assert "force" not in call.lower()
    assert {c.split("--secret-id ")[1].split()[0] for c in deletes} == {
        "panther/viewer-credentials", "panther/grafana-cloudwatch-readonly"}


def test_delete_is_idempotent_for_gone_and_already_scheduled_secrets(tmp_path):
    result, calls = run_delete(tmp_path, viewer="gone", grafana="scheduled")
    assert result.returncode == 0, result.stderr
    assert not [c for c in calls if " delete-secret " in f" {c} "]
    assert "does not exist" in result.stdout and "already scheduled" in result.stdout


def test_delete_stops_on_an_unexpected_error_instead_of_guessing(tmp_path):
    result, calls = run_delete(tmp_path, viewer="broken", grafana="live")
    assert result.returncode == 1
    assert not [c for c in calls if " delete-secret " in f" {c} "]


def workflow(name):
    data = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
    data["triggers"] = data.pop(True, data.get("on"))  # YAML reads a bare `on` key as True
    return data


def test_foundation_workflow_is_dispatch_only_and_fails_fast_off_main():
    data = workflow("foundation-deploy.yml")
    assert list(data["triggers"]) == ["workflow_dispatch"]
    assert data["triggers"]["workflow_dispatch"]["inputs"]["delete_retired_secrets"]["default"] is False
    job = data["jobs"]["foundation"]
    assert "environment" not in job  # an environment would change the OIDC subject and break the trust policy
    first = job["steps"][0]
    assert "refs/heads/main" in first["run"] and "exit 1" in first["run"]
    steps = [s.get("name", s.get("uses", "")) for s in job["steps"]]
    assert steps.index(first["name"]) < steps.index("aws-actions/configure-aws-credentials@v6")
    text = (ROOT / ".github/workflows/foundation-deploy.yml").read_text()
    assert "--exclusively --require-approval never" in text and "foundation-diff-guard.py" in text
    assert text.index("foundation-diff-guard.py") < text.index("cdk deploy PantherFoundation")
    assert job["steps"][-1]["if"] == "${{ inputs.delete_retired_secrets }}"


def test_push_deploy_still_triggers_on_main_pushes_only():
    data = workflow("deploy.yml")
    assert data["triggers"] == {"push": {"branches": ["main"]}}
    assert "foundation" not in (ROOT / ".github/workflows/deploy.yml").read_text().lower()
