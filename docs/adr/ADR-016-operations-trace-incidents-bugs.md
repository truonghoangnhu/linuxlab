# ADR-016 — Operations Trace, Incidents and Bug Register

**Status:** Proposed (2026-12-07, revised 2026-12-08 after review of PR #5 at `e015d0a`) — implemented on `feature/ops-traceability`; in force once the Owner accepts it (ADR-015 section 1).

## Context

The Owner's requirement: when something goes wrong, the operator must know where to start looking; every failure must be traceable to the operation that caused it; every confirmed bug must have exactly one main record, one responsible person, and a handling history until it is closed.

Before this ADR the repository had good *local* mechanisms and no common thread between them:

| Mechanism | What it covers | What it does not |
| --- | --- | --- |
| Outbox / Inbox (`linuxlab.sync`) | Delivery state, retry count and failure category per sync event; idempotent receipt on Central | Who caused the event; how many times Central was handed it; anything outside sync |
| `DomainEvent` (`linuxlab.core`) | That `activity.completed` happened | Who, from where, through which request; failures |
| Diagnostics (`diagnose_deployment`, `/readyz`) | Current configuration and reachability, read-only | History; individual operations |
| Release evidence (`scripts/release_gate`) | One gate run, sanitized | Runtime operation of a deployment |
| Sync ACK codes, Outbox failure categories, diagnostic check codes, gate exit codes | Stable codes inside each mechanism | One place to look a code up |
| Django logging | Nothing configured; one logger call in the whole code base | Everything |

There was no operation identifier, no record of reads, no record of denied access, no incident concept, no code shown to the person at the screen, and no bug register.

The review of the first implementation (`e015d0a`) found two gaps, both closed in this revision: an operator holding only the code from a teacher's screen had to know *which machine* to ask before the lookup helped; and a bug could be recorded as confirmed before it had a GitHub Issue.

## Decision

### 1. One new module, no new service

`linuxlab.ops` is a Django app in the existing monolith, storing its records in the deployment's own PostgreSQL database. No external error tracker, log shipper or message broker is introduced: a school Node must keep full traceability with no Internet, and a second system to operate is a cost the single-owner project does not need. (If one is ever proposed, the proposal must state the need, the running cost and what a Node does while offline.)

`linuxlab.ops` owns its models. Other modules call only its public API (`linuxlab.ops.trace`, `linuxlab.ops.commands.traced_command`, `linuxlab.ops.routes.register_route`). It reads other modules only through public read services (`linuxlab.sync.status`, `linuxlab.learning.services.describe_attempt`, `linuxlab.sync.processing.process_received_events`).

The one outbound call it makes is a read-only check of a GitHub Issue number at the moment a bug is confirmed (section 5).

### 2. Three identifiers, and a code that names where it was issued

| Identifier | Code shown to people | Model | Meaning |
| --- | --- | --- | --- |
| `operation_id` | `OP-<origin>-XXXX-XXXX-XXXX` | `OperationRecord` (several steps may share one id) | One traced business operation on one instance |
| `incident_id` | `INC-<origin>-XXXX-XXXX-XXXX` | `Incident` | One occurrence of something going wrong |
| `bug_id` | `BUG-XXXX-XXXX` | `BugRecord` | One software defect; when confirmed, its main record is one GitHub Issue |

`<origin>` is the first eight hex digits of the issuing Node's id, `C` for Central, or `L` for a Node that has no Node id yet. It is part of the code so that **an operator can always start at Central with nothing but the code**: Central resolves the origin against its Node registrations and names the Node, even when that Node has never sent it anything. Codes issued before origins existed (`OP-XXXX-XXXX-XXXX`) still parse and still work wherever the records are.

The **sync event id** (`DomainEvent.event_id` = `OutboxMessage.event_id` = `InboxMessage.event_id`) that already existed remains the link between a Node's operation and Central's receipt of its result.

### 3. One lookup, started at Central

`manage.py ops_lookup <code>` and the admin page "Tra cứu theo mã" (`/django-admin/ops/operationrecord/lookup/`) render the same text from the same function. They also search by sync event id, affected object, Node, time window and status.

For a code issued by a Node, Central answers in one of three ways and states only what it holds:

1. **A report from the Node exists** — source Node, time of occurrence, last known step, outcome, the Node's intake contact, and where the result stands.
2. **Nothing received** — the source Node read from the code, when Central last heard from that Node, where to look on the spot, and the Node's intake contact if Central was ever told it.
3. **The Node cannot be determined** (legacy code, `L` code, no registered Node matches) — how to find it with additional information.

Where a result stands is always one of four states: *saved on the Node, no sync event* (sync was switched off), *waiting to be sent*, *retries used up* (`dead_letter`), *Central confirmed*. What Central itself holds (the Inbox row) outranks what a Node last reported.

### 4. What a trace record answers

Every `OperationRecord` carries: **who** (actor kind, pseudonymous id, role, on whose behalf), **when** (`occurred_at` at the origin, `recorded_at` in this database, duration; UTC, displayed also in the operations time zone), **where** (profile, Node id, component, entry point, software version), **what** (action, object type and id, scope, count), **why** (trigger, and the reason a privileged actor gave), **how/outcome** (step, outcome, stable error code, retry count, incident id, related sync event id).

Records are written at business-operation boundaries, not per SQL statement: `OperationTraceMiddleware` for HTTP (modules describe their routes with `register_route()`), `@traced_command` for management commands, one operation per sync-worker cycle that had work, and `trace.record_step()` inside services.

Two write modes:

- `required=True` for changes whose history must match reality. The record is an ordinary insert in the caller's transaction: rolled back with it, and if it cannot be written the change fails.
- best-effort for everything else. A failed write is swallowed behind a savepoint, never breaks the operation, and is reported on the `linuxlab.ops.fallback` logger (identifiers only).

**Never traced** (decided): the sync probe endpoint, `diagnose_deployment`, `/healthz` and `/readyz`. Corrective B defines the probe and diagnostics as writing nothing, "no audit record" included, and that contract is kept; tests assert it. If accountability for a manual diagnostic run is needed, it is recorded by the tool that called it (an incident's triage note, release-gate evidence), not by the probe or the command.

One error-code catalog (`linuxlab/ops/catalog.py`, printed by `ops_lookup catalog`) lists every code a record or incident may carry; a test fails if code under `linuxlab/` emits an uncatalogued code. Being offline, mistyping, or being refused access are **operational events**, not incidents or bugs.

### 5. Incidents and the bug register

An `Incident` is filed once per occurrence. It can be received, classified and handed to a person (`assigned_to`) on any instance at any time; nothing about incidents depends on GitHub. Its intake contact is the deployment's `LINUXLAB_INCIDENT_INTAKE` at the moment of filing. **If none is configured the value is stored empty and shown as "chưa cấu hình đầu mối tiếp nhận"** — on the error page, in lookups and in `ops_lookup intake` — so the Owner can see which deployment still needs one. Nothing is invented in its place.

A `BugRecord` starts as a **draft**: an owner, the grouped incidents, no Issue needed. A draft is not a confirmed bug.

**From the moment a record says `confirmed` until it is closed it has exactly one owner and exactly one main GitHub Issue of `truonghoangnhu/linuxlab`:**

- `confirm_bug()` is the only way into `confirmed`. Under a row lock it requires an owner and records the Issue number, after asking GitHub's public API (number only, no token, no LinuxLab data) that the number is an *open Issue* of that repository — not a pull request, not closed, not missing. If GitHub cannot be asked, nothing is confirmed and the record stays a draft.
- The database enforces the same rule independently: a check constraint refuses a confirmed-or-later record without owner or Issue, and the unique `github_issue` column refuses one Issue for two bugs. Concurrent operators therefore cannot break it either: two confirmations of one draft yield one; two drafts racing for one Issue yield one owner of it; two records opened at once for the same defect yield one.
- Lifecycle: `draft → confirmed → in_progress → fixed_in_code → deployed_verified → closed`. `fixed_in_code` requires the verified root cause, the fix PR/commit and the proving test; `deployed_verified` requires the deployed version. Every owner change is kept in the append-only history.
- Incidents group under a bug by fingerprint; maintainers can link, split and merge. A confirmed record is never merged *into* a draft. A recurrence after `deployed_verified` or `closed` reopens the same record with the same owner and Issue.
- **Records of the earlier version.** Migration `0002` preserves confirmed records that lack an owner or Issue and flags them `legacy_missing_issue`. `ops_bug reconcile` lists these records and the steps they need. Use `ops_bug assign` to set the owner and `ops_bug issue` to attach a verified Issue when one is missing. Once the record has both, the flag clears.

Bug records are kept on Central only. The repository is public. The output of `ops_bug issue-body` includes codes, technical classifications, versions and counts. The operator's internal title and affected-feature text stay in the bug register.

### 6. Node → Central

A Node keeps serving and keeps tracing with no Internet. Two registered sync contracts carry the minimum to Central through the **existing Outbox/Inbox** and the existing Node credential:

- `ops.operation.reported` v1 — one report per operation whose code a person may have seen (an operation that saved something, or that ended in an incident). A fixed allow-list: code, time, pseudonymous actor, object, last step and outcome, the business event's id and delivery state as the Node sees it, the incident code, the Node's intake contact. The Node keeps one `OperationDigest` per such operation, created in the same transaction as the operation's first `required` record; the sync worker turns digests into reports before each flush and re-reports only when the delivery state changed. Central keeps the latest report per operation (`NodeOperationReport`), by revision.
- Central retries an operation report from its Inbox when it next processes reports, including when someone looks up the operation. While processing is incomplete, a lookup by operation code shows the Central receipt. The Node can keep its original acknowledgement.
- `ops.incident.recorded` v1 — one event per incident that may indicate a defect; Central materializes one `Incident` with the original id, code and occurrence time.

Operation records themselves are not synced. Read-only operations are not reported.

The worker sends ops events in **a pass of their own**, after the business events of the same cycle (`flush_cycle` in `sync_events`; `flush_outbox` gained an optional event-type filter for this). The summary line the worker prints, and that the release gate asserts on, therefore still counts business events only — no gate criterion changes. The ops pass is skipped in a cycle whose business pass just showed Central unreachable or the credential refused.

**Bad channel, no loop.** A report is produced only by the worker cycle, never from inside the delivery state machine; no ops event ever files an incident; an outage dead-letter files one local incident about the *result* and queues nothing. When an ops event of this module is itself dead-lettered by an outage or a credential problem, the next worker cycle **re-arms that same row** through sync's public requeue function instead of creating another, so the queue does not grow and reports arrive by themselves once the channel works. *This automatic re-arming applies to ops' own two event types only* — status reports with no business effect. Business events keep the explicit, operator-run requeue that Corrective B defined. A report Central rejects as invalid is not re-armed.

Resends and lost acknowledgements are harmless: Central upserts by operation id, a late lower revision changes nothing, and mere delivery does not trigger a new report — so the same code gives the same lookup result however often things were resent.

"The Node saved it" and "Central confirmed it" are separate, separately visible facts.

The worker checks open digests in batches ordered by when they were last checked. A backlog of results requiring manual requeue can stay open while later operations still get reported.

### 7. First flow, then the rest

Implemented end to end first for: a learner submits a quiz on a Node → the Node saves the result → the sync event is created → the worker delivers it → Central receives it. Coverage of the other components, with evidence and gaps, is kept in `docs/development/OPS_TRACEABILITY.md`; the project is not "covered" until every row there has evidence.

### 8. Access, privacy, retention

- Viewing, exporting and triaging are separate Django permissions (`ops.view_*`, `ops.export_operationrecord`, `ops.triage_incident`); a lookup is itself traced, and so is a refused one.
- Records never contain passwords, tokens, keys, answer keys, submissions or request/response bodies. Scope values pass an allow-list filter; guests are identified by their existing Learner pseudonym.
- **Retention is a proposal awaiting the school's review and approval:** 180 days for routine successful reads, 5 years for everything else; incidents and bug records kept. No automatic deletion runs on these two figures. Removal happens only through `ops_retention`: explicit, with a cut-off date and a reason, recording who purged, why, and how many records. Backup is the deployment's ordinary database backup.

## Consequences

- One place to start (Central), one code to quote, one owner to name.
- Every traced request costs one extra insert (measured on the development machine: about 0.7–0.9 ms on a 6–7 ms page, roughly 12%). A result-producing operation adds one digest row and, later, one report event.
- Central needs outbound HTTPS to `api.github.com` at the moment a bug is confirmed, and at no other time. Without it bugs stay drafts; everything else works.
- Ops' own status events are re-armed automatically after a channel failure. This is a deliberate, narrow exception to "requeue is an explicit operator action" and is the Owner's to accept with this ADR.
- Modules gain a dependency on `linuxlab.ops`' small public API; `linuxlab.ops` depends on sync's public contract registry, enqueue, requeue and read services.
- Phase 2 (Exam) must use `required=True` records for every invigilator action and may build its `ExamEvent` log on the same primitives; that decision belongs to the Phase 2 ADRs.
