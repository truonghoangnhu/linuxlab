# ADR-015 — Project Governance, Image Retention and CI Scope

**Status:** Accepted (2026-12-03) — approved by the Owner.

## Context

LinuxLab is a single-owner project. The repository `truonghoangnhu/linuxlab` has one owner and maintainer, who also authored or commissioned the Architecture Spec, ADR-001 to ADR-014, the Phase 1 plan and the task prompts.

Phase 1 Tasks 1–14 are implemented. The last code commit is `247e37e` (2026-09-21). Since then, Task 15 work has consisted of planning and review documents only:

- the Task 15 CI Corrective Plan reached V16 (`docs/superpowers/plans/linuxlab-task15-ci-corrective-plan.md`, 2026-10-20), whose own verdict is `BLOCKED_PENDING_HUMAN_AUTHORITY`, with 13 open decisions (HA-IMG, D-01 to D-10, RD, TE);
- the HA-IMG-B track (R41–R59, OP56, REC56, H58, PR-1 to PR-9, OP-B1, OP-B8) sought a document proving the Owner's authority to decide HA-IMG. Under its own rule that a self-declaration cannot confer authority beyond its source, no document inside a single-owner project can close it.

The original Task 15 prompt (`docs/codex/task-prompts/TASK_15_end-to-end-acceptance-ci-and-operations-docs.md`) asks for a CI that runs Python 3.12 with PostgreSQL 16, `ruff check .`, `pytest`, and `manage.py check` for Central and Node. That CI does not exist yet, so no change has had automated Linux feedback, and the release gate (`scripts/release_gate/environment.py`) can produce authoritative evidence only on Linux.

## Decision

1. **Authority.** The Owner is the sole owner and the specification owner of LinuxLab. A decision the Owner records in this repository (an ADR, a devlog entry or a commit the Owner makes or approves) is in force without further proof of authority. Roles named in project documents (approver, custodian, architecture approver, ledger owner, document-control authority and similar) are held by the Owner unless the Owner delegates them in writing in this repository.

2. **HA-IMG-B track closed.** The HA-IMG-B governance track (R41–R59, OP56 V2 and its 21 selections, REC56, H58, PR-1 to PR-9, OP-B1, OP-B8, Q-R* questions) is closed by this decision and archived as history. Nothing further is produced for it.

3. **HA-IMG: Option 2 selected.** On standard GitHub-hosted runners, images that the job pulls by digest or builds may remain after the job, because GitHub destroys the runner VM. Containers, networks, volumes, firewall rules, databases, keys and private files remain fully in the cleanup scope of T15-D21. This exception never applies to a self-hosted runner or a persistent Docker daemon.

4. **CI in two tiers.**
   - **FAST CI** (`.github/workflows/test.yml`): exactly the original Task 15 CI line. It runs on every push and pull request and must be green before any merge to `main`.
   - **RELEASE CI**: runs `scripts/phase1_release_gate.py` on a GitHub-hosted Linux runner, on manual dispatch, to produce authoritative release evidence. It is designed after FAST CI is green and does not wait for a complete V16 plan. V16 remains a reference, not a precondition.

5. **Defaults for the open CI decisions.** D-01: integration branch is `main`. D-03: `pyyaml>=6.0.2,<7` may be added to dev dependencies when needed. D-04: release approval through a GitHub Environment whose required reviewer is the Owner. D-05: branch protection on `main` after the first workflow merge. D-06: third-party actions pinned to full commit SHAs; workflow token read-only. D-07: FAST CI runs on `feature/**`. D-08: attestation and artifact retention 30 days. D-10: a GitHub-hosted runner is sufficient isolation for Phase 1. D-02, D-09, RD and TE are settled when RELEASE CI is designed.

6. **Review budget.** Each change gets at most two independent review rounds. After that, the Owner decides. Plans should be proportionate to the change they describe.

## Consequences

- Task 15 can resume implementation immediately, starting with FAST CI.
- Phase 1 release (Gate A) is decided by the Owner once FAST CI is green and the release gate has passed on Linux.
- Uncommitted Task 15 governance documents move to `docs/archive/task15-governance/` or out of the repository; they carry no authority after this ADR.
- If LinuxLab later gains more maintainers, a new ADR can introduce separate roles without changing earlier decisions.
