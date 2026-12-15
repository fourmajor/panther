"""Account-authenticated Panther commands. No AWS credentials are needed."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import time
import uuid
from contextlib import contextmanager, nullcontext
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

import boto3
import click
import keyring
import requests
from panther_journal.encrypted_session import EncryptedSessionStore
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

SITE = "https://panther.fourmajor.com"
# Credential-store service name, not a URL. Kept so stored sessions survive the domain move.
SERVICE = "panther.place/cli"
ACCOUNT = "session"
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024


def credential_store():
    from panther_journal import box_session

    try:
        if box_session.enabled():
            return box_session.BoxSessionStore()
    except keyring.errors.KeyringError as error:
        raise click.ClickException(str(error)) from error
    encrypted_file = os.environ.get("PANTHER_SESSION_CREDENTIAL_FILE")
    if encrypted_file:
        return EncryptedSessionStore(encrypted_file)
    backend = keyring.get_keyring()
    candidates = getattr(backend, "backends", [backend])
    approved = {
        "keyring.backends.macOS",
        "keyring.backends.Windows",
        "keyring.backends.SecretService",
        "keyring.backends.kwallet",
        "keyring.backends.libsecret",
    }
    for candidate in candidates:
        if type(candidate).__module__ in approved:
            return candidate
    raise click.ClickException(
        "No supported OS credential store. Enable macOS Keychain, Windows Credential Manager, "
        "or Linux Secret Service. Panther will not save tokens in plaintext."
    )


def saved_session():
    try:
        return json.loads(credential_store().get_password(SERVICE, ACCOUNT) or "null")
    except (keyring.errors.KeyringError, ValueError):
        raise click.ClickException("Cannot read Panther credentials. Run panther login again.")


def save_session(session):
    try:
        credential_store().set_password(SERVICE, ACCOUNT, json.dumps(session))
    except keyring.errors.KeyringError:
        raise click.ClickException("Cannot save the session in your OS credential store.")


def _request_error_detail(error):
    """Return a concise, safe error class (and OS reason if any) with no URLs, headers, or tokens."""
    name = type(error).__name__
    cause = error.__cause__ or error.__context__
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, OSError) and getattr(cause, "strerror", None):
            return f"{name}: {cause.strerror}"
        if cause.__cause__ is None and cause.__context__ is None:
            break
        cause = cause.__cause__ or cause.__context__
    return name


def configuration():
    try:
        response = requests.get(f"{SITE}/cli-config.json", timeout=(10, 20), allow_redirects=False)
        response.raise_for_status()
        config = response.json()
        parsed = urlparse(config["apiUrl"])
        if (
            parsed.scheme != "https"
            or not (parsed.hostname or "").endswith(".execute-api.us-west-2.amazonaws.com")
            or config["region"] != "us-west-2"
            or not config["clientId"]
        ):
            raise ValueError()
        return config
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        raise click.ClickException(
            f"Cannot load Panther's CLI configuration ({type(error).__name__}). Check your connection."
        )


def cognito(config):
    return boto3.client(
        "cognito-idp",
        region_name=config["region"],
        config=Config(
            signature_version=UNSIGNED,
            connect_timeout=10,
            read_timeout=20,
            retries={"max_attempts": 1},
        ),
    )


def remember(result, username, config, refresh_token=None):
    session = {
        "username": username,
        "clientId": config["clientId"],
        "idToken": result["IdToken"],
        "refreshToken": result.get("RefreshToken", refresh_token),
        "expiresAt": time.time() + result["ExpiresIn"],
    }
    save_session(session)
    return session


@contextmanager
def refresh_lock():
    """One refresh at a time. Rotation invalidates the previous token after 60 seconds."""
    import fcntl

    directory = Path.home() / ".local" / "state" / "panther"
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = directory / "cli-refresh.lock"
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        os.chmod(path, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def token(config, force_refresh=False):
    store = credential_store()
    nested = store.refresh_lock() if hasattr(store, "refresh_lock") else nullcontext()
    with refresh_lock(), nested:
        session = saved_session()
        if not session or session.get("clientId") != config["clientId"]:
            raise click.ClickException("Sign in first: panther login --username YOUR_USERNAME")
        if force_refresh or session["expiresAt"] <= time.time() + 60:
            try:
                result = cognito(config).get_tokens_from_refresh_token(
                    ClientId=config["clientId"],
                    RefreshToken=session["refreshToken"],
                )["AuthenticationResult"]
                session = remember(result, session["username"], config, session["refreshToken"])
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code in {"NotAuthorizedException", "UserNotFoundException", "InvalidParameterException"}:
                    raise click.ClickException("Your session expired. Run panther login again.")
                detail = code if isinstance(code, str) and code else type(error).__name__
                raise click.ClickException(
                    f"Could not reach Panther authentication ({detail}). Check your connection and retry."
                )
            except (BotoCoreError, KeyError) as error:
                raise click.ClickException(
                    f"Could not reach Panther authentication ({type(error).__name__}). Check your connection and retry."
                )
        return session["idToken"]


def api(config, method, route, **kwargs):
    try:
        response = requests.request(
            method,
            config["apiUrl"].rstrip("/") + route,
            headers={"Authorization": f"Bearer {token(config)}"},
            timeout=(10, 30),
            allow_redirects=False,
            **kwargs,
        )
        if response.status_code == 401:
            response = requests.request(
                method,
                config["apiUrl"].rstrip("/") + route,
                headers={"Authorization": f"Bearer {token(config, force_refresh=True)}"},
                timeout=(10, 30),
                allow_redirects=False,
                **kwargs,
            )
    except requests.RequestException as error:
        detail = _request_error_detail(error)
        raise click.ClickException(
            f"Could not reach Panther ({detail}). Check your connection and retry."
        )
    if response.status_code in (401, 403):
        raise click.ClickException("Access denied or session expired. Run panther login again.")
    if response.status_code >= 400:
        try:
            message = response.json().get("error", "Request failed")
        except ValueError:
            message = "Request failed"
        raise click.ClickException(f"Panther: {message}")
    if response.status_code not in (200, 201):
        raise click.ClickException("Unexpected Panther response.")
    try:
        return response.json()
    except ValueError:
        raise click.ClickException("Unexpected Panther response (invalid JSON).")


def list_games():
    """Return available Panther games as [{id, name}, ...] using the saved CLI session."""
    config = configuration()
    data = api(config, "GET", "/games")
    games = []
    for item in data.get("games") or []:
        gid = item.get("id")
        if isinstance(gid, str) and gid:
            games.append({"id": gid, "name": item.get("name") or gid})
    return games


def check_session_status():
    """Verify whether a valid Panther CLI session is stored without prompting."""
    try:
        session = saved_session()
    except click.ClickException as error:
        return {"state": "unavailable", "username": None, "message": error.message}
    if not session:
        return {"state": "signed_out", "username": None, "message": "Not signed in to Panther."}
    username = session.get("username")
    try:
        config = configuration()
        if session.get("clientId") != config["clientId"]:
            return {
                "state": "signed_out",
                "username": username,
                "message": "Saved Panther sign-in is outdated. Sign in again.",
            }
        token(config)
        return {
            "state": "signed_in",
            "username": username,
            "message": f"Signed in as {username}." if username else "Signed in.",
        }
    except click.ClickException as error:
        lower = error.message.lower()
        if "sign in" in lower or "expired" in lower:
            return {"state": "signed_out", "username": username, "message": error.message}
        return {"state": "unavailable", "username": username, "message": error.message}


def _login_step_result(result, username, config):
    challenge = result.get("ChallengeName")
    if not challenge:
        remember(result["AuthenticationResult"], username, config)
        return {"status": "signed_in", "username": username}
    if challenge not in {"SOFTWARE_TOKEN_MFA", "NEW_PASSWORD_REQUIRED"}:
        raise click.ClickException(
            f"Finish account or MFA setup at {SITE}, then sign in again."
        )
    return {
        "status": "challenge",
        "challenge": challenge,
        "session": result["Session"],
        "username": username,
        "challengeUsername": result.get("ChallengeParameters", {}).get(
            "USER_ID_FOR_SRP", username
        ),
        "config": config,
    }


def begin_login(username, password):
    """Start Cognito USER_PASSWORD_AUTH login; save tokens on success, never store password."""
    username = (username or "").strip()
    if not username or not password:
        raise click.ClickException("Enter both your username and password.")
    credential_store()  # Fail before contacting Cognito if secure storage is unavailable.
    config = configuration()
    try:
        result = cognito(config).initiate_auth(
            ClientId=config["clientId"],
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": username, "PASSWORD": password},
        )
        del password
        return _login_step_result(result, username, config)
    except click.ClickException:
        raise
    except (BotoCoreError, ClientError, KeyError):
        raise click.ClickException("Sign-in failed. Check your username, password, and MFA code.")


def complete_login_challenge(pending, answer):
    """Submit an MFA code or new password for a pending Cognito login challenge."""
    answer = (answer or "").strip() if pending.get("challenge") == "SOFTWARE_TOKEN_MFA" else answer
    if not answer:
        raise click.ClickException("Enter the requested verification value.")
    challenge = pending["challenge"]
    answers = {"USERNAME": pending["challengeUsername"]}
    if challenge == "SOFTWARE_TOKEN_MFA":
        answers["SOFTWARE_TOKEN_MFA_CODE"] = answer
    elif challenge == "NEW_PASSWORD_REQUIRED":
        answers["NEW_PASSWORD"] = answer
    else:
        raise click.ClickException(f"Finish account or MFA setup at {SITE}, then sign in again.")
    del answer
    try:
        result = cognito(pending["config"]).respond_to_auth_challenge(
            ClientId=pending["config"]["clientId"],
            ChallengeName=challenge,
            Session=pending["session"],
            ChallengeResponses=answers,
        )
        return _login_step_result(result, pending["username"], pending["config"])
    except click.ClickException:
        raise
    except (BotoCoreError, ClientError, KeyError):
        raise click.ClickException("Sign-in failed. Check your username, password, and MFA code.")


@click.command()
@click.option("--username", prompt=True, help="Your existing Panther username.")
def login(username):
    """Sign in; keep session tokens in the OS credential store, never your password."""
    credential_store()  # Fail before asking for a password if secure storage is unavailable.
    password = click.prompt("Password", hide_input=True)
    step = begin_login(username, password)
    del password
    for _ in range(3):
        if step["status"] == "signed_in":
            break
        challenge = step["challenge"]
        if challenge == "SOFTWARE_TOKEN_MFA":
            answer = click.prompt("Authenticator code", hide_input=True)
        elif challenge == "NEW_PASSWORD_REQUIRED":
            answer = click.prompt("New password", hide_input=True, confirmation_prompt=True)
        else:
            raise click.ClickException(
                f"Finish account or MFA setup at {SITE}, then sign in again."
            )
        step = complete_login_challenge(step, answer)
        del answer
    if step["status"] != "signed_in":
        raise click.ClickException("Sign-in did not complete. Try again.")
    click.echo(f"Signed in to Panther as {step['username']}.")


@click.command()
def logout():
    """Remove this CLI's saved session and revoke its refresh token."""
    session = saved_session()
    if session:
        try:
            credential_store().delete_password(SERVICE, ACCOUNT)
        except keyring.errors.KeyringError:
            raise click.ClickException("Could not remove the session from your credential store.")
        try:
            config = configuration()
            cognito(config).revoke_token(
                ClientId=session["clientId"], Token=session["refreshToken"]
            )
        except (BotoCoreError, ClientError, click.ClickException):
            click.echo(
                "Saved session removed; remote revocation failed. Tokens may remain valid "
                "until expiry.",
                err=True,
            )
    click.echo("Signed out of the Panther CLI.")


@click.command()
def instructions():
    """Print the bundled agent guide for organization, categories, and metadata."""
    click.echo(files("panther_journal").joinpath("agent-instructions.md").read_text("utf-8"))


def slug(value):
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value) or len(value) > 96:
        raise click.BadParameter(
            "Use lowercase words separated by hyphens (at most 96 characters)."
        )
    return value


@click.command()
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--game", required=True, help="Stable game ID.")
@click.option(
    "--asset", help="Stable asset ID; generated if omitted. Existing files cannot be replaced."
)
@click.option(
    "--kind", required=True, help="Open-ended kind, e.g. portrait, map, music, video, transcript."
)
@click.option(
    "--metadata",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Structured metadata JSON; see panther instructions.",
)
@click.option(
    "--new-version-of",
    help="Immutable key of the earlier asset; Panther assigns the next version in that series.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Machine-readable result without signed URLs."
)
def upload(file, game, asset, kind, metadata, new_version_of=None, as_json=False):
    """Upload one private asset (up to 1 GiB), with checksum verification and no overwrites."""
    game, kind = slug(game), slug(kind)
    asset = slug(asset) if asset else f"asset-{uuid.uuid4().hex}"
    details = {"title": file.stem, "category": "unclassified"}
    if metadata:
        try:
            if metadata.stat().st_size > 16 * 1024:
                raise ValueError()
            provided = json.loads(metadata.read_text("utf-8"))
            if not isinstance(provided, dict):
                raise ValueError()
            details.update(provided)
        except (OSError, ValueError):
            raise click.ClickException("Metadata must be a small UTF-8 JSON object.")
    if new_version_of:
        extra = details.setdefault("extra", {})
        if not isinstance(extra, dict) or "version" in extra:
            raise click.ClickException(
                "Set the predecessor with --new-version-of, not metadata.extra.version."
            )
        extra["version"] = {"previousKey": new_version_of}
    content_type = {".glb": "model/gltf-binary", ".md": "text/markdown"}.get(
        file.suffix.lower(), mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    )
    config = configuration()
    try:
        with file.open("rb") as source:
            size = source.seek(0, 2)
            if size > MAX_UPLOAD_BYTES:
                raise click.ClickException(
                    "This version supports files up to 1 GiB; no multipart yet."
                )
            source.seek(0)
            digest = hashlib.file_digest(source, "sha256").digest()
            source.seek(0)
            checksum = base64.b64encode(digest).decode("ascii")
            request = api(
                config,
                "POST",
                "/uploads",
                json={
                    "gameId": game,
                    "assetId": asset,
                    "kind": kind,
                    "filename": file.name,
                    "size": size,
                    "contentType": content_type,
                    "sha256": checksum,
                    "metadata": details,
                },
            )
            target = urlparse(request["url"])
            if target.scheme != "https" or not (target.hostname or "").endswith(".amazonaws.com"):
                raise click.ClickException("Panther returned an invalid upload destination.")
            response = requests.put(
                request["url"],
                data=source,
                headers=request["headers"],
                timeout=(15, 300),
                allow_redirects=False,
            )
            if response.status_code in (409, 412):
                raise click.ClickException(
                    "That file already exists or another upload conflicted. "
                    "Nothing was overwritten; choose a new asset ID."
                )
            if response.status_code != 200:
                raise click.ClickException(
                    f"Storage rejected the upload (HTTP {response.status_code}). "
                    "Check the file and retry for a fresh upload link."
                )
    except OSError:
        raise click.ClickException(
            "Cannot read the file or upload it. Check panther info before "
            "retrying: a disconnected upload might have completed."
        )
    result = {
        "key": request["key"],
        "assetId": asset,
        "gameId": game,
        "kind": kind,
        "bytes": size,
        "sha256": checksum,
    }
    click.echo(json.dumps(result) if as_json else f"Uploaded privately: {request['key']}")


@click.command("ls")
@click.argument("prefix", default="games/")
@click.option("--json", "as_json", is_flag=True)
def list_assets(prefix, as_json):
    """List a private folder; use game/asset prefixes to drill down."""
    config = configuration()
    folders, objects, cursor = [], [], None
    while True:
        page = api(config, "GET", "/objects", params={"prefix": prefix, "cursor": cursor})
        folders.extend(page["prefixes"])
        objects.extend(page["objects"])
        cursor = page.get("nextCursor")
        if not cursor:
            break
    if as_json:
        click.echo(json.dumps({"prefix": prefix, "prefixes": folders, "objects": objects}))
    else:
        for folder in folders:
            click.echo(folder)
        for item in objects:
            click.echo(f"{item['size']:>12}  {item['key']}")


@click.command()
@click.argument("key")
def info(key):
    """Show private asset metadata as JSON, without exposing signed URLs."""
    result = api(configuration(), "GET", "/object-url", params={"key": key})
    result.pop("url", None)
    result.pop("expiresIn", None)
    click.echo(json.dumps(result, indent=2))


@click.group()
def character():
    """Inspect characters and publish a tested web model without deleting history."""


@character.command("list")
@click.option("--game", required=True)
def character_list(game):
    """List the complete structured character roster for a game."""
    from panther_journal.character_details import pages

    records = pages(configuration(), "/characters", {"gameId": slug(game)}, "characters")
    click.echo(json.dumps({"characters": records}, indent=2))


@character.command("show")
@click.option("--game", required=True)
@click.option("--character", "character_id", required=True)
def character_show(game, character_id):
    """Show the profile and revision token, without signed URLs."""
    click.echo(
        json.dumps(
            api(
                configuration(),
                "GET",
                "/character-profile",
                params={
                    "gameId": slug(game),
                    "characterId": slug(character_id),
                },
            ),
            indent=2,
        )
    )


@character.command("create-profile")
@click.argument("manifest", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def character_create_profile(manifest):
    """Initialize an existing roster character with a portrait; never overwrite a profile."""
    try:
        body = json.loads(manifest.read_text())
    except (ValueError, OSError):
        raise click.ClickException("Cannot read the character profile manifest.")
    click.echo(json.dumps(api(configuration(), "POST", "/character-profile", json=body), indent=2))


def activation_revision(_context, _parameter, value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise click.BadParameter(
            "Use the exact 32 lowercase hex activation revision from character show, without embedded quotes"
        )
    return value


@character.command("set-model")
@click.option("--game", required=True)
@click.option("--character", "character_id", required=True)
@click.option(
    "--web-key", required=True, help="Already uploaded, browser-tested GLB (at most 5 MiB)."
)
@click.option("--source-key", required=True, help="Already uploaded editable source model.")
@click.option("--provenance-key", help="Already uploaded provenance document.")
@click.option(
    "--expected-revision",
    required=True,
    callback=activation_revision,
    help="Exact 32-hex current activation revision from character show.",
)
@click.option("--reason", required=True, help="Why this model is becoming the current model.")
def character_set_model(
    game, character_id, web_key, source_key, provenance_key, expected_revision, reason
):
    """Publish a paired model edition; preserve the portrait and all previous artwork."""
    body = {
        "gameId": slug(game),
        "characterId": slug(character_id),
        "webKey": web_key,
        "sourceKey": source_key,
        "provenanceKey": provenance_key,
        "expectedRevision": expected_revision,
        "reason": reason,
    }
    click.echo(json.dumps(api(configuration(), "PUT", "/character-model", json=body), indent=2))


@character.command("set-portrait")
@click.option("--game", required=True)
@click.option("--character", "character_id", required=True)
@click.option("--portrait-key", required=True)
@click.option("--expected-revision", required=True, callback=activation_revision)
@click.option("--reason", required=True)
def character_set_portrait(game, character_id, portrait_key, expected_revision, reason):
    """Select a new portrait/model pair, preserving old editions and the selected model."""
    body = {
        "gameId": slug(game),
        "characterId": slug(character_id),
        "portraitKey": portrait_key,
        "expectedRevision": expected_revision,
        "reason": reason,
    }
    click.echo(json.dumps(api(configuration(), "PUT", "/character-portrait", json=body), indent=2))


def register(group):
    from panther_journal.workflows import workflows
    group.add_command(workflows)
    from panther_journal.notifications import notifications
    group.add_command(notifications)
    from panther_journal.novel_library import novels

    group.add_command(novels)
    from panther_journal.character_details import register as register_details

    register_details(character)
    from panther_journal.character_appearances import register as register_appearances

    register_appearances(character)
    from panther_journal.video_library import videos

    group.add_command(videos)
    from panther_journal.transcript_selection import transcripts

    group.add_command(transcripts)
    from panther_journal.shares import share
    from panther_journal.asset_migrations import assets
    from panther_journal.model_workflow import model
    from panther_journal.games import game, player
    from panther_journal.recording import recording
    from panther_journal.recording_sync import sync
    from panther_journal.recording_playback import playback as playback_preview
    from panther_journal.playback_worker import playback
    from panther_journal.editorial import editorial
    from panther_journal.capture_audit import audit_command
    from panther_journal.video import video
    from panther_journal.narration import narration
    from panther_journal.soundtrack import soundtrack
    from panther_journal.video_production import production
    from panther_journal.live_transcript import live
    from panther_journal.speaker_profiles import enroll
    from panther_journal.live_finalize import finish_live
    from panther_journal.session_worker import automation
    from panther_journal.session_speakers import command as reconcile_speakers
    from panther_journal.speaker_evaluation import command as evaluate_speakers
    from panther_journal.nemotron_diarization import command as diarize_nemotron

    group.add_command(model)
    group.add_command(share)
    from panther_journal.asset_archive import archive, archive_migrate
    assets.add_command(archive)
    assets.add_command(archive_migrate)
    group.add_command(assets)
    group.add_command(game)
    group.add_command(player)
    group.add_command(recording)
    group.add_command(editorial)
    group.add_command(video)
    group.add_command(narration)
    group.add_command(soundtrack)
    video.add_command(production)
    recording.add_command(sync)
    recording.add_command(playback)
    recording.add_command(playback_preview)
    recording.add_command(audit_command)
    recording.add_command(live)
    recording.add_command(enroll)
    recording.add_command(finish_live)
    recording.add_command(automation)
    recording.add_command(reconcile_speakers)
    recording.add_command(evaluate_speakers)
    recording.add_command(diarize_nemotron)
    for command in (login, logout, upload, list_assets, info, instructions, character):
        group.add_command(command)
