"""Read-only delivery status of sync events (ADR-016 section 3).

The public way for the operations lookup to answer "where is this result
now?" without reading sync's tables itself. Both tables exist on every
instance; a Node normally has Outbox rows and Central has Inbox rows, and
each function simply reports what this instance holds. Identifiers,
states, counters and timestamps only -- never an event payload.
"""

from .models import INBOX_FAILED, INBOX_RECEIVED, InboxMessage, OutboxMessage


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


def unprocessed_inbox_events(
    event_type, *, aggregate_id_range, source_node_id=None, source_node_range=None, limit=200
):
    """Receipt metadata for matching accepted events that still need processing."""
    rows = InboxMessage.objects.filter(
        event_type=event_type,
        aggregate_public_id__range=aggregate_id_range,
        processing_state__in=(INBOX_RECEIVED, INBOX_FAILED),
    )
    if source_node_id is not None:
        source_node_range = (source_node_id, source_node_id)
    if source_node_range is not None:
        rows = rows.filter(source_node__node_id__range=source_node_range)
    return [_inbox(row) for row in rows.select_related("source_node").order_by("-received_at", "-id")[:limit]]


def failed_inbox_events(event_type, *, limit=200):
    """Receipt metadata of the accepted events of one type whose
    processing failed, the longest waiting first, each with the reason
    the processor gave and when it last tried. The reason is the
    processor's own text; the payload is not returned."""
    rows = (
        InboxMessage.objects.filter(event_type=event_type, processing_state=INBOX_FAILED)
        .select_related("source_node")
        .order_by("received_at", "id")[:limit]
    )
    return [
        {
            **_inbox(row),
            "last_processing_attempt_at": row.last_processing_attempt_at,
            "processing_error": row.processing_error,
        }
        for row in rows
    ]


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


def find_nodes_by_id_prefix(hex_prefix):
    """Registered Nodes whose id starts with `hex_prefix` (the origin part
    of an operations code). One entry per Node id, with the display name
    and state of its most recent registration. Central only has rows."""
    from .models import NodeRegistration

    hex_prefix = hex_prefix.lower()
    found = {}
    for row in NodeRegistration.objects.order_by("id"):
        if row.node_id.hex.startswith(hex_prefix):
            found[row.node_id] = {"node_id": row.node_id, "display_name": row.display_name, "state": row.state}
    return list(found.values())


def describe_node(node_id):
    """Display name and state of one registered Node, or None."""
    from .models import NodeRegistration

    row = NodeRegistration.objects.filter(node_id=node_id).order_by("-id").first()
    if row is None:
        return None
    return {"node_id": row.node_id, "display_name": row.display_name, "state": row.state}


def last_received_from_node(node_id):
    """When this instance last stored any event from that Node, or None."""
    from django.db.models import Max

    return InboxMessage.objects.filter(source_node__node_id=node_id).aggregate(at=Max("received_at"))["at"]


def dead_letter_event_ids(event_types, *, failure_categories):
    """Event ids of dead-lettered Outbox events of the given types whose
    last failure was one of `failure_categories` -- for a module that
    re-arms ITS OWN event types (see linuxlab.ops.reports)."""
    return list(
        OutboxMessage.objects.filter(
            state="dead_letter",
            event_type__in=list(event_types),
            last_failure_category__in=list(failure_categories),
        ).values_list("event_id", flat=True)
    )
