"""RR-MCM-039 characterization tests for scripts/scan_secrets.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _scanner():
    path = ROOT / "scripts" / "scan_secrets.py"
    spec = importlib.util.spec_from_file_location("scan_secrets_rr", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_scan_content_detects_live_key_and_skips_placeholders():
    scanner = _scanner()
    live_key = "AIza" + ("A" * 35)
    content = f"GOOGLE_API_KEY={live_key}\nOTHER_KEY=changeme\n"

    findings = scanner.scan_content(content, Path("example.env"))
    assert len(findings) == 1
    assert findings[0]["pattern_name"] == "google_api_key"
    assert findings[0]["line_number"] == 1
    assert live_key not in findings[0]["line_redacted"]
    assert "match_fingerprint" in findings[0]
    assert "match_text" not in findings[0]


def test_scan_clean_tracked_tree_writes_audit(tmp_path):
    """RR-MCM-039 AC1: a non-dry-run scan writes an audit artifact even
    when the result is clean."""
    scanner_path = ROOT / "scripts" / "scan_secrets.py"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "clean.txt").write_text("TOKEN=changeme\n", encoding="utf-8")
    subprocess.run(["git", "add", "clean.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run([
        "git", "-c", "user.name=RR Test", "-c", "user.email=rr@example.invalid",
        "commit", "-m", "baseline",
    ], cwd=tmp_path, check=True, capture_output=True)

    proc = subprocess.run([
        sys.executable, str(scanner_path),
        "--repo-root", str(tmp_path), "--audit-dir", "audit",
    ], cwd=tmp_path, capture_output=True, text=True, timeout=30)

    assert proc.returncode == 0
    audits = list((tmp_path / "audit").glob("secret_scan_*.json"))
    assert len(audits) == 1
    report = json.loads(audits[0].read_text(encoding="utf-8"))
    assert report["secrets_found"] == 0
    assert report["files_scanned"] == 1


def test_scan_secrets_staged_mode_writes_redacted_audit(tmp_path):
    scanner_path = ROOT / "scripts" / "scan_secrets.py"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    tracked = tmp_path / "settings.txt"
    tracked.write_text("TOKEN=changeme\n", encoding="utf-8")
    subprocess.run(["git", "add", "settings.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run([
        "git", "-c", "user.name=RR Test", "-c", "user.email=rr@example.invalid",
        "commit", "-m", "baseline",
    ], cwd=tmp_path, check=True, capture_output=True)

    live_key = "AIza" + ("B" * 35)
    tracked.write_text(f"GOOGLE_API_KEY={live_key}\n", encoding="utf-8")
    subprocess.run(["git", "add", "settings.txt"], cwd=tmp_path, check=True, capture_output=True)

    proc = subprocess.run([
        sys.executable, str(scanner_path), "--staged-only",
        "--repo-root", str(tmp_path), "--audit-dir", "audit",
    ], cwd=tmp_path, capture_output=True, text=True, timeout=30)

    assert proc.returncode == 1
    assert live_key not in proc.stdout
    assert live_key not in proc.stderr
    audits = list((tmp_path / "audit").glob("secret_scan_*.json"))
    assert len(audits) == 1
    report = json.loads(audits[0].read_text(encoding="utf-8"))
    assert report["secrets_found"] == 1
    assert report["files_with_secrets"] == 1
    assert live_key not in audits[0].read_text(encoding="utf-8")
