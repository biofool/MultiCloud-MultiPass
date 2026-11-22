"""
Automatic teardown of cloud boxes that exceed a declared policy.

Primary trigger is TTL (max lifetime): a box whose age exceeds its policy's
``ttl_hours`` is torn down. Boxes are discovered by AWS tag filter, so only
the instances a policy explicitly governs are ever considered.

This is the ephemeral-box counterpart to the other kill paths:
  - poller.py              stops runaway spend from a *running job*.
  - the intent/actual path kills a *job* that overran its declared budget.
  - teardown.py            frees a *box* that was simply left running too long.

Teardown reuses the AWS provider (providers/aws.py) for the actual action via
the provider registry, so it inherits the provider's DRY_RUN handling, its
Secrets-Manager-backed boto3 session, and its stop-vs-terminate semantics. It
applies the SAME protection gate as ``intent_kill.kill_intent``: a box is
never torn down when its logical project is ``SELF_PROJECT_ID``, is
allowlisted (env ``ALLOWLIST`` or the registry), or when the instance id is
in the policy's own ``allowlist_instances``.

Policies live in a YAML file (``TEARDOWN_POLICY_FILE``, default
``config/teardown.yaml``) — see ``config/teardown.example.yaml``. Storing the
tag filter + TTL as config rather than hardcoding them follows the CLAUDE.md
"prefer stored data files" rule.

Environment variables:
  DRY_RUN               "true" => discover and log only; no stop/terminate is
                        executed (default "true"). Honored by the AWS provider
                        as well, so the observe-only path is enforced twice.
  TEARDOWN_POLICY_FILE  Path to the policy YAML (default config/teardown.yaml).

This module is NEW local feature work, not part of the frozen maintenance-mode
snapshot (see docs/convergence.md). It is wired into main.py via
teardown_routes.py with a single blueprint registration.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from paths import resolve as _resolve_path

log = logging.getLogger("killswitch.teardown")

# Safe default: "stop" is reversible and keeps EBS at the lower storage rate.
# A policy opts into "terminate" explicitly when the box is disposable.
_DEFAULT_ACTION = "stop"
_VALID_ACTIONS = ("stop", "terminate")

# Instance states worth discovering. "shutting-down" and "terminated" are
# already on their way out, so there is nothing to tear down.
_ACTIVE_STATES = ("pending", "running", "stopping", "stopped")

TEARDOWN_POLICY_FILE = _resolve_path(
    os.environ.get("TEARDOWN_POLICY_FILE", "config/teardown.yaml")
)


def _dry_run() -> bool:
    # Read live (not cached at import) so tests and runtime env changes apply,
    # matching providers/aws.py._dry_run().
    return os.environ.get("DRY_RUN", "true").lower() == "true"


# ---------------------------------------------------------------------------
# Policy model
# ---------------------------------------------------------------------------


@dataclass
class TeardownPolicy:
    """One teardown policy: a tag-scoped set of boxes plus a TTL + action."""

    name: str
    project_id: str = ""
    cloud: str = "aws"
    region: str = "us-east-1"
    tag_filters: dict[str, str] = field(default_factory=dict)
    ttl_hours: float = 0.0
    action: str = _DEFAULT_ACTION
    enabled: bool = True
    allowlist_instances: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TeardownPolicy":
        action = str(d.get("action", _DEFAULT_ACTION)).strip().lower() or _DEFAULT_ACTION
        return cls(
            name=str(d.get("name", "")),
            project_id=str(d.get("project_id", "")),
            cloud=str(d.get("cloud", "aws")),
            region=str(d.get("region", "us-east-1")),
            tag_filters=dict(d.get("tag_filters") or {}),
            ttl_hours=float(d.get("ttl_hours", 0) or 0),
            action=action,
            enabled=bool(d.get("enabled", True)),
            allowlist_instances=list(d.get("allowlist_instances") or []),
        )

    def is_valid(self) -> tuple[bool, str]:
        """A policy must be well-formed before it can select anything.

        Returns (ok, reason). An invalid policy is skipped, never applied, so
        a typo cannot widen the blast radius (e.g. an empty tag filter would
        otherwise match every box in the account).
        """
        if not self.name:
            return False, "missing name"
        if self.cloud != "aws":
            return False, f"unsupported cloud: {self.cloud!r}"
        if not self.tag_filters:
            return False, "empty tag_filters (would match everything)"
        if self.ttl_hours <= 0:
            return False, "ttl_hours <= 0 (policy disabled)"
        if self.action not in _VALID_ACTIONS:
            return False, f"invalid action: {self.action!r}"
        return True, ""


# ---------------------------------------------------------------------------
# Policy loading
# ---------------------------------------------------------------------------


def load_policies() -> list[TeardownPolicy]:
    """Load enabled, valid teardown policies from the YAML file.

    A missing file yields an empty list (teardown does nothing). Parse or
    validation errors are logged and the offending policy is skipped — never
    fail silently, and never apply a malformed policy.
    """
    if not os.path.exists(TEARDOWN_POLICY_FILE):
        log.info(json.dumps({
            "event": "teardown_no_policy_file",
            "path": TEARDOWN_POLICY_FILE,
        }))
        return []

    try:
        import yaml

        with open(TEARDOWN_POLICY_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception as exc:
        log.error(json.dumps({
            "event": "teardown_policy_load_error",
            "path": TEARDOWN_POLICY_FILE,
            "error": str(exc)[:200],
        }))
        return []

    policies: list[TeardownPolicy] = []
    for raw in data.get("policies", []):
        policy = TeardownPolicy.from_dict(raw)
        if not policy.enabled:
            log.info(json.dumps({"event": "teardown_policy_disabled", "policy": policy.name}))
            continue
        ok, why = policy.is_valid()
        if not ok:
            log.warning(json.dumps({
                "event": "teardown_policy_invalid",
                "policy": policy.name or "<unnamed>",
                "reason": why,
            }))
            continue
        policies.append(policy)
    return policies


# ---------------------------------------------------------------------------
# Discovery — read-only EC2 DescribeInstances by tag
# ---------------------------------------------------------------------------


def _normalize_instance(raw: dict[str, Any], region: str) -> dict[str, Any]:
    """Flatten a boto3 Instance dict into the shape the rest of the module uses."""
    tags = {t.get("Key", ""): t.get("Value", "") for t in (raw.get("Tags") or [])}
    return {
        "instance_id": raw.get("InstanceId", ""),
        "state": ((raw.get("State") or {}).get("Name", "")),
        "launch_time": raw.get("LaunchTime"),
        "tags": tags,
        "region": region,
    }


def discover_instances(policy: TeardownPolicy, now: datetime | None = None) -> list[dict[str, Any]]:
    """Return the governed instances for a policy via EC2 DescribeInstances.

    Read-only: DescribeInstances never mutates anything, so it runs even under
    DRY_RUN (the whole point of DRY_RUN is to observe). On any error the error
    is logged and an empty list is returned — a discovery failure must not
    silently look like "nothing to tear down" without a log line.
    """
    filters = [
        {"Name": f"tag:{k}", "Values": [v]} for k, v in policy.tag_filters.items()
    ]
    filters.append({"Name": "instance-state-name", "Values": list(_ACTIVE_STATES)})

    try:
        import aws_session

        client = aws_session.get_client("ec2", region=policy.region)
        resp = client.describe_instances(Filters=filters)
    except Exception as exc:
        log.error(json.dumps({
            "event": "teardown_discover_error",
            "policy": policy.name,
            "region": policy.region,
            "error": str(exc)[:200],
        }))
        try:
            import aws_session as _s
            if _s.is_auth_error(exc):
                _s.invalidate_session()
        except Exception:
            pass
        return []

    instances: list[dict[str, Any]] = []
    for reservation in resp.get("Reservations", []):
        for raw in reservation.get("Instances", []):
            instances.append(_normalize_instance(raw, policy.region))
    return instances


# ---------------------------------------------------------------------------
# Evaluation — TTL selection
# ---------------------------------------------------------------------------


def instance_age_seconds(instance: dict[str, Any], now: datetime | None = None) -> float | None:
    """Age of an instance from its LaunchTime, in seconds. None if unknown."""
    launch = instance.get("launch_time")
    if launch is None:
        return None
    if launch.tzinfo is None:
        launch = launch.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (now - launch).total_seconds()


def evaluate_instance(
    instance: dict[str, Any], policy: TeardownPolicy, now: datetime | None = None
) -> dict[str, Any] | None:
    """Decide whether one instance should be torn down (TTL rule).

    Returns a decision dict when the box is expired, otherwise None. A box
    that is already stopped is not re-stopped (nothing to do); it is still a
    candidate for a terminate policy, which frees its EBS.
    """
    age = instance_age_seconds(instance, now)
    if age is None:
        log.warning(json.dumps({
            "event": "teardown_no_launch_time",
            "policy": policy.name,
            "instance": instance.get("instance_id", ""),
        }))
        return None

    ttl_seconds = policy.ttl_hours * 3600.0
    if age <= ttl_seconds:
        return None  # fresh — keep it

    # Already-stopped box under a "stop" policy: nothing left to do.
    if policy.action == "stop" and instance.get("state") == "stopped":
        return None

    return {
        "rule": "ttl_exceeded",
        "instance_id": instance.get("instance_id", ""),
        "age_hours": round(age / 3600.0, 2),
        "ttl_hours": policy.ttl_hours,
        "state": instance.get("state", ""),
    }


# ---------------------------------------------------------------------------
# Protection gate — same rule as intent_kill.kill_intent
# ---------------------------------------------------------------------------


def _is_protected(policy: TeardownPolicy, instance: dict[str, Any]) -> tuple[bool, str]:
    """True if this box must never be torn down. Returns (protected, reason)."""
    instance_id = instance.get("instance_id", "")

    # Per-policy instance allowlist.
    if instance_id in policy.allowlist_instances:
        return True, "instance_allowlisted"

    # Logical project: the policy's project_id, falling back to the box's
    # own `project` tag so an untagged-in-policy box is still gated.
    project_id = policy.project_id or instance.get("tags", {}).get("project", "")

    # Deferred import: main imports teardown_routes which imports this module.
    # Same pattern as intent_kill.kill_intent.
    import main

    if project_id and main.SELF_PROJECT_ID and project_id == main.SELF_PROJECT_ID:
        return True, "self_project"
    if project_id and main.is_project_protected(project_id):
        return True, "project_allowlisted"
    return False, ""


# ---------------------------------------------------------------------------
# Teardown execution
# ---------------------------------------------------------------------------


def teardown_instance(
    instance: dict[str, Any],
    policy: TeardownPolicy,
    decision: dict[str, Any],
    kill_fn: Callable[[dict[str, Any], str], Any],
    reason: str = "teardown_ttl",
) -> dict[str, Any]:
    """Tear down one selected instance via the provider kill path.

    Applies the protection gate first, then routes an "ec2" kill descriptor
    through ``kill_fn`` (defaults to the provider registry at the poll level).
    The provider honors DRY_RUN. Every outcome — skip, success, failure,
    exception — is logged and returned; nothing is swallowed.
    """
    instance_id = instance.get("instance_id", "")
    project_id = policy.project_id or instance.get("tags", {}).get("project", "")
    record: dict[str, Any] = {
        "policy": policy.name,
        "instance_id": instance_id,
        "region": policy.region,
        "project_id": project_id,
        "action": policy.action,
        "reason": reason,
        "age_hours": decision.get("age_hours"),
        "ttl_hours": policy.ttl_hours,
        "dry_run": _dry_run(),
    }

    protected, why = _is_protected(policy, instance)
    if protected:
        level = log.critical if why == "self_project" else log.warning
        level(json.dumps({
            "event": "teardown_protected_skip",
            "skip_reason": why,
            **{k: record[k] for k in ("policy", "instance_id", "region", "project_id")},
        }))
        record.update({"skipped": True, "skip_reason": why, "killed": False})
        return record

    log.info(json.dumps({"event": "teardown_selected", **{
        k: record[k] for k in ("policy", "instance_id", "region", "project_id",
                               "action", "age_hours", "ttl_hours", "dry_run")}}))

    descriptor = {
        "type": "ec2",
        "instance_id": instance_id,
        "region": policy.region,
        "action": policy.action,
        "job_id": instance_id,
        "project_id": project_id,
    }

    try:
        result = kill_fn(descriptor, reason)
    except Exception as exc:
        # A provider should return KillResult(killed=False, ...) rather than
        # raise, but an unexpected raise must still be surfaced, not swallowed.
        log.error(json.dumps({
            "event": "teardown_action_error",
            "instance_id": instance_id,
            "region": policy.region,
            "error": str(exc)[:200],
        }))
        record.update({"killed": False, "error": str(exc)[:200]})
        return record

    record.update({
        "killed": bool(getattr(result, "killed", False)),
        "detail": getattr(result, "detail", ""),
        "error": getattr(result, "error", ""),
    })

    if record["killed"]:
        log.info(json.dumps({"event": "teardown_action", **{
            k: record[k] for k in ("policy", "instance_id", "region", "action",
                                   "detail", "dry_run")}}))
    else:
        # Surface the failure loudly — a box that should have been torn down
        # is still running (and still billing).
        log.error(json.dumps({"event": "teardown_action_failed", **{
            k: record[k] for k in ("policy", "instance_id", "region", "action",
                                   "error")}}))
    return record


# ---------------------------------------------------------------------------
# Poll entry point — Cloud-Scheduler-friendly
# ---------------------------------------------------------------------------


def poll_teardown(
    kill_fn: Callable[[dict[str, Any], str], Any] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Evaluate every policy and tear down every expired, unprotected box.

    ``kill_fn`` is injected (defaulting to the provider registry) so tests can
    pass a fake without boto3 — the same pattern poller.poll_all_accounts uses
    for ``execute_killswitch``. Returns one record per box acted on or skipped.
    """
    if kill_fn is None:
        from providers import registry as provider_registry
        kill_fn = provider_registry.kill_job

    now = now or datetime.now(timezone.utc)
    policies = load_policies()
    log.info(json.dumps({
        "event": "teardown_poll_start",
        "policies": len(policies),
        "dry_run": _dry_run(),
    }))

    results: list[dict[str, Any]] = []
    for policy in policies:
        instances = discover_instances(policy, now)
        expired = 0
        fresh = 0
        for instance in instances:
            decision = evaluate_instance(instance, policy, now)
            if decision is None:
                fresh += 1
                continue
            expired += 1
            results.append(teardown_instance(instance, policy, decision, kill_fn))

        log.info(json.dumps({
            "event": "teardown_policy_evaluated",
            "policy": policy.name,
            "discovered": len(instances),
            "expired": expired,
            "skipped_fresh": fresh,
        }))

    torn_down = sum(1 for r in results if r.get("killed"))
    log.info(json.dumps({
        "event": "teardown_poll_complete",
        "acted_on": len(results),
        "torn_down": torn_down,
        "dry_run": _dry_run(),
    }))
    return results
