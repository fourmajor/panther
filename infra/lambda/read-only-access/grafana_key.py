"""Keep the Grafana reader's access key in Parameter Store, never in a response or log.

The key is a SecureString parameter encrypted with the AWS-managed ``aws/ssm`` key.
An existing key is moved from the retired Secrets Manager secret. A new key is only
created when neither location holds one (a fresh account).
"""

import json

import boto3
from botocore.exceptions import ClientError

USER_NAME = "panther-grafana-readonly"
PARAMETER_NAME = "/panther/grafana-cloudwatch-readonly"
# Retired Secrets Manager location. Read only to migrate the existing key.
LEGACY_SECRET_NAME = "panther/grafana-cloudwatch-readonly"


def _clients():
    return boto3.client("iam"), boto3.client("ssm"), boto3.client("secretsmanager")


def _code(error):
    return error.response.get("Error", {}).get("Code", "AWS service error")


def _complete(raw, label):
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise RuntimeError(f"{label} Grafana credential is unreadable") from None
    if not isinstance(payload, dict) or not payload.get("accessKeyId") or not payload.get("secretAccessKey"):
        raise RuntimeError(f"{label} Grafana credential is incomplete")
    return json.dumps({"accessKeyId": payload["accessKeyId"], "secretAccessKey": payload["secretAccessKey"]})


def _stored(ssm):
    try:
        raw = ssm.get_parameter(Name=PARAMETER_NAME, WithDecryption=True)["Parameter"]["Value"]
    except ClientError as error:
        if _code(error) == "ParameterNotFound":
            return False
        raise RuntimeError(_code(error)) from None
    _complete(raw, "Stored")
    return True


def _legacy(secrets_client):
    if secrets_client is None:
        return None
    try:
        raw = secrets_client.get_secret_value(SecretId=LEGACY_SECRET_NAME)["SecretString"]
    except ClientError as error:
        if _code(error) in {"ResourceNotFoundException", "InvalidRequestException", "AccessDeniedException"}:
            return None
        raise RuntimeError(_code(error)) from None
    except KeyError:
        return None
    return _complete(raw, "Retired")


def _put(ssm, body):
    # No KeyId: SecureString uses the AWS-managed aws/ssm key, not a customer key.
    ssm.put_parameter(
        Name=PARAMETER_NAME, Value=body, Type="SecureString", Tier="Standard", Overwrite=False,
        Description="Read-only CloudWatch access key for Grafana. Never print the value.",
    )


def ensure_grafana_key(event, *, iam, ssm, secrets_client=None):
    if event.get("RequestType") not in {"Create", "Update", "Delete"}:
        raise ValueError("Invalid provisioning operation")
    physical = event.get("PhysicalResourceId") or PARAMETER_NAME
    result = {"PhysicalResourceId": physical, "Data": {"ParameterName": PARAMETER_NAME}}
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": physical}
    props = event.get("ResourceProperties") or {}
    if props.get("UserName") != USER_NAME:
        raise ValueError("Unexpected principal")
    if _stored(ssm):
        return result
    body = _legacy(secrets_client)
    if body:
        try:
            _put(ssm, body)
        except ClientError as error:
            if _code(error) != "ParameterAlreadyExists":
                raise RuntimeError(_code(error)) from None
        return result
    try:
        created = iam.create_access_key(UserName=USER_NAME)["AccessKey"]
    except ClientError as error:
        raise RuntimeError(_code(error)) from None
    try:
        _put(ssm, json.dumps({
            "accessKeyId": created["AccessKeyId"],
            "secretAccessKey": created["SecretAccessKey"],
        }))
    except Exception:
        try:
            iam.delete_access_key(UserName=USER_NAME, AccessKeyId=created["AccessKeyId"])
        except ClientError:
            pass
        raise RuntimeError("Could not store the Grafana credential") from None
    return result


def handler(event, _context):
    iam, ssm, secrets_client = _clients()
    return ensure_grafana_key(event, iam=iam, ssm=ssm, secrets_client=secrets_client)
