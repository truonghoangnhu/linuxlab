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
| `OP-…` / `operation_id` | one operation on one instance | opened by the trace middleware, `@traced_command`, the sync worker, or `trace.ensure_operation()` |
| `INC-…` / `incident_id` | one occurrence of a failure | `trace.report_incident()` |
| `BUG-…` / `bug_id` (+ GitHub Issue number) | one confirmed defect | `manage.py ops_bug open` on Central |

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

8. **Node → Central.** A Node incident reaches Central automatically
   unless it is an operational event. If your feature needs its *own*
   records on Central, register a sync contract in your own module — do
   not put payloads into ops records.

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

Status as of commit on `feature/ops-traceability`, 2026-12-07. "Evidence"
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
| Bug register | `ops_bug …` | One record per defect, owner, lifecycle, grouping, merge/split, recurrence, sanitized issue text | `linuxlab/ops/tests/test_bugs.py`, `test_acceptance_missing_result.py` |
| End to end | teacher's code → final state | Who, when, Node saved, sync stage, retries, receipts on Central, final state; one bug record | `linuxlab/ops/tests/test_acceptance_missing_result.py`; run for real on two separate databases on 2026-12-07 (operator guide, section 4) |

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

### 2.3 Not traced by decision

| Component | Reason | To change it |
| --- | --- | --- |
| `GET /api/v1/sync/probe/` | Corrective B spec section 7: the probe writes nothing, "no audit record" | Owner decision amending that spec |
| `manage.py diagnose_deployment` (all modes) | Defined as read-only; reports on its own output | Same |
| `/healthz`, `/readyz`, `/health/`, `/ready/` | Probes must not write; pure noise | — |
| Release gate (`scripts/phase1_release_gate.py`) | Has its own sanitized evidence and exit codes; runs against throw-away databases | — |

Evidence: `test_central_ingest.py::test_routes_defined_as_writing_nothing_are_not_traced`.

### 2.4 Not covered — gaps

| Gap | Effect | Proposed next step |
| --- | --- | --- |
| Service functions called with no boundary: authoring through `manage.py shell` (`create_question`, `publish_question_version`, `create_activity_version`, `publish_learning_path` when not via the command) | Creating and publishing questions/activities leaves no trace record | `required=True` steps inside those publish services |
| Package activation/rollback at service level | Traced only when run through the command; the in-transaction record is missing | `required=True` step in `sync.services.activate_package` / `rollback_package` |
| Role assignments (`identity.RoleAssignment`) | No service exists for changing them; changes via stock admin get only the generic record | A role-change service with a `required=True` step and a reason |
| Contextual role in "who" | `actor_role` is `superuser` / `staff` / `account` / `node` / `sync-worker`; the role held *in a context* (Instructor of class X) is not resolved | Resolve through `identity.policies` once actions beyond `learning.review` exist |
| School / room in "where" | Only the Node id is recorded; LinuxLab has no room or school model | Phase 2 (exam rooms) |
| Central → Node feedback | A Node does not learn that its incident became `BUG-…` | Not planned; the Node operator asks Central |
| Bulk requeue after a long outage | One `requeue` per event (pre-existing; see Phase 2 requirement R29) | Out of scope here |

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

Proposed; the periods need the Owner's confirmation against the
education-sector retention rules that apply (not reviewed here).

| Data | Contains | Proposed retention | Backup | Who may delete, how |
| --- | --- | --- | --- | --- |
| Operation records — routine (successful read/search, no incident) | Pseudonymous actor id, object ids, scope | 180 days | With the database | Operator, `ops_retention --class routine`, reason required, itself recorded |
| Operation records — evidence (every change, submission, grading, sync step, admin action, export, every denied or failed operation, anything tied to an incident) | As above plus reason text | 5 years | With the database | Operator, `ops_retention --class evidence`, same conditions |
| Incidents | Codes, exception type, ids, triage text | Kept | With the database | Not deletable through LinuxLab |
| Bug records and history | Title, owner, references, history | Kept | With the database | Not deletable through LinuxLab |
| `linuxlab.ops` / `linuxlab.ops.fallback` log lines | Identifiers; incident lines include a Python traceback | Per host log rotation | Not backed up by LinuxLab | Host administrator |

Permissions: `ops.view_operationrecord`, `ops.view_incident`,
`ops.view_bugrecord` (look), `ops.export_operationrecord` (export),
`ops.triage_incident` (triage), `ops.purge_operationrecord` (reserved for
a future UI; today purging is a command-line operation). None is granted
by default.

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
