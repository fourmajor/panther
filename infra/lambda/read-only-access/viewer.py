"""Create the synthetic catalog reader and set its permanent password from Parameter Store.

The password is a SecureString parameter encrypted with the AWS-managed ``aws/ssm`` key.
It is read once and sent only to Cognito. It is never logged, returned, or copied into
the custom-resource response. When the parameter does not exist yet, the value is moved
from the retired Secrets Manager secret (so the existing password keeps working), or a
new password is generated.
"""

import json
import re
import secrets
import string

import boto3
from botocore.exceptions import ClientError

USERNAME = "penelope-viewer"
PARAMETER_NAME = "/panther/viewer-credentials"
# Retired Secrets Manager location. Read only to migrate an existing password.
LEGACY_SECRET_NAME = "panther/viewer-credentials"


def _clients():
    return boto3.client("cognito-idp"), boto3.client("ssm"), boto3.client("secretsmanager")


def _code(error):
    return error.response.get("Error", {}).get("Code", "AWS service error")


def _error(error):
    raise RuntimeError(_code(error)) from None


def _decode(raw):
    try:
        value = json.loads(raw).get("password")
    except (json.JSONDecodeError, AttributeError, TypeError):
        raise RuntimeError("Viewer credential is unreadable") from None
    if not _acceptable(value):
        raise RuntimeError("Viewer credential does not meet the pool policy")
    return value


def _legacy(secrets_client):
    if secrets_client is None:
        return None
    try:
        raw = secrets_client.get_secret_value(SecretId=LEGACY_SECRET_NAME)["SecretString"]
    except ClientError as error:
        if _code(error) in {"ResourceNotFoundException", "InvalidRequestException", "AccessDeniedException"}:
            return None
        _error(error)
    except KeyError:
        return None
    return _decode(raw)


def _password(ssm, secrets_client, parameter):
    if parameter != PARAMETER_NAME:
        raise ValueError("Unexpected credential location")
    try:
        raw = ssm.get_parameter(Name=parameter, WithDecryption=True)["Parameter"]["Value"]
        return _decode(raw)
    except ClientError as error:
        if _code(error) != "ParameterNotFound":
            _error(error)
    value = _legacy(secrets_client) or _generated_password()
    body = json.dumps({"username": USERNAME, "password": value})
    try:
        # No KeyId: SecureString uses the AWS-managed aws/ssm key, not a customer key.
        ssm.put_parameter(
            Name=parameter, Value=body, Type="SecureString", Tier="Standard", Overwrite=False,
            Description="Synthetic Panther catalog reader. Username and password only.",
        )
    except ClientError as error:
        if _code(error) != "ParameterAlreadyExists":
            _error(error)
        # A concurrent writer won. Use its value so Cognito and the parameter agree.
        return _decode(ssm.get_parameter(Name=parameter, WithDecryption=True)["Parameter"]["Value"])
    return value


def _acceptable(value):
    if not isinstance(value, str) or not 16 <= len(value) <= 128 or any(character.isspace() for character in value):
        return False
    return (
        any(character.islower() for character in value)
        and any(character.isupper() for character in value)
        and any(character.isdigit() for character in value)
        and any(not character.isalnum() for character in value)
    )


def _random_password(length):
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!#$%^&*()-_=+"]
    characters = [secrets.choice(group) for group in groups]
    alphabet = "".join(groups)
    characters.extend(secrets.choice(alphabet) for _ in range(length - len(groups)))
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def _temporary_password():
    return _random_password(24)


def _generated_password():
    return _random_password(32)


def _ensure_user(cognito, pool, username):
    try:
        cognito.admin_get_user(UserPoolId=pool, Username=username)
        return
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "UserNotFoundException":
            _error(error)
    try:
        cognito.admin_create_user(
            UserPoolId=pool,
            Username=username,
            TemporaryPassword=_temporary_password(),
            MessageAction="SUPPRESS",
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "UsernameExistsException":
            _error(error)


def ensure_viewer(event, *, cognito, ssm, secrets_client=None):
    if event.get("RequestType") not in {"Create", "Update", "Delete"}:
        raise ValueError("Invalid provisioning operation")
    physical = event.get("PhysicalResourceId") or USERNAME
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": physical}
    props = event.get("ResourceProperties") or {}
    username = props.get("Username")
    pool = props.get("UserPoolId")
    if username != USERNAME or not isinstance(pool, str) or not re.fullmatch(r"[\w-]{1,64}", pool):
        raise ValueError("Unexpected account")
    password = _password(ssm, secrets_client, props.get("ParameterName"))
    _ensure_user(cognito, pool, username)
    try:
        cognito.admin_set_user_password(
            UserPoolId=pool, Username=username, Password=password, Permanent=True,
        )
    except ClientError as error:
        _error(error)
    return {"PhysicalResourceId": f"{pool}:{username}"}


def handler(event, _context):
    cognito, ssm, secrets_client = _clients()
    return ensure_viewer(event, cognito=cognito, ssm=ssm, secrets_client=secrets_client)
