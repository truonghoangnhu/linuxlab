"""Read-only result dump for pilot reconciliation (Node or Central).

    DJANGO_SETTINGS_MODULE=linuxlab.settings.node    .venv/bin/python manage.py shell < docs/pilot/dump_results.py > node.json
    DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py shell < docs/pilot/dump_results.py > central.json

On a Node it lists every submitted installed Attempt with its Result and
the state of every Outbox event. On Central it lists every received
activity.completed Inbox event. It only reads: no row is created,
changed or deleted, and nothing is sent. Output is one JSON object on
the last line of stdout (identifiers and scores only -- no answers, no
answer keys, no credentials).
"""

import json

from django.conf import settings
from django.db.models import Count

profile = settings.LINUXLAB_PROFILE
report = {"profile": profile}

if profile == "node":
    from linuxlab.learning.models import Attempt, Result
    from linuxlab.sync.models import OutboxMessage

    results = {r.attempt_id: r for r in Result.objects.all()}
    attempts = Attempt.objects.filter(installed_activity_version__isnull=False).select_related("learner")
    report["attempts_started"] = attempts.count()
    report["submitted"] = [
        {
            "attempt_public_id": str(a.public_id),
            "learner_public_id": str(a.learner.public_id),
            "score": results[a.pk].score if a.pk in results else None,
            "max_score": results[a.pk].max_score if a.pk in results else None,
        }
        for a in attempts
        if a.submitted_at is not None
    ]
    report["outbox_states"] = {
        row["state"]: row["n"] for row in OutboxMessage.objects.values("state").annotate(n=Count("id"))
    }
    report["outbox"] = [
        {
            "event_id": str(o.event_id),
            "attempt_public_id": str(o.aggregate_public_id),
            "state": o.state,
            "attempts": o.attempts,
        }
        for o in OutboxMessage.objects.all()
    ]
elif profile == "central":
    from linuxlab.sync.models import InboxMessage

    inbox = InboxMessage.objects.filter(event_type="activity.completed").select_related("source_node")
    report["received"] = [
        {
            "event_id": str(m.event_id),
            "node_id": str(m.source_node.node_id),
            "attempt_public_id": m.payload.get("attempt_public_id"),
            "learner_public_id": m.payload.get("learner_public_id"),
            "score": m.payload.get("score"),
            "max_score": m.payload.get("max_score"),
            "received_at": m.received_at.isoformat(),
        }
        for m in inbox
    ]
else:
    raise SystemExit(f"unsupported profile for a pilot dump: {profile}")

print(json.dumps(report, sort_keys=True))
