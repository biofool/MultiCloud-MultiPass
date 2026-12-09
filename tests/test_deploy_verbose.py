"""Tests for scripts/deploy.sh verbose flag wiring.

Runs the script end-to-end with stubbed gcloud/bq binaries on PATH.
"""

import os
import subprocess

# --- deploy.sh: -v verbose flag is wired ----------------------------------

def _run_deploy(tmp_path, extra_args):
    """Run deploy.sh with stubbed gcloud/bq so it executes end-to-end locally."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("gcloud", "bq"):
        stub = bin_dir / tool
        stub.write_text("#!/usr/bin/env bash\nexit 0\n")
        stub.chmod(0o755)
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "scripts", "deploy.sh")
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    return subprocess.run(
        ["bash", script, "--skip-audit"] + extra_args + ["test-proj", "01AB-23CD-EF45"],
        capture_output=True, text=True, env=env, cwd=tmp_path,
    )


def test_deploy_verbose_prints_command_details(tmp_path):
    result = _run_deploy(tmp_path, ["-v"])
    assert result.returncode == 0, result.stderr[-500:]
    assert "[VERBOSE]" in result.stderr
    assert "gcloud run deploy" in result.stderr
    assert "test-proj" in result.stderr


def test_deploy_without_verbose_is_quiet(tmp_path):
    result = _run_deploy(tmp_path, [])
    assert result.returncode == 0, result.stderr[-500:]
    assert "[VERBOSE]" not in result.stderr
