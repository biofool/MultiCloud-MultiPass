"""Tests for the automatic AWS box teardown feature (teardown.py +
teardown_routes.py).

Mirrors the existing test style: GCP client libraries are mocked before
importing main, boto3 is mocked via the aws_session module (same approach as
tests/test_providers.py's AWS cases), and no test makes a live cloud call.

Covers the required cases:
  - a TTL-expired instance is selected and torn down
  - a fresh instance is skipped
  - DRY_RUN performs no real stop/terminate call
  - protected / allowlisted projects and instances are skipped
  - teardown failures are logged and surfaced, not swallowed
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

import pytest

# Mock GCP client libraries before importing main — same as test_admin_routes.py.
for _mod in ("google.cloud.run_v2", "google.cloud.scheduler_v1",
             "google.cloud.compute_v1", "google.cloud.billing_v1",
             "google.cloud.api_keys_v2", "google.cloud.container_v1"):
    sys.modules[_mod] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import teardown  # noqa: E402
import main  # noqa: E402
from providers.base import KillResult  # noqa: E402


NOW = datetime(2026, 11, 14, 12, 0, 0, tzinfo=timezone.utc)


def make_policy(**kwargs):
    defaults = dict(
        name="vakt-eval",
        project_id="vakt-analysis",
        cloud="aws",
        region="us-east-1",
        tag_filters={"project": "vakt-analysis", "owner": "kkron"},
        ttl_hours=24.0,
        action="terminate",
        enabled=True,
        allowlist_instances=[],
    )
    defaults.update(kwargs)
    return teardown.TeardownPolicy(**defaults)


def make_instance(age_hours=48.0, state="running", instance_id="i-0expired",
                  tags=None, launch_time="auto"):
    if launch_time == "auto":
        launch_time = NOW - timedelta(hours=age_hours)
    return {
        "instance_id": instance_id,
        "state": state,
        "launch_time": launch_time,
        "tags": tags if tags is not None else {"project": "vakt-analysis", "owner": "kkron"},
        "region": "us-east-1",
    }


# ---------------------------------------------------------------------------
# Policy loading
# ---------------------------------------------------------------------------

class TestLoadPolicies:
    def test_missing_file_returns_empty(self, monkeypatch, tmp_path):
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(tmp_path / "nope.yaml"))
        assert teardown.load_policies() == []

    def test_load_valid_policy(self, monkeypatch, tmp_path):
        p = tmp_path / "teardown.yaml"
        p.write_text(
            "policies:\n"
            "  - name: vakt-eval\n"
            "    project_id: vakt-analysis\n"
            "    region: us-east-1\n"
            "    ttl_hours: 24\n"
            "    action: terminate\n"
            "    tag_filters:\n"
            "      project: vakt-analysis\n"
            "      owner: kkron\n"
        )
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(p))
        policies = teardown.load_policies()
        assert len(policies) == 1
        assert policies[0].name == "vakt-eval"
        assert policies[0].action == "terminate"
        assert policies[0].tag_filters == {"project": "vakt-analysis", "owner": "kkron"}

    def test_default_action_is_stop(self, monkeypatch, tmp_path):
        p = tmp_path / "teardown.yaml"
        p.write_text(
            "policies:\n"
            "  - name: dev\n"
            "    ttl_hours: 72\n"
            "    tag_filters: {project: dev}\n"
        )
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(p))
        policies = teardown.load_policies()
        assert policies[0].action == "stop"

    def test_invalid_policy_skipped(self, monkeypatch, tmp_path):
        # Empty tag_filters would match everything -> must be rejected.
        p = tmp_path / "teardown.yaml"
        p.write_text(
            "policies:\n"
            "  - name: dangerous\n"
            "    ttl_hours: 24\n"
            "    tag_filters: {}\n"
        )
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(p))
        assert teardown.load_policies() == []

    def test_disabled_policy_skipped(self, monkeypatch, tmp_path):
        p = tmp_path / "teardown.yaml"
        p.write_text(
            "policies:\n"
            "  - name: off\n"
            "    enabled: false\n"
            "    ttl_hours: 24\n"
            "    tag_filters: {project: x}\n"
        )
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(p))
        assert teardown.load_policies() == []

    def test_zero_ttl_rejected(self, monkeypatch, tmp_path):
        p = tmp_path / "teardown.yaml"
        p.write_text(
            "policies:\n"
            "  - name: z\n"
            "    ttl_hours: 0\n"
            "    tag_filters: {project: x}\n"
        )
        monkeypatch.setattr(teardown, "TEARDOWN_POLICY_FILE", str(p))
        assert teardown.load_policies() == []


# ---------------------------------------------------------------------------
# Evaluation — TTL selection
# ---------------------------------------------------------------------------

class TestEvaluateInstance:
    def test_expired_is_selected(self):
        decision = teardown.evaluate_instance(make_instance(age_hours=48), make_policy(), NOW)
        assert decision is not None
        assert decision["rule"] == "ttl_exceeded"
        assert decision["age_hours"] == 48.0
        assert decision["ttl_hours"] == 24.0

    def test_fresh_is_skipped(self):
        decision = teardown.evaluate_instance(make_instance(age_hours=1), make_policy(), NOW)
        assert decision is None

    def test_exactly_at_ttl_is_kept(self):
        # age == ttl is not "exceeded".
        decision = teardown.evaluate_instance(make_instance(age_hours=24), make_policy(ttl_hours=24), NOW)
        assert decision is None

    def test_already_stopped_under_stop_policy_is_skipped(self):
        inst = make_instance(age_hours=48, state="stopped")
        decision = teardown.evaluate_instance(inst, make_policy(action="stop"), NOW)
        assert decision is None

    def test_stopped_under_terminate_policy_is_selected(self):
        # A terminate policy still frees a long-stopped box's EBS.
        inst = make_instance(age_hours=48, state="stopped")
        decision = teardown.evaluate_instance(inst, make_policy(action="terminate"), NOW)
        assert decision is not None

    def test_missing_launch_time_is_skipped(self):
        inst = make_instance(launch_time=None)
        decision = teardown.evaluate_instance(inst, make_policy(), NOW)
        assert decision is None

    def test_naive_launch_time_treated_as_utc(self):
        inst = make_instance(launch_time=datetime(2026, 11, 1, 12, 0, 0))  # naive, 13 days old
        decision = teardown.evaluate_instance(inst, make_policy(), NOW)
        assert decision is not None


# ---------------------------------------------------------------------------
# Discovery — DescribeInstances parsing + filters
# ---------------------------------------------------------------------------

class TestDiscoverInstances:
    def test_builds_tag_and_state_filters_and_parses(self):
        mock_client = MagicMock()
        mock_client.describe_instances.return_value = {
            "Reservations": [{
                "Instances": [{
                    "InstanceId": "i-0abc",
                    "State": {"Name": "running"},
                    "LaunchTime": NOW - timedelta(hours=30),
                    "Tags": [{"Key": "project", "Value": "vakt-analysis"},
                             {"Key": "owner", "Value": "kkron"}],
                }],
            }],
        }
        mock_session = MagicMock()
        mock_session.get_client.return_value = mock_client
        with patch.dict("sys.modules", {"aws_session": mock_session}):
            instances = teardown.discover_instances(make_policy(), NOW)

        assert len(instances) == 1
        assert instances[0]["instance_id"] == "i-0abc"
        assert instances[0]["state"] == "running"
        assert instances[0]["tags"]["owner"] == "kkron"

        filters = mock_client.describe_instances.call_args.kwargs["Filters"]
        names = {f["Name"] for f in filters}
        assert "tag:project" in names
        assert "tag:owner" in names
        assert "instance-state-name" in names

    def test_discover_error_returns_empty_and_logs(self, caplog):
        mock_client = MagicMock()
        mock_client.describe_instances.side_effect = Exception("throttled")
        mock_session = MagicMock()
        mock_session.get_client.return_value = mock_client
        mock_session.is_auth_error.return_value = False
        with patch.dict("sys.modules", {"aws_session": mock_session}):
            with caplog.at_level("ERROR"):
                instances = teardown.discover_instances(make_policy(), NOW)
        assert instances == []
        assert any("teardown_discover_error" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Protection gate — mirrors intent_kill.kill_intent
# ---------------------------------------------------------------------------

class TestProtectionGate:
    def test_instance_allowlist_protected(self):
        policy = make_policy(allowlist_instances=["i-0keep"])
        protected, why = teardown._is_protected(policy, make_instance(instance_id="i-0keep"))
        assert protected is True
        assert why == "instance_allowlisted"

    def test_self_project_protected(self, monkeypatch):
        monkeypatch.setattr(main, "SELF_PROJECT_ID", "vakt-analysis")
        protected, why = teardown._is_protected(make_policy(project_id="vakt-analysis"), make_instance())
        assert protected is True
        assert why == "self_project"

    def test_allowlisted_project_protected(self, monkeypatch):
        monkeypatch.setattr(main, "SELF_PROJECT_ID", "")
        monkeypatch.setattr(main, "is_project_protected", lambda pid: pid == "vakt-analysis")
        protected, why = teardown._is_protected(make_policy(project_id="vakt-analysis"), make_instance())
        assert protected is True
        assert why == "project_allowlisted"

    def test_unprotected_passes(self, monkeypatch):
        monkeypatch.setattr(main, "SELF_PROJECT_ID", "")
        monkeypatch.setattr(main, "is_project_protected", lambda pid: False)
        protected, why = teardown._is_protected(make_policy(project_id="vakt-analysis"), make_instance())
        assert protected is False


# ---------------------------------------------------------------------------
# poll_teardown — end to end with an injected kill_fn
# ---------------------------------------------------------------------------

class TestPollTeardown:
    @pytest.fixture(autouse=True)
    def _unprotected(self, monkeypatch):
        # Default: nothing protected, so teardown logic is what is under test.
        monkeypatch.setattr(main, "SELF_PROJECT_ID", "")
        monkeypatch.setattr(main, "is_project_protected", lambda pid: False)

    def test_expired_instance_is_torn_down(self, monkeypatch):
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy(action="terminate")])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=48, instance_id="i-0old")])
        kill_fn = MagicMock(return_value=KillResult(killed=True, action="ec2", detail="terminate:i-0old"))

        results = teardown.poll_teardown(kill_fn=kill_fn, now=NOW)

        assert len(results) == 1
        assert results[0]["killed"] is True
        assert results[0]["instance_id"] == "i-0old"
        assert results[0]["action"] == "terminate"
        kill_fn.assert_called_once()
        descriptor, reason = kill_fn.call_args.args
        assert descriptor["type"] == "ec2"
        assert descriptor["instance_id"] == "i-0old"
        assert descriptor["action"] == "terminate"
        assert descriptor["region"] == "us-east-1"
        assert reason == "teardown_ttl"

    def test_fresh_instance_is_skipped(self, monkeypatch):
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy()])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=1)])
        kill_fn = MagicMock()

        results = teardown.poll_teardown(kill_fn=kill_fn, now=NOW)

        assert results == []
        kill_fn.assert_not_called()

    def test_protected_project_is_skipped(self, monkeypatch):
        monkeypatch.setattr(main, "is_project_protected", lambda pid: True)
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy(project_id="vakt-analysis")])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=48)])
        kill_fn = MagicMock()

        results = teardown.poll_teardown(kill_fn=kill_fn, now=NOW)

        assert len(results) == 1
        assert results[0]["skipped"] is True
        assert results[0]["skip_reason"] == "project_allowlisted"
        assert results[0]["killed"] is False
        kill_fn.assert_not_called()

    def test_allowlisted_instance_is_skipped(self, monkeypatch):
        monkeypatch.setattr(teardown, "load_policies",
                            lambda: [make_policy(allowlist_instances=["i-0keep"])])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=48, instance_id="i-0keep")])
        kill_fn = MagicMock()

        results = teardown.poll_teardown(kill_fn=kill_fn, now=NOW)

        assert results[0]["skip_reason"] == "instance_allowlisted"
        kill_fn.assert_not_called()

    def test_teardown_failure_is_surfaced_not_swallowed(self, monkeypatch, caplog):
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy()])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=48, instance_id="i-0fail")])
        kill_fn = MagicMock(return_value=KillResult(killed=False, action="ec2", error="access denied"))

        with caplog.at_level("ERROR"):
            results = teardown.poll_teardown(kill_fn=kill_fn, now=NOW)

        assert len(results) == 1
        assert results[0]["killed"] is False
        assert results[0]["error"] == "access denied"
        assert any("teardown_action_failed" in r.message for r in caplog.records)

    def test_kill_fn_exception_is_surfaced_not_swallowed(self, monkeypatch, caplog):
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy()])
        monkeypatch.setattr(teardown, "discover_instances",
                            lambda policy, now=None: [make_instance(age_hours=48, instance_id="i-0boom")])

        def boom(desc, reason):
            raise RuntimeError("unexpected")

        with caplog.at_level("ERROR"):
            results = teardown.poll_teardown(kill_fn=boom, now=NOW)

        assert len(results) == 1
        assert results[0]["killed"] is False
        assert "unexpected" in results[0]["error"]
        assert any("teardown_action_error" in r.message for r in caplog.records)

    def test_dry_run_performs_no_real_call(self, monkeypatch):
        """End to end on the real provider path: discovery runs (read-only),
        but DRY_RUN blocks any stop/terminate boto3 call."""
        monkeypatch.setenv("DRY_RUN", "true")
        monkeypatch.setattr(teardown, "load_policies", lambda: [make_policy(action="terminate")])

        mock_client = MagicMock()
        mock_client.describe_instances.return_value = {
            "Reservations": [{
                "Instances": [{
                    "InstanceId": "i-0dry",
                    "State": {"Name": "running"},
                    "LaunchTime": NOW - timedelta(hours=48),
                    "Tags": [{"Key": "project", "Value": "vakt-analysis"},
                             {"Key": "owner", "Value": "kkron"}],
                }],
            }],
        }
        mock_session = MagicMock()
        mock_session.get_client.return_value = mock_client

        # kill_fn=None => real provider registry path (providers/aws.py).
        with patch.dict("sys.modules", {"aws_session": mock_session}):
            results = teardown.poll_teardown(now=NOW)

        # Discovery happened (read-only)...
        mock_client.describe_instances.assert_called_once()
        # ...but no mutating call was made.
        mock_client.terminate_instances.assert_not_called()
        mock_client.stop_instances.assert_not_called()

        assert len(results) == 1
        assert results[0]["killed"] is True
        assert results[0]["detail"] == "dry_run"
        assert results[0]["dry_run"] is True


# ---------------------------------------------------------------------------
# Route — POST /poll-teardown
# ---------------------------------------------------------------------------

class TestPollTeardownRoute:
    @pytest.fixture
    def app(self):
        main.app.config["TESTING"] = True
        return main.app.test_client()

    def test_route_reports_results(self, app, monkeypatch):
        monkeypatch.setattr(teardown, "poll_teardown", lambda: [
            {"instance_id": "i-0old", "killed": True, "action": "terminate"},
            {"instance_id": "i-0keep", "killed": False, "skipped": True, "skip_reason": "instance_allowlisted"},
        ])
        resp = app.post("/poll-teardown")
        assert resp.status_code == 200
        body = json.loads(resp.data)
        assert body["checked"] is True
        assert body["acted_on"] == 2
        assert body["torn_down"] == 1
        assert body["skipped_protected"] == 1
        assert "dry_run" in body

    def test_route_no_policies(self, app, monkeypatch):
        monkeypatch.setattr(teardown, "poll_teardown", lambda: [])
        resp = app.post("/poll-teardown")
        assert resp.status_code == 200
        body = json.loads(resp.data)
        assert body["acted_on"] == 0
        assert body["results"] == []
