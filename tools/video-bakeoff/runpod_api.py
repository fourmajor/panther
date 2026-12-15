#!/usr/bin/env python3
"""Minimal RunPod GraphQL API client.

Reads RUNPOD_API_KEY from the environment (never printed).
When run as a script, reads a GraphQL query from stdin and prints the JSON response.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

GRAPHQL_URL = "https://api.runpod.io/graphql"
USER_AGENT = "panther-video-bakeoff/1"


def gql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    api_key = os.environ.get("RUNPOD_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("RUNPOD_API_KEY environment variable is required.")

    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:2000]
        return {"http_error": exc.code, "body": body}


def main() -> int:
    query = sys.stdin.read()
    print(json.dumps(gql(query), indent=2)[:20000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
