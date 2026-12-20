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
key.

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
- another submission is already held for the same attempt.

These are not retried into success by themselves; they point at a fault
on the sending Node and need investigation.

If storing failed for a passing reason (for example the database was
briefly unavailable), Central tries again the next time any Node
delivers. To do it at once:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_results receive
```

It prints `processed <n> received exam results`.

## After a long outage

The worker retries a result a limited number of times
(`LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS`, `LINUXLAB_SYNC_RETRY_MAX_AGE`; see
[configuration.md](configuration.md)). With the defaults, a session held
through an outage of a few hours with the worker running leaves its
results in `dead_letter`: intact on the Node, but no longer sent on their
own.

When connectivity is back, put all of them in the queue again with one
command — no work per record:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --all --event-type-prefix exam.
```

It prints `requeued <n> dead-lettered events`. The next worker cycle
delivers them; Central keeps one copy per submission even if some had
already arrived.

To avoid the dead letters altogether for a session known to be offline,
stop the sync worker for its duration and start it afterwards: an event
that is never attempted uses no retry budget.
