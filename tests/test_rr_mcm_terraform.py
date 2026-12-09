"""RR-MCM-042 static characterization of terraform-as-documentation.

No terraform binary or cloud API is invoked. These assertions pin the
resource coverage promised by the approved ticket.
"""

from __future__ import annotations

from pathlib import Path

TF = Path(__file__).resolve().parents[1] / "terraform"


def _read(name: str) -> str:
    return (TF / name).read_text(encoding="utf-8")


def test_terraform_provisions_hub_service_pubsub_budgets_scheduler_iam_and_storage():
    cloud_run = _read("cloud_run.tf")
    pubsub = _read("pubsub.tf")
    budgets = _read("budgets.tf")
    scheduler = _read("scheduler.tf")
    iam = _read("iam.tf")
    storage = _read("storage.tf")

    assert 'resource "google_cloud_run_service" "killswitch"' in cloud_run
    assert 'name  = "PROJECT_ID"' in cloud_run
    assert 'name  = "USE_FIRESTORE"' in cloud_run

    assert 'resource "google_pubsub_topic" "budget_alerts"' in pubsub
    assert 'resource "google_pubsub_subscription" "killswitch_push"' in pubsub
    assert "google_cloud_run_service.killswitch.status[0].url" in pubsub

    assert 'resource "google_billing_budget" "monthly"' in budgets
    assert "google_pubsub_topic.budget_alerts.id" in budgets
    assert budgets.count("threshold_percent") >= 4
    assert "FORECASTED_SPEND" in budgets

    assert 'resource "google_cloud_scheduler_job" "poll_trigger"' in scheduler
    assert 'uri         = "${google_cloud_run_service.killswitch.status[0].url}/poll"' in scheduler
    assert 'resource "google_cloud_scheduler_job" "poll_intents_trigger"' in scheduler

    assert 'resource "google_service_account" "killswitch_runtime"' in iam
    assert 'resource "google_cloud_run_service_iam_member" "invoker"' in iam
    assert 'roles/run.invoker' in iam
    assert 'roles/bigquery.dataViewer' in iam

    assert 'resource "google_bigquery_dataset" "billing_export"' in storage
    assert 'resource "google_firestore_database" "registry"' in storage
    assert 'resource "google_firestore_document" "account_registry_seed"' in storage
