"""AWS Secrets Manager adapter tests — boto3 boundary mocked."""

from __future__ import annotations

import sys
import types

import pytest

from biofool_secrets import asm


def test_access_returns_secret_string(monkeypatch):
    client_calls = []

    class FakeClient:
        def get_secret_value(self, SecretId):  # noqa: N803 — boto3 API casing
            assert SecretId == "prod/example"
            return {"SecretString": "aws-value"}

    def fake_client(service_name, region_name=None):
        client_calls.append((service_name, region_name))
        return FakeClient()

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=fake_client))
    asm.reset()
    assert asm.access("prod/example", region="us-east-1") == "aws-value"
    assert client_calls == [("secretsmanager", "us-east-1")]
    asm.reset()


def test_access_rejects_binary_only_secret(monkeypatch):
    class FakeClient:
        def get_secret_value(self, SecretId):  # noqa: N803 — boto3 API casing
            return {"SecretBinary": b"bytes"}

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda *args, **kwargs: FakeClient()),
    )
    asm.reset()
    with pytest.raises(ValueError, match="SecretString"):
        asm.access("binary-secret")
    asm.reset()
