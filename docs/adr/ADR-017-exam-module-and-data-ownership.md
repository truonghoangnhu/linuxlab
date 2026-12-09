# ADR-017 — Exam Module, Data Ownership and Exam Result Flow

**Status:** Accepted (2026-12-09), effective on merge of PR #8 under ADR-015 section 1.

## Context

Phase 1 is released (`v0.1.0`). Phase 2 adds formal tests on computers; the first target is one mock exam session in one school lab on one Node (`docs/roadmap/ROADMAP.md`, `docs/plans/Phase2-Exam-Requirements.md` backlog E0–E14).

The Architecture Spec already fixes the outline: section 13 (Assessment owns the Question Bank, pools, blueprints and grading), section 14 (the Exam Engine orchestrates and owns `Exam`, `ExamVersion`, `ExamSection`, `ExamSession`, `ExamCandidate`, `ExamAttempt`, `ExamResponse`, `ExamSubmission`, `ExamEvent`), section 12.4 (an exam submission is owned by the Node/session where it was created) and ADR-013 (the Exam Engine reuses Assessment; final submissions are sealed immutable records).

What Phase 1 has today is a learning quiz: anonymous, untimed, one POST on submit, no autosave, graded at once (`linuxlab/quiz/provider.py`, `linuxlab/learning/services.py`). Question-type providers already separate what a learner may see (`learner_payload`) from grading (`evaluate`) in `linuxlab/assessment/providers.py`.

This ADR fixes the boundaries before any Phase 2 code is written, so that each backlog task lands in the module that owns its data.

## Decision

### 1. One new module: `linuxlab.exam`

`linuxlab.exam` is a Django app in the existing monolith. No new service, database, broker or front-end framework is introduced (invariant 16).

It owns these models and nothing else writes them:

| Model | Mutability | Identity across instances |
| --- | --- | --- |
| `Exam` | Mutable container (name, subject) | `public_id` (UUID) |
| `ExamVersion` | Immutable once frozen | `Exam.public_id` + version number |
| `ExamSession` | Mutable until closed; state changes only through services | `public_id` |
| `ExamCandidate` | Roster entry of one session (ADR-018) | `public_id` |
| `ExamAttempt` | Variant fixed at creation; state and deadline change only through services | `public_id` |
| `ExamResponse` | Append-only saves (point 5) | Local to the Node |
| `ExamSubmission` | Sealed, immutable | `public_id` |
| `ExamGrading` | Immutable; a regrade adds a row | `ExamSubmission.public_id` + grading number |
| `ExamEvent` | Append-only (point 7) | `ExamSession.public_id` + sequence number |

`ExamSection` (spec section 14) is part of the frozen `ExamVersion` content. It becomes a table of its own only when a task needs to query sections.

### 2. What stays in the other modules

| Module | Keeps | How `exam` uses it |
| --- | --- | --- |
| `assessment` | `Question`, `QuestionVersion`, question-type providers, grading; **classification of a question version** (backlog E1); **`QuestionPool` and `Blueprint`** — the "ma trận đề" — and the seeded draw from a blueprint (E2), as spec section 13 assigns them | Public service functions only. `exam` never writes assessment models and never reads an answer key except by calling the provider's grading |
| `identity` | Accounts, role assignments, the policy service `can(actor, action, resource, context)` | ADR-018 |
| `publication`, `sync` | Package building and verification, Node package lifecycle, Outbox/Inbox, Node registration | ADR-019; point 8 below |
| `learning` | `Attempt`, `Result`, `Progress` for learning | Not used. An exam creates no learning `Attempt`, `Result` or `Progress` row: a test result is not learning progress |
| `ops` (ADR-016) | Operational trace, incidents | An exam operation carries the `operation_id`; `ExamEvent` is not replaced by it (point 7) |

### 3. An exam is not an Activity and not a flag on a quiz

The Exam Engine orchestrates (ADR-013). A learning quiz stays what it is. In the first scope an exam section lists exact question versions and is graded through the question-type providers. Items that are Activities (Python, terminal) can be added later through the Activity contract without changing this ADR.

### 4. Versions and variants

- A frozen `ExamVersion` holds the exact `QuestionVersion` references (question `public_id` + version), the section structure, the scoring policy, the duration, and — when it was drawn from a blueprint — the blueprint reference and the draw seed. Nothing in it can change afterwards; a change is a new version.
- An `ExamSession` references the exact `ExamVersion`(s) it uses. The first scope uses one.
- An `ExamAttempt` is created once per candidate per session (unique constraint). It stores everything needed to rebuild the candidate's paper: seed, selected question versions, question order, choice order, scoring-policy version (spec section 14.1). Reconnecting or moving to another workstation resumes the same attempt. No code path creates a second variant for the same candidate and session.

### 5. Responses, sealing and grading

- **Saves are append-only.** Every save of an answer is a new `ExamResponse` row: attempt, item, value, a per-attempt sequence number, the time the Node received it, and a running hash over the previous hash and this save. The current answer to an item is its latest save. This keeps "the process of doing the test" (requirement R18) and makes any change outside the save path detectable.
- The Node answers "saved" to the browser only after the row is committed.
- **Sealing.** Submitting, running out of time, or collection by the invigilator creates exactly one `ExamSubmission` per attempt (unique constraint): the variant, the final answers, the last running hash, the timestamps, how it was sealed, and a content hash over a canonical serialization. After sealing, no further save is accepted for that attempt.
- A sealed submission is never edited (invariant 15). Any later administrative act — an annotation, a regrade, an invalidation — is a new record plus an `ExamEvent`.
- **Grading** is server-side, through the question-type provider, from the sealed submission. Its outcome is an `ExamGrading` row. A regrade (for example after a wrong answer key is found) adds a row with its reason and never changes an earlier one.
- A candidate's browser receives only the learner payload of that candidate's own variant. Answer keys never reach it (invariant 12). Whether and when a candidate sees a score is a setting of the session; the default is not at all.

### 6. Time

The Node's server clock is the only clock. Start time and deadline of each attempt are stored on the Node; the page shows the remaining time the Node computes. Extra time is a new deadline for that attempt, recorded with who and why. When a deadline passes, the Node seals the attempt from the saved answers — on the next request for it or in a periodic management command, the same way the sync worker runs. No scheduler service is added.

### 7. `ExamEvent`: the exam's own audit record

- Append-only: the model refuses update and delete, in the manner of `ImmutableArtifact` in `linuxlab/sync/models.py`.
- Per session, events carry a sequence number without gaps and the hash of the previous event, so a missing or altered event shows in any export.
- Each event records: actor (kind and id), role, action, target, Node time, workstation (ADR-020), reason where the action needs one, and the `operation_id` of ADR-016 when there is one.
- A state change and its event are written in one transaction. There is no exam state change without an event.
- `ExamEvent` belongs to the exam record: it is exported with the session dossier and kept as long as the exam. The operational trace of ADR-016 keeps its own purpose and retention.

### 8. Deployment profiles and result flow

Two fail-closed settings flags, in the pattern of `LINUXLAB_CAN_AUTHOR` and `LINUXLAB_CAN_RUN_SYNC_WORKER`:

| Flag | Profile | Allows |
| --- | --- | --- |
| `LINUXLAB_CAN_PLAN_EXAMS` | Central | Define exams, freeze versions, plan sessions and rosters, build exam packages, receive results |
| `LINUXLAB_CAN_CONDUCT_EXAMS` | Node | Import an exam package, run the session, save, seal, grade, export the dossier, send results |

A Node conducts a whole session with no Internet (invariant 11).

Results go to Central through the existing Outbox/Inbox, with contracts registered in sync's public registry:

- `exam.submission.sealed` v1 — a fixed allow-list: session, candidate and attempt public ids, the variant, the final answers, the sealing data and hashes, and the grading outcome. No candidate name: Central already holds the roster.
- The Outbox row is written in the same transaction as the seal.
- Central stores what it receives as read-only copies in exam-owned tables, idempotent per submission `public_id`, using `process_received_events(..., retry_failed=True)`. Central never edits a Node's submission (spec section 12.4).
- An exam result must not be left in `dead_letter` by a long outage. `sync` gets a retry policy per event type or a bulk requeue (backlog E12); that is sync's own change, reached through its public API.

### 9. Session dossier

A Node exports, for one session, a self-contained archive: the frozen exam version, every candidate's variant, the sealed submissions, the gradings, the full `ExamEvent` log and the roster, with a hash per file and the Node's signature (ADR-019). From the dossier alone — without the Node's database — a candidate's paper, answers and score can be rebuilt (requirement R43).

### 10. Front end

Server-rendered pages with a small amount of plain JavaScript: a save queue in the page for a flaky LAN, and periodic polling for the invigilator screen. No WebSocket and no front-end framework in the first scope.

## Alternatives considered

- **Exam as an Activity provider with a learning `Attempt`.** Rejected: an `Attempt` is submitted once and feeds `Progress`; an exam needs candidates, sessions, autosave, sealing and audit that the learning module must not grow.
- **A "graded" flag on the quiz.** Rejected by the requirements document (section 2) and by spec section 14.
- **Overwriting one row per answer.** Rejected: it loses the save history that proves what was saved before an incident.

## Consequences

- E1 (classification) and the blueprint and seeded draw of E2 are `assessment` tasks; freezing an `ExamVersion` and E3 onwards are `exam` tasks.
- Module boundaries stay checkable: `exam` imports no model of another app in order to write it.
- The append-only response and event tables grow with every save; one session of 45 candidates and a few hundred saves each is small for PostgreSQL. Retention is decided in E20.
- Central and Node may run different versions; the event contract and the dossier format are versioned from the start.

## Owner decisions

Decided by the Owner on 2026-12-09:

1. `ExamGrading` is added beside the entities the spec lists, so that a regrade never touches a sealed submission (point 5).

Defaults that stand as written unless the Owner changes them:

- `ExamSection` is kept inside the frozen `ExamVersion` instead of being a table (point 1).
- Scores are not shown to candidates unless the session says otherwise (point 5).
