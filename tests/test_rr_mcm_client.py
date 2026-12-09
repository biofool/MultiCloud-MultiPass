"""RR-MCM-032/033 characterization tests for the live client library.

These are offline unit tests. They mock the stdlib HTTP boundary and never
require a hub, a report token, or cloud credentials.
"""

from __future__ import annotations

import glob
import json
import os
import urllib.error
import urllib.request

import pytest

from cloud_management_client import (
    CloudManagementClient,
    CloudManagementError,
    IntentResponse,
    JobKilledError,
)


class _Response:
    def __init__(self, payload: dict):
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _client(tmp_path, **overrides) -> CloudManagementClient:
    kwargs = {
        "project_id": "proj-test",
        "report_token": "token-test",
        "base_url": "https://hub.example",
        "spool_dir": str(tmp_path / "spool"),
        "cost_history_file": "",
    }
    kwargs.update(overrides)
    return CloudManagementClient(**kwargs)


def test_declare_intent_posts_sync_and_returns_approval(tmp_path, monkeypatch):
    """RR-MCM-032 AC1: declaration is synchronous and returns approved."""
    calls = []

    def fake_urlopen(req, timeout=0):
        calls.append((req, timeout))
        return _Response({
            "intent_id": "int-123",
            "approved": True,
            "budget_remaining_usd": 4.75,
            "kill_switch_armed": True,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = _client(tmp_path)
    resp = client.declare_intent(
        job_id="job-1",
        job_name="unit-test",
        provider="google",
        api="places",
        expected_calls=10,
        expected_cost_usd=0.25,
        rate_limit_rpm=60,
    )

    assert resp.approved is True
    assert resp.intent_id == "int-123"
    assert resp.kill_switch_armed is True
    assert len(calls) == 1  # response is already available — no background wait
    req, timeout = calls[0]
    assert timeout == client.intent_timeout
    assert req.full_url == "https://hub.example/api/v1/intent"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer token-test"
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["project_id"] == "proj-test"
    assert payload["job_id"] == "job-1"
    assert payload["expected_calls"] == 10


def test_report_actual_and_exposure_post_usage(tmp_path, monkeypatch):
    """RR-MCM-032 AC2: actual and exposure reports post usage back."""
    seen = {}

    def fake_urlopen(req, timeout=0):
        payload = json.loads(req.data.decode("utf-8"))
        seen[req.full_url] = payload
        if req.full_url.endswith("/api/v1/actual"):
            return _Response({"actual_id": "act-1", "status": "completed", "overrun_detected": False})
        return _Response({"accepted": True})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = _client(tmp_path)
    actual = client.report_actual(
        intent_id="int-123",
        job_id="job-1",
        provider="google",
        api="places",
        actual_calls=7,
        actual_cost_usd=0.14,
        status="completed",
        sync=True,
    )
    exposure = client.report_exposure(display_name="leaked-key", dry_run=True)

    assert actual.actual_id == "act-1"
    assert actual.status == "completed"
    assert exposure == {"accepted": True}
    actual_payload = seen["https://hub.example/api/v1/actual"]
    assert actual_payload["intent_id"] == "int-123"
    assert actual_payload["actual_calls"] == 7
    assert actual_payload["client_seq"] == 1
    exposure_payload = seen["https://hub.example/api/v1/exposure"]
    assert exposure_payload["project_id"] == "proj-test"
    assert exposure_payload["display_name"] == "leaked-key"
    assert exposure_payload["dry_run"] is True


def test_check_budget_get_and_post_modes_expose_admission_state(tmp_path, monkeypatch):
    """RR-MCM-032 AC2: budget status/admission is exposed through check_budget."""
    calls = []

    def fake_urlopen(req, timeout=0):
        calls.append(req)
        if req.get_method() == "POST":
            return _Response({
                "admit": True,
                "deferred": False,
                "budget_remaining_usd": 3.5,
                "budget_configured": True,
            })
        return _Response({
            "over_budget": False,
            "budget_remaining_usd": 4.0,
            "budget_configured": True,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = _client(tmp_path)

    status = client.check_budget()
    admission = client.check_budget(expected_cost_usd=0.5, expected_calls=3)

    assert status.admit is True
    assert status.budget_remaining_usd == 4.0
    assert admission.admit is True
    assert admission.budget_remaining_usd == 3.5
    assert [r.get_method() for r in calls] == ["GET", "POST"]
    assert all(r.full_url == "https://hub.example/api/v1/budget/proj-test" for r in calls)


def test_non_strict_unreachable_warns_and_strict_raises(tmp_path, monkeypatch, caplog):
    """RR-MCM-032 AC3: unreachable hub degrades non-strict, raises strict."""
    def fail_open(req, timeout=0):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fail_open)
    non_strict = _client(tmp_path / "n", strict=False)
    with caplog.at_level("WARNING", logger="cloud_management_client"):
        resp = non_strict.declare_intent(job_id="job", provider="google")
    assert resp.unreachable is True
    assert resp.approved is False
    assert "connection error" in caplog.text

    strict = _client(tmp_path / "s", strict=True)
    with pytest.raises(CloudManagementError):
        strict.declare_intent(job_id="job", provider="google")


def test_kill_order_polling_and_context_kill_directive(tmp_path, monkeypatch):
    """RR-MCM-032 AC4: client parses kill orders and a killed job stops itself."""
    responses = {
        "kill_orders": {
            "kill_orders": [{
                "kill_id": "kill-1",
                "intent_id": "int-123",
                "project_id": "proj-test",
                "job_id": "job-1",
                "reason": "overrun",
                "rule": "actual_exceeds_intent_calls",
                "killed": True,
                "timestamp": "2026-12-09T00:00:00Z",
            }]
        },
        "actual": {
            "actual_id": "act-1",
            "status": "running",
            "kill_result": {
                "killed": True,
                "reason": "overrun",
                "rule": "actual_exceeds_intent_calls",
            },
        },
    }

    def fake_urlopen(req, timeout=0):
        if "kill-orders" in req.full_url:
            return _Response(responses["kill_orders"])
        return _Response(responses["actual"])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = _client(tmp_path)
    orders = client.check_kill_orders(since="2026-12-08T00:00:00Z")
    assert len(orders) == 1
    assert orders[0].kill_id == "kill-1"
    assert orders[0].killed is True
    assert orders[0].rule == "actual_exceeds_intent_calls"

    client.declare_intent = lambda **kwargs: IntentResponse(intent_id="int-123", approved=True)
    ctx = client.intent(job_id="job-1", provider="google", api="places")
    ctx.__enter__()
    ctx.add_calls(2, cost_usd=0.2)
    with pytest.raises(JobKilledError) as excinfo:
        ctx.report_incremental(sync=True)
    assert excinfo.value.kill_order["killed"] is True


def test_spooled_report_flushes_after_recovery(tmp_path, monkeypatch):
    """RR-MCM-033 AC1: an unreachable hub leaves a local spool entry; a
    restarted client replays and removes it when delivery recovers."""
    spool_dir = tmp_path / "spool"
    first = _client(tmp_path / "first", spool_dir=str(spool_dir))
    monkeypatch.setattr(first, "_post_sync", lambda *args, **kwargs: None)
    first.report_actual(
        intent_id="int-recover",
        job_id="job-recover",
        actual_calls=3,
        actual_cost_usd=0.03,
        status="running",
        sync=True,
    )
    spooled = glob.glob(os.path.join(str(spool_dir), "*.json"))
    assert len(spooled) == 1

    # Simulate process restart: a new client over the same spool directory.
    second = _client(tmp_path / "second", spool_dir=str(spool_dir))
    monkeypatch.setattr(second, "_post_sync", lambda *args, **kwargs: {"ok": True})
    assert second._ensure_worker() is True
    second.flush(timeout=2.0)
    second.close()

    assert glob.glob(os.path.join(str(spool_dir), "*.json")) == []
