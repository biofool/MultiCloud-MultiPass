# AGENTS.md — CloudManagement

## Rules for AI Agents

### Validation requests — do not change code

When the user asks to validate or check a conclusion, do NOT start changing
code or making edits. Investigate, verify the conclusion against the actual
state of the codebase/data, and report findings only. If the conclusion is
clearly invalid, state that and wait for instructions. Only make code changes
when the user explicitly asks for a fix or implementation.

### Never read secrets files

NEVER read, cat, print, or otherwise access `.env`, `.env.secrets`,
`.env.local`, `*.key`, `credentials*.json`, `service-account*.json`,
`.dvc/config.local`, DVC `credentialpath` files (e.g.
`~/.config/dvc/*.credentials`), `~/.aws/credentials`,
`~/.config/rclone/rclone.conf`, or any file containing API keys, tokens, or
passwords. If you need a credential value to complete a task, ask the user to
provide it directly or set it as an environment variable. Do not attempt to
discover secrets by reading files.

`.dvc/config.local` also holds non-secret settings (`cache.dir`), and in a
worktree it may be a symlink to the main checkout's file — so never `cat` it
to check the cache. Use `dvc cache dir`, `dvc config --local <one.key>` for a
non-secret key, or key names only:
`dvc config --local --list | sed -E 's/=.*/=<redacted>/'`
(biofool/story_graph#593: a `cat` of a worktree's symlinked
config.local printed an R2 key pair into a session transcript).

### Never commit or log secrets

Never commit credentials, private keys, tokens, or customer-identifying data
to git. Never log secrets to files, stdout, or dashboards. Treat scripts that
touch infrastructure as potentially production-impacting; prefer dry-run flags
and documented env vars. The root `.gitignore` excludes `.env`, `*.key`,
`*.pem`, `credentials.json`, and `cookies.txt` — keep those entries when
editing `.gitignore`.

### Don't trust, verify — adversarial checks before "done"

Post-edit lint hooks run automatically on every edited file
(`.claude/hooks/post_edit_lint.py` for Claude Code, the
`magic-compact-devin` plugin hook for Devin): ruff/py_compile, `php -l`,
`node --check`, `bash -n`/shellcheck, `json.tool`, gofmt, pyyaml. A hook
finding is a defect — fix it. Before reporting done: run the repo's own
gates, review the diff adversarially (callers, edge cases, leftovers,
secrets, silent catches), and name the command that proves the claim.
The `verify-change` skill encodes this gate.

### Automate the annoying stuff

A process explained more than once becomes a hook, a `scripts/` tool, or
a `.devin/skills/<name>/SKILL.md` — not repeated prompt text.

### Never fail silently

Every exception, auth failure, or unavailable dependency must be logged at
WARNING or ERROR level with a specific message. Silent `pass` or bare
`except: return` blocks are forbidden. If a subsystem degrades gracefully,
log *why* it was disabled and surface the status to the UI, dashboard, or
log file.

### Waiting on a job — never `pgrep -f` / `ps | grep`

`pgrep -f "<pattern>"` also matches the waiting shell, whose own command
line holds the pattern, so the loop never ends (2026-11-22: a
`while pgrep -f "pytest ..."` loop ran ~40 h and hung a second waiter).
Use, in this order:

1. The agent's own background-job notification (Claude Code:
   `run_in_background: true`). Do not poll.
2. A known PID: `cmd & pid=$!`, then `wait "$pid"` (same shell) or
   `timeout 1800 tail --pid="$pid" -f /dev/null` (any shell).
3. A job you did not start: find its PID once, confirm it with
   `ps -p PID -o args=`, then wait on that PID.
4. A done-marker the job writes (`cmd; echo $? > done.rc`). Never wait on
   "output file is not empty".
5. If a name match is unavoidable: `pgrep -x <process-name>` (name only,
   not arguments).

Every wait loop has a `timeout`. Put this rule in subagent prompts that
run long jobs.

### No backslash line continuations in shell commands

Write commands on a single line — backslash continuations break copy-paste.

### One-off fix scripts (workflow convention)

When building repair/fix scripts:

1. **Store scripts in `scripts/fix/`**
2. **Always support `--dry-run`**
3. **Write results to `data/audit/`** — JSON output with per-record details
4. **Support `--limit` and `--offset`** for testing on subsets

### Prefer stored data files over hardcoding

NEVER hardcode arrays or lookup tables with more than 15 items directly in
source files. Prefer reading from a JSON/YAML/TOML data file whenever
possible.

---

## Project-specific: CloudManagement

### Overview

Multi-cloud cost kill switch and intent/actual reporting hub. One hub
project watches every teammate's cloud project and can automatically stop
runaway spend. Sub-projects declare expected API usage before making calls
and report actuals after.

### Key files

- `main.py` — Cloud Run service entry point (poll, budget alerts, dashboard, inventory, intent/actual)
- `poller.py` — quota-based polling loop
- `registry.py` — monitored account registry (YAML or Firestore backend)
- `intent.py` — kill-switch intent/actual evaluation
- `inventory.py` — unified cloud resource inventory (reads accounts + terraform state)
- `dashboard.py` — Flask dashboard blueprint
- `paths.py` — project-root path resolver (all config/data paths resolve via this module)
- `cloud_management_client/` — pip-installable client for sub-projects (intent/actual reporting)
- `providers/` — cloud provider adapters (GCP, OpenStack, Cloudflare, HTTP callback)
- `config/` — YAML config files (accounts, intents, kill events)
- `terraform/` — GCP infrastructure provisioning
- `docs/PRD.md` — CloudManagement PRD (scope, inventory schema, job-placement policy)

**Frozen-snapshot rule:** the server-side modules (`main.py`,
`poller.py`, `registry.py`, `intent*.py`, `admin_routes.py`, `alerts.py`,
`dedup.py`, `killswitch_actions.py`, `dashboard.py`, `inventory.py`) are
a maintenance-mode snapshot — the canonical implementation is maintained
upstream in `biofool/CloudManagement`. Do NOT extend or refactor them in
this repo; security fixes and upstream backports only. See
`docs/convergence.md`.

### Commands

```bash
# Setup
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run locally
.venv/bin/python main.py

# Tests
.venv/bin/python -m pytest tests/ -v

# Terraform
cd terraform && terraform init && terraform plan
```

### Security notes

- `cloud_auth/` and `config/accounts.yaml` contain secrets — gitignored, never commit.
- `config/api_actuals.yaml`, `config/api_intents.yaml`, `config/kill_events.yaml` are runtime state — gitignored.
- This project touches cloud billing and can shut down projects — treat all
  kill-switch operations as production-impacting. Always test with `--dry-run`
  where available.

## Chat reply style — Simplified Technical English (unless it hurts clarity)

Write all chat replies in **Simplified Technical English (STE)**: short
sentences, active voice, one instruction per sentence, approved and
consistent terminology, no unexplained jargon. If strict STE would create
confusion or ambiguity in a reply, drop the constraint and write whatever
is briefest and clearest — STE serves clarity, not the other way around.
Applies to chat output only — code, commit messages, and documentation
keep their normal style.
