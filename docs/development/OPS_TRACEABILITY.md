# Operations trace — conventions and coverage

Decision record: [ADR-016](../adr/ADR-016-operations-trace-incidents-bugs.md).
Operator guide: [Khi LinuxLab báo lỗi, tra ở đâu?](../operator/khi-linuxlab-bao-loi-tra-o-dau.md).

This file is for whoever adds or changes a feature. Part 1 is how to make
new code traceable. Part 2 is the inventory: what is covered today, with
the test that proves it, and what is not.

## 1. Conventions

### 1.1 The three identifiers

| You have | It identifies | Where it comes from |
| --- | --- | --- |
| `OP-<origin>-…` / `operation_id` | one operation on one instance | opened by the trace middleware, `@traced_command`, the sync worker, or `trace.ensure_operation()` |
| `INC-<origin>-…` / `incident_id` | one occurrence of a failure | `trace.report_incident()` |
| `BUG-…` / `bug_id` (+ GitHub Issue number once confirmed) | one defect | `manage.py ops_bug open` on Central |

`<origin>` is the issuing instance: eight hex digits of the Node id, `C`
for Central, `L` for a Node without an id. Always build a code with
`trace.operation_code()` / `trace.incident_code()` (for a stored record,
pass `origin=trace.code_origin_of(record)`); never assemble one by hand.
The page shows the `X-LinuxLab-Operation-Code` response header.

The sync event id (`DomainEvent.event_id`) is the cross-instance link. Put
it in `related_event_id` whenever a step creates, sends or receives an event.

### 1.2 Adding a traced feature — checklist

1. **Routes.** In your app's `AppConfig.ready()`:

   ```python
   from linuxlab.ops.routes import register_route

   register_route("exam-response-save", component="exam", action="update",
                  object_type="exam_attempt", object_kwarg="attempt_public_id")
   ```

   Without this the request is still traced, but only as "POST <route>".

2. **Who.** An authenticated account is identified by the middleware. For
   anything else the view says who, as soon as it knows:
   `trace.annotate(actor_kind="guest", actor_id=str(learner.public_id))`.
   Use an existing pseudonymous public id. Never a name, e-mail, session key
   or credential. If a job acts for a person, set `on_behalf_of="user:<id>"`.

3. **What and scope.** For a list, search or export:
   `trace.annotate(action="search", object_type="exam_result", scope={"exam": exam_id, "class": "10A3"}, object_count=len(rows))`.
   `scope` keeps short scalar facts; keys that look like credentials,
   answers or bodies are dropped.

4. **Changes that must have a history** (grading, submission, extra time,
   machine change, credentials, role changes, deletion): inside the same
   `transaction.atomic()` as the change,

   ```python
   trace.record_step("exam.extra_time_granted", required=True, component="exam",
                     action="admin", object_type="exam_attempt", object_id=str(attempt.public_id),
                     reason=reason)   # the reason the invigilator typed
   ```

   `required=True` means: rolled back with the change, and if the record
   cannot be written the change fails. A privileged change must take a
   `reason` from the person and pass it on.

5. **Everything else** uses plain `trace.record_step("step.name")`
   (best-effort) or nothing — the boundary record already exists.

6. **Failures.**
   - Expected and harmless (bad input, no permission, offline): return the
     normal error; set a catalog code with `trace.annotate(error_code="…")`
     if the HTTP status alone is not specific enough. No incident.
   - Something an operator must act on: `trace.report_incident("CODE", …)`.
   - Unexpected: do nothing. Let the exception rise; the boundary files the
     incident, shows the code, and the caller still gets the failure. Do
     not catch-and-log.

7. **Codes.** Add every new code to `linuxlab/ops/catalog.py` with its
   meaning, component, severity, retryability and first response.
   `test_every_error_code_the_code_base_emits_is_in_the_catalog` fails
   otherwise. Never reuse a code for a new meaning.

8. **Node → Central.** Nothing to do: an operation that writes a
   `required` record, or ends in an incident, gets an `OperationDigest` in
   the same transaction and the sync worker reports it to Central. Set
   `related_event_id` on the `required` step that enqueues your business
   event, so Central can tell "waiting to be sent" from "retries used up"
   from "confirmed". If your feature needs its *own* records on Central,
   register a sync contract in your own module — do not put payloads into
   ops records or reports.

9. **Tests.** At least: success, denied, unexpected error (assert the
   incident and that no exception text is stored), and — for a `required`
   record — rollback (assert the record is gone with the change).

### 1.3 Never in a record

Passwords, tokens, bearer secrets, signing keys, answer keys, submissions
or essay text, request/response bodies, exception messages, real names.
Identify people by pseudonymous public id; identify objects by public id.

### 1.4 If the trace itself fails

| Record kind | Behaviour |
| --- | --- |
| `required=True` | The surrounding change fails and rolls back. No change without its record. |
| best-effort | Swallowed behind a savepoint; the operation continues; one `TRACE_WRITE_FAILED` line (identifiers only) on logger `linuxlab.ops.fallback`, which goes to the service's stderr/journal. |
| incident could not be stored | `report_incident()` returns `None`; the page shows "(không ghi được)" in place of the incident code and still shows the operation code; the fallback line carries both. |

### 1.5 Phase 2 (Exam) — what applies when it is built

Nothing of Phase 2 exists yet. When it does:

- every invigilator and administrator action is a `required=True` step
  with a typed reason (extra time, machine change, pause, suspension,
  re-grade, opening the candidate–script mapping);
- autosave is high-volume: one boundary record per save request is
  enough; do not add a step per answer;
- a sealed submission and its `required` record commit together;
- whether `ExamEvent` (spec section 14) is a separate append-only table or
  is built on `OperationRecord` is a Phase 2 ADR decision; either way it
  must carry `operation_id` so the two can be joined.

## 2. Coverage inventory

Status of `feature/ops-traceability`, 2026-12-08. "Evidence"
is an automated test unless it says otherwise. A row without evidence is
not covered.

### 2.1 Covered

| Component | Entry points | What is recorded | Evidence |
| --- | --- | --- | --- |
| Learner pages on a Node | `learn`, `learn-activity`, `learn-activity-start`, `learn-attempt` | One record per request: guest pseudonym, object, outcome, duration; denied and not-found coded | `linuxlab/ops/tests/test_slice_node_submit.py::test_reading_an_attempt_page_is_traced_as_a_read`, `::test_submit_from_another_session_is_traced_as_denied_and_changes_nothing` |
| Quiz submission on a Node | `learn-attempt-submit` → `learning.services.submit*` | `result.saved` (in the submission's transaction), `sync.enqueued` with the event id or `sync.not_enqueued` with the reason, boundary record | `test_slice_node_submit.py::test_successful_submit_is_traced_from_who_to_sync_event`, `::test_submit_with_sync_off_says_the_result_stays_on_the_node`, `::test_rolled_back_submission_never_appears_as_saved` |
| Guest progress claim on Central | `claim-progress` → `learning.services.claim_activity_completion` | `completion.claimed` (in transaction) + sync step | `linuxlab/ops/tests/test_coverage_other_entry_points.py::test_a_guest_claim_is_traced_inside_its_transaction` |
| Unexpected failure in a request | any traced route | One incident, code shown on the page/JSON and in a response header; no exception text stored | `test_slice_node_submit.py::test_unexpected_error_shows_an_incident_code_and_keeps_the_exception_text_out` |
| Sync worker on a Node | `manage.py sync_events` | One record per cycle that had events (`sync.cycle`), outcome and counts; an event that stops being retried files one incident with its retry count | `test_coverage_other_entry_points.py::test_a_sync_cycle_with_work_is_traced_and_an_idle_one_is_not`, `linuxlab/ops/tests/test_incident_sync.py::test_an_outage_dead_letter_is_a_local_incident_and_queues_nothing_new` |
| Outbox requeue | `manage.py sync_events requeue` | Operator, event id, outcome | `test_coverage_other_entry_points.py::test_requeue_is_traced_with_the_event_it_names` |
| Sync ingestion on Central | `sync-events` | Node principal; one receipt per event (`central.accepted` / `.duplicate` / `.rejected`); incident for a rejection that points at a defect | `linuxlab/ops/tests/test_central_ingest.py` |
| Node incidents on Central | Outbox → Inbox → `Incident` | Same id, code and occurrence time; one row however often it is resent | `test_incident_sync.py::test_an_offline_node_keeps_the_incident_and_central_gets_exactly_one_copy`, `::test_central_materializes_a_node_incident_it_has_never_seen` |
| Node registration commands | `manage_sync_node issue/rotate/revoke` | Operator, Node id, optional `--reason`, outcome; never the secret | `linuxlab/ops/tests/test_commands.py` |
| Package commands | `manage_central_package publish/build`, `manage_node_package verify/import/status/activate/rollback` | Operator, object ids, outcome (boundary record) | `test_coverage_other_entry_points.py::test_package_commands_are_traced_at_their_boundary` |
| Trace lookup itself | `ops_lookup`, `ops_bug`, `ops_retention`, Django admin `ops/*` | Who searched/exported what scope, count; refused attempts | `linuxlab/ops/tests/test_lookup_access.py`, `test_retention.py`, `test_commands.py` |
| Start at Central with only the code | `ops_lookup <code>`, admin "Tra cứu theo mã" | Source Node from the code when nothing was received; after sync: Node, time, last step, outcome, intake contact and one of four result states; legacy and unplaceable codes explained | `linuxlab/ops/tests/test_central_start.py` (offline → Central → Node → reconnect → Central; dead letter; lost ACK; legacy code; sync off; incident code; admin page and 403), `test_regression_review_e015d0a.py` |
| Node operation reports | sync worker → `ops.operation.reported` → `NodeOperationReport` | One digest per result-producing or failed operation, written in its transaction; reported by the worker; re-armed after a channel failure without growth or incident loop | `test_central_start.py::test_a_dead_lettered_result_is_reported_without_a_loop_and_without_manual_requeue_of_reports`, `::test_a_lost_acknowledgement_and_resends_give_the_same_lookup_result`, `test_intake_and_untraced.py::test_a_successful_submit_shows_a_code_that_names_the_node_and_owes_central_one_report` |
| Incident intake contact | `LINUXLAB_INCIDENT_INTAKE`, error page, `ops_lookup intake` | The configured contact on the page and on each incident; "chưa cấu hình đầu mối" when unset; a Node's contact reaches Central with its reports | `test_intake_and_untraced.py`, `test_trace_core.py::test_an_unconfigured_intake_is_stored_empty_and_shown_as_not_configured`, `test_central_start.py` |
| Bug register | `ops_bug …` | Draft → confirmed only with one owner and one verified open Issue of the repository; database constraint; concurrency; lifecycle; grouping, merge/split/withdraw; recurrence reopens; legacy records flagged and reconciled; sanitized issue text | `linuxlab/ops/tests/test_bug_confirmation.py`, `test_bugs.py`, `test_acceptance_missing_result.py` |
| End to end | teacher's code → final state | Who, when, Node saved, sync stage, retries, receipts on Central, final state; one bug record | `linuxlab/ops/tests/test_acceptance_missing_result.py`; run for real on two separate databases on 2026-12-08 (operator guide, section 4) |

### 2.2 Covered generically only

Traced at the boundary (who, when, route, method, outcome, duration) with
no object-level or scope detail, because the module has not described its
routes or annotated its views.

| Component | Why only generic | What is missing |
| --- | --- | --- |
| Wagtail admin (`/admin/…`) — authoring pages, publishing page revisions | Third-party views; LinuxLab has no hooks there yet | Which page/revision was read or changed; the editor's contextual role |
| Django admin (`/django-admin/…`) outside `ops` | Stock admin views | Object ids for changes made through the stock admin (Django's own `LogEntry` records those separately) |
| Documents (`/documents/…`) | Wagtail document serving | Which document |

Evidence that the generic record exists:
`test_coverage_other_entry_points.py::test_an_undescribed_route_is_still_traced_generically`.

### 2.3 Not traced — a kept contract, not a gap

Decided by the Owner (2026-12-08): these keep their "writes nothing"
contract. They are exceptions to "every access is recorded", on purpose.

| Component | Contract kept | If accountability for a manual run is needed |
| --- | --- | --- |
| `GET /api/v1/sync/probe/` | Corrective B spec section 7: no row of any kind, "no audit record" included | Recorded by the caller: the operator notes the run on the incident (`ops_bug triage --cause`), or the release gate records its own diagnostics run in its evidence |
| `manage.py diagnose_deployment` (all modes) | Read-only; reports on its own output | Same |
| `/healthz`, `/readyz`, `/health/`, `/ready/` | Probes never write | — |
| Release gate (`scripts/phase1_release_gate.py`) | Own sanitized evidence and exit codes, against throw-away databases | — |

Evidence that the contract still holds:
`linuxlab/ops/tests/test_central_ingest.py::test_routes_defined_as_writing_nothing_are_not_traced`
(health endpoints and the probe: no record, no trace header),
`linuxlab/ops/tests/test_intake_and_untraced.py::test_diagnose_deployment_still_writes_no_trace_record`,
and the unchanged suites `linuxlab/sync/tests/test_probe.py`,
`linuxlab/core/tests/test_diagnose_deployment.py`,
`linuxlab/core/tests/test_health.py`.

### 2.4 Not covered — the tracking table

One table for everything still missing. Update the status column here
when an item is picked up; do not track these anywhere else.

| # | Missing | Effect today | Next step | Status (2026-12-08) |
| --- | --- | --- | --- | --- |
| G1 | **Contextual role** in "who": `actor_role` is `superuser` / `staff` / `account` / `node` / `sync-worker`; the role held *in a context* (Instructor of class X) is not resolved | A record cannot say "as invigilator of session S" | Resolve through `identity.policies` once actions beyond `learning.review` exist; record the context id | Open — not started; needed by Phase 2 E3 |
| G2 | **Changes to `RoleAssignment`**: no service exists for granting or revoking a role; a change through the stock admin gets only the generic boundary record | Who gave whom which role, and why, is not recorded | A role-change service in `identity` writing a `required=True` step with a reason | Open — not started |
| G3 | **Package activation / rollback at service level**: traced only at the command boundary | A call to `sync.services.activate_package` / `rollback_package` from anywhere else leaves no record; the record is not in the activation's own transaction | `required=True` step inside both service functions | Open — not started |
| G4 | **School / room** in "where": only the Node id (and its registered display name on Central) | Two rooms behind one Node cannot be told apart; a school is only as identifiable as its Node's display name | Needs a room/school model — Phase 2 (exam rooms) | Open — depends on Phase 2 |
| G5 | Authoring through `manage.py shell` (`create_question`, `publish_question_version`, `create_activity_version`, `publish_learning_path` outside the command) | Creating and publishing questions/activities leaves no trace record | `required=True` steps inside those publish services | Open — not started |
| G6 | Central → Node feedback | A Node does not learn that its incident became `BUG-…` | Not planned; the Node operator asks Central | Accepted limitation |
| G7 | Bulk requeue of dead-lettered *results* after a long outage | One `requeue` per event (reports no longer need it) | Phase 2 requirement R29 | Open — out of scope here |
| G8 | Read-only operations at Central | A page view on a Node is traced on the Node only; Central cannot answer for its code | By design (volume, data minimisation); revisit if a need appears | Accepted limitation |

### 2.5 Access paths that bypass the application layer

These reach data without passing through any code that could write a
trace record. LinuxLab does not see them; control and logging are the
host's and the database's.

| Path | Reaches | Trace by LinuxLab | Control that exists today |
| --- | --- | --- | --- |
| `psql`, any client with the database password | Everything, read and write, including `ops_*` tables | None | PostgreSQL role/password; host access. PostgreSQL statement logging / `pgaudit` are **not** configured by LinuxLab |
| `pg_dump` / `pg_restore`, backup files | Full copies of all data | None | File permissions on the backup location (`docs/operator/backup-restore.md`) |
| `manage.py shell`, `manage.py dbshell` | Everything through the ORM or SQL | None for ad-hoc code; service functions that write `required` steps still write them | Shell access to the host |
| Environment files, key files (`/etc/linuxlab/*.env`, `/etc/linuxlab/keys/`) | Credentials and signing key | None | File mode `0600`, service account |
| `.llpkg` files on disk or removable media | Lesson content and server-side answer data (signed, not encrypted) | None | Physical/file access |
| Gunicorn / Caddy access logs, journald | Request paths (contain object ids), incident log lines with tracebacks | Separate from the trace | Host log permissions and rotation |
| A restored older database | Trace history as of the backup | — | Operator procedure |

Coverage statement: the trace covers operations that go **through** the
application's HTTP routes, management commands and the sync worker, to
the extent listed in 2.1–2.2. It cannot detect or prove the absence of
direct database or file access.

## 3. Data classes, retention, backup, deletion

**The periods below are a proposal awaiting the school's review and
approval** (against the education-sector retention rules that apply, not
reviewed here): 180 days for routine reads, 5 years for the rest. Until
they are approved nothing is deleted on a schedule — LinuxLab starts no
automatic purge at all. Deletion is always a deliberate act.

| Data | Contains | Proposed retention | Backup | Who may delete, how |
| --- | --- | --- | --- | --- |
| Operation records — routine (successful read/search, no incident) | Pseudonymous actor id, object ids, scope | 180 days (proposed) | With the database | An operator, `ops_retention --class routine --before … --reason … --confirm` |
| Operation records — evidence (every change, submission, grading, sync step, admin action, export, every denied or failed operation, anything tied to an incident) | As above plus reason text | 5 years (proposed) | With the database | An operator, `ops_retention --class evidence`, same conditions |
| Operation digests / Node operation reports | Code, pseudonymous actor, object id, step, outcome, delivery state, intake contact | With the evidence class (proposed) | With the database | Not purged by `ops_retention` today |
| Incidents | Codes, exception type, ids, triage text, assignee | Kept | With the database | Not deletable through LinuxLab |
| Bug records and history | Title, owner, Issue number, references, history | Kept | With the database | Not deletable through LinuxLab |
| `linuxlab.ops` / `linuxlab.ops.fallback` log lines | Identifiers; incident lines include a Python traceback | Per host log rotation | Not backed up by LinuxLab | Host administrator |

Every purge is intentional and accountable: without `--confirm` the command
only counts; with it, a cut-off date and a reason are required, and the
purge writes its own record — who ran it, which class, up to when, why,
and how many records were removed
(`linuxlab/ops/tests/test_retention.py`).

Permissions: `ops.view_operationrecord`, `ops.view_incident`,
`ops.view_bugrecord`, `ops.view_nodeoperationreport` (look),
`ops.export_operationrecord` (export), `ops.triage_incident` (triage),
`ops.purge_operationrecord` (reserved for a future UI; today purging is a
command-line operation by someone with access to the host). None is
granted by default.

## 4. Measured cost

Development machine (MacBook Pro M4, PostgreSQL 18.1), in-process,
sequential, 400 requests each way alternating, the full test suite
running on the same machine at the time; two runs:

| Path | Without trace middleware | With | Overhead |
| --- | --- | --- | --- |
| GET attempt page (median) | 6.95 ms / 5.71 ms | 7.80 ms / 6.43 ms | +0.85 ms / +0.72 ms (≈12%) |
| GET attempt page (p95) | 8.57 ms / 7.63 ms | 9.48 ms / 8.58 ms | ≈ +0.9 ms |

One trace record was written per traced request (400 of 400). The cost of
the two in-transaction records on submit was not isolated. Not measured:
a Node's real hardware, concurrent load, table growth over months.
