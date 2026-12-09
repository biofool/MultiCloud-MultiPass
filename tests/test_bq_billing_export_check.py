"""Tests for scripts/fix/check_bq_billing_export.py + bq_export_checks.py.

Regression coverage for the audit-trail fix: API failures must not raise
KeyError before the audit JSON is written — the failure is logged and the
audit file records it.
"""

import json
import os
import sys
from unittest.mock import patch


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "fix"))

import bq_export_checks as checks  # noqa: E402
import check_bq_billing_export as cli  # noqa: E402

API_ERROR = {"_error": True, "status": 403, "body": "forbidden"}


def _patch_apis_error():
    return patch.object(checks, "_api_request", return_value=API_ERROR)


# --- error-path dicts carry every key the CLI indexes ---------------------

def test_check_apis_error_dict_has_all_keys():
    with _patch_apis_error():
        result = checks.check_apis("proj", "tok")
    assert result["ok"] is False
    assert result["all_enabled"] is False
    assert result["apis"] == {}


def test_check_export_tables_error_dict_has_all_keys():
    with _patch_apis_error():
        result = checks.check_export_tables("proj", "ds", ["01AB-23CD-EF45"], "tok")
    assert result["ok"] is False
    assert result["any_enabled"] is False
    assert result["table_count"] == 0
    assert result["expected"] == {}
    assert result["tables"] == []


def test_check_runtime_sa_error_dict_has_all_keys():
    with _patch_apis_error():
        result = checks.check_runtime_sa("proj", "tok")
    assert result["ok"] is False
    assert result["all_roles_granted"] is False
    assert result["roles"] == {}


def test_api_request_network_error_returns_error_dict():
    import urllib.error
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("conn refused")):
        result = checks._api_get("https://example.com/x", "tok")
    assert result["_error"] is True
    assert "conn refused" in result["body"]


# --- main(): audit JSON written even when checks fail ---------------------

def _run_main(argv, monkeypatch, tmp_path, **patches):
    for target, replacement in patches.items():
        monkeypatch.setattr(cli, target, replacement)
    monkeypatch.setattr(sys, "argv", argv + ["--audit-dir", str(tmp_path)])
    return cli.main()


def _read_audit(tmp_path):
    files = list(tmp_path.glob("bq_billing_export_check_*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


def test_main_api_errors_no_keyerror_and_audit_written(monkeypatch, tmp_path, capsys):
    """Every API call fails — old code raised KeyError on tables["any_enabled"]
    before writing the audit JSON."""
    rc = _run_main(
        ["prog", "--project", "proj", "--billing-account", "01AB-23CD-EF45"],
        monkeypatch, tmp_path,
        _get_access_token=lambda: "tok",
        check_apis=lambda *a: {"ok": False, "error": API_ERROR, "apis": {}, "all_enabled": False},
        check_dataset=lambda *a: {"ok": False, "exists": False, "error": "x"},
        check_runtime_sa=lambda *a: {"ok": False, "exists": False, "email": "e",
                                     "roles": {}, "all_roles_granted": False},
        check_export_tables=lambda *a: {"ok": False, "error": "x", "tables": [],
                                        "table_count": 0, "expected": {}, "any_enabled": False},
    )
    assert rc == 1
    report = _read_audit(tmp_path)
    assert "fatal_error" not in report
    assert report["checks"]["export_tables"]["any_enabled"] is False


def test_main_unexpected_exception_still_writes_audit(monkeypatch, tmp_path, capsys):
    def boom(*a):
        raise KeyError("any_enabled")

    rc = _run_main(
        ["prog", "--project", "proj", "--billing-account", "01AB-23CD-EF45"],
        monkeypatch, tmp_path,
        _get_access_token=lambda: "tok",
        check_apis=boom,
    )
    assert rc == 2
    assert "ERROR" in capsys.readouterr().err
    report = _read_audit(tmp_path)
    assert "KeyError" in report["fatal_error"]


def test_main_token_failure_still_writes_audit(monkeypatch, tmp_path, capsys):
    import subprocess

    def boom():
        raise subprocess.CalledProcessError(1, "gcloud")

    rc = _run_main(
        ["prog", "--project", "proj", "--billing-account", "01AB-23CD-EF45"],
        monkeypatch, tmp_path,
        _get_access_token=boom,
    )
    assert rc == 2
    report = _read_audit(tmp_path)
    assert "fatal_error" in report
