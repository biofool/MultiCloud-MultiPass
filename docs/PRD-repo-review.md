# PRD: Repo review (MultiCloud-MultiPass)

**Status:** Active — first run completed 2026-12-09
**Cadence:** monthly, started by the jobs scheduler (never cron). Each run reads the Checkpoint below first and rewrites it last.

## 1. Checkpoint

<!-- RR-CHECKPOINT: P5 rewrites this table at the end of every run. Codes per the legend in section 2. -->
| Field | Value |
|---|---|
| last_run | 2026-12-09 |
| commit | 6e22bb0 (reviewed merge of PR #31 into dev) |
| next_due | 2026-01-09 |
| mode | DELTA |
| tickets | NEW 0 · OK 0 · MRG 0 · DONE 11 · HOLD 0 · STUCK 0 · DROP 31 |
| findings open | S1 0 · S2 2 · S3 0 · K 2 |
| pr | #31 (test PR, merged) · checkpoint PR pending |
| last_ticket_id | RR-MCM-042 |

### Run history
| date | commit | mode | DONE | HOLD | STUCK | open S1/S2 | pr |
|---|---|---|---|---|---|---|---|
| 2026-12-09 | 6e22bb0 | FULL (first run) | 11 | 0 | 0 | 0/2 | #31 |

### Monthly revisit rule
- `mode DELTA` (default after the first run): P1 extracts only features changed in `git diff <commit>..HEAD`, plus any ticket still `HOLD`, `STUCK` or `K`. New IDs continue from `last_ticket_id`.
- P5 always reviews the whole repo against all tickets, old and new.
- `mode FULL` re-extracts everything. Kenneth asks for it with `RR full`.
- The run appends one row to Run history and rewrites the Checkpoint table in the same PR.

### Open items for the next run
- K: scan_secrets.py diverged from canonical biofool/starter after the RR-MCM-039 fix — upstream port in progress; DELTA run must confirm the port landed or the divergence survives. See `.agent-work/rr/critic.md` F3.
- K: AWS Secrets Manager is a direct `biofool_secrets.asm` adapter, not part of the generic `resolve_secret` env/GSM/Proton chain — open design question, user has not confirmed. F4.
- S2: deploy.sh `-v/--verbose` parsed but `log_verbose` never called — dead flag. F1.
- S2: check_bq_billing_export.py can KeyError on API-error before writing audit output. F2.
- Scope note: RR-MCM-001..031 DROPped — frozen mirror of upstream CloudManagement, reviewed as RR-CM. If the RR-CM review never runs, that surface is unreviewed everywhere.

## 2. Process

Canonical process definition: `FindMyStudio/docs/PRD-repo-review.md` section 2 (same rollout). Key points mirrored:

### Runner: no API keys
- Claude subscription only. No GitHub Actions, no stored keys, no paid API calls.
- Repeat runs go through the jobs scheduler, never cron.
- On a usage-limit stop: state stays in `.agent-work/rr/`; copy it back to the main checkout before any worktree removal.

### Legend (RRL)
Ticket IDs `RR-MCM-<NNN>`. Statuses: `NEW` `OK` `PLN` `TST` `GAP` `FIX` `MRG` `DONE` `HOLD` `STUCK` `DROP`. AC results: `P` `F` `N` `X`. Severities `S1` `S2` `S3`; types `BUG` `REG` `MAC` `SEC` `COST` `DSN` `INV`; dispositions `A` `K` `Y` `R`.

#### Handoff files (`.agent-work/rr/`, gitignored)
`tickets.md` (P1) → `plan.md` (P2) → `act.log` (P3) → `merge.md` (P4) → `critic.md` (P5). Each phase reads only the previous file plus the code it names.

## 3. First-run notes (2026-12-09)

- Scope: client library, secrets infrastructure, ops scripts, deploy, terraform-as-documentation. Server modules frozen mirror of upstream CloudManagement (DROPped, reviewed as RR-CM).
- Characterization tests added offline throughout — mocked HTTP/provider/subprocess boundaries, no live cloud calls.
- One real defect found by characterization and fixed: clean non-dry-run scan_secrets runs wrote no audit JSON (RR-MCM-039). Note: this makes the vendored script diverge from starter — see open items.
- Final verify: root suite 241 passed / 10 skipped; biofool-secrets package 71 passed; scan dry-run 0 findings.
- Default branch is `dev` (verified via refs/remotes/origin/HEAD), not `main`.
- Verdict (P5): ACCEPT. Full detail in `.agent-work/rr/critic.md`.
