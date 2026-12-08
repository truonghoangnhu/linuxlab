"""Retention of operations trace data (ADR-016 section 8).

Two classes of OperationRecord, because they are worth keeping for very
different lengths of time:

* routine  -- successful reads and searches with no incident attached.
              High volume, low value once the period for questions about
              "who looked at what" has passed.
* evidence -- everything else: any change, submission, grading, sync
              step, administration, export, every denied or failed
              operation, and every record tied to an incident.

Incidents and bug records are never purged by this module.

Purging is the ONE sanctioned removal from the append-only table. It is
explicit (a cut-off date and a reason are required), it never happens on
a schedule this code starts by itself, and it leaves a record of its own:
who purged which class, up to when, how many rows, and why.
"""

from django.db import models, transaction

from . import trace
from .models import OperationRecord

ROUTINE = "routine"
EVIDENCE = "evidence"
CLASSES = (ROUTINE, EVIDENCE)

_ROUTINE_ACTIONS = (OperationRecord.Action.READ, OperationRecord.Action.SEARCH)


def _class_queryset(record_class, before):
    routine = models.Q(
        action__in=_ROUTINE_ACTIONS,
        outcome=OperationRecord.Outcome.SUCCESS,
        incident_id__isnull=True,
    )
    queryset = OperationRecord.objects.filter(occurred_at__lt=before)
    if record_class == ROUTINE:
        return queryset.filter(routine)
    if record_class == EVIDENCE:
        return queryset.exclude(routine)
    raise ValueError(f"unknown record class: {record_class}")


def count_purgeable(record_class, before) -> int:
    return _class_queryset(record_class, before).count()


@transaction.atomic
def purge(record_class, before, *, actor, reason) -> int:
    """Delete one class of operation records older than `before` and record
    the purge itself in the same transaction."""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("a reason is required to purge trace records")
    queryset = _class_queryset(record_class, before)
    deleted, _per_model = models.QuerySet.delete(queryset)  # bypasses the append-only guard, here only
    with trace.ensure_operation(component="ops", entry_point="service:ops.retention"):
        trace.record_step(
            "trace.purged",
            required=True,
            component="ops",
            action=OperationRecord.Action.DELETE,
            object_type="trace",
            object_count=deleted,
            scope={"class": record_class, "before": before.isoformat()},
            reason=reason,
            **({} if trace.current_operation().actor_id else {"actor_kind": "operator", "actor_id": str(actor)}),
        )
    return deleted
