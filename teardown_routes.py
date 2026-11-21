"""Teardown Blueprint: POST /poll-teardown.

Exposes the automatic AWS box teardown poll (teardown.py) as a
Cloud-Scheduler-friendly route, consistent with the /poll, /poll-intents,
and /reconcile routes in admin_routes.py.

This is NEW local feature work, not part of the frozen maintenance-mode
snapshot (see docs/convergence.md). It is registered on ``main.app`` with a
single ``register_blueprint`` call — the only, minimal, hook into the frozen
``main.py``.

Auth: like the admin routes, this carries no in-app token check and does not
need one — the Cloud Run service is deployed private (terraform/iam.tf), so
only the OIDC-authenticated Cloud Scheduler service account can invoke it. An
unauthenticated caller is rejected by Cloud Run before this code runs. See
admin_routes.py's module docstring for the full rationale.
"""

from __future__ import annotations

import json

import flask

import main  # qualified access for live config (DRY_RUN) — same as admin_routes

bp = flask.Blueprint("teardown", __name__)


@bp.route("/poll-teardown", methods=["POST"])
def handle_poll_teardown():
    """Invoked by Cloud Scheduler — tear down AWS boxes past their TTL.

    Discovers governed boxes by tag, selects the ones older than their
    policy's TTL, and stops/terminates them via the AWS provider. Honors
    DRY_RUN (observe-and-log only) and the same protection gate as
    kill_intent. See teardown.py for the policy model and rules.
    """
    import teardown

    results = teardown.poll_teardown()
    torn_down = sum(1 for r in results if r.get("killed"))
    skipped = sum(1 for r in results if r.get("skipped"))
    return (
        json.dumps({
            "checked": True,
            "acted_on": len(results),
            "torn_down": torn_down,
            "skipped_protected": skipped,
            "results": results,
            "dry_run": teardown._dry_run(),
        }),
        200,
        {"Content-Type": "application/json"},
    )
