"""Explicitly approved fal comparisons; durable, conservative local spending reservations.

This is not an editorial-worker fallback and never runs from a Step Functions callback.
"""

from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import time
from urllib.parse import urlsplit
import uuid
import zlib

import click
import requests
from keyring.errors import KeyringError

from panther_journal import cloud, generation_metadata as generation
from panther_journal.audio_storage import flush_directory, flush_file, write_json

ROOT = Path.home() / "Library/Application Support/Panther/video-comparison"
LIMIT_CENTS = 5000
EXTENDED_LIMIT_CENTS = 5100  # Explicitly owner-approved extension ceiling, never automatic.
ZERO_OUTPUT_ERRORS = {"content_policy_violation", "no_media_generated"}
PLATFORM = "https://api.fal.ai/v1"
QUEUE = "https://queue.fal.run"
OPENROUTER_API = "https://openrouter.ai/api/v1"
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"
OPENROUTER_KEY_FILE_ENV = "OPENROUTER_KEY_FILE"
# Disqualified models that refused or softened legal content (gore, violence, realistic faces).
DISQUALIFIED_MODELS = frozenset(
    {
        "h3-max",
        "h3-max-image",
        "minimax/hailuo-3-max",
        "minimax/h3-max/text-to-video",
        "minimax/h3-max/image-to-video",
        "minimax/h3-max/reference-to-video",
        "seedance-2.0",
        "seedance-2.0-image",
        "seedance-2.5",
        "bytedance/seedance-2.5",
    }
)
# Reviewed bounded text/image-to-video profiles only. Do not accept arbitrary model arguments,
# unreviewed billing units, voice references, multi-shot expansion or automatic prompt rewriting.
PROFILES = {
    "wan-3.0": {
        "provider": "openrouter",
        "endpoint": "alibaba/wan-3.0",
        "floor": "0.05",  # List price $0.05/s at 480p as of 2026-12-15.
        "multiplier": "1",
        "resolution": "480p",
        "source": "https://openrouter.ai/alibaba/wan-3.0",
        "imageField": "frame_images",
        "optionalImage": True,
    },
    "kling-3-pro-image-silent": {
        "provider": "fal",
        "endpoint": "fal-ai/kling-video/v3/pro/image-to-video",
        "floor": "0.112", "multiplier": "1", "reviewedBase": "0.14",
        "source": "https://fal.ai/models/fal-ai/kling-video/v3/pro/image-to-video",
        "imageField": "start_image_url",
    },
    "kling-3-pro-image": {
        "provider": "fal",
        "endpoint": "fal-ai/kling-video/v3/pro/image-to-video",
        "floor": "0.21",
        "multiplier": "1.5",
        "source": "https://fal.ai/models/fal-ai/kling-video/v3/pro/image-to-video",
        "imageField": "start_image_url",
    },
    "kling-3-pro": {
        "provider": "fal",
        "endpoint": "fal-ai/kling-video/v3/pro/text-to-video",
        "floor": "0.21",
        "multiplier": "1.5",
        "source": "https://fal.ai/models/fal-ai/kling-video/v3/pro/text-to-video",
    },
}


def check_not_disqualified(model, *, use_click=True):
    """Refuse H3 Max and Seedance profiles with a clear disqualified-model error."""
    if isinstance(model, str) and (
        model in DISQUALIFIED_MODELS
        or model.startswith(("h3-max", "seedance", "minimax/hailuo-3-max", "bytedance/seedance"))
    ):
        message = (
            f"Disqualified model {model!r}: refused or softened legal content; "
            "use wan-3.0 or an explicit Kling profile."
        )
        if use_click:
            fail(message)
        raise ValueError(message)


def load_openrouter_key(env=None):
    """Read OpenRouter API key from OPENROUTER_API_KEY or OPENROUTER_KEY_FILE.

    Rejects symlinked or non-regular key files. Never prints or raises the key value.
    """
    source = os.environ if env is None else env
    key = str(source.get(OPENROUTER_KEY_ENV, "")).strip()
    if key:
        return key
    key_file = str(source.get(OPENROUTER_KEY_FILE_ENV, "")).strip()
    if not key_file:
        return None
    try:
        st = os.lstat(key_file)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(key_file, flags)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                return None
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                value = handle.read(4096).strip()
        finally:
            if fd >= 0:
                os.close(fd)
        return value or None
    except OSError:
        return None


def fail(message):
    raise click.ClickException(message)


class TerminalModelRejection(Exception):
    """A typed rejection from a verified, completed queue result, not an uncertain POST."""


class TerminalInputRejection(Exception):
    """Typed input rejection from a verified completed result; billing stays unknown."""

    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response


class UnavailableResult(Exception):
    """HTTP 404 only on a verified completed result GET; not proof of success or failure."""


def number(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError):
        fail("Invalid monetary value; refusing to spend.")


def cents(value):
    return int((number(value) * 100).to_integral_value(rounding=ROUND_CEILING))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identifier(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value)
        or len(value) > 96
    ):
        fail("Expected a lowercase, hyphenated identifier of at most 96 characters.")
    return value


def private_root():
    root = ROOT.resolve()
    if any((p / ".git").exists() for p in (root, *root.parents)) or root in {
        Path.home(),
        Path("/"),
    }:
        fail("Video state must be in its dedicated private directory outside Git.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    return root


@contextmanager
def database(*, initialize=False):
    root = private_root()
    path = root / "budget.sqlite3"
    if not initialize and not path.exists():
        fail("Budget not initialized. Run panther video budget init first.")
    # Private journal files too; no user-controlled state-root flag or automatic reset.
    old_umask = os.umask(0o077)
    db = None
    try:
        db = sqlite3.connect(path, timeout=1, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if initialize:
            db.execute(
                "CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1), limit_cents INTEGER NOT NULL CHECK(limit_cents=5000))"
            )
            db.execute("INSERT OR IGNORE INTO budget VALUES (1, ?)", (LIMIT_CENTS,))
            db.execute(
                "CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, content TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, shot TEXT NOT NULL, ordinal INTEGER NOT NULL, reserved_cents INTEGER NOT NULL CHECK(reserved_cents>0), state TEXT NOT NULL, content TEXT NOT NULL, UNIQUE(plan_id,shot,ordinal))"
            )
        if db.execute("SELECT limit_cents FROM budget WHERE id=1").fetchone()[0] != LIMIT_CENTS:
            fail("Unexpected budget configuration; refusing to spend.")
        effective_limit(db)  # Validate any extension before reads or writes.
        yield db
        db.commit()
    except sqlite3.Error:
        if db:
            db.rollback()
        fail(
            "Budget ledger unavailable, locked or damaged. Do not reset it or resubmit; inspect first."
        )
    finally:
        if db:
            db.close()
        os.umask(old_umask)


def effective_limit(db):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='budget_extension'").fetchone()
    if not exists:
        return LIMIT_CENTS
    rows = db.execute("SELECT * FROM budget_extension").fetchall()
    if len(rows) != 1:
        fail("Invalid budget extension audit; refusing to spend.")
    row = rows[0]
    if (row["id"] != 1 or row["from_cents"] != LIMIT_CENTS
            or row["to_cents"] != EXTENDED_LIMIT_CENTS
            or not isinstance(row["reason"], str) or not row["reason"].strip()
            or not isinstance(row["approved_at"], int) or row["approved_at"] <= 0):
        fail("Invalid budget extension audit; refusing to spend.")
    return row["to_cents"]


def totals(db):
    held = reserved_for(db, None)
    limit = effective_limit(db)
    return {
        "limitUsd": f"{limit / 100:.2f}",
        "reservedLifetimeUsd": f"{held / 100:.2f}",
        "availableToReserveUsd": f"{max(0, limit - held) / 100:.2f}",
        "actualProviderSpendUsd": None,
        "reservationCents": held,
    }


def reserved_for(db, project):
    """Immutable plan scope; historical attempts can never be relabeled or erased."""
    held = 0
    for row in db.execute("SELECT plan_id, SUM(reserved_cents) AS held FROM attempts GROUP BY plan_id"):
        plan, _ = read_plan(db, row["plan_id"])
        if plan["manifest"].get("projectId") == project:
            held += row["held"]
    from panther_journal import video_settlement
    settlement = video_settlement.audit(db, project)
    return held - rejection_credits(db, project) - (settlement['releasedHeadroomCents'] if settlement else 0)


def rejection_credits(db, project):
    """An additive evidence ledger, never deletion or mutation of original reservations."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='video_rejection_credits'").fetchone():
        return 0
    credit = 0
    for audit in db.execute("SELECT * FROM video_rejection_credits"):
        row = db.execute("SELECT * FROM attempts WHERE id=?", (audit["attempt_id"],)).fetchone()
        if not row:
            fail("Rejection credit has no original attempt; refusing to spend.")
        plan, _ = read_plan(db, row["plan_id"])
        data, evidence = json.loads(row["content"]), json.loads(audit["content"])
        scope = plan["manifest"].get("projectId")
        if (not scope or row["state"] != "FAILED"
                or not ZERO_OUTPUT_ERRORS.intersection(data.get("providerErrorTypes", []))
                or evidence.get("projectId") != scope
                or evidence.get("planId") != row["plan_id"]
                or evidence.get("requestId") != data.get("requestId")
                or not evidence.get("requestId")
                or evidence.get("billingAccount") != plan["billingAccount"]
                or data.get("endpoint") != plan["inputs"][row["shot"]]["endpoint"]
                or evidence.get("creditedCents") != row["reserved_cents"]
                or evidence.get("billingEvent", {}).get("endpoint") != data.get("endpoint")
                or number(evidence.get("billingEvent", {}).get("amount")) != 0
                or not evidence.get("ownerAuthorization")
                or type(evidence.get("verifiedAt")) is not int
                or evidence["verifiedAt"] <= 0):
            fail("Invalid zero-charge rejection credit; refusing to spend.")
        if scope == project:
            credit += row["reserved_cents"]
    return credit


def reconcile_rejection(attempt_id, fal, reason):
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 1000:
        fail("Explicit owner replacement authorization is required.")
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            fail("Unknown attempt.")
        plan, _ = read_plan(db, row["plan_id"])
        data = json.loads(row["content"])
        if (not plan["manifest"].get("projectId") or row["state"] != "FAILED"
                or not ZERO_OUTPUT_ERRORS.intersection(data.get("providerErrorTypes", []))
                or not data.get("requestId")):
            fail("Only a terminal production content-policy or no-output rejection is eligible.")
        original = dict(row)
    if fal.billing()["account"] != plan["billingAccount"]:
        fail("Billing account changed.")
    event = fal.billing_events([data["requestId"]]).get(data["requestId"])
    if (not event or event.get("endpoint") != data["endpoint"]
            or number(event.get("amount")) != 0):
        fail("An exact zero-charge billing event is required; reservation retained.")
    evidence = dict(projectId=plan["manifest"]["projectId"], planId=row["plan_id"],
                    requestId=data["requestId"], billingAccount=plan["billingAccount"],
                    billingEvent=event, creditedCents=row["reserved_cents"],
                    verifiedAt=int(time.time()), ownerAuthorization=reason.strip())
    with database() as db:
        current = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if dict(current) != original:
            fail("Attempt changed during verification; inspect before reconciling.")
        db.execute("CREATE TABLE IF NOT EXISTS video_rejection_credits (attempt_id TEXT PRIMARY KEY, content TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO video_rejection_credits VALUES (?,?)", (attempt_id, canonical(evidence)))
        rejection_credits(db, plan["manifest"]["projectId"])
        return json.loads(db.execute("SELECT content FROM video_rejection_credits WHERE attempt_id=?", (attempt_id,)).fetchone()[0])


def check_budget(db, plan, amount):
    project = plan["manifest"].get("projectId")
    assert_generation_open(db, project)
    from panther_journal import video_settlement
    settlement = video_settlement.audit(db, project)
    if settlement and hashlib.sha256(canonical(plan).encode()).hexdigest() in settlement['closedPlanIds']:
        fail('This prior plan is closed by audited settlement; prepare and approve a new replacement plan.')
    if project is None:
        if reserved_for(db, None) + amount > effective_limit(db):
            fail("Plan including all retries exceeds the remaining configured budget; it cannot cover this reservation.")
        return
    from panther_journal import narration
    narration.schema(db)
    allocation = narration.budget_status(db, project)
    if (allocation["gameId"] != plan["manifest"]["gameId"]
            or allocation["billingAccount"] != plan["billingAccount"]):
        fail("Project allocation game or billing account mismatch.")
    if reserved_for(db, project) + amount > allocation["otherHeldCents"]:
        fail("Project video allowance cannot cover this reservation; narration remains protected.")


def assert_generation_open(db, project):
    if project and db.execute("SELECT 1 FROM sqlite_master WHERE name='soundtrack_projects'").fetchone():
        if db.execute("SELECT 1 FROM soundtrack_projects WHERE id=?", (project,)).fetchone():
            fail("Project generation is closed after soundtrack reconciliation; original history is retained.")


def has_unresolved(db):
    """One shared submission lock across video and separately allocated narration."""
    if db.execute("SELECT 1 FROM attempts WHERE state NOT IN ('COMPLETED','FAILED','UNAVAILABLE')").fetchone():
        return True
    for table in ('narration_attempts', 'soundtrack_attempts'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            if db.execute(f"SELECT 1 FROM {table} WHERE state NOT IN ('COMPLETED','FAILED','UNAVAILABLE')").fetchone():
                return True
    return False


class Fal:
    def __init__(self):
        key = cloud.credential_store().get_password("panther.place/fal", "api-key")
        if not key or not key.strip():
            fail("fal key missing from the OS credential store (panther.place/fal, api-key).")
        self.session = requests.Session()
        self.session.trust_env = False  # No netrc or accidental credential-bearing proxy fallback.
        self.session.headers["Authorization"] = "Key " + key

    def billing(self):
        # Admin credentials never enter the generation client or a general-purpose API method.
        key = cloud.credential_store().get_password("panther.place/fal", "admin-key")
        if not key or not key.strip():
            fail("Store the separate admin-key in Keychain for read-only billing checks.")
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(
                    PLATFORM + "/account/billing",
                    params={"expand": "credits"},
                    headers={"Authorization": "Key " + key},
                    timeout=(10, 20),
                    allow_redirects=False,
                )
                if response.status_code != 200:
                    fail("Read-only fal billing check failed; generation is blocked.")
                data = response.json()
                if (
                    not isinstance(data, dict)
                    or not data.get("username")
                    or data["credits"]["currency"] != "USD"
                ):
                    raise ValueError()
                balance = number(data["credits"]["current_balance"])
                return {"account": data["username"], "balanceUsd": str(balance)}
        except (requests.RequestException, KeyError, TypeError, ValueError):
            fail("Read-only fal billing response unavailable or invalid; generation is blocked.")

    @staticmethod
    def billing_events(request_ids):
        """Read-only, request-scoped cost evidence. Never settles/releases a reservation."""
        if not request_ids or len(request_ids) > 50 or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", r) for r in request_ids):
            fail("Invalid billing request IDs")
        try:
            key = cloud.credential_store().get_password("panther.place/fal", "admin-key")
            if not key:
                fail("Read-only billing key unavailable")
            with requests.Session() as session:
                session.trust_env = False
                # The API caps date windows at 90 days; older history remains unknown here.
                from datetime import datetime, timedelta, timezone
                start = (datetime.now(timezone.utc) - timedelta(days=89)).isoformat()
                response = session.get(PLATFORM + "/models/billing-events",
                    params={"request_id": ",".join(request_ids), "start": start, "limit": 1000},
                    headers={"Authorization": "Key " + key}, timeout=(10, 30), allow_redirects=False)
                if response.status_code != 200:
                    fail("Read-only billing events unavailable")
                data = response.json()
                if not isinstance(data, dict) or data.get("has_more") is not False or not isinstance(data.get("billing_events"), list):
                    fail("Incomplete billing events; do not infer costs")
                result = {}
                for event in data["billing_events"]:
                    rid, endpoint = event["request_id"], event["endpoint_id"]
                    if rid not in request_ids or rid in result or not isinstance(endpoint, str):
                        fail("Ambiguous billing records; inspect before assigning costs")
                    amount = number(event["cost_total"])
                    if amount < 0 or amount > Decimal("999999999"):
                        fail("Invalid billed amount")
                    result[rid] = {"endpoint": endpoint, "amount": format(amount, "f")}
                return result
        except (requests.RequestException, KeyringError, ValueError, TypeError, KeyError):
            fail("Read-only billing events unavailable or invalid")

    def request(self, method, url, *, completed_result=False, **kwargs):
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc not in {"api.fal.ai", "queue.fal.run"}
            or parts.username
            or parts.fragment
        ):
            fail("Refusing to send fal credentials to an untrusted URL.")
        try:
            response = self.session.request(
                method, url, timeout=(10, 30), allow_redirects=False, **kwargs
            )
            if completed_result and method == "GET" and response.status_code == 404:
                raise UnavailableResult()
            if completed_result and method == "GET" and response.status_code == 422:
                body = response.json()
                details = body.get("detail") if isinstance(body, dict) else None
                if isinstance(details, list) and len(details) == 1 and isinstance(details[0], dict) and details[0].get('type') == 'string_too_long' and details[0].get('loc') == ['body', 'prompt']:
                    raise TerminalInputRejection('The provider rejected the video prompt because it exceeds its length limit. Shorten the shot before generating again.', body)
                # Never parse prose, echo inputs, accept an unknown error, or interpret a
                # failed POST as safely rejected. The caller has verified COMPLETED and URL.
                if (
                    isinstance(details, list)
                    and 1 <= len(details) <= 10
                    and all(
                        isinstance(item, dict)
                        and isinstance(item.get("type"), str)
                        and item.get("type") in {"content_policy_violation", "no_media_generated"}
                        for item in details
                    )
                ):
                    raise TerminalModelRejection(sorted({item["type"] for item in details}))
            # Never print provider error bodies/headers: they may echo prompts or credentials.
            if not 200 <= response.status_code < 300:
                fail(f"fal returned HTTP {response.status_code}; no automatic retry was made.")
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (requests.RequestException, ValueError):
            fail("fal response unavailable or invalid. No automatic retry was made.")

    def price(self, model):
        endpoint = PROFILES[model]["endpoint"]
        data = self.request("GET", PLATFORM + "/models/pricing", params={"endpoint_id": endpoint})
        if not isinstance(data.get("prices"), list) or not all(
            isinstance(p, dict) for p in data["prices"]
        ):
            fail("Invalid pricing response; refusing to spend.")
        matches = [p for p in data["prices"] if p.get("endpoint_id") == endpoint]
        if (
            len(matches) != 1
            or matches[0].get("currency") != "USD"
            or matches[0].get("unit") != PROFILES[model].get("unit", "seconds")
        ):
            fail("Unknown currency or billing units; refusing to estimate or generate.")
        price = number(matches[0]["unit_price"])
        if price <= 0:
            fail("Missing positive model pricing; refusing to spend.")
        return price


class OpenRouter:
    """OpenRouter video client for Wan 3.0 (alibaba/wan-3.0) with no automatic retries."""

    def __init__(self, env=None):
        key = load_openrouter_key(env)
        if not key:
            fail(
                "OpenRouter key missing; set OPENROUTER_API_KEY or OPENROUTER_KEY_FILE "
                "(regular, non-symlink file)."
            )
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Authorization"] = "Bearer " + key
        self.session.headers["Content-Type"] = "application/json"

    def billing(self):
        return {"account": "openrouter", "balanceUsd": None}

    def price(self, model):
        check_not_disqualified(model)
        if model not in PROFILES or PROFILES[model].get("provider") != "openrouter":
            fail("Unsupported OpenRouter video profile.")
        return number(PROFILES[model]["floor"])

    def request(self, method, path, *, raw=False, **kwargs):
        url = OPENROUTER_API + path
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc != "openrouter.ai"
            or parts.username
            or parts.fragment
        ):
            fail("Refusing to send OpenRouter credentials to an untrusted URL.")
        try:
            response = self.session.request(
                method, url, timeout=(15, 300), allow_redirects=False, **kwargs
            )
            if not 200 <= response.status_code < 300:
                fail(
                    f"OpenRouter returned HTTP {response.status_code}; no automatic retry was made."
                )
            if raw:
                return response.content
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (requests.RequestException, ValueError):
            fail("OpenRouter response unavailable or invalid. No automatic retry was made.")

    def submit_video(self, body):
        return self.request("POST", "/videos", json=body)

    def poll_video(self, video_id):
        if not isinstance(video_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", video_id):
            fail("Invalid OpenRouter video ID.")
        return self.request("GET", f"/videos/{video_id}")

    def download_video(self, video_id):
        if not isinstance(video_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", video_id):
            fail("Invalid OpenRouter video ID.")
        return self.request("GET", f"/videos/{video_id}/content?index=0", raw=True)


def production_duration(model, duration):
    """Explicit supported output duration; never silently round a paid request."""
    check_not_disqualified(model)
    if type(duration) is bool or type(duration) not in (int, float):
        fail("Production duration must be a finite number.")
    if model == "wan-3.0":
        if not (2 <= duration <= 30 and float(duration).is_integer()):
            fail("Wan 3.0 duration must be an integer between 2 and 30 seconds.")
        return int(duration)
    if model.startswith("kling-3-pro"):
        if not (3 <= duration <= 15 and float(duration).is_integer()):
            fail("Kling 3 Pro duration must be an integer between 3 and 15 seconds.")
        return int(duration)
    fail("Unsupported production duration for this model; no automatic rounding or fallback.")


def quote_key(manifest, shot):
    if manifest["schemaVersion"] != 2:
        return shot["model"]
    resolution = shot.get("resolution") or PROFILES.get(shot["model"], {}).get("resolution")
    suffix = f"@{resolution}" if resolution else ""
    return f"{shot['model']}@{shot['durationSeconds']}s{suffix}"


def shot_quote(client, manifest, shot):
    return quote(
        client,
        shot["model"],
        duration_seconds=shot.get("durationSeconds", 8),
        resolution=shot.get("resolution"),
    )


def quote(client, model, *, duration_seconds=8, resolution=None, _base_price=None):
    check_not_disqualified(model)
    if model not in PROFILES:
        fail("Unsupported model profile.")
    if duration_seconds != 8:
        production_duration(model, duration_seconds)
    profile = PROFILES[model]
    if profile.get("provider") == "openrouter":
        chosen_res = (resolution or profile.get("resolution") or "480p").lower()
        if chosen_res != "480p":
            fail("Wan 3.0 default profile supports 480p.")
        base = number(profile["floor"]) if _base_price is None else number(_base_price)
        estimate = base * number(duration_seconds)
        return {
            "baseUnitPriceUsd": str(base),
            "conservativeEstimateUsd": str(estimate),
            "reserveCents": cents(estimate),
            "quotedAt": int(time.time()),
            "source": profile["source"],
            "unit": profile.get("unit", "seconds"),
            "durationSeconds": duration_seconds,
            "resolution": chosen_res,
        }
    base = client.price(model) if _base_price is None else _base_price
    # fal pricing API returns a base, not a settings-aware binding quotation. Audio can be
    # a multiplier (Kling); use the higher reviewed rate, then reserve another 25% headroom.
    floor = profile["floor"]
    rate = max(number(floor), base * number(profile["multiplier"]))
    if "reviewedBase" in profile:
        # Public settings-specific rate reviewed against this exact API base. Never infer
        # a permanent discount ratio from the API's non-settings-aware number.
        if base != number(profile["reviewedBase"]):
            fail("Silent profile pricing changed; review settings-specific pricing before spending.")
        rate = number(profile["floor"])
    estimate = rate * number(duration_seconds)
    return {
        "baseUnitPriceUsd": str(base),
        "conservativeEstimateUsd": str(estimate),
        "reserveCents": cents(estimate * Decimal("1.25")),
        "quotedAt": int(time.time()),
        "source": profile["source"],
        "unit": profile.get("unit", "seconds"),
        "durationSeconds": duration_seconds,
    }


def validate_manifest(value, *, check_prompt_policy=True):
    fields = {"schemaVersion", "gameId", "sessionId", "sourceKeys", "shots"}
    if (
        not isinstance(value, dict)
        or not fields <= set(value)
        or set(value) - fields - {"characterIds", "projectId"}
        or type(value["schemaVersion"]) is not int
        or value["schemaVersion"] not in {1, 2}
    ):
        fail("Expected a version-1 comparison or version-2 production manifest; see docs/fal-video-comparison.md.")
    identifier(value["gameId"])
    if "projectId" in value:
        identifier(value["projectId"])
    if value["schemaVersion"] == 2 and not value.get("projectId"):
        fail("Production durations require an existing explicitly allocated project budget.")
    if value["sessionId"] is not None:
        identifier(value["sessionId"])
    sources = value["sourceKeys"]
    if (
        not isinstance(sources, list)
        or len(sources) > 20
        or any(
            not isinstance(k, str)
            or not k.startswith(f"games/{value['gameId']}/assets/")
            or ".." in k
            or "?" in k
            for k in sources
        )
    ):
        fail("Source keys must refer to immutable assets in the same game.")
    if not isinstance(value["shots"], list) or not 1 <= len(value["shots"]) <= 20:
        fail("Provide 1–20 explicitly bounded comparison shots.")
    seen = set()
    characters = value.get("characterIds", [])
    if not isinstance(characters, list) or len(characters) > 20:
        fail("Invalid character associations.")
    for character in characters:
        identifier(character)
    for shot in value["shots"]:
        if (
            not isinstance(shot, dict)
            or not {"id", "model", "prompt", "maxAttempts"} <= set(shot)
            or set(shot) - {"id", "model", "prompt", "maxAttempts", "image", "endImage", "resolution"}
            - ({"durationSeconds"} if value["schemaVersion"] == 2 else set())
        ):
            fail(
                "Each shot requires id, model, prompt and maxAttempts; arbitrary provider arguments are forbidden."
            )
        identifier(shot["id"])
        check_not_disqualified(shot["model"])
        if shot["id"] in seen or shot["model"] not in PROFILES:
            fail("Duplicate shot or unsupported model profile.")
        seen.add(shot["id"])
        from panther_journal.film_prompt_policy import prompt_blockers
        blockers = prompt_blockers(shot["prompt"]) if check_prompt_policy else []
        if blockers:
            fail("Shot prompt needs repair: " + "; ".join(blockers))
        if value["schemaVersion"] == 2:
            production_duration(shot["model"], shot.get("durationSeconds"))
        profile = PROFILES[shot["model"]]
        if not profile.get("optionalImage") and bool(profile.get("imageField")) != ("image" in shot):
            fail("Image profiles require exactly one pinned image; text profiles forbid it.")
        if "endImage" in shot and shot["model"] not in {"kling-3-pro-image", "kling-3-pro-image-silent"}:
            fail("Ending frames are verified only for kling-3-pro-image; no silent fallback.")
        for name in ("image", "endImage"):
            if name not in shot:
                continue
            ref = shot[name]
            if (
                not isinstance(ref, dict)
                or set(ref) != {"path", "sha256", "key"}
                or ref["key"] not in sources
            ):
                fail("Image needs an absolute private path, SHA-256, and same-game source key.")
            if (
                not isinstance(ref["path"], str)
                or not Path(ref["path"]).is_absolute()
                or not isinstance(ref["sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", ref["sha256"])
            ):
                fail("Invalid image path or checksum.")
        if not isinstance(shot["prompt"], str) or not shot["prompt"].strip():
            fail("Prompts must contain text.")
        if "resolution" in shot:
            if shot["model"] != "wan-3.0" or str(shot["resolution"]).lower() != "480p":
                fail("Resolution is fixed to 480p on Wan 3.0 and not supported on other profiles.")
        attempt_limit = 1 if value["schemaVersion"] == 2 else 2
        if type(shot["maxAttempts"]) is not int or not 1 <= shot["maxAttempts"] <= attempt_limit:
            fail(
                "A production shot is one take. A failed review is kept and flagged, not bought again."
                if attempt_limit == 1
                else "Each comparison shot allows one take and at most one explicit retry."
            )
    return value


def reviewed_estimate(shots):
    """Settings estimate for a plan. The session budget is a narration allocation."""
    lines = []
    total = 0
    for shot in shots:
        model = shot["model"]
        check_not_disqualified(model)
        if model not in PROFILES:
            fail("Unsupported model profile.")
        duration = number(shot.get("durationSeconds", 8))
        resolution = PROFILES[model].get("resolution")
        rate = number(PROFILES[model]["floor"])
        amount = cents(rate * duration) * shot.get("maxAttempts", 1)
        total += amount
        lines.append({
            "id": shot["id"],
            "model": model,
            "durationSeconds": float(duration),
            "resolution": resolution,
            "estimatedCents": amount,
        })
    return {
        "currency": "USD",
        "estimatedUsd": f"{total / 100:.2f}",
        "estimatedCents": total,
        "shots": lines,
        "budgetSource": "panther narration allocate",
    }


def fit_prompt(text, limit=2500):
    """Bound provider prose without changing the preserved source request."""
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    # Prefer a word boundary, but do not discard long unbroken strings entirely.
    boundary = max(prefix.rfind(' '), prefix.rfind('\n'))
    return prefix[:boundary].rstrip() if boundary >= limit * .9 else prefix.rstrip()


DEFAULT_VIDEO_MODEL = "wan-3.0"
PLANNED_SHOT_MIN = 2
PLANNED_SHOT_MAX = 12
PLANNED_CUT_SECONDS = 90
PLANNED_SHOT_COUNT = 16
PLANNED_SESSION_MIN_SHOTS = 8


def configured_video_model():
    """The default scene video model is Wan 3.0 (480p, OpenRouter). Kling is an explicit override."""
    value = os.environ.get("PANTHER_VIDEO_MODEL", DEFAULT_VIDEO_MODEL).strip() or DEFAULT_VIDEO_MODEL
    check_not_disqualified(value, use_click=False)
    if value not in PROFILES:
        raise ValueError("PANTHER_VIDEO_MODEL is not a reviewed video profile")
    folded = value.casefold()
    if folded.endswith("-fast"):
        raise ValueError("Video model cannot select a Fast tier")
    return value


def scene_model(job):
    """Every scene uses wan-3.0 unless the shot names another reviewed profile."""
    if job.get("sceneType", job.get("type")) == "map" and not job.get("mapPin") and not job.get("model"):
        raise ValueError("Choose a map asset for this scene")
    override = job.get("model")
    model = override.strip() if isinstance(override, str) and override.strip() else configured_video_model()
    check_not_disqualified(model, use_click=False)
    if model not in PROFILES:
        raise ValueError("Unsupported scene video model")
    framed = bool(job.get("storyboardFramePin") or job.get("mapPin"))
    if framed and "image" not in model:
        image_model = model + "-image"
        if image_model in PROFILES:
            return image_model
    return model


def assert_planned_cut(shots, *, session=False):
    """A cut is at most 16 shots and 90 seconds. A session cut is 8–16 shots and 60–90 seconds.

    The locked master mix sets the cut length; shots are 2–12 seconds so a dialogue
    shot can hold a whole line.
    """
    if len(shots) > PLANNED_SHOT_COUNT or (session and len(shots) < PLANNED_SESSION_MIN_SHOTS):
        raise ValueError("A session cut is 8–16 shots" if session else "A cut is at most 16 shots")
    total = 0
    for shot in shots:
        duration = shot.get("durationSeconds")
        if (
            type(duration) is bool
            or type(duration) not in (int, float)
            or not PLANNED_SHOT_MIN <= duration <= PLANNED_SHOT_MAX
        ):
            raise ValueError("Each planned shot is 2–12 seconds")
        total += duration
    if total > PLANNED_CUT_SECONDS or (session and total < 60):
        raise ValueError("A session cut is 60–90 seconds" if session else "A cut is 90 seconds or less")


def generation_duration(model, planned):
    """Duration capability of the chosen model; the comparison CLI remains fixed at 8s."""
    import math
    check_not_disqualified(model, use_click=False)
    if type(planned) is bool or type(planned) not in (int, float) or not math.isfinite(planned) or planned <= 0:
        raise ValueError('Choose a positive finite video duration')
    if model == 'wan-3.0':
        duration = min(30, max(2, math.ceil(planned)))
    elif model.startswith('kling-3-pro'):
        duration = min(15, max(3, math.ceil(planned)))
    else:
        raise ValueError('Unsupported scene video model')
    if duration + .001 < planned * .8:
        raise ValueError(f'{model} supports up to {duration}s here; this {planned}s item needs a shorter cut or separate items')
    return duration


def payload(shot, *, duration_seconds=None, check_prompt_policy=True):
    check_not_disqualified(shot["model"])
    from panther_journal.film_prompt_policy import prompt_blockers
    blockers = prompt_blockers(shot['prompt']) if check_prompt_policy else []
    if blockers:
        fail('Shot prompt needs repair: ' + '; '.join(blockers))
    duration_seconds = shot.get("durationSeconds", 8) if duration_seconds is None else duration_seconds
    duration_seconds = production_duration(shot['model'], duration_seconds)
    if shot["model"] == "wan-3.0":
        body = {
            "model": PROFILES["wan-3.0"]["endpoint"],
            "prompt": fit_prompt(shot["prompt"]),
            "duration": duration_seconds,
            "resolution": "480p",
            "aspect_ratio": "16:9",
            "generate_audio": False,
        }
        if "image" in shot:
            img = dict(shot["image"]) if isinstance(shot["image"], dict) else shot["image"]
            body["frame_images"] = [
                {
                    "type": "image_url",
                    "image_url": {"url": img},
                    "frame_type": "first_frame",
                }
            ]
        return body
    body = {"prompt": fit_prompt(shot["prompt"]), "aspect_ratio": "16:9", "generate_audio": True}
    model = shot["model"].removesuffix("-silent")
    if shot["model"].endswith("-silent"):
        body["generate_audio"] = False
    if model in {"kling-3-pro", "kling-3-pro-image"}:
        body.update(duration=str(duration_seconds), shot_type="customize")
        if model.endswith("-image"):
            body.pop("aspect_ratio")  # The bounded input frame supplies 16:9.
    else:
        fail("Unsupported model profile.")
    if "image" in shot:
        # Pin the descriptor, not an expiring URL or megabytes of duplicated private data.
        body[PROFILES[shot["model"]]["imageField"]] = dict(shot["image"])
    if "endImage" in shot:
        body["end_image_url"] = dict(shot["endImage"])
    return body


def reference_bytes(ref, *, verify_cloud=False):
    path = Path(ref["path"]).resolve()
    if any((parent / ".git").exists() for parent in (path.parent, *path.parents)):
        fail("Game image references must stay outside Git.")
    try:
        with path.open("rb") as stream:
            data = stream.read(8 * 1024 * 1024 + 1)
    except OSError:
        fail("Pinned reference image is unavailable.")
    if len(data) > 8 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != ref["sha256"]:
        fail("Pinned reference image changed or exceeds 8 MiB.")
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        fail("Reference images must be PNG files.")
    width, height = struct.unpack(">II", data[16:24])
    if (
        not 1280 <= width <= 3840
        or not 720 <= height <= 2160
        or abs(width / height - 16 / 9) > 0.02
    ):
        fail("Reference image must be 16:9, at least 1280x720, and at most 3840x2160.")
    # Decode bounded RGB/RGBA PNG data before reserving money. No image processing,
    # arbitrary URLs or extra image dependencies are required for this narrow adapter.
    try:
        if data[24] != 8 or data[25] not in {2, 6} or data[26:29] != b"\x00\x00\x00":
            raise ValueError()
        offset, compressed, ended = 8, bytearray(), False
        while offset < len(data):
            size = struct.unpack(">I", data[offset : offset + 4])[0]
            kind = data[offset + 4 : offset + 8]
            chunk = data[offset + 8 : offset + 8 + size]
            checksum = struct.unpack(">I", data[offset + 8 + size : offset + 12 + size])[0]
            if zlib.crc32(kind + chunk) != checksum:
                raise ValueError()
            if kind == b"IDAT":
                compressed.extend(chunk)
            offset += size + 12
            if kind == b"IEND":
                ended = size == 0 and offset == len(data)
                break
        expected = height * (1 + width * (3 if data[25] == 2 else 4))
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(compressed, expected + 1)
        if not ended or len(pixels) != expected or not decoder.eof or decoder.unused_data:
            raise ValueError()
    except (ValueError, struct.error, zlib.error):
        fail("Reference PNG is corrupt or uses an unsupported format; no money reserved.")
    if verify_cloud:
        remote = cloud.api(cloud.configuration(), "GET", "/object-url", params={"key": ref["key"]})
        if (
            remote.get("sha256") != base64.b64encode(hashlib.sha256(data).digest()).decode()
            or remote.get("size") != len(data)
            or remote.get("contentType") != "image/png"
        ):
            fail("Local reference does not match its immutable Panther source.")
    return data


def provider_for(model):
    return PROFILES[model].get("provider", "fal")


def prepare(value, client):
    validate_manifest(value)
    for shot in value["shots"]:
        for name in ("image", "endImage"):
            if name in shot:
                reference_bytes(shot[name], verify_cloud=True)
    billing = client.billing()
    # One live pricing read per endpoint, not one repeated call per short shot.
    # Submission still refreshes independently before its money reservation.
    prices = {
        model: (
            number(PROFILES[model]["floor"])
            if provider_for(model) == "openrouter"
            else client.price(model)
        )
        for model in {s["model"] for s in value["shots"]}
    }
    quotes = {
        quote_key(value, s): quote(
            client,
            s["model"],
            duration_seconds=s.get("durationSeconds", 8),
            resolution=s.get("resolution"),
            _base_price=prices[s["model"]],
        )
        for s in value["shots"]
    }
    plan = {
        "profileVersion": value["schemaVersion"],
        "manifest": value,
        "inputs": {
            s["id"]: {"endpoint": PROFILES[s["model"]]["endpoint"], "payload": payload(s)}
            for s in value["shots"]
        },
        "quotes": quotes,
        "createdAt": int(time.time()),
        "billingAccount": billing["account"],
        "estimatedCostCents": sum(
            cents(quotes[quote_key(value, s)]["conservativeEstimateUsd"]) * s["maxAttempts"]
            for s in value["shots"]
        ),
        "budgetSource": "panther narration allocate" if value.get("projectId") else "comparison-ledger",
        "worstCaseReservationCents": sum(
            quotes[quote_key(value, s)]["reserveCents"] * s["maxAttempts"] for s in value["shots"]
        ),
    }
    plan_id = hashlib.sha256(canonical(plan).encode()).hexdigest()
    for shot in value["shots"]:
        upload_metadata(
            value,
            shot["id"],
            PROFILES[shot["model"]]["endpoint"],
            "r" * 128,
            plan_id,
            "a" * 64,
            quotes[quote_key(value, shot)]["reserveCents"],
            "0" * 64,
            provider=provider_for(shot["model"]),
        )
    with database() as db:
        check_budget(db, plan, plan["worstCaseReservationCents"])
        db.execute(
            "INSERT OR IGNORE INTO plans (id,content) VALUES (?,?)", (plan_id, canonical(plan))
        )
    return {
        "planId": plan_id,
        "approved": False,
        "estimatedCostUsd": f"{plan['estimatedCostCents'] / 100:.2f}",
        "budgetSource": plan["budgetSource"],
        "worstCaseReservationUsd": f"{plan['worstCaseReservationCents'] / 100:.2f}",
        "quotes": quotes,
    }


def read_plan(db, plan_id):
    row = db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        fail("Unknown plan.")
    plan = json.loads(row["content"])
    if (
        hashlib.sha256(canonical(plan).encode()).hexdigest() != plan_id
        or plan.get("profileVersion") not in {1, 2}
        or plan.get("profileVersion") != plan.get("manifest", {}).get("schemaVersion")
    ):
        fail("Pinned plan changed or is incompatible. Refusing to spend.")
    # Immutable historical evidence remains readable under newer creative policy.
    # Actual new submission still validates the current policy below.
    validate_manifest(plan["manifest"], check_prompt_policy=False)
    for shot in plan["manifest"]["shots"]:
        if plan["inputs"][shot["id"]] != {
            "endpoint": PROFILES[shot["model"]]["endpoint"],
            "payload": payload(shot, check_prompt_policy=False),
        }:
            fail("Model adapter changed. Prepare and approve a new plan.")
    return plan, bool(row["approved"])


def summary(row):
    data = json.loads(row["content"])
    return {
        "attemptId": row["id"],
        "planId": row["plan_id"],
        "shotId": row["shot"],
        "attempt": row["ordinal"],
        "state": row["state"],
        "reservedUsd": f"{row['reserved_cents'] / 100:.2f}",
        "requestId": data.get("requestId"),
        "downloadPath": data.get("downloadPath"),
        **(
            {"providerErrorTypes": data["providerErrorTypes"]}
            if "providerErrorTypes" in data
            else {}
        ),
    }


def update_attempt(attempt_id, state, additions):
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        data = {**json.loads(row["content"]), **additions}
        db.execute(
            "UPDATE attempts SET state=?,content=? WHERE id=?", (state, canonical(data), attempt_id)
        )
        return summary(db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone())


def queue_url(url, request_id, endpoint, kind):
    parts = urlsplit(url)
    # fal may return the model root or the full subpath. Only its exact queue origin,
    # matching request and matching model family are allowed to receive credentials.
    roots = {endpoint, "/".join(endpoint.split("/")[:2])}
    suffixes = {"status": ["/status"], "response": ["", "/response"], "cancel": ["/cancel"]}[kind]
    allowed = {f"/{root}/requests/{request_id}{suffix}" for root in roots for suffix in suffixes}
    if (
        parts.scheme != "https"
        or parts.netloc != "queue.fal.run"
        or parts.path not in allowed
        or parts.query
        or parts.fragment
    ):
        fail("Untrusted queue response URL. Reservation retained; inspect the request.")
    return url


def submit(plan_id, shot_id, ordinal, reason, client):
    with database() as db:
        previous = db.execute(
            "SELECT * FROM attempts WHERE plan_id=? AND shot=? AND ordinal=?",
            (plan_id, shot_id, ordinal),
        ).fetchone()
        if previous:
            return summary(previous)  # Idempotent locally, even after an uncertain POST.
        plan, approved = read_plan(db, plan_id)
        if not approved:
            fail("Plan is not approved for these models, rights and account settings.")
        shot = next((s for s in plan["manifest"]["shots"] if s["id"] == shot_id), None)
        if plan["manifest"]["schemaVersion"] == 2 and ordinal > 1:
            fail("A failed review is kept and flagged. This plan does not buy another take.")
        if not shot or not 1 <= ordinal <= shot["maxAttempts"]:
            fail("Attempt not allowed by the pinned plan.")
        payload(shot)  # Current creative safeguards apply before any new paid request.
    provider = provider_for(shot["model"])
    current_quote = shot_quote(client, plan["manifest"], shot)
    billing = client.billing()
    reserve = plan["quotes"][quote_key(plan["manifest"], shot)]["reserveCents"]
    if current_quote["reserveCents"] > reserve:
        fail("Pricing increased. Prepare and approve a new plan before spending.")
    if billing["account"] != plan["billingAccount"] or (
        billing.get("balanceUsd") is not None and number(billing["balanceUsd"]) * 100 < reserve
    ):
        fail(
            "Billing account changed or credit balance cannot cover this reservation."
        )
    attempt_id = hashlib.sha256(f"{plan_id}:{shot_id}:{ordinal}".encode()).hexdigest()
    endpoint = PROFILES[shot["model"]]["endpoint"]
    content = {
        "provider": provider,
        "endpoint": endpoint,
        "input": payload(shot),
        "quote": current_quote,
        "createdAt": int(time.time()),
        "retryReason": reason,
    }
    request_input = dict(content["input"])
    if provider == "openrouter":
        if "image" in shot:
            data = reference_bytes(shot["image"])
            request_input["frame_images"] = [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/png;base64," + base64.b64encode(data).decode()
                    },
                    "frame_type": "first_frame",
                }
            ]
        if "frame_images" in request_input and "input_references" in request_input:
            fail("Alibaba Wan 3.0 does not accept input_references alongside frame_images.")
    else:
        for name, field in (("image", PROFILES[shot["model"]].get("imageField")),
                            ("endImage", "end_image_url")):
            if name not in shot:
                continue
            data = reference_bytes(shot[name])
            request_input[field] = (
                "data:image/png;base64," + base64.b64encode(data).decode()
            )
    with database() as db:
        previous = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if previous:
            return summary(previous)
        if has_unresolved(db):
            fail("An outstanding or uncertain request must be resolved before another submission.")
        if ordinal > 1:
            prior = db.execute(
                "SELECT state FROM attempts WHERE plan_id=? AND shot=? AND ordinal=?",
                (plan_id, shot_id, ordinal - 1),
            ).fetchone()
            if not prior or not reason.strip():
                fail("Retries require the previous attempt and an explicit reason.")
            if prior["state"] == "UNAVAILABLE":
                fail("Unavailable results cannot be retried; inspect provider history first.")
            folded = reason.casefold()
            rejected = any(word in folded for word in ("invalid", "failed", "rejected"))
            if prior["state"] != "FAILED" and not (prior["state"] == "COMPLETED" and rejected):
                fail("A retry is only for a failed or invalid generation.")
            if ordinal > 2:
                fail("At most one retry is allowed.")
        check_budget(db, plan, reserve)
        db.execute(
            "INSERT INTO attempts VALUES (?,?,?,?,?,?,?)",
            (attempt_id, plan_id, shot_id, ordinal, reserve, "SUBMITTING", canonical(content)),
        )
    # The full reservation is durable before any byte of a billable POST is sent.
    # Never automatically retry this POST (including 4xx, 5xx, timeouts and bad JSON).
    try:
        if provider == "openrouter":
            result = client.submit_video(request_input)
            request_id = result["id"]
            if not isinstance(request_id, str) or not re.fullmatch(
                r"[a-zA-Z0-9_.:-]{1,128}", request_id
            ):
                raise ValueError()
            return update_attempt(attempt_id, "SUBMITTED", {"requestId": request_id})
        result = client.request(
            "POST",
            QUEUE + "/" + endpoint,
            json=request_input,
            headers={
                "X-Fal-No-Retry": "1",
                "x-app-fal-disable-fallback": "true",
                "X-Fal-Request-Timeout": "300",
                "X-Fal-Store-IO": "1" if plan["manifest"].get("projectId") else "0",
            },
        )
        request_id = result["request_id"]
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", request_id):
            raise ValueError()
        update_attempt(attempt_id, "UNKNOWN", {"requestId": request_id})
        urls = {
            kind: queue_url(result[kind + "_url"], request_id, endpoint, kind)
            for kind in ("status", "response", "cancel")
        }
        return update_attempt(attempt_id, "SUBMITTED", {"requestId": request_id, "urls": urls})
    except (click.ClickException, KeyError, ValueError, TypeError):
        update_attempt(attempt_id, "UNKNOWN", {})
        fail(
            f"Submission outcome uncertain. Reservation retained. Do NOT resubmit. Inspect attempt {attempt_id} and provider request history."
        )


def poll(attempt_id, client):
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            fail("Unknown attempt.")
        data = json.loads(row["content"])
        if row["state"] in {"COMPLETED", "FAILED", "UNAVAILABLE"}:
            return summary(row)
        provider = data.get("provider", "fal")
        if provider == "openrouter":
            if not data.get("requestId"):
                fail(
                    "Request ID missing after uncertain submission. Inspect OpenRouter history; do not retry or erase the reservation."
                )
        elif not data.get("requestId") or not data.get("urls"):
            fail(
                "Request ID or verified queue URLs missing after uncertain submission. Inspect fal history; do not retry or erase the reservation."
            )
    if data.get("provider") == "openrouter":
        status = client.poll_video(data["requestId"])
        state = str(status.get("status") or "").lower()
        if state == "completed":
            cost = (status.get("usage") or {}).get("cost")
            extra = {"result": status}
            if cost is not None:
                extra["billedUsd"] = str(cost)
            return update_attempt(attempt_id, "COMPLETED", extra)
        if state in {"failed", "cancelled", "expired"}:
            err = status.get("error")
            if isinstance(err, dict):
                err_msg = err.get("message") or err.get("code") or json.dumps(err)
            elif isinstance(err, str) and err:
                err_msg = err
            else:
                err_msg = status.get("error_message") or status.get("message") or ""
            cost = (status.get("usage") or {}).get("cost")
            extra = {"providerError": True, "result": status}
            if err_msg:
                extra["providerErrorMessage"] = str(err_msg)
            if cost is not None:
                extra["billedUsd"] = str(cost)
            lower = str(err_msg).lower()
            if "green net" in lower or "datainspectionfailed" in lower or "rejected video" in lower:
                extra["rejected"] = True
            return update_attempt(attempt_id, "FAILED", extra)
        return update_attempt(attempt_id, "IN_PROGRESS", {})
    status = client.request(
        "GET", queue_url(data["urls"]["status"], data["requestId"], data["endpoint"], "status")
    )
    if status.get("status") not in {"IN_QUEUE", "IN_PROGRESS", "COMPLETED"}:
        fail("Unknown queue status; reservation retained.")
    if status["status"] != "COMPLETED":
        return update_attempt(attempt_id, status["status"], {})
    if status.get("error") or status.get("error_type"):
        return update_attempt(attempt_id, "FAILED", {"providerError": True})
    try:
        result = client.request(
            "GET",
            queue_url(data["urls"]["response"], data["requestId"], data["endpoint"], "response"),
            completed_result=True,
        )
    except TerminalModelRejection as exc:
        return update_attempt(
            attempt_id, "FAILED", {"providerError": True, "providerErrorTypes": exc.args[0]}
        )
    except UnavailableResult:
        fail("Completed result is unavailable (HTTP 404). Reservation retained; use reconcile-unavailable only with verified completion and billing.")
    if not isinstance(result.get("video"), dict) or not isinstance(result["video"].get("url"), str):
        fail("Completed response has no video. Reservation retained; inspect before retrying.")
    return update_attempt(attempt_id, "COMPLETED", {"result": result})


def reconcile_unavailable(attempt_id, fal):
    """Close a known completed, zero-billed request with lost output; never release money."""
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            fail("Unknown attempt.")
        if row["state"] == "UNAVAILABLE":
            return summary(row)
        if row["state"] not in {"SUBMITTED", "IN_QUEUE", "IN_PROGRESS"}:
            fail("Only acknowledged submissions can be reconciled; uncertain submissions stay blocked.")
        original_state, original_content = row["state"], row["content"]
        data = json.loads(original_content)
        plan, _ = read_plan(db, row["plan_id"])
        shot = next(s for s in plan["manifest"]["shots"] if s["id"] == row["shot"])
        endpoint = PROFILES[shot["model"]]["endpoint"]
        if data.get("endpoint") != endpoint or not data.get("requestId") or not data.get("urls"):
            fail("Missing or conflicting pinned request identity; reservation retained.")
    if fal.billing()["account"] != plan["billingAccount"]:
        fail("Billing account changed; reservation retained.")
    rid = data["requestId"]
    status = fal.request("GET", queue_url(data["urls"]["status"], rid, endpoint, "status"))
    if status.get("request_id") != rid or status.get("status") != "COMPLETED":
        fail("Request is not verifiably completed; reservation retained.")
    try:
        fal.request("GET", queue_url(data["urls"]["response"], rid, endpoint, "response"),
                    completed_result=True)
    except UnavailableResult:
        pass
    else:
        fail("Result is available; use poll/download instead of reconciliation.")
    event = fal.billing_events([rid]).get(rid)
    if not event or event.get("endpoint") != endpoint or number(event.get("amount")) != 0:
        fail("Exact zero-charge billing evidence required; reservation retained.")
    evidence = {"schemaVersion": 1, "verifiedAt": int(time.time()), "requestId": rid,
                "endpoint": endpoint, "queueStatus": "COMPLETED", "resultHttpStatus": 404,
                "billingEvent": event, "previousState": original_state,
                "previousContentSha256": hashlib.sha256(original_content.encode()).hexdigest(),
                "outcome": "output-unavailable-success-or-failure-unknown",
                "reservationRetained": True}
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if row["state"] != original_state or row["content"] != original_content:
            fail("Attempt changed during verification; no reconciliation applied.")
        db.execute("UPDATE attempts SET state='UNAVAILABLE',content=? WHERE id=?",
                   (canonical({**data, "reconciliation": evidence}), attempt_id))
        return summary(db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone())


def media_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port not in {None, 443}
        or parts.fragment
    ):
        fail("Untrusted generated-media URL.")
    if host == "fal.media" or host.endswith(".fal.media"):
        return url
    if host == "storage.googleapis.com" and parts.path.startswith("/falserverless/"):
        return url
    fail("Generated media is not on an approved fal delivery host.")


def upload_metadata(
    manifest, shot, endpoint, request_id, plan_id, attempt_id, reserve, digest, billed=None, *, provider="fal"
):
    gen = (
        generation.openrouter(endpoint, request_id, billed)
        if provider == "openrouter"
        else generation.fal(endpoint, request_id, billed)
    )
    metadata = {
        "title": f"Video comparison — {shot}",
        "category": "creative-reimagining",
        **({"sessionId": manifest["sessionId"]} if manifest["sessionId"] is not None else {}),
        "sourceKeys": manifest["sourceKeys"],
        "characterIds": manifest.get("characterIds", []),
        "tags": ["video-comparison", "ai-generated"],
        "extra": {
            "generation": gen,
            "relationshipRole": "finished",
            "provider": provider,
            "endpoint": endpoint,
            "requestId": request_id,
            "planId": plan_id,
            "attemptId": attempt_id,
            "sha256": digest,
            "reviewStatus": "unreviewed",
            "reservedUsd": f"{reserve / 100:.2f}",
        },
    }
    if manifest["schemaVersion"] == 2:
        definition = next(item for item in manifest["shots"] if item["id"] == shot)
        metadata["extra"]["requestedDurationSeconds"] = definition["durationSeconds"]
    # Leave headroom for S3's base64 encoding and Panther's authenticated metadata headers.
    if len(canonical(metadata).encode()) > 1200:
        fail(
            "Upload metadata is too large. Reference a compact same-game provenance asset instead of many source keys."
        )
    return metadata


def compact_provenance_manifest(key, manifest, plan_id, attempt_id, request_id):
    """Read and verify an immutable exact-request lineage document, never rewrite a plan."""
    if (not isinstance(key, str) or not key.startswith(f"games/{manifest['gameId']}/assets/")
            or any(c in key for c in ('..', '?', '#', '\\'))):
        fail("Provenance must be an immutable same-game JSON asset.")
    remote = cloud.api(cloud.configuration(), "GET", "/object-url", params={"key": key})
    url = urlsplit(remote.get("url", ""))
    if (url.scheme != "https" or not (url.hostname or "").endswith(".amazonaws.com")
            or remote.get("contentType") != "application/json"
            or type(remote.get("size")) is not int or not 0 < remote["size"] <= 128 * 1024):
        fail("Invalid provenance object pin.")
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(remote["url"], timeout=(10, 30), allow_redirects=False)
            raw = response.content
            if (response.status_code != 200 or len(raw) != remote["size"]
                    or base64.b64encode(hashlib.sha256(raw).digest()).decode() != remote.get("sha256")):
                fail("Provenance bytes do not match the immutable pin.")
            doc = json.loads(raw)
    except (requests.RequestException, ValueError):
        fail("Provenance could not be read; no generation or metadata rewrite occurred.")
    if (not isinstance(doc, dict) or doc.get("schemaVersion") != 1
            or doc.get("entityType") != "VideoGenerationProvenance"
            or doc.get("planId") != plan_id or doc.get("attemptId") != attempt_id
            or doc.get("requestId") != request_id or doc.get("manifest") != manifest
            or doc.get("sourceKeys") != manifest["sourceKeys"]):
        fail("Provenance must pin this exact plan, request and every original input.")
    return {**manifest, "sourceKeys": [key]}


def download(attempt_id, *, recover_existing=False, provenance_key=None, client=None):
    with database() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row or row["state"] != "COMPLETED":
            fail("Only completed video attempts can be downloaded.")
        data = json.loads(row["content"])
        plan, _ = read_plan(db, row["plan_id"])
    metadata_manifest = (compact_provenance_manifest(provenance_key, plan["manifest"],
        row["plan_id"], attempt_id, data["requestId"]) if provenance_key else plan["manifest"])
    provider = data.get("provider", "fal")
    folder = private_root() / "outputs"
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"{attempt_id}.mp4"
    metadata = folder / f"{attempt_id}.metadata.json"
    recovering = target.exists() and recover_existing
    if recover_existing and (not target.is_file() or target.is_symlink() or data.get("downloadPath")):
        fail("Recovery requires an incomplete regular original, not an already finished download.")
    if target.exists() and not recovering:
        fail(
            f"Original already exists at {target}; inspect it instead of overwriting or regenerating."
        )
    temporary = folder / f".{uuid.uuid4().hex}.partial"
    digest, size = hashlib.sha256(), 0
    try:
        if provider == "openrouter":
            raw = (client or OpenRouter()).download_video(data["requestId"])
            size = len(raw)
            if size > 128 * 1024**2:
                fail("Generated video exceeds the 128 MiB download limit.")
            digest.update(raw)
            with os.fdopen(
                os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            url = media_url(data["result"]["video"]["url"])
            # A separate, unauthenticated client: never attach either API key to a CDN download.
            with requests.Session() as session:
                session.trust_env = False
                with session.get(url, stream=True, timeout=(10, 30), allow_redirects=False) as response:
                    if response.status_code != 200:
                        fail(
                            "Media download failed; poll/inspect the existing request, do not regenerate."
                        )
                    with os.fdopen(
                        os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                    ) as stream:
                        for chunk in response.iter_content(1024 * 1024):
                            size += len(chunk)
                            if size > 128 * 1024**2:
                                fail("Generated video exceeds the 128 MiB download limit.")
                            digest.update(chunk)
                            stream.write(chunk)
                        stream.flush()
                        os.fsync(stream.fileno())
        with temporary.open("rb") as stream:
            if size < 12 or stream.read(12)[4:8] != b"ftyp":
                fail("Expected an MP4 original; inspect the provider output without rerunning it.")
        flush_file(temporary)
        if recovering:
            with target.open("rb") as existing:
                if hashlib.file_digest(existing, "sha256").hexdigest() != digest.hexdigest():
                    fail("Existing original differs from provider bytes; preserved both evidence and reservation. No overwrite.")
        else:
            os.link(temporary, target)
        flush_directory(folder)
    except requests.RequestException:
        fail("Download interrupted. Retry the download, not the generation.")
    finally:
        temporary.unlink(missing_ok=True)
    manifest = metadata_manifest
    billed = None
    if provider == "openrouter":
        cost = (data.get("result", {}).get("usage") or {}).get("cost")
        billed = str(cost) if cost is not None else data.get("billedUsd")
    else:
        try:
            event = Fal.billing_events([data["requestId"]]).get(data["requestId"])
            if event and event["endpoint"] == data["endpoint"]:
                billed = event["amount"]
        except click.ClickException:
            pass  # Preserve the download; unavailable/delayed billing is explicitly unknown.
    details = upload_metadata(
            manifest,
            row["shot"],
            data["endpoint"],
            data["requestId"],
            row["plan_id"],
            attempt_id,
            row["reserved_cents"],
            digest.hexdigest(),
            billed,
            provider=provider,
        )
    if metadata.exists():
        if json.loads(metadata.read_text()) != details:
            fail("Existing metadata differs; no overwrite. Inspect the incomplete download.")
    else:
        write_json(metadata, details)
    return update_attempt(
        attempt_id,
        "COMPLETED",
        {"downloadPath": str(target), "metadataPath": str(metadata), "sha256": digest.hexdigest()},
    )


@click.group()
def video():
    """Explicitly approved fal comparisons with one audited lifetime budget (initially $50)."""


@video.command("check")
def check():
    """Check authentication/pricing only. Never submits a generation."""
    fal = Fal()
    result = {
        "authenticated": True,
        "quotes": {model: quote(fal, model) for model in PROFILES},
        "billingAccess": False,
    }
    try:
        billing = fal.billing()
        result.update(billingAccess=True, billing=billing)
    except click.ClickException:
        result["billingNote"] = (
            "Balance unavailable. Store the separate admin-key; paid submission remains blocked."
        )
    click.echo(json.dumps(result, indent=2))


@video.group()
def budget():
    """Inspect conservative reservations, not an assertion of actual provider charges."""


@video.command("costs")
def costs():
    """Read actual per-request billing without changing the ledger or submitting anything."""
    with database() as db:
        attempts = [{"shot": r["shot"], "reservedUsd": f"{r['reserved_cents'] / 100:.2f}",
                     **json.loads(r["content"])} for r in db.execute("SELECT * FROM attempts")]
    fal_ids = [r["requestId"] for r in attempts if r.get("requestId") and r.get("provider", "fal") == "fal"]
    events = {}
    for i in range(0, len(fal_ids), 50):
        events.update(Fal.billing_events(fal_ids[i:i + 50]))
    rows = []
    for r in attempts:
        rid, endpoint = r.get("requestId"), r.get("endpoint")
        if r.get("provider") == "openrouter":
            cost = (r.get("result", {}).get("usage") or {}).get("cost")
            billed = str(cost) if cost is not None else r.get("billedUsd")
            gen = generation.openrouter(endpoint, rid, billed)
        else:
            event = events.get(rid)
            billed = event["amount"] if event and event["endpoint"] == endpoint else None
            gen = generation.fal(endpoint, rid, billed)
        rows.append({"shot": r["shot"], "requestId": rid, "reservedUsd": r["reservedUsd"],
                     "generation": gen})
    click.echo(json.dumps({"attempts": rows}, indent=2))


@budget.command("init")
def initialize():
    """Initialize once; repeated invocations preserve all reservations. No reset or top-up."""
    with database(initialize=True) as db:
        click.echo(json.dumps(totals(db), indent=2))


@budget.command("status")
def budget_status():
    with database() as db:
        click.echo(
            json.dumps(
                {
                    **totals(db),
                    "attempts": [
                        summary(r) for r in db.execute("SELECT * FROM attempts ORDER BY rowid")
                    ],
                },
                indent=2,
            )
        )


@budget.command('settle-project')
@click.argument('project')
@click.option('--video-allowance', required=True)
@click.option('--reason', required=True)
@click.option('--owner-approved', is_flag=True, required=True)
def settle_project(project, video_allowance, reason, owner_approved):
    """Settle completed project bills and reallocate within its unchanged cap."""
    from panther_journal import video_settlement
    if not owner_approved:
        fail('Explicit replacement approval required.')
    result = video_settlement.settle(project, cents(video_allowance), reason, Fal())
    click.echo(json.dumps({k: result[k] for k in ('projectId', 'historicalBilledCents', 'releasedHeadroomCents', 'videoAllowanceCents', 'settledAt')}, indent=2))


@budget.command("extend")
@click.option("--expected-limit", required=True)
@click.option("--limit", required=True)
@click.option("--reason", required=True)
@click.option("--owner-approved", is_flag=True, required=True)
def extend_budget(expected_limit, limit, reason, owner_approved):
    """Explicit one-time $50 → $51 extension, preserving every reservation and approval."""
    if (not owner_approved or number(expected_limit) != Decimal("50")
            or number(limit) != Decimal("51") or not reason.strip() or len(reason) > 1000):
        fail("Only an explicitly approved $50 to $51 extension with a reason is supported.")
    with database() as db:
        current = effective_limit(db)
        if current == EXTENDED_LIMIT_CENTS:
            prior = db.execute("SELECT reason FROM budget_extension WHERE id=1").fetchone()
            if prior["reason"] != reason.strip():
                fail("Budget extension already recorded with different approval evidence.")
        else:
            if db.execute("SELECT 1 FROM attempts WHERE state NOT IN ('COMPLETED','FAILED','UNAVAILABLE')").fetchone():
                fail("Resolve outstanding requests before extending the budget.")
            db.execute("CREATE TABLE budget_extension (id INTEGER PRIMARY KEY CHECK(id=1), from_cents INTEGER NOT NULL CHECK(from_cents=5000), to_cents INTEGER NOT NULL CHECK(to_cents=5100), reason TEXT NOT NULL, approved_at INTEGER NOT NULL)")
            db.execute("INSERT INTO budget_extension VALUES (1,?,?,?,?)",
                       (LIMIT_CENTS, EXTENDED_LIMIT_CENTS, reason.strip(), int(time.time())))
        click.echo(json.dumps({**totals(db), "extension": dict(db.execute("SELECT * FROM budget_extension WHERE id=1").fetchone())}, indent=2))


def _client_for_manifest(value):
    providers = {provider_for(s["model"]) for s in value.get("shots", []) if s.get("model") in PROFILES}
    if providers == {"openrouter"}:
        return OpenRouter()
    return Fal()


def _client_for_attempt(attempt_id):
    with database() as db:
        row = db.execute("SELECT content FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if row and json.loads(row["content"]).get("provider") == "openrouter":
        return OpenRouter()
    return Fal()


@video.command("prepare")
@click.argument("manifest", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def prepare_command(manifest):
    """Pin a private plan and conservative live quotes; no generation or approval."""
    if manifest.stat().st_size > 100000:
        fail("Manifest too large.")
    try:
        value = json.loads(manifest.read_text())
    except ValueError:
        fail("Invalid JSON manifest.")
    validate_manifest(value)
    click.echo(json.dumps(prepare(value, _client_for_manifest(value)), indent=2))


@video.command("reconcile-rejection")
@click.argument("attempt_id")
@click.option("--owner-approved", is_flag=True, required=True)
@click.option("--reason", required=True)
def reconcile_rejection_command(attempt_id, owner_approved, reason):
    """Credit a proven zero-charge production rejection, preserving its full history."""
    if not owner_approved:
        fail("Owner replacement authorization is required.")
    click.echo(json.dumps(reconcile_rejection(attempt_id, Fal(), reason), indent=2))


@video.command("show-plan")
@click.argument("plan_id")
def show_plan(plan_id):
    """Inspect pinned prompts/settings/quotes privately before approving or retrying."""
    with database() as db:
        plan, approved = read_plan(db, plan_id)
        click.echo(json.dumps({"planId": plan_id, "approved": approved, **plan}, indent=2))


@video.command("approve")
@click.argument("plan_id")
@click.option(
    "--models-and-rights-approved",
    is_flag=True,
    required=True,
    help="Owner explicitly approved these models, prompts, native audio and rights; no voice cloning.",
)
@click.option(
    "--auto-topup-disabled",
    is_flag=True,
    required=True,
    help="Owner confirmed auto-top-up is disabled and this is the dedicated $50 comparison balance.",
)
def approve(plan_id, models_and_rights_approved, auto_topup_disabled):
    """Record explicit owner decisions only; never infer them from an AI review."""
    if not models_and_rights_approved or not auto_topup_disabled:
        fail("Both owner declarations are required.")
    with database() as db:
        plan, _ = read_plan(db, plan_id)
        check_budget(db, plan, plan["worstCaseReservationCents"])
        db.execute("UPDATE plans SET approved=1 WHERE id=?", (plan_id,))
    click.echo("Plan approved; no generation submitted.")


@video.command("submit")
@click.argument("plan_id")
@click.option("--shot", required=True)
@click.option("--attempt", type=click.IntRange(1, 3), default=1)
@click.option("--reason", default="", help="Required for another paid attempt.")
def submit_command(plan_id, shot, attempt, reason):
    """Submit one explicitly approved attempt. Repeating the command never duplicates it."""
    with database() as db:
        plan, _ = read_plan(db, plan_id)
    target = next((s for s in plan["manifest"]["shots"] if s["id"] == shot), None)
    client = OpenRouter() if target and provider_for(target["model"]) == "openrouter" else Fal()
    click.echo(json.dumps(submit(plan_id, shot, attempt, reason, client), indent=2))
    from panther_journal.workflows import report_video
    report_video(plan_id)


@video.command("poll")
@click.argument("attempt_id")
def poll_command(attempt_id):
    """Resume one existing request; does not submit or retry a generation."""
    click.echo(json.dumps(poll(attempt_id, _client_for_attempt(attempt_id)), indent=2))
    from panther_journal.workflows import report_video
    with database() as db:
        row = db.execute("SELECT plan_id FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if row:
        report_video(row["plan_id"])


@video.command("download")
@click.argument("attempt_id")
@click.option("--recover-existing", is_flag=True, help="Verify an incomplete original against provider bytes and finish metadata; never overwrite or generate.")
@click.option("--provenance-key", help="Verified same-game JSON asset pinning this exact request and all original inputs; keeps upload metadata compact.")
def download_command(attempt_id, recover_existing, provenance_key):
    """Keep the original MP4 and upload-ready metadata privately; no generation or S3 write."""
    click.echo(json.dumps(download(attempt_id, recover_existing=recover_existing, provenance_key=provenance_key), indent=2))


@video.command("reconcile-unavailable")
@click.argument("attempt_id")
def reconcile_unavailable_command(attempt_id):
    """Verify completed + missing result + zero bill; keep reservation and audit history."""
    click.echo(json.dumps(reconcile_unavailable(attempt_id, Fal()), indent=2))
