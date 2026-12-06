"""Synthetic reader and Grafana key handlers keep values in Parameter Store and never return them."""

import json
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).parents[1] / "infra/lambda/read-only-access"))

import grafana_key  # noqa: E402
import viewer  # noqa: E402


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "operation")


class Ssm:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.puts = []

    def get_parameter(self, Name, WithDecryption):
        assert WithDecryption is True
        if Name not in self.values:
            raise client_error("ParameterNotFound")
        return {"Parameter": {"Name": Name, "Value": self.values[Name]}}

    def put_parameter(self, **kwargs):
        assert kwargs["Type"] == "SecureString" and kwargs["Tier"] == "Standard"
        assert "KeyId" not in kwargs  # AWS-managed aws/ssm key, never a customer key
        assert kwargs["Overwrite"] is False
        if kwargs["Name"] in self.values:
            raise client_error("ParameterAlreadyExists")
        self.values[kwargs["Name"]] = kwargs["Value"]
        self.puts.append(kwargs["Name"])


class Cognito:
    def __init__(self, exists=False):
        self.exists = exists
        self.created = False
        self.password = None
        self.permanent = None

    def admin_get_user(self, UserPoolId, Username):
        if not self.exists:
            raise client_error("UserNotFoundException")
        return {"Username": Username, "UserPoolId": UserPoolId}

    def admin_create_user(self, **kwargs):
        self.created = True
        self.exists = True
        assert kwargs["MessageAction"] == "SUPPRESS"
        assert "UserAttributes" not in kwargs

    def admin_set_user_password(self, **kwargs):
        self.password = kwargs["Password"]
        self.permanent = kwargs["Permanent"]


class Iam:
    def __init__(self):
        self.created = 0
        self.deleted = None

    def create_access_key(self, UserName):
        assert UserName == grafana_key.USER_NAME
        self.created += 1
        return {"AccessKey": {"AccessKeyId": "AKIAEXAMPLE", "SecretAccessKey": "example-secret-not-real"}}

    def delete_access_key(self, UserName, AccessKeyId):
        self.deleted = (UserName, AccessKeyId)


VIEWER_PROPS = {"Username": viewer.USERNAME, "UserPoolId": "us-west-2_Example", "ParameterName": viewer.PARAMETER_NAME}
PASSWORD = "Correct-Horse-Battery-9!"


def test_viewer_uses_the_stored_parameter_and_returns_none_of_it():
    cognito = Cognito()
    ssm = Ssm({viewer.PARAMETER_NAME: json.dumps({"username": viewer.USERNAME, "password": PASSWORD})})
    result = viewer.ensure_viewer({"RequestType": "Create", "ResourceProperties": VIEWER_PROPS},
                                  cognito=cognito, ssm=ssm)
    assert result == {"PhysicalResourceId": "us-west-2_Example:penelope-viewer"}
    assert PASSWORD not in json.dumps(result)
    assert cognito.created and cognito.permanent is True and cognito.password == PASSWORD
    assert ssm.puts == []


def test_viewer_generates_a_policy_compliant_password_on_a_fresh_account():
    cognito = Cognito()
    ssm = Ssm()
    viewer.ensure_viewer({"RequestType": "Create", "ResourceProperties": VIEWER_PROPS}, cognito=cognito, ssm=ssm)
    stored = json.loads(ssm.values[viewer.PARAMETER_NAME])
    assert viewer._acceptable(stored["password"]) and cognito.password == stored["password"]


def test_viewer_refuses_any_other_account_or_location():
    ssm = Ssm({viewer.PARAMETER_NAME: json.dumps({"password": PASSWORD})})
    with pytest.raises(ValueError):
        viewer.ensure_viewer({"RequestType": "Create", "ResourceProperties": {**VIEWER_PROPS, "Username": "someone-else"}},
                             cognito=Cognito(), ssm=ssm)
    with pytest.raises(ValueError):
        viewer.ensure_viewer({"RequestType": "Create", "ResourceProperties": {**VIEWER_PROPS, "ParameterName": "/other"}},
                             cognito=Cognito(), ssm=ssm)
    assert viewer.ensure_viewer({"RequestType": "Delete", "PhysicalResourceId": "kept"}, cognito=Cognito(), ssm=ssm) == {
        "PhysicalResourceId": "kept"}


GRAFANA_EVENT = {"ResourceProperties": {"UserName": grafana_key.USER_NAME, "ParameterName": grafana_key.PARAMETER_NAME}}


def test_grafana_key_keeps_a_stored_key_without_creating_another():
    stored = {"accessKeyId": "AKIAEXISTING", "secretAccessKey": "existing-secret-not-real"}
    iam, ssm = Iam(), Ssm({grafana_key.PARAMETER_NAME: json.dumps(stored)})
    result = grafana_key.ensure_grafana_key({"RequestType": "Update", "PhysicalResourceId": "old-arn", **GRAFANA_EVENT},
                                            iam=iam, ssm=ssm)
    assert result == {"PhysicalResourceId": "old-arn", "Data": {"ParameterName": grafana_key.PARAMETER_NAME}}
    assert iam.created == 0 and ssm.puts == [] and "existing-secret-not-real" not in json.dumps(result)


def test_grafana_key_is_created_only_when_none_is_stored():
    iam, ssm = Iam(), Ssm()
    created = grafana_key.ensure_grafana_key({"RequestType": "Create", **GRAFANA_EVENT}, iam=iam, ssm=ssm)
    assert iam.created == 1 and "example-secret-not-real" not in json.dumps(created)
    assert json.loads(ssm.values[grafana_key.PARAMETER_NAME])["accessKeyId"] == "AKIAEXAMPLE"


def test_grafana_key_deletes_an_unstored_key_and_hides_the_failure():
    iam = Iam()

    class Broken(Ssm):
        def put_parameter(self, **kwargs):
            raise RuntimeError("store failed")

    with pytest.raises(RuntimeError, match="Could not store the Grafana credential"):
        grafana_key.ensure_grafana_key({"RequestType": "Create", **GRAFANA_EVENT}, iam=iam, ssm=Broken())
    assert iam.deleted == (grafana_key.USER_NAME, "AKIAEXAMPLE")
