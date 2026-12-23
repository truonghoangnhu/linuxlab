# Sync operations

Node → Central sync moves completed learner activity events from a Node's
local Outbox to Central's durable Inbox over `HTTPS POST
/api/v1/sync/events/`, authenticated with a bearer credential Central
issued to that Node. Content/configuration only ever flows the other way
(Central → Node, as signed `.llpkg` packages) — this document covers the
learner-event direction only.

Never rewrite `OutboxMessage` or `InboxMessage` rows directly with SQL to
"fix" a stuck sync state. Every state transition is meant to happen
through the real ingestion/worker code paths below, because those paths
enforce the idempotency and trust guarantees (unique event IDs, hashed
credential checks, atomic claim/lease) that a manual SQL edit would
bypass.

## Node provisioning

A Node must be provisioned by Central before it can sync. There is no
self-service enrollment. On Central:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node issue --name "Lab A"
```

This prints the new Node's UUID and a plaintext bearer secret **exactly
once**. Copy both into the Node's `node.env` as `LINUXLAB_NODE_ID` and
`LINUXLAB_SYNC_SECRET` immediately — Central stores only a password hash
of the secret and cannot show it again.

## Credential rotate / revoke

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node rotate <node_uuid>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node revoke <node_uuid>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node issue --name "Lab A" --node-id <node_uuid>
```

`issue`, `rotate` and `revoke` accept an optional `--reason "…"`; it is kept in the
operations trace next to who ran the command (never the secret itself).

`rotate` issues a new secret (again printed once). There is no grace
window: the previous secret stops authenticating the moment the command
succeeds, so update the Node's `LINUXLAB_SYNC_SECRET` and restart its sync
worker right away.

`revoke` disables the Node's registration immediately. A revoked Node's
sync attempts fail authentication (HTTP 401/403); its local learning
continues uninterrupted (see "Central unreachable" below). To bring the
same Node back, `issue` again with its existing `--node-id` (only valid
while that Node has no active registration), apply the new secret, then
requeue the events that were dead-lettered meanwhile (see "Requeue"
below).

## Running the worker

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events --once   # single flush cycle
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events           # continuous loop, for service-manager use
```

The worker never runs as a background thread inside the Gunicorn web
process — it is a separate, explicitly supervised process. No reference
systemd unit ships for it yet (`deploy/systemd/linuxlab-node.service` only
runs Gunicorn); supervise it with your own service definition matching
your host's conventions. `--once` is useful for a manual check or a
cron-style invocation; the no-flag continuous loop is meant for a
long-running supervised service and backs off after an auth or protocol
fault before retrying. Each cycle prints one summary line:

```
claimed=<n> delivered=<n> dead_lettered=<n> released_transient=<n> released_auth_failure=<n> auth_fault=<bool> protocol_fault=<bool>
```

The line counts learner results (business events) only. In the same cycle
the worker also sends this Node's operation reports for Central's lookup
(see [Khi LinuxLab báo lỗi, tra ở đâu?](khi-linuxlab-bao-loi-tra-o-dau.md));
those travel in a separate pass and never change these numbers. A report
that an outage dead-lettered is re-sent by the worker on its own — only
learner results need the explicit `requeue` below.

To check the Node's credential against Central without sending any event,
run the read-only remote diagnostics on the Node (they issue one
authenticated `GET /api/v1/sync/probe/`, which writes nothing on either
side):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py diagnose_deployment --mode remote
```

## Central unreachable / Node offline

If Central cannot be reached, learners are unaffected — Node grades and
records attempts locally regardless of sync state, and the Outbox keeps
every event.

Delivery retries are bounded, though. Each failed delivery attempt of a
pending event counts against `LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS` (default
10) and `LINUXLAB_SYNC_RETRY_MAX_AGE` (default 86400 seconds, measured
from the event's first failed attempt); when either is exhausted the
event becomes `dead_letter` and is no longer retried automatically. With
the default backoff, a continuously running worker can use up ten
attempts within roughly 20–45 minutes of Central being unreachable. An
event that is never attempted (the worker is not running, or the event is
created while the others are waiting) uses no budget.

For a planned or long offline period, either stop the sync worker until
connectivity is back, or raise the two limits in `node.env` beforehand.
After the outage, requeue any event that did reach `dead_letter` (see
"Requeue" below) — nothing is lost, but those events are not resent on
their own.

## Diagnosing pending / dead-letter state

There is no dedicated inspection command or admin screen for
`OutboxMessage`/`InboxMessage` in Phase 1. Inspect them read-only through
the Django shell:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py shell -c \
  "from linuxlab.sync.models import OutboxMessage; \
   print(list(OutboxMessage.objects.filter(state='pending').values('event_id','attempts','next_attempt_at')))"
```

Read methods (`filter`, `get`, `values`, ...) are always safe; the
underlying model deliberately blocks any direct `save()` / `update()` /
`delete()` outside its own service functions, so there is no way to "fix"
a row this way even by mistake.

Outbox states: `pending` → `in_flight` (claimed, leased) → `delivered`, or
`dead_letter`. An event is dead-lettered when Central permanently rejects
it (unsupported event type/schema version, invalid payload, a malformed
request, or a 413 payload-too-large that survives batch bisection), when
the Node's credential is rejected (401/403), or when a transient failure
(timeout, 5xx, lost ACK, rate limiting) has exhausted the retry budget
above. Until then a transient failure returns the event to `pending` with
an increased backoff delay.

Count events per state, and list dead-lettered ones with the recorded
reason:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py shell -c \
  "from django.db.models import Count; from linuxlab.sync.models import OutboxMessage; \
   print(list(OutboxMessage.objects.values('state').annotate(n=Count('id')))); \
   print(list(OutboxMessage.objects.filter(state='dead_letter').values('event_id','attempts','last_failure_category','last_http_status')))"
```

## Requeue

`dead_letter` is terminal until an operator explicitly resets the event.
One event, by its `event_id`:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --event-id <event_uuid>
```

`requeue` only resets that one Outbox row to `pending` with a fresh retry
budget; it sends nothing itself. The next ordinary worker cycle delivers
it. Central ingestion is idempotent per `event_id`, so requeueing an
event Central already holds does not create a duplicate. Fix the cause
first (connectivity, credential, version mismatch) — requeueing into the
same fault only dead-letters the event again.

### Why an event stopped, and what to do

When a cycle dead-letters events the worker writes a warning to its log,
one line per cause, with how many events wait and what to do first; each
event is also recorded as an incident on the Node. The cause decides the
response — a requeue is right only when the events are sound and the
channel was the problem:

| Cause (as the worker names it) | What happened | First response |
| --- | --- | --- |
| `outage` | Central could not be reached, or rate limited, until the retry budget ran out | Restore the connection to Central, then `sync_events requeue --all` |
| `authentication` | Central refused the Node's credential (HTTP 401/403) | Check `LINUXLAB_NODE_ID`, `LINUXLAB_SYNC_SECRET` and the Node's registration on Central; when the remote diagnostics pass, `sync_events requeue --all --cause authentication` |
| `protocol` | Central refused the request itself as malformed (HTTP 400) | Check the sync protocol: the LinuxLab versions on the Node and on Central. Do not requeue before it is fixed |
| `invalid_payload` | Central rejected the event's data (`INVALID_PAYLOAD`) | Investigate the data and the contract Central holds for that event type. Do not requeue: the same data is rejected again |
| `rejected` | Any other permanent rejection (the code is on the Outbox row and in the incident) | Fix the cause first; do not requeue before that |

For the last three, once the cause is fixed, requeue each event by its
id (`--event-id`). They are never part of a bulk requeue.

### Requeue many at once

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --all
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --all --event-type-prefix exam.
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events requeue --all --cause authentication
```

`requeue --all` resets the dead letters an outage left (`--cause outage`,
the default); `--cause authentication` resets the ones a refused
credential left, after it was fixed. `--event-type-prefix` keeps either to
one family of events by the beginning of its event type. The command
prints `requeued <n> dead-lettered events`, and on its error output one
line for each other cause that still has dead letters, with what to do
about them. Each row is reset exactly as `--event-id` resets one; rows in
any other state are left alone, and nothing is sent by the command.
`--all` and `--event-id` cannot be combined. Exam results are covered in
[exam-results.md](exam-results.md).

## HTTP 400 vs 413

The sync endpoint distinguishes:

- **413** — the request body exceeds `LINUXLAB_SYNC_BATCH_MAX_BYTES`, or
  the event count in the batch exceeds `LINUXLAB_SYNC_BATCH_MAX_EVENTS`.
  The worker bisects the batch and retries the surviving events
  separately; a single event that is itself oversized is dead-lettered as
  `EVENT_TOO_LARGE` and does not block its neighbors.
- **400** — the request body is not valid JSON, or does not match the
  expected envelope shape. This is a request-level protocol failure that
  will not resolve on its own: every event claimed in that batch is
  dead-lettered at once, the worker prints a warning and reports
  `protocol_fault=True`, and the continuous worker pauses before its next
  cycle.
- **401/403** — the bearer credential is missing, unknown, wrong, or
  belongs to a revoked/superseded registration. Every event attempted
  with the rejected credential is dead-lettered and the cycle reports
  `auth_fault=True`. Resolve it by reissuing/rotating the Node's
  credential (see above), updating `node.env`, restarting the worker, and
  requeueing the affected events.
- **429** — Central is rate limiting. Treated like a transient failure,
  honouring a valid `Retry-After` in place of the computed backoff.

## Retry / backoff

Ordinary transient failures (timeout, 5xx, unconfirmed ACK, 429) use
full-jitter exponential backoff and a bounded retry budget (Node-only
settings, consumed in `linuxlab/sync/outbox.py`):

```
LINUXLAB_SYNC_BACKOFF_BASE_SECONDS=5      # default
LINUXLAB_SYNC_BACKOFF_CAP_SECONDS=3600    # default; must be greater than the base
LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS=10       # default; failed attempts before dead_letter
LINUXLAB_SYNC_RETRY_MAX_AGE=86400         # default, seconds since the first failed attempt
```

The delay before retry *n* is a random duration between zero and
`min(cap, base × 2^(n-1))`. 401/403 auth faults and the HTTP 400
protocol-fault path are not retried at all — see
[configuration.md](configuration.md) for the full settings reference.
