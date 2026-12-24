# LinuxLab Development Roadmap

## Status and order of work

| Phase | Status |
| --- | --- |
| Phase 1 — Learning Foundation | Released as `v0.1.0` on 2026-12-09 (commit `6bc28b8`) |
| Phase 2 — Exam | **In progress — next.** First target: one mock exam session at one school before 2027-04-30 |
| Phase 1.5 — Interactive Linux Lab | After the Phase 2 mock exam session |
| Phase 3 — Advanced activities and LMS expansion | Later |

**Owner decision, 2026-12-09:** Phase 2 is built before Phase 1.5. The phase
names and their capabilities are unchanged (Architecture Spec section 25);
only the order of work changes. Reason: Official Letter 8709/BGDĐT-QLCL
(2026-12-03) guides periodic tests on computers and asks for a report before
2027-04-30, so a mock exam session in a school lab is the most useful next
evidence. Phase 2 does not depend on any Phase 1.5 capability: terminal
Activities are not part of the first exam scope.

## Phase 1 — Learning Foundation (released: `v0.1.0`)

The architecture proof:

- Django/Wagtail modular monolith
- Central and Node profiles
- guest-first identity
- structured learning content
- versioned Activities
- lightweight Assessment/Quiz
- Attempts, Results, rebuildable Progress
- immutable publication snapshots
- software catalog
- signed `.llpkg`
- Node stage/activate/rollback
- offline Node serving
- idempotent event sync

## Phase 2 — Exam

- Question Bank expansion
- Exam/ExamVersion/ExamSession
- Candidate and identity assurance
- deterministic variants
- autosave/resume
- sealed submissions
- audit log
- signed/encrypted exam packages
- offline Node exam
- result sync

Requirements, acceptance case and ordered backlog (E0–E24):
`docs/plans/Phase2-Exam-Requirements.md`.

Milestones for the first mock exam session (backlog E0–E14):

| Milestone | Backlog | Gate |
| --- | --- | --- |
| M1 — Architecture | E0: ADR-017 to ADR-020 | The Owner accepts the four ADRs |
| M2 — Exam definition and session | E1–E4 | One immutable `ExamVersion` drawn from a blueprint; same seed, same exam |
| M3 — Taking an exam on a Node | E5–E9 | One candidate completes an exam on a Node with no Internet; the submission is sealed |
| M4 — Incidents and records | E10–E14 | The acceptance case "power loss mid-exam, move to a spare machine" passes in the release gate on Linux. **Met 2026-12-23** at `823a8a8` (`docs/devlog/2026-12-23-phase2-m4-baseline.md`) |
| M5 — Mock exam session at one school | — | Session record and Node ↔ Central reconciliation |

Not in the first mock exam session: question types other than single choice,
essay marking, the workstation kiosk profile, the question review workflow
(backlog E15–E24). Until the kiosk profile exists, LinuxLab is not used for
graded tests.

## Phase 1.5 — Interactive Linux Lab

Add the distinctive LinuxLab practice layer without changing Phase 1 learning/content contracts:

- xterm.js UI
- WebSocket session transport
- sandbox service boundary
- rootless Podman provider
- LabProfile versions
- validators
- TTL and resource limits
- Linux Basics terminal exercises

## Phase 3 — Advanced activities and LMS expansion

- Python, Git, Database, and Network Activity providers
- multi-container labs only where genuinely required
- analytics
- optional badge/certificate module
- optional classroom/school module
- optional browser/WASM Quick Try mode

The roadmap is capability-driven. Do not implement a later-phase feature merely because it is easy to add while touching an earlier task.
