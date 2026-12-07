#!/usr/bin/env bash
# starter-script-version: 2026.12.08 — canonical copy lives in biofool/starter/scripts/; sync, never edit vendored copies.
# audit-deps.sh — dependency vulnerability audit across committed lockfiles.
#
# Shared auditor for the SCA deploy-gating pattern (see AGENTS.md,
# "Dependency vulnerability gating"). Used by:
#   - .github/workflows/dependency-audit.yml  (scheduled layer 2 audit)
#   - deploy preflight in sync.sh / deploy.sh (layer 3):
#         ./scripts/audit-deps.sh || exit 1
#   - optionally as a pull_request check where dependency-review-action is
#     unavailable (private repos without GitHub Advanced Security)
#
# Behavior:
#   - Detects committed lockfiles/manifests per ecosystem and runs the
#     ecosystem auditor. Exits non-zero if ANY auditor reports findings.
#   - FAILS CLOSED: if a lockfile exists but its auditor is not installed,
#     prints a loud warning and exits non-zero — an unaudited deploy is an
#     ungated deploy. Deploy-script escape hatches (--skip-audit) belong in
#     the deploy script and must warn loudly + log.
#   - npm gates at severity >= high natively (--audit-level=high). Most other
#     ecosystem auditors report all severities — stricter than required.
#   - Skips node_modules/, vendor/, .venv/, and data/audit/ (fix-script audit
#     artifacts — never source manifests).
#
# Exceptions live in `vulnerability-allowlist.json` at the repo root — a dated
# allowlist with an issue link per entry:
#   {"entries": [
#     {"id": "GHSA-…", "package": "braces", "ecosystem": "npm",
#      "reason": "no patched release; build-time dep only",
#      "issue": "owner/repo#123", "expires": "YYYY-MM-DD"}]}
# Honored by the npm auditor (leaf advisories filtered via `npm audit --json`)
# and pip-audit (native --ignore-vuln). Other ecosystems do not yet support
# exceptions — an unfixable finding there blocks until the auditor gains an
# ignore mechanism. Expired entries are ignored with a loud warning.
# Never suppress findings by editing this script.
set -uo pipefail

cd "$(git rev-parse --show-toplevel 2>/dev/null)" || cd "$(dirname "$0")/.."

status=0   # 1 = findings or unaudited manifest
found=0    # 1 = at least one manifest/lockfile detected

shopt -s globstar nullglob

have() { command -v "$1" >/dev/null 2>&1; }

missing() { # missing <tool> <manifest> <install-hint>
  echo "!! AUDIT GAP: '$2' present but '$1' is not installed — cannot audit."
  echo "   Failing closed. Install: $3"
  status=1
  found=1
}

section() { echo; echo "=== $1 ==="; }

# ---------- allowlist ----------
# Loads active (unexpired) exception ids into ALLOWLIST_IDS (space-separated).
ALLOWLIST_IDS=""
if [ -f vulnerability-allowlist.json ]; then
  if have python3; then
    # Issue #3 / AF#126: never eval generated text. Python prints only the
    # active ids (charset-validated) on stdout; warnings go to stderr. An
    # unreadable allowlist fails closed rather than silently granting nothing.
    _allowlist_ids=$(python3 - <<'PY'
import datetime, json, re, sys
try:
    with open("vulnerability-allowlist.json", encoding="utf-8") as f:
        entries = json.load(f).get("entries", [])
except Exception as e:
    print("!! vulnerability-allowlist.json is invalid JSON: %s" % e, file=sys.stderr)
    raise SystemExit(1)
today = datetime.date.today().isoformat()
active = []
for e in entries:
    if not isinstance(e, dict):
        continue
    advisory_id = e.get("id", "")
    if not isinstance(advisory_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]+", advisory_id):
        print("!! allowlist entry id %r is not a valid advisory id — ignored" % (advisory_id,), file=sys.stderr)
        continue
    if e.get("expires") and e["expires"] < today:
        print("!! allowlist entry %s is EXPIRED — ignored (renew the issue or fix the dep)" % advisory_id, file=sys.stderr)
    else:
        active.append(advisory_id)
print(" ".join(active))
PY
)
    if [ $? -eq 0 ]; then
      ALLOWLIST_IDS=$_allowlist_ids
    else
      echo "!! vulnerability-allowlist.json could not be read — refusing to trust its exceptions."
      status=1
    fi
  else
    echo "!! vulnerability-allowlist.json present but python3 unavailable — allowlist ignored."
  fi
fi

# npm_json_audit <dir>: runs `npm audit --json` and fails only on leaf
# advisories (severity >= high, matching --audit-level=high) NOT in the
# allowlist. Parent packages flagged purely through an allowlisted leaf carry
# no advisory object of their own, so leaf-only filtering is sound.
# Requires node (implied by npm).
npm_json_audit() {
  local dir="$1" tmp rc
  tmp=$(mktemp)
  (cd "$dir" && npm audit --audit-level=high --json >"$tmp" 2>/dev/null || true)
  ALLOWLIST="$ALLOWLIST_IDS" node - "$tmp" <<'JS'
const fs = require("fs");
const al = new Set((process.env.ALLOWLIST || "").split(" ").filter(Boolean));
let d; try { d = JSON.parse(fs.readFileSync(process.argv[2], "utf8")); }
catch { console.log("npm audit produced no JSON — cannot verify findings"); process.exit(1); }
// Fail closed (AF#126): an error object (registry unreachable) must not read as "all allowlisted".
if (d.error || !d.vulnerabilities || typeof d.vulnerabilities !== "object") {
  console.log("npm audit did not report vulnerabilities (" + ((d.error && (d.error.summary || d.error.code)) || "no 'vulnerabilities' key") + ") — cannot verify findings");
  process.exit(1);
}
const bad = new Set();
const gated = new Set(["high", "critical"]);
for (const [name, v] of Object.entries(d.vulnerabilities || {}))
  for (const via of v.via || [])
    if (typeof via === "object" && via.url && gated.has(via.severity)) {
      const id = via.url.split("/").pop();
      if (!al.has(id)) bad.add(`${id} [${via.severity}] ${via.title || name}`);
    }
if (bad.size) { console.log("Non-allowlisted advisories:"); [...bad].forEach(b => console.log("  " + b)); process.exit(1); }
console.log("npm audit: findings, if any, are covered by vulnerability-allowlist.json");
JS
  rc=$?
  rm -f "$tmp"
  return "$rc"
}

# ---------- npm / pnpm / yarn ----------
for lock in **/package-lock.json; do
  case "$lock" in */node_modules/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "npm audit: $lock"
  found=1
  if have npm; then
    if [ -n "$ALLOWLIST_IDS" ]; then
      npm_json_audit "$(dirname "$lock")" || status=1
    else
      (cd "$(dirname "$lock")" && npm audit --audit-level=high) || status=1
    fi
  else
    missing npm "$lock" "install Node.js/npm"
  fi
done

for lock in **/pnpm-lock.yaml; do
  case "$lock" in */node_modules/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "pnpm audit: $lock"
  found=1
  if have pnpm; then
    (cd "$(dirname "$lock")" && pnpm audit) || status=1   # no severity flag — fails on any finding
  else
    missing pnpm "$lock" "npm i -g pnpm"
  fi
done

for lock in **/yarn.lock; do
  case "$lock" in */node_modules/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "yarn audit: $lock"
  found=1
  if have yarn; then
    (cd "$(dirname "$lock")" && {
      if [ "$(yarn --version | cut -d. -f1)" -ge 2 ] 2>/dev/null; then
        yarn npm audit --severity high
      else
        yarn audit --level high
      fi
    }) || status=1
  else
    missing yarn "$lock" "npm i -g yarn / corepack enable"
  fi
done

# ---------- internal packages: dependency-confusion guard ----------
# A package vendored under packages/<dir>/ (its pyproject name) or listed in
# .internal-packages (one name per line) must install from its local path.
# A bare requirement (`name`, `name==1.0`) resolves from a public index,
# where anyone can register the name. This guard makes claiming internal
# names on PyPI unnecessary (biofool/starter#32).
if have python3; then
  python3 - <<'PY' || status=1
import re
import sys
from pathlib import Path

SKIP = {"node_modules", "vendor", ".venv", ".git"}
norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()
internal = set()
for pp in Path("packages").glob("*/pyproject.toml"):
    m = re.search(r'(?m)^name\s*=\s*["\']([^"\']+)', pp.read_text(encoding="utf-8"))
    if m:
        internal.add(norm(m.group(1)))
lst = Path(".internal-packages")
if lst.exists():
    internal |= {norm(x.split("#")[0].strip()) for x in lst.read_text(encoding="utf-8").splitlines()
                 if x.split("#")[0].strip()}
if not internal:
    sys.exit(0)
bad = []
for req in sorted(Path(".").rglob("requirements*")):
    if req.suffix not in (".txt", ".lock") or SKIP & set(req.parts) or "data/audit" in req.as_posix():
        continue
    for n, line in enumerate(req.read_text(encoding="utf-8").splitlines(), 1):
        s = line.split(" #")[0].strip()
        if not s or s.startswith("#") or s.startswith(("-e ", "--editable")):
            continue
        if " @ " in s:
            url = s.split(" @ ", 1)[1].strip()
            if url.startswith(("file:", ".", "/")):
                continue
        m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", s)
        if m and norm(m.group(0)) in internal:
            bad.append(f"{req}:{n}: {s}")
print(f"\n=== internal packages ({len(internal)}) ===")
for b in bad:
    print(f"!! {b} — internal package by bare name; install it from its path (-e ./packages/...)")
sys.exit(1 if bad else 0)
PY
fi

# ---------- Python ----------
_ign=()
for _id in $ALLOWLIST_IDS; do _ign+=(--ignore-vuln "$_id"); done
for req in **/requirements*.txt; do
  case "$req" in */node_modules/*|*/.venv/*|*/venv/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "pip-audit: $req"
  found=1
  if have pip-audit; then
    pip-audit -r "$req" --skip-editable "${_ign[@]}" || status=1
  elif have pipx; then
    pipx run pip-audit -r "$req" --skip-editable "${_ign[@]}" || status=1
  else
    missing pip-audit "$req" "pipx install pip-audit  (or: pip install pip-audit)"
  fi
done

# requirements.lock is what the image actually installs (Dockerfile) — audit
# it pinned-exact (--no-deps: no resolution, every line is already ==), and
# fail if requirements.txt pins a package or version the lock disagrees with
# (the lock is what ships; an unscanned drift is a gap). Not --require-hashes:
# the lock carries an editable vendored package, which pip refuses to install
# in hash-checking mode, so the Dockerfile cannot use a hashed lock.
for lock in **/requirements.lock; do
  case "$lock" in */.venv/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "pip-audit: $lock (locked, pinned)"
  found=1
  _ign=()
  for _id in $ALLOWLIST_IDS; do _ign+=(--ignore-vuln "$_id"); done
  # The lock is resolved for the Docker image's interpreter, not the deploy
  # host's — pins like backports-zstd carry Requires-Python bounds that make
  # a hash-verified dry-run fail under a newer host python (issue #956).
  # Audit under the image's python (parsed from the Dockerfile FROM line)
  # when it is available; otherwise the host interpreter, which may fail on
  # version-bounded pins — install the matching python to fix that.
  _lock_py=""
  # Last python FROM = the runtime stage; allow a registry prefix
  # (mirror.gcr.io/library/python:3.12-slim) and a --platform= flag.
  _img_py=$(sed -n 's/^FROM[[:space:]]\{1,\}\(--platform=[^[:space:]]*[[:space:]]\{1,\}\)\{0,1\}\([^[:space:]]*\/\)\{0,1\}python:\([0-9]\{1,\}\.[0-9]\{1,\}\).*/\3/p' Dockerfile 2>/dev/null | tail -1)
  if [ -n "$_img_py" ] && command -v "python${_img_py}" >/dev/null 2>&1; then
    _lock_py="python${_img_py}"
  fi
  if [ -n "$_lock_py" ] && have pipx; then
    pipx run --python "$_lock_py" pip-audit -r "$lock" --no-deps --skip-editable "${_ign[@]}" || status=1
  elif [ -n "$_lock_py" ] && "$_lock_py" -m pip_audit --version >/dev/null 2>&1; then
    "$_lock_py" -m pip_audit -r "$lock" --no-deps --skip-editable "${_ign[@]}" || status=1
  elif have pip-audit; then
    if [ -n "$_img_py" ] && [ -z "$_lock_py" ]; then
      echo "!! python${_img_py} not on PATH — auditing $lock under host python; version-bounded pins may fail (issue #956)"
    elif [ -n "$_lock_py" ]; then
      echo "!! $_lock_py has neither pipx nor pip_audit — auditing $lock under host python (issue #956)"
    fi
    pip-audit -r "$lock" --no-deps --skip-editable "${_ign[@]}" || status=1
  elif have pipx; then
    pipx run pip-audit -r "$lock" --no-deps --skip-editable "${_ign[@]}" || status=1
  else
    missing pip-audit "$lock" "pipx install pip-audit  (or: pip install pip-audit)"
  fi

  dir=$(dirname "$lock")
  # Consistency check covers only the manifest the lock was compiled FROM —
  # requirements-dev/test manifests are not in the prod image (issue #956).
  for req in "$dir"/requirements.txt; do
    [ -f "$req" ] || continue
    if have python3; then
      python3 - "$req" "$lock" <<'PY' || status=1
import re, sys
req_path, lock_path = sys.argv[1], sys.argv[2]
def pins(path):
    out = {}
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.split("#", 1)[0].split("--hash", 1)[0].strip()
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
        if m:
            out[re.sub(r"[-_.]+", "-", m.group(1).lower())] = m.group(2)
    return out
reqs, locked = pins(req_path), pins(lock_path)
missing = sorted(set(reqs) - set(locked))
drift = sorted(p for p in set(reqs) & set(locked) if reqs[p] != locked[p])
if missing or drift:
    print("!! LOCK DRIFT: %s disagrees with %s:" % (req_path, lock_path))
    for p in missing:
        print("     %s==%s (absent from lock)" % (p, reqs[p]))
    for p in drift:
        print("     %s: requirements %s, lock %s" % (p, reqs[p], locked[p]))
    print("   Regenerate the lock (see its header) or fix the pin.")
    sys.exit(1)
print("lock consistency: %s matches every pin in %s" % (lock_path, req_path))
PY
    else
      echo "!! python3 unavailable — skipping lock consistency check for $req"
    fi
  done
done

for lock in **/uv.lock; do
  case "$lock" in */.venv/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "pip-audit via uv export: $lock"
  found=1
  if have uv && have pip-audit; then
    tmp=$(mktemp)
    # uv export includes "-e ." for the project itself — unhashable, not a
    # package-index dep; drop it before the audit.
    (cd "$(dirname "$lock")" && uv export --format requirements-txt --locked --no-dev -o "$tmp") \
      && sed -i '/^\s*-e /d' "$tmp" && pip-audit -r "$tmp" || status=1
    rm -f "$tmp"
  else
    missing "uv+pip-audit" "$lock" "pipx install uv pip-audit"
  fi
done

for lock in **/poetry.lock; do
  # requirements*.txt already cover the env — only warn when poetry.lock is
  # the sole Python manifest in its directory.
  dir=$(dirname "$lock")
  compgen -G "$dir/requirements*.txt" >/dev/null && continue
  [ -f "$dir/uv.lock" ] && continue
  section "poetry.lock: $lock"
  found=1
  # Poetry 2.x ships no `export` — it lives in poetry-plugin-export.
  if have poetry && have pip-audit && poetry export --help >/dev/null 2>&1; then
    tmp=$(mktemp)
    (cd "$dir" && poetry export -f requirements.txt --without-hashes -o "$tmp") \
      && sed -i '/^\s*-e /d' "$tmp" && pip-audit -r "$tmp" || status=1
    rm -f "$tmp"
  elif have osv-scanner; then
    osv-scanner scan --lockfile="$lock" || status=1
  else
    missing "poetry+export-plugin|osv-scanner" "$lock" \
      "poetry self add poetry-plugin-export, or install osv-scanner"
  fi
done

# ---------- PHP ----------
for lock in **/composer.lock; do
  case "$lock" in */vendor/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "composer audit: $lock"
  found=1
  if have composer; then
    (cd "$(dirname "$lock")" && composer audit) || status=1
  else
    missing composer "$lock" "install Composer 2.4+"
  fi
done

# composer.json without a committed lockfile cannot be audited — flag it.
for manifest in **/composer.json; do
  case "$manifest" in */vendor/*|data/audit/*|*/data/audit/*) continue ;; esac
  dir=$(dirname "$manifest")
  [ -f "$dir/composer.lock" ] && continue
  echo "!! AUDIT GAP: $manifest has no committed composer.lock — cannot audit."
  echo "   Commit composer.lock (never gitignore it) or exclude dev-only tooling."
  status=1
  found=1
done

# ---------- Rust ----------
for lock in **/Cargo.lock; do
  section "cargo audit: $lock"
  found=1
  if have cargo-audit || have cargo; then
    (cd "$(dirname "$lock")" && cargo audit) || status=1
  else
    missing cargo-audit "$lock" "cargo install cargo-audit"
  fi
done

# ---------- Go ----------
for mod in **/go.mod; do
  case "$mod" in */vendor/*|data/audit/*|*/data/audit/*) continue ;; esac
  section "govulncheck: $mod"
  found=1
  if have govulncheck; then
    (cd "$(dirname "$mod")" && govulncheck ./...) || status=1
  else
    missing govulncheck "$mod" "go install golang.org/x/vuln/cmd/govulncheck@latest"
  fi
done

# ---------- Ruby ----------
for lock in **/Gemfile.lock; do
  section "bundler-audit: $lock"
  found=1
  if have bundle-audit; then
    (cd "$(dirname "$lock")" && bundle-audit check --update) || status=1
  else
    missing bundle-audit "$lock" "gem install bundler-audit"
  fi
done

# ---------- Flutter/Dart ----------
for lock in **/pubspec.lock; do
  section "dart pub audit: $lock"
  found=1
  if have dart; then
    (cd "$(dirname "$lock")" && dart pub audit) || status=1   # dart >=3.x
  else
    missing dart "$lock" "install Dart/Flutter SDK"
  fi
done

# requirements.lock is what the image actually installs (Dockerfile) — audit
# it with hash verification, and fail if requirements.txt pins a package the
# lock does not contain (the lock is what ships; an unscanned drift is a gap).
for lock in **/requirements.lock; do
  case "$lock" in */.venv/*|data/audit/*|*/data/audit/*) continue ;; esac
  # Hash verification only applies to locks that carry hashes (pip-compile
  # --generate-hashes). A uv/pip-compile lock without --generate-hashes has
  # none — audit it plainly and flag the gap rather than fail spuriously.
  _rh=(--require-hashes)
  _lock_kind="locked, hash-verified"
  if ! grep -q '^\s*--hash=\|--hash=' "$lock"; then
    _rh=()
    _lock_kind="locked, no hashes"
    echo "!! $lock carries no hashes — auditing pins without hash verification (regenerate with --generate-hashes to close this gap)"
  fi
  section "pip-audit: $lock ($_lock_kind)"
  found=1
  _ign=()
  for _id in $ALLOWLIST_IDS; do _ign+=(--ignore-vuln "$_id"); done
  # The lock is resolved for the Docker image's interpreter, not the deploy
  # host's — pins like backports-zstd carry Requires-Python bounds that make
  # a hash-verified dry-run fail under a newer host python (issue #956).
  # Audit under the image's python (parsed from the Dockerfile FROM line)
  # when it is available; otherwise the host interpreter, which may fail on
  # version-bounded pins — install the matching python to fix that.
  _lock_py=""
  _img_py=$(sed -n 's/^FROM python:\([0-9]*\.[0-9]*\).*/\1/p' Dockerfile 2>/dev/null | head -1)
  if [ -n "$_img_py" ] && command -v "python${_img_py}" >/dev/null 2>&1; then
    _lock_py="python${_img_py}"
  fi
  # Editable/local-path lines (vendored packages under packages/)
  # have no hashable artifact — pip rejects them under --require-hashes and
  # --skip-editable does not rescue it. Audit a filtered copy; warn per line.
  _audit_lock="$lock"
  _audit_tmp=""
  if grep -Eq '^\s*(-e |[^#[:space:]]+ @ (file:|\.))' "$lock"; then
    _audit_lock=$(mktemp)
    _audit_tmp="$_audit_lock"
    grep -Ev '^\s*(-e |[^#[:space:]]+ @ (file:|\.))' "$lock" > "$_audit_lock"
    grep -E '^\s*(-e |[^#[:space:]]+ @ (file:|\.))' "$lock" | while IFS= read -r _line; do
      echo "!! $lock: skipping local/editable dep (unhashable, not on a package index): ${_line%% *}"
    done
  fi
  if [ -n "$_lock_py" ] && have pipx; then
    pipx run --python "$_lock_py" pip-audit -r "$_audit_lock" "${_rh[@]}" "${_ign[@]}" || status=1
  elif [ -n "$_lock_py" ] && "$_lock_py" -m pip_audit --version >/dev/null 2>&1; then
    "$_lock_py" -m pip_audit -r "$_audit_lock" "${_rh[@]}" "${_ign[@]}" || status=1
  elif have pip-audit; then
    [ -n "$_img_py" ] && [ -z "$_lock_py" ] && \
      echo "!! python${_img_py} not on PATH — auditing $lock under host python; version-bounded pins may fail (issue #956)"
    pip-audit -r "$_audit_lock" "${_rh[@]}" "${_ign[@]}" || status=1
  elif have pipx; then
    pipx run pip-audit -r "$_audit_lock" "${_rh[@]}" "${_ign[@]}" || status=1
  else
    missing pip-audit "$lock" "pipx install pip-audit  (or: pip install pip-audit)"
  fi
  [ -n "$_audit_tmp" ] && rm -f "$_audit_tmp"

  dir=$(dirname "$lock")
  # Consistency check covers only the manifest the lock was compiled FROM —
  # requirements-dev/test manifests are not in the prod image (issue #956).
  for req in "$dir"/requirements.txt; do
    [ -f "$req" ] || continue
    if have python3; then
      python3 - "$req" "$lock" <<'PY' || status=1
import re, sys
req_path, lock_path = sys.argv[1], sys.argv[2]
def pins(path):
    out = {}
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.split("#", 1)[0].split("--hash", 1)[0].strip()
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
        if m:
            out[re.sub(r"[-_.]+", "-", m.group(1).lower())] = m.group(2)
    return out
reqs, locked = pins(req_path), pins(lock_path)
missing = sorted(set(reqs) - set(locked))
if missing:
    print("!! LOCK DRIFT: %s pins packages absent from %s:" % (req_path, lock_path))
    for p in missing:
        print("     %s==%s" % (p, reqs[p]))
    print("   Regenerate the lock (pip-compile / pip install --require-hashes) or drop the pin.")
    sys.exit(1)
print("lock consistency: %s covers every pin in %s" % (lock_path, req_path))
PY
    else
      echo "!! python3 unavailable — skipping lock consistency check for $req"
    fi
  done
done

# ---------- Other ecosystems ----------
# Gradle: no lightweight local auditor — use GitHub dependency review
# (gradle dependency submission) or OWASP dependency-check. Flag presence.
for build in **/build.gradle **/build.gradle.kts; do
  case "$build" in */node_modules/*|*/.gradle/*|data/audit/*|*/data/audit/*) continue ;; esac
  echo "!! NOTE: $build — Gradle deps are not covered by this script."
  echo "   Configure gradle dependency submission + dependency-review-action,"
  echo "   or run OWASP dependency-check in CI."
  found=1
done

echo
if [ "$found" -eq 0 ]; then
  echo "No dependency manifests/lockfiles found — nothing to audit."
elif [ "$status" -ne 0 ]; then
  echo "DEPENDENCY AUDIT FAILED — findings reported or unaudited manifests above."
else
  echo "Dependency audit passed — no findings."
fi
exit "$status"
