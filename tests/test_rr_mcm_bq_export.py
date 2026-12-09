"""RR-MCM-040 characterization tests for BigQuery billing-export checks."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def bq_checks():
    scripts_dir = str(ROOT / "scripts" / "fix")
    sys.path.insert(0, scripts_dir)
    try:
        path = ROOT / "scripts" / "fix" / "bq_export_checks.py"
        spec = importlib.util.spec_from_file_location("bq_export_checks_rr", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(scripts_dir)


def test_bq_api_request_refuses_non_https_without_network(bq_checks, monkeypatch):
    monkeypatch.setattr(
        bq_checks.urllib.request, "urlopen",
        lambda *args, **kwargs: pytest.fail("network must not be called"),
    )
    result = bq_checks._api_request("http://insecure.example/api", "token")
    assert result["_error"] is True
    assert result["status"] == 0
    assert "non-https" in result["body"]


def test_bq_checks_parse_enabled_apis_tables_and_rows(bq_checks, monkeypatch):
    apis_payload = {
        "services": [
            {"config": {"name": "services/cloudbilling.googleapis.com"}},
            {"config": {"name": "services/bigquery.googleapis.com"}},
            {"config": {"name": "services/bigquerydatatransfer.googleapis.com"}},
        ]
    }
    monkeypatch.setattr(bq_checks, "_api_get", lambda url, token, headers=None: apis_payload)
    apis = bq_checks.check_apis("hub-proj", "token")
    assert apis["all_enabled"] is True
    assert apis["apis"]["bigquery.googleapis.com"]["enabled"] is True

    table = "gcp_billing_export_resource_v1_01AB_23CD_EF45"
    monkeypatch.setattr(
        bq_checks, "_api_get",
        lambda url, token, headers=None: {"tables": [{"id": table}], "numRows": "12"},
    )
    tables = bq_checks.check_export_tables(
        "hub-proj", "cloud_billing_export", ["01AB-23CD-EF45"], "token",
    )
    assert tables["any_enabled"] is True
    assert tables["expected"]["01AB-23CD-EF45"]["found"] is True

    rows = bq_checks.check_table_rows(
        "hub-proj", "cloud_billing_export", ["01AB-23CD-EF45"], "token",
    )
    assert rows["tables"]["01AB-23CD-EF45"]["exists"] is True
    assert rows["tables"]["01AB-23CD-EF45"]["num_rows"] == 12


def test_bq_cli_success_path_writes_audit_without_cloud_calls(tmp_path, monkeypatch):
    """The CLI composes the read-only checks and writes the audit artifact."""
    scripts_dir = str(ROOT / "scripts" / "fix")
    sys.path.insert(0, scripts_dir)
    try:
        path = ROOT / "scripts" / "fix" / "check_bq_billing_export.py"
        spec = importlib.util.spec_from_file_location("check_bq_billing_export_rr", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(scripts_dir)

    monkeypatch.setattr(module, "_get_access_token", lambda: "token")
    monkeypatch.setattr(module, "check_apis", lambda project, token: {
        "all_enabled": True,
        "apis": {"bigquery.googleapis.com": {"enabled": True}},
    })
    monkeypatch.setattr(module, "check_dataset", lambda project, dataset, token: {
        "ok": True, "exists": True, "id": dataset, "location": "US",
    })
    monkeypatch.setattr(module, "check_runtime_sa", lambda project, token: {
        "ok": True,
        "exists": True,
        "all_roles_granted": True,
        "email": "killswitch-rt@example",
        "roles": {"roles/bigquery.jobUser": {"granted": True}},
    })
    monkeypatch.setattr(module, "check_export_tables", lambda project, dataset, accounts, token: {
        "any_enabled": True,
        "table_count": 1,
        "expected": {accounts[0]: {"expected_table": "table", "found": True}},
    })
    monkeypatch.setattr(module, "check_table_rows", lambda project, dataset, accounts, token: {
        "tables": {accounts[0]: {"exists": True, "num_rows": 12}},
    })
    monkeypatch.setattr(sys, "argv", [
        "check_bq_billing_export.py",
        "--project", "hub-proj",
        "--billing-account", "01AB-23CD-EF45",
        "--audit-dir", str(tmp_path),
    ])

    assert module.main() == 0
    audits = list(tmp_path.glob("bq_billing_export_check_*.json"))
    assert len(audits) == 1
    report = __import__("json").loads(audits[0].read_text(encoding="utf-8"))
    assert report["project"] == "hub-proj"
    assert report["checks"]["row_counts"]["tables"]["01AB-23CD-EF45"]["num_rows"] == 12
