"""RR-MCM-038 characterization tests for scripts/deploy.sh.

The deploy script is executed with mock `gcloud`/`bq` binaries first in
PATH. No cloud API is called.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "scripts" / "deploy.sh"


def _mock_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    mockbin = tmp_path / "bin"
    mockbin.mkdir()
    log_path = tmp_path / "commands.log"
    gcloud = mockbin / "gcloud"
    gcloud.write_text(f"""#!/usr/bin/env bash
echo "gcloud $*" >> {log_path}
if [[ "${{1:-}}" == "run" && "${{2:-}}" == "services" && "${{3:-}}" == "describe" ]]; then
  echo "https://run.example"
fi
exit 0
""", encoding="utf-8")
    gcloud.chmod(0o755)
    bq = mockbin / "bq"
    bq.write_text(f"""#!/usr/bin/env bash
echo "bq $*" >> {log_path}
exit 0
""", encoding="utf-8")
    bq.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{mockbin}:{os.environ.get('PATH', '')}"
    return env, log_path


def test_deploy_skip_audit_builds_image_and_deploys_cloud_run(tmp_path):
    env, log_path = _mock_env(tmp_path)
    proc = subprocess.run([
        "bash", str(DEPLOY), "-d", "-v", "--skip-audit", "proj-test", "01AB-23CD-EF45", "us-east1",
    ], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = log_path.read_text(encoding="utf-8")
    assert "gcloud builds submit --tag us-east1-docker.pkg.dev/proj-test/cloud-billing/killswitch:latest --project=proj-test" in log
    assert "gcloud run deploy cost-killswitch" in log
    deploy_line = next(line for line in log.splitlines() if line.startswith("gcloud run deploy "))
    assert "--image=us-east1-docker.pkg.dev/proj-test/cloud-billing/killswitch:latest" in deploy_line
    assert "--service-account=killswitch-rt@proj-test.iam.gserviceaccount.com" in deploy_line
    assert "--set-env-vars=DRY_RUN=true" in deploy_line
    assert "PROJECT_ID=proj-test" in deploy_line
    assert "--allow-unauthenticated" not in deploy_line
    assert "gcloud pubsub subscriptions create killswitch-push" in log
    assert (tmp_path / ".deploy-audit-skip.log").exists()
    assert "Deployment complete" in proc.stdout


def test_deploy_dependency_audit_failure_blocks_before_cloud_commands(tmp_path):
    env, log_path = _mock_env(tmp_path)
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    audit = scripts_dir / "audit-deps.sh"
    audit.write_text("#!/usr/bin/env bash\necho audit-failed >&2\nexit 1\n", encoding="utf-8")
    audit.chmod(0o755)

    proc = subprocess.run([
        "bash", str(DEPLOY), "proj-test", "01AB-23CD-EF45",
    ], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)

    assert proc.returncode == 1
    assert "DEPLOY BLOCKED" in proc.stderr
    assert not log_path.exists()
