# Phase 2 baseline after E12–E14 (milestone M4)

**Date:** 2026-12-23
**Baseline commit:** `823a8a8f19fa570d4c765934b535d76221b93bbd` (`main`)
**Status:** FAST CI and the RELEASE gate passed on this exact commit.

This file records evidence only. It is not a release: no version tag or GitHub
Release was made, and nothing was deployed.

## What the baseline contains

| Task | PR | Reviewed head | Merge commit |
| --- | --- | --- | --- |
| E12 — sealed submissions to Central | #23 | `8b9cc1d` | `4d6f46d` |
| E13 — signed session dossier and reconciliation | #24 | `454ea55` | `5bb4b2f` |
| E14 — power-loss acceptance case | #25 | `1c00f33` | `823a8a8` |

The code tree of `main` after each merge is identical to the reviewed head.
Last migrations: `exam/0013_session_conditions`, `sync/0012_node_signing_key`.

## Evidence

**FAST CI**, run [51230314064](https://github.com/truonghoangnhu/linuxlab/actions/runs/51230314064):
4365 passed, 2 skipped, 1 warning; Ruff 0.17.6 and the Django checks of both
profiles clean. The two skips are by design: the Node restart test applies to
one variation of the acceptance case only.

**RELEASE gate**, run [51281338180](https://github.com/truonghoangnhu/linuxlab/actions/runs/51281338180),
approved by the Owner:

- E14 acceptance case, three variations: 34 passed, 2 skipped (same reason).
- Seven scenarios: 7/7 PASS. Proofs: 5/5 OK.
- Overall PASS, exit code 0, authoritative on Linux, cleanup clean, no
  migration drift in either profile.
- Evidence `r68a693cee15f`, kept by GitHub until 2027-01-22:
  - `release-evidence.json` SHA-256
    `3aee3fb23207fd9cfe871d7bf11fd4927498758e88f920ab53ae349ebf16582b`
  - `release-evidence.md` SHA-256
    `31333b822f74beee6754b3fe53602f8fbc6f61fa1e4c9bd58f51be15daa0876d`

The M4 gate in `docs/roadmap/ROADMAP.md` ("the acceptance case passes in the
release gate on Linux") is therefore met.

## Known limits

- Dossier format 1 cannot tell an event from before migration 0013 from a newer
  event that lost both condition fields. Both get a `NOTE`, not a `PROBLEM`.
- Flagging a question for later (D6 in the acceptance case) is not in the
  product.
- The acceptance case marks HTTPS with `X-Forwarded-Proto`; it does not perform
  a real TLS handshake or use a real browser.
- This baseline has no kiosk profile (E19 is separate, later work). Graded
  sessions are refused.
