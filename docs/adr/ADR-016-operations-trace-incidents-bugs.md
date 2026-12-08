# ADR-016 — Operations Trace, Incidents and Bug Register

**Status:** Proposed (2026-12-07) — implemented on `feature/ops-traceability`; in force once the Owner accepts it (ADR-015 section 1).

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

## Decision

### 1. One new module, no new service

`linuxlab.ops` is a Django app in the existing monolith, storing its records in the deployment's own PostgreSQL database. No external error tracker, log shipper or message broker is introduced: a school Node must keep full traceability with no Internet, and a second system to operate is a cost the single-owner project does not need. (If one is ever proposed, the proposal must state the need, the running cost and what a Node does while offline.)

`linuxlab.ops` owns its models. Other modules call only its public API (`linuxlab.ops.trace`, `linuxlab.ops.commands.traced_command`, `linuxlab.ops.routes.register_route`). It reads other modules only through public read services added for the purpose (`linuxlab.sync.status`, `linuxlab.learning.services.describe_attempt`, `linuxlab.sync.processing.process_received_events`).

### 2. Three identifiers, one lookup

| Identifier | Short code shown to people | Model | Meaning |
| --- | --- | --- | --- |
| `operation_id` | `OP-XXXX-XXXX-XXXX` | `OperationRecord` (several steps may share one id) | One traced business operation on one instance |
| `incident_id` | `INC-XXXX-XXXX-XXXX` | `Incident` | One occurrence of something going wrong |
| `bug_id` | `BUG-XXXX-XXXX` | `BugRecord` | One confirmed software defect; its main record is one GitHub Issue |

An identifier that already existed is reused rather than duplicated: the **sync event id** (`DomainEvent.event_id` = `OutboxMessage.event_id` = `InboxMessage.event_id`) is the link between a Node's operation and Central's receipt of its result. An `operation_id` is local to the instance where the operation ran; the event id is what both sides share.

The one lookup is `manage.py ops_lookup` (works on Central and on a Node, needs no web server), mirrored in the existing Django admin at `/django-admin/ops/`. It searches by incident code, operation code, sync event id, affected object, Node, time window and status.

### 3. What a trace record answers

Every `OperationRecord` carries: **who** (actor kind, pseudonymous id, role, and on whose behalf), **when** (`occurred_at` at the origin, `recorded_at` in this database, duration; UTC, displayed also in the operations time zone), **where** (profile, Node id, component, entry point, software version), **what** (action, object type and id, scope, count), **why** (trigger, and the reason a privileged actor gave), **how/outcome** (step, outcome, stable error code, retry count, incident id, related sync event id).

Records are written at business-operation boundaries, not per SQL statement:

- **HTTP** — `OperationTraceMiddleware` opens one operation per request and writes one boundary record after the view answers. Modules describe their routes with `register_route()`; an undescribed route is still traced generically (method, route name, actor, outcome).
- **Management commands** — `@traced_command` on `handle()`; output, `CommandError` and exit status are unchanged.
- **Background work** — the sync worker opens one operation per flush cycle that had something to send.
- **Inside services** — `trace.record_step()` adds steps to the operation in progress.

Two write modes:

- `required=True` for changes whose history must match reality (a saved result, a grading change, a credential or register change). The record is an ordinary insert in the caller's transaction: rolled back with it, and if it cannot be written the change fails. A rolled-back change therefore never reads as done, and a committed change always has its record.
- best-effort for everything else. A failed write is swallowed behind a savepoint, never breaks the operation, and is reported on the `linuxlab.ops.fallback` logger (identifiers only), which does not need the database.

Not traced, by decision: `/healthz`, `/readyz` and static files; **the sync probe endpoint and `diagnose_deployment`**, which Corrective B (spec sections 7–8) defines as writing nothing, "no audit record" included. Tracing them needs an explicit Owner decision that amends that spec.

### 4. One error-code catalog

`linuxlab/ops/catalog.py` lists every stable code a record or incident may carry: meaning, owning component, severity, whether a retry can help, whether it opens an incident, whether it is an ordinary operational event, and the operator's first response. Codes that other modules already define keep their names and are documented there. `manage.py ops_lookup catalog` prints it. A test fails if code under `linuxlab/` emits a code that is not in the catalog.

Being offline, mistyping, or being refused access are **operational events**: they are recorded as failed or denied operations with a code, and do not become incidents or bugs by themselves.

### 5. Incidents and the bug register

An `Incident` is filed once per occurrence, by the layer that has the context; an exception already reported is not filed again as it travels up. Each incident has, from the moment it exists, a triage status and an intake owner (per-deployment setting; role default), and a cause that reads "under investigation" until someone says otherwise. Free text from exceptions is never stored — only the exception type, the catalog code and the catalog's wording.

When something fails in front of a person, the page or JSON answer says so in plain words and shows the incident code and operation code. Unexpected failures still fail: commands and jobs return the same failure to their caller.

A `BugRecord` is one confirmed defect. Its main record is **one GitHub Issue** (unique `github_issue`), it has **one owner at a time**, and every change appends to its history. Lifecycle: `confirmed → in_progress → fixed_in_code → deployed_verified → closed`, where `fixed_in_code` requires the verified root cause, the fix PR/commit and the proving test, and `deployed_verified` requires the deployed version. Incidents group under a bug by fingerprint (error code, component, entry point, exception type, originating function); maintainers can link, split and merge when grouping is wrong. A recurrence after `deployed_verified` or `closed` reopens the same record.

Bug records are kept on Central only, so there is never a second main record.

The repository is public. Only `ops_bug issue-body` output — codes, components, versions, counts — goes to GitHub. Which Node, which operation, when and who stay in the access-controlled lookup.

### 6. Node → Central

A Node keeps serving and keeps tracing with no Internet. Incidents that point at a possible defect are queued for Central through the **existing Outbox**, as one registered sync contract (`ops.incident.recorded` v1), in the same transaction as the incident; Central materializes each accepted event into one `Incident` with the original id, code and occurrence time, so any number of resends yields one record. `occurred_at` (at the Node) and `recorded_at` (when Central stored it) stay distinct.

Not synced: operation records (each instance keeps its own; the event id links them), and incidents that are ordinary operational events — notably dead letters caused by an outage, which are about the channel being down and would only double the requeue work if sent over it.

"The Node saved it" and "Central confirmed it" are separate, separately visible facts.

### 7. First flow, then the rest

Implemented end to end first for: a learner submits a quiz on a Node → the Node saves the result → the sync event is created → the worker delivers it → Central receives it. Coverage of the other components, with evidence and gaps, is kept in `docs/development/OPS_TRACEABILITY.md`; the project is not "covered" until every row there has evidence.

### 8. Access, privacy, retention

- Viewing, exporting and triaging are separate Django permissions (`ops.view_*`, `ops.export_operationrecord`, `ops.triage_incident`); a lookup is itself traced, and so is a refused one.
- Records never contain passwords, tokens, keys, answer keys, submissions or request/response bodies. Scope values pass an allow-list filter; guests are identified by their existing Learner pseudonym.
- Proposed retention (to be confirmed against the education-sector rules the Owner applies): routine successful reads 180 days; all other operation records 5 years; incidents and bug records kept. Removal is only through `ops_retention`, explicit, reasoned and itself recorded. Backup is the deployment's ordinary database backup.

## Consequences

- One place to start, one code to quote, one owner to name.
- Every traced request costs one extra insert (measured on the development machine: about 0.7–0.9 ms on a 6–7 ms page, roughly 12%).
- Modules gain a dependency on `linuxlab.ops`' small public API; `linuxlab.ops` depends on sync's public contract registry and enqueue. Both directions go through public functions only.
- Phase 2 (Exam) must use `required=True` records for every invigilator action (extra time, machine change, pause, re-grade) and may build its `ExamEvent` log on the same primitives; that decision belongs to the Phase 2 ADRs.
- The probe and diagnostics stay untraced until the Owner decides otherwise.
