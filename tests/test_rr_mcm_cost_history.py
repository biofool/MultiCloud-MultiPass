"""RR-MCM-034 characterization tests for local cost history."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from cloud_management_client import LocalCostHistory, expected_cost_from_list


def test_expected_cost_from_list_applies_headroom_and_zero_guards():
    assert expected_cost_from_list(0.005, 100) == 0.6
    assert expected_cost_from_list(0.005, 100, headroom=1.0) == 0.5
    assert expected_cost_from_list(0.005, 0) == 0.0
    assert expected_cost_from_list(-1, 100) == 0.0


def test_cost_history_records_actuals_and_suggests_expected_cost(tmp_path):
    path = tmp_path / "history.json"
    hist = LocalCostHistory(str(path))
    hist.record("google", "places", calls=10, cost_usd=0.20)
    hist.record("google", "places", calls=30, cost_usd=0.90)

    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data["records"]["google::places"]
    assert len(entries) == 2
    assert entries[0]["unit_cost_usd"] == 0.02

    # Weighted local average: 1.10 / 40 * 20 expected calls.
    assert hist.get_unit_cost("google", "places") == 0.0275
    assert hist.suggest_expected_cost("google", "places", 20) == 0.55


def test_hub_expected_cost_wins_over_local_observation(tmp_path):
    hist = LocalCostHistory(str(tmp_path / "history.json"))
    hist.record("google", "places", calls=10, cost_usd=1.0)
    hist.update_hub_expected(
        provider="google",
        api="",
        unit_cost_usd=0.04,
        calibration_delta=-0.005,
        updated_at="2026-12-09T00:00:00Z",
    )

    # Hub keys are provider-level; calibration delta adjusts the unit cost.
    assert hist.suggest_expected_cost("google", "places", 100) == 3.5


def test_price_change_detection_surfaces_direction_and_percent(tmp_path):
    hist = LocalCostHistory(str(tmp_path / "history.json"), price_change_threshold=0.15)
    base = datetime.now(UTC) - timedelta(days=1)
    # Four samples are required. With len=4 the first three are baseline
    # and the last one is the recent sample.
    for idx, unit in enumerate((0.010, 0.010, 0.010, 0.020)):
        hist.record(
            "google",
            "geocode",
            calls=100,
            cost_usd=unit * 100,
            timestamp=(base + timedelta(minutes=idx)).isoformat(),
        )

    changes = hist.detect_price_changes()
    assert len(changes) == 1
    change = changes[0]
    assert change.provider == "google"
    assert change.api == "geocode"
    assert change.direction == "up"
    assert change.pct == 100.0
    assert change.sample_count == 4
