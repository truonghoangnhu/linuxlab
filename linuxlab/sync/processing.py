"""Task 14 Central processor boundary (T14-D12).

process_inbox_event() runs a caller-supplied SyncEventProcessor against
one already-accepted InboxMessage and records ONLY processing metadata
(processing_state, last_processing_attempt_at, processed_at,
processing_error) -- it never mutates
Attempt, Result, or Progress, and has no effect whatsoever on Node
ACK/delivery semantics (those already completed, durably, at ingest
time in linuxlab.sync.ingestion). Task 14 defines no processor that
writes Central learning aggregates; that is out of this task's scope.
"""

from typing import Protocol

from django.db import transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import (
    INBOX_FAILED,
    INBOX_PROCESSED,
    INBOX_RECEIVED,
    InboxMessage,
    _write_immutable_row_fields,
)


class SyncEventProcessor(Protocol):
    """Caller-supplied processing logic for one accepted InboxMessage.
    Raise any exception to signal failure; process_inbox_event() catches
    it and records processing_state=FAILED with a safe string summary,
    never letting a processor's failure propagate into the ingestion
    boundary or affect Node ACK/delivery semantics."""

    def process(self, inbox_message: InboxMessage) -> None: ...


def process_inbox_event(inbox_message, processor, now=None):
    """Run `processor` against `inbox_message`, then write exactly the
    processing-metadata outcome -- PROCESSED on success, FAILED on any
    exception. Returns the resulting
    processing_state. The Inbox event envelope itself is never touched
    here (only linuxlab.sync.ingestion's insert can set those fields)."""
    now = now or timezone.now()
    try:
        with transaction.atomic():
            processor.process(inbox_message)
    except Exception as exc:  # noqa: BLE001 -- this boundary must isolate
        # any caller-supplied processor's failure so it can never crash
        # or roll back the durable ingestion/ACK path that already
        # completed before processing ever runs.
        _write_immutable_row_fields(
            inbox_message,
            processing_state=INBOX_FAILED,
            last_processing_attempt_at=now,
            processing_error=str(exc),
        )
        return INBOX_FAILED

    _write_immutable_row_fields(
        inbox_message,
        processing_state=INBOX_PROCESSED,
        last_processing_attempt_at=now,
        processed_at=now,
        processing_error="",
    )
    return INBOX_PROCESSED


def process_received_events(event_type, processor, *, limit=500, retry_failed=False):
    """Process a bounded batch of accepted events of one type on Central.

    An idempotent processor can opt in to retrying failures. Order that
    batch by receipt or last attempt so a persistent failure cannot keep
    other rows waiting. Return the number attempted by this caller.
    """
    states = (INBOX_RECEIVED, INBOX_FAILED) if retry_failed else (INBOX_RECEIVED,)
    messages = InboxMessage.objects.filter(event_type=event_type, processing_state__in=states)
    order = (Coalesce("last_processing_attempt_at", "received_at"), "id") if retry_failed else ("id",)
    message_ids = list(messages.order_by(*order).values_list("pk", flat=True)[:limit])
    attempted = 0
    for message_id in message_ids:
        with transaction.atomic():
            message = (
                messages.select_related("source_node")
                .select_for_update(skip_locked=True, of=("self",))
                .filter(pk=message_id)
                .first()
            )
            if message is not None:
                process_inbox_event(message, processor)
                attempted += 1
    return attempted
