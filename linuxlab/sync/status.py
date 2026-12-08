"""Read-only delivery status of sync events (ADR-016 section 3).

The public way for the operations lookup to answer "where is this result
now?" without reading sync's tables itself. Both tables exist on every
instance; a Node normally has Outbox rows and Central has Inbox rows, and
each function simply reports what this instance holds. Identifiers,
states, counters and timestamps only -- never an event payload.
"""

from .models import InboxMessage, OutboxMessage


def _outbox(row):
    return {
        "event_id": row.event_id,
        "event_type": row.event_type,
        "aggregate_type": row.aggregate_type,
        "aggregate_public_id": row.aggregate_public_id,
        "state": row.state,
        "attempts": row.attempts,
        "created_at": row.created_at,
        "first_failure_at": row.first_failure_at,
        "next_attempt_at": row.next_attempt_at,
        "delivered_at": row.delivered_at,
        "last_failure_category": row.last_failure_category,
        "last_http_status": row.last_http_status,
        "rejection_code": row.rejection_code,
    }


def _inbox(row):
    return {
        "event_id": row.event_id,
        "event_type": row.event_type,
        "aggregate_type": row.aggregate_type,
        "aggregate_public_id": row.aggregate_public_id,
        "source_node_id": row.source_node.node_id,
        "occurred_at": row.occurred_at,
        "received_at": row.received_at,
        "processing_state": row.processing_state,
    }


def describe_outbox_event(event_id):
    """This instance's Outbox view of one event (a Node: has it left yet,
    how many delivery attempts, why the last one failed), or None."""
    row = OutboxMessage.objects.filter(event_id=event_id).first()
    return _outbox(row) if row is not None else None


def describe_inbox_event(event_id):
    """This instance's Inbox view of one event (Central: did it arrive,
    from which Node, when), or None."""
    row = InboxMessage.objects.select_related("source_node").filter(event_id=event_id).first()
    return _inbox(row) if row is not None else None


def events_for_aggregate(aggregate_public_id):
    """Event ids this instance holds about one aggregate (for example one
    attempt), Outbox and Inbox together, oldest first."""
    outbox = OutboxMessage.objects.filter(aggregate_public_id=aggregate_public_id).values_list(
        "event_id", "created_at"
    )
    inbox = InboxMessage.objects.filter(aggregate_public_id=aggregate_public_id).values_list(
        "event_id", "received_at"
    )
    ordered = sorted({*outbox, *inbox}, key=lambda pair: pair[1])
    seen, result = set(), []
    for event_id, _at in ordered:
        if event_id not in seen:
            seen.add(event_id)
            result.append(event_id)
    return result


def outbox_state_counts():
    """How many Outbox events this instance holds per state."""
    from django.db.models import Count

    return {
        row["state"]: row["n"] for row in OutboxMessage.objects.values("state").annotate(n=Count("id"))
    }
