"""RR-MCM-041 characterization tests for scripts/jev_review.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def jev_module():
    path = ROOT / "scripts" / "jev_review.py"
    spec = importlib.util.spec_from_file_location("jev_review_rr", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_jev_secret_guard_blocks_review_api_call(jev_module, monkeypatch, capsys):
    key = "AKIA" + ("A" * 16)
    diff = f"+AWS_ACCESS_KEY_ID={key}\n"
    assert jev_module.has_secret(diff) is True

    monkeypatch.setattr(jev_module, "outgoing_diff", lambda ref: (diff, "base"))
    monkeypatch.setattr(
        jev_module, "jev",
        lambda state: pytest.fail("diff containing a credential must not be sent"),
    )
    monkeypatch.setattr(sys, "argv", ["jev_review.py"])
    assert jev_module.main() == 0  # shadow mode: advisory, non-blocking
    assert "not sent to review API" in capsys.readouterr().out


def test_jev_unavailable_and_flagged_are_nonblocking_unless_strict(jev_module, monkeypatch):
    monkeypatch.setattr(jev_module, "outgoing_diff", lambda ref: ("+safe change\n", "base"))

    monkeypatch.setattr(jev_module, "jev", lambda state: {"error": "no key"})
    monkeypatch.setattr(sys, "argv", ["jev_review.py"])
    assert jev_module.main() == 0
    monkeypatch.setattr(sys, "argv", ["jev_review.py", "--strict"])
    assert jev_module.main() == 1

    flagged_response = {
        "answers": {
            "introduces_defect": 0.9,
            "security_issue": 0.0,
            "risk_score": 2.0,
            "review_route": "reject",
        }
    }
    monkeypatch.setattr(jev_module, "jev", lambda state: flagged_response)
    monkeypatch.setattr(sys, "argv", ["jev_review.py"])
    assert jev_module.main() == 0
    monkeypatch.setattr(sys, "argv", ["jev_review.py", "--strict"])
    assert jev_module.main() == 1
