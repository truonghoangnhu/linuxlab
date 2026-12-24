# Exam results: from the Node to Central

A Node conducts an exam session with or without Internet. Every attempt
that ends — handed in, or collected when the time is up — is sealed and
graded on the Node, and its result is sent to Central by the same sync
worker that sends learner results (see
[sync-operations.md](sync-operations.md)). This page says what travels,
what Central keeps, and what to do after a long outage.

## What travels

One sync event, `exam.submission.sealed`, per sealed submission. It
carries the submission's public id and content hash, the sealed record
(the session, candidate and attempt public ids, the candidate's variant,
the final answers, the sealing times) and the grading in force. It
carries no candidate name, no exam number, no access code and no answer
key. Text a candidate typed as an answer travels as they typed it.

The list of fields is fixed at every depth — the sealed record, its
variant, each answer, the saves, the grading and each graded question.
Central refuses an event that holds any other field, wherever it sits, or
whose grading does not add up to its own items; such an event is rejected
on arrival and becomes a `dead_letter` on the sending Node
(`SYNC_DEAD_LETTER_REJECTED`), which points at a version mismatch or a
fault on that Node, and is investigated, not requeued. A choice id is
whatever the published question holds — any non-blank text, of any length.

The event has two versions, which differ only in the answers they carry.
Version 1 carries single-choice answers only. Version 2 carries the
answers of every [question type](question-types.md). The Node sends each submission by
version 1 when that is enough, so Central has to be upgraded before the
first paper that uses another type, not before.

The event is put in the Node's sync Outbox in the same database
transaction that seals the attempt: a sealed submission and its queued
result exist together or not at all. The session's event log gets a
`result.queued` entry naming the sync event.

## On the Node

Nothing to do when sync was configured before the session: results wait
in the Outbox while the Node is offline and go out when the worker next
reaches Central.

Handing in never depends on sync. If a session was held while sync was
off or not yet configured on the Node (`LINUXLAB_SYNC_ENABLED`,
`LINUXLAB_NODE_ID`), the attempts are sealed and graded all the same and
nothing is queued. Once sync is configured, queue the whole session in
one command:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_exam_results queue --session <session_uuid>
```

It prints `queued <n> sealed submissions`, queues only what was never
queued (running it again prints `queued 0 sealed submissions`), and sends
nothing itself.

## On Central

Central stores each result as it arrives, as a read-only copy: exactly
one per submission, however many times the Node resends. A copy is never
changed or replaced. Central does not regrade and does not edit what a
Node sealed.

A result is **not** stored, and stays in the sync Inbox as evidence with
the reason, when

- its content does not match its content hash;
- it disagrees with the copy Central already holds for that submission;
- it is the same submission and the same grading number as the copy
  Central holds, but with another score or grading outcome;
- another submission is already held for the same attempt.

These are not retried into success by themselves; they point at a fault
on the sending Node and need investigation.

If storing failed for a passing reason (for example the database was
briefly unavailable), Central tries again the next time any Node
delivers. To do it at once:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_results receive
```

It prints, for example,

```
tried 12 received exam results: 10 stored, 1 already held, 1 not stored
```

- **tried** — received results the command looked at in this run;
- **stored** — new copies made;
- **already held** — the same result sent again; nothing changes. A later
  grading of a result Central already holds also counts here: regrades
  are not synced, and the copy keeps the grading it arrived with;
- **not stored** — left `failed` in the sync Inbox with the reason.

Every result that was never tried is tried, however many there are.
Results that failed before are tried again at most 500 per run, the
longest waiting first, so a run always ends; with more than 500 failed
results, run the command again. A count of `not stored` that does not go
down between runs is the cases listed above, not a passing fault.

## After a long outage

The worker retries a result a limited number of times
(`LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS`, `LINUXLAB_SYNC_RETRY_MAX_AGE`; see
[configuration.md](configuration.md)). With the defaults, a session held
through an outage of a few hours with the worker running leaves its
results in `dead_letter`: intact on the Node, but no longer sent on their
own.

The Node says so when it happens: the sync worker writes a warning to its
log (`... event(s) stopped being retried (dead_letter), cause: outage ...`,
with what to do first), and each
result that stopped is recorded on the Node as an incident with the code
`SYNC_DEAD_LETTER_TRANSIENT`, which `ops_lookup` shows (see
[Khi LinuxLab báo lỗi, tra ở đâu?](khi-linuxlab-bao-loi-tra-o-dau.md)).

When connectivity is back, put all of them in the queue again with one
command — no work per record:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --all --event-type-prefix exam.
```

It prints `requeued <n> dead-lettered events`. The next worker cycle
delivers them; Central keeps one copy per submission even if some had
already arrived.

That command takes only what the outage stopped. A result Central
**rejected** — `INVALID_PAYLOAD`, or any other permanent rejection — is
not requeued by it and must not be resent as it is: the same data gets
the same answer. The worker's warning and the command's error output name
each such group and its first response; the table is in
[sync-operations.md](sync-operations.md) ("Why an event stopped, and what
to do"). The sealed submission itself is intact on the Node either way.

To avoid the dead letters altogether for a session known to be offline,
stop the sync worker for its duration and start it afterwards: an event
that is never attempted uses no retry budget.

## Checking that nothing is missing

To see what Central holds for a session, which received results it could
not store and why, and whether a Node's signed dossier and Central agree
— sealed, received, missing, conflicting — see
[exam-dossier.md](exam-dossier.md) ("On Central").
