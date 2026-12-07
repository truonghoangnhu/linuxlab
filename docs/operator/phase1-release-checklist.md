# Phase 1 human release checklist

This is the human approval checklist for closing Task 15 / Phase 1
Learning Foundation. It does not automatically create a git tag — a
release candidate or final tag remains an explicit, separate human action
taken only after every item below is checked and the independent Task 15
review has returned PASS.

```
CODE
[ ] FAST CI PASS
[ ] RELEASE CI PASS
[ ] working tree/release SHA confirmed
[ ] no migration drift

SECURITY
[ ] no secrets in repo/evidence/log
[ ] package signing verified
[ ] Node credential lifecycle verified

CENTRAL/NODE
[ ] both /readyz PASS
[ ] dual-deployment E2E PASS
[ ] offline behavior PASS
[ ] retry/idempotency PASS

RECOVERY
[ ] Central restore smoke PASS
[ ] Node restore smoke PASS

OPERATIONS
[ ] deployment templates reviewed
[ ] operator docs current
[ ] known Minor backlog recorded

EVIDENCE
[ ] release-evidence.json present
[ ] release-evidence.md present
[ ] evidence git_sha == release candidate SHA
```

## Where the evidence for each item comes from

- **FAST CI PASS** — `.github/workflows/test.yml` (workflow `test`, check
  `ruff, pytest, Django checks`) concluded `success` on the exact release
  candidate SHA. ADR-015 section 4 requires it green before any merge to
  `main`.
- **RELEASE CI PASS** — `.github/workflows/phase1-release-gate.yml`,
  dispatched manually (`workflow_dispatch`) on `main` with the input
  `candidate_sha` set to the full 40-character release candidate SHA. The
  job runs in the GitHub Environment `phase1-release`, so it waits until
  the Owner approves it (ADR-015 section 5, D-04). A PASS from a different
  SHA is not release evidence for this SHA.
- **working tree/release SHA confirmed** — the workflow stops unless
  `candidate_sha`, `GITHUB_SHA` and the checked-out `HEAD` are the same
  commit, and the gate itself refuses a dirty working tree
  (`validation.clean_tree` is `true` in the evidence).
- **release-gate exit code** — `scripts/phase1_release_gate.py` must exit
  `0`, and `exit_code` in the evidence must also be `0`. See
  [troubleshooting.md](troubleshooting.md) for the full exit-code table if
  it does not.
- **release-evidence.json / release-evidence.md** — the gate writes both
  under `artifacts/phase1-release/<run_id>/` once the run's identity is
  established, PASS or FAIL (a failure in the very first preflight step
  leaves no evidence; the workflow run summary then says so). RELEASE CI
  uploads exactly these two files, unchanged, as the workflow artifact
  `phase1-release-evidence-<run_id>`, kept for 30 days (ADR-015 D-08);
  the run summary records each file's size and SHA-256 and the artifact
  ID/URL. Download the artifact and confirm `run.git_sha` in the JSON
  matches the release candidate commit exactly, `overall` is `PASS`,
  `run.authority` is authoritative Linux, and that neither file contains a
  database password, bearer credential, or signing private key.
- **no migration drift** — `validation.central_migration_drift` and
  `validation.node_migration_drift` are both `none`, and
  `validation.central_check` / `validation.node_check` are both `ok`, in
  the same evidence.
- **package signing verified, Node credential lifecycle verified** — the
  `proofs` object (`package_sha256`, `payload_sha256`,
  `public_key_fingerprint`, `signature.verified`, `outbox_to_inbox`) and
  the `n1_tampered_replacement` / `n2_revoked_credential` scenarios in
  the same evidence.
- **Central/Node `/readyz` PASS, dual-deployment E2E, offline behavior,
  retry/idempotency, both restore smokes** — all asserted by the same
  RELEASE CI run; see the top-level `scenarios` object in
  `release-evidence.json` for per-scenario PASS/FAIL and duration. All
  seven must be `PASS`: `happy_path`, `n1_tampered_replacement`,
  `n2_revoked_credential`, `n3_ack_lost_real_proxy`,
  `n4_central_unavailable`, `n5_node_restart`, `backup_restore_smoke`.
  `cleanup_status` must be `clean` and
  `retention.execution_resources_retained` must be `false`.
- **Deployment templates reviewed** — `deploy/systemd/`, `deploy/caddy/`,
  `deploy/env/` match [deployment-systemd-caddy.md](deployment-systemd-caddy.md)
  and pass `scripts/tests/test_deploy_templates.py`.
- **Operator docs current** — this directory (`docs/operator/`) reflects
  the actual shipped commands/endpoints/templates, not aspirational ones:
  the package operator commands (`manage_central_package`,
  `manage_node_package`), Node registration (`manage_sync_node`), the
  sync worker and its explicit `requeue` action (`sync_events`) and
  `diagnose_deployment` are documented in [central.md](central.md),
  [node.md](node.md) and [sync-operations.md](sync-operations.md); see
  [troubleshooting.md](troubleshooting.md) for known Phase 1 gaps to carry
  forward.
- **Known Minor backlog recorded** — the three deferred Task 14 Minors
  (FileSyncTransport deterministic output, durable Central
  idempotency-conflict audit trail, claim-path index/schema-version
  hardening) remain recorded in the decision ledger
  (`docs/devlog/2026-08-30-task14-sync-decisions.md`, "Minor backlog";
  `docs/devlog/2026-08-31-task15-release-decisions.md`, T15-D04) and do
  not block closure unless their severity has materially increased.
