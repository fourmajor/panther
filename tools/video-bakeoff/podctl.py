#!/usr/bin/env python3
"""Manage RunPod GPU pods for video-model bake-off runs.

Usage:
    podctl.py status
    podctl.py create <gpu_type_id> [disk_gb]
    podctl.py terminate <pod_id>
    podctl.py sweep
    podctl.py balance

Environment variables:
    RUNPOD_API_KEY          Required. RunPod API key.
    RUNPOD_SSH_PUBKEY       Required for create. Path to SSH public key file.
    RUNPOD_POD_NAME_PREFIX  Pod name prefix (default: panther-video-bakeoff).
    RUNPOD_IMAGE            Container image
                            (default: runpod/pytorch:3.1.0-cu1290-torch291-ubuntu2404).
    RUNPOD_CLOUD_TYPE       COMMUNITY or SECURE (default: COMMUNITY).
    RUNPOD_MIN_VCPU         Minimum vCPU count (default: 8).
    RUNPOD_MIN_MEM_GB       Minimum system memory in GB (default: 64).
    RUNPOD_PUBLIC_IP        Set to 0 to disable public IP (default: 1).
    RUNPOD_NO_CUDA_FILTER   Set to 1 to omit allowedCudaVersions filter.
    BAKEOFF_SPEND_LOG       Append-only spend/action log path (default: ./spend.log).
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from runpod_api import gql  # noqa: E402

DEFAULT_IMAGE = "runpod/pytorch:3.1.0-cu1290-torch291-ubuntu2404"
DEFAULT_CUDA_VERSIONS = ["12.9", "13.0", "13.1", "13.2"]

ME_QUERY = """
query {
  myself {
    clientBalance
    currentSpendPerHr
    pods {
      id
      name
      desiredStatus
      costPerHr
      runtime {
        uptimeInSeconds
        ports {
          ip
          isIpPublic
          privatePort
          publicPort
          type
        }
      }
    }
    networkVolumes {
      id
      name
    }
    endpoints {
      id
      name
    }
  }
}
"""


def spend_log_path() -> Path:
    return Path(os.environ.get("BAKEOFF_SPEND_LOG", "./spend.log"))


def log_event(message: str) -> None:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    line = f"{ts} {message}"
    log_path = spend_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line)


def fetch_myself() -> dict[str, Any]:
    return gql(ME_QUERY)


def cmd_status() -> int:
    print(json.dumps(fetch_myself(), indent=2))
    return 0


def cmd_create(args: list[str]) -> int:
    if not args:
        print("Usage: podctl.py create <gpu_type_id> [disk_gb]", file=sys.stderr)
        return 2

    gpu_type = args[0]
    disk_gb = int(args[1]) if len(args) > 1 else 250

    pubkey_env = os.environ.get("RUNPOD_SSH_PUBKEY", "").strip()
    if not pubkey_env:
        print("RUNPOD_SSH_PUBKEY environment variable is required for create.", file=sys.stderr)
        return 2
    pubkey = Path(pubkey_env).expanduser().read_text(encoding="utf-8").strip()

    prefix = os.environ.get("RUNPOD_POD_NAME_PREFIX", "panther-video-bakeoff").strip()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M")
    pod_name = f"{prefix}-{stamp}"

    pod_input: dict[str, Any] = {
        "cloudType": os.environ.get("RUNPOD_CLOUD_TYPE", "COMMUNITY"),
        "gpuCount": 1,
        "gpuTypeId": gpu_type,
        "volumeInGb": 0,
        "containerDiskInGb": disk_gb,
        "minVcpuCount": int(os.environ.get("RUNPOD_MIN_VCPU", "8")),
        "minMemoryInGb": int(os.environ.get("RUNPOD_MIN_MEM_GB", "64")),
        "imageName": os.environ.get("RUNPOD_IMAGE", DEFAULT_IMAGE),
        "name": pod_name,
        "ports": "22/tcp",
        "supportPublicIp": os.environ.get("RUNPOD_PUBLIC_IP", "1") == "1",
        "startSsh": True,
        "env": [{"key": "PUBLIC_KEY", "value": pubkey}],
    }
    if not os.environ.get("RUNPOD_NO_CUDA_FILTER"):
        pod_input["allowedCudaVersions"] = DEFAULT_CUDA_VERSIONS

    mutation = (
        "mutation($input: PodFindAndDeployOnDemandInput) { "
        "podFindAndDeployOnDemand(input: $input) { "
        "id costPerHr machine { gpuDisplayName } } }"
    )
    resp = gql(mutation, {"input": pod_input})
    print(json.dumps(resp)[:1500])
    created = (resp.get("data") or {}).get("podFindAndDeployOnDemand")
    if created:
        log_event(
            f"CREATE pod {created['id']} {gpu_type} {created['costPerHr']}/hr disk {disk_gb}GB"
        )
    return 0


def cmd_terminate(args: list[str]) -> int:
    if not args:
        print("Usage: podctl.py terminate <pod_id>", file=sys.stderr)
        return 2
    pod_id = args[0]
    mutation = "mutation($input: PodTerminateInput!) { podTerminate(input: $input) }"
    resp = gql(mutation, {"input": {"podId": pod_id}})
    print(json.dumps(resp))
    log_event(f"TERMINATE pod {pod_id} -> {json.dumps(resp)[:200]}")
    return 0


def cmd_sweep() -> int:
    myself = fetch_myself()["data"]["myself"]
    for pod in myself["pods"]:
        resp = gql(
            "mutation($input: PodTerminateInput!) { podTerminate(input: $input) }",
            {"input": {"podId": pod["id"]}},
        )
        log_event(f"SWEEP terminate pod {pod['id']} {json.dumps(resp)[:200]}")
    for endpoint in myself["endpoints"]:
        resp = gql(
            "mutation($id: String!) { deleteEndpoint(id: $id) }",
            {"id": endpoint["id"]},
        )
        log_event(f"SWEEP delete endpoint {endpoint['id']} {json.dumps(resp)[:200]}")
    for volume in myself["networkVolumes"]:
        resp = gql(
            "mutation($input: DeleteNetworkVolumeInput!) { deleteNetworkVolume(input: $input) }",
            {"input": {"id": volume["id"]}},
        )
        log_event(f"SWEEP delete volume {volume['id']} {json.dumps(resp)[:200]}")

    time.sleep(5)
    after = fetch_myself()["data"]["myself"]
    log_event(
        f"SWEEP result pods={len(after['pods'])} endpoints={len(after['endpoints'])} "
        f"volumes={len(after['networkVolumes'])} balance={after['clientBalance']}"
    )
    return 0


def cmd_balance() -> int:
    myself = fetch_myself()["data"]["myself"]
    log_event(
        f"BALANCE {myself['clientBalance']} spend/hr {myself['currentSpendPerHr']} "
        f"pods={len(myself['pods'])}"
    )
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: podctl.py <status|create|terminate|sweep|balance> [...]", file=sys.stderr)
        return 2

    cmd = sys.argv[1]
    rest = sys.argv[2:]
    if cmd == "status":
        return cmd_status()
    if cmd == "create":
        return cmd_create(rest)
    if cmd == "terminate":
        return cmd_terminate(rest)
    if cmd == "sweep":
        return cmd_sweep()
    if cmd == "balance":
        return cmd_balance()

    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
