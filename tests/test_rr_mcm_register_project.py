"""RR-MCM-037 characterization tests for scripts/register_project.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    path = ROOT / "scripts" / "register_project.py"
    spec = importlib.util.spec_from_file_location("register_project_rr", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_register_project_builds_account_and_uses_registry_backend(tmp_path, monkeypatch, capsys):
    module = _load_module()
    import registry

    captured = []
    monkeypatch.setattr(registry, "register_account", captured.append)
    monkeypatch.setattr(registry, "USE_FIRESTORE", False)
    monkeypatch.setattr(registry, "ACCOUNTS_FILE", str(tmp_path / "accounts.yaml"))
    monkeypatch.setattr(sys, "argv", [
        "register_project.py",
        "--project", "proj-a",
        "--billing-account", "01AB-23CD-EF45",
        "--owner", "owner@example.com",
        "--budget", "12.5",
        "--quota-rpm-cap", "600",
        "--allowlist",
    ])

    assert module.main() == 0
    assert len(captured) == 1
    account = captured[0]
    assert account.project_id == "proj-a"
    assert account.billing_account_id == "01AB-23CD-EF45"
    assert account.owner_email == "owner@example.com"
    assert account.budget_amount_usd == 12.5
    assert account.quota_rpm_cap == 600
    assert account.allowlist is True
    assert "Registered 'proj-a'" in capsys.readouterr().out


def test_register_project_reports_firestore_backend(monkeypatch, capsys):
    module = _load_module()
    import registry

    monkeypatch.setattr(registry, "register_account", lambda account: None)
    monkeypatch.setattr(registry, "USE_FIRESTORE", True)
    monkeypatch.setattr(sys, "argv", [
        "register_project.py",
        "--project", "proj-b",
        "--billing-account", "BA",
        "--owner", "owner@example.com",
    ])

    assert module.main() == 0
    assert "in Firestore" in capsys.readouterr().out
