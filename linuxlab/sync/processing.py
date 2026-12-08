"""Task 14 Central processor boundary (T14-D12).

process_inbox_event() runs a caller-supplied SyncEventProcessor against
one already-accepted InboxMessage and records ONLY processing metadata
(processing_state, processed_at, processing_error) -- it never mutates
Attempt, Result, or Progress, and has no effect whatsoever on Node
ACK/delivery semantics (those already completed, durably, at ingest
time in linuxlab.sync.ingestion). Task 14 defines no processor that
writes Central learning aggregates; that is out of this task's scope.
"""

from typing import Protocol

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
    processing-metadata outcome -- RECEIVED -> PROCESSED on success,
    RECEIVED -> FAILED on any exception. Returns the resulting
    processing_state. A FAILED message given to it again (see
    process_received_events' `retry_failed`) moves the same way. The
    Inbox event envelope itself is never touched here (only
    linuxlab.sync.ingestion's insert can set those fields)."""
    now = now or timezone.now()
    try:
        processor.process(inbox_message)
    except Exception as exc:  # noqa: BLE001 -- this boundary must isolate
        # any caller-supplied processor's failure so it can never crash
        # or roll back the durable ingestion/ACK path that already
        # completed before processing ever runs.
        _write_immutable_row_fields(
            inbox_message,
            processing_state=INBOX_FAILED,
            processing_error=str(exc),
        )
        return INBOX_FAILED

    _write_immutable_row_fields(
        inbox_message,
        processing_state=INBOX_PROCESSED,
        processed_at=now,
        processing_error="",
    )
    return INBOX_PROCESSED


def process_received_events(event_type, processor, *, limit=500, retry_failed=False):
    """Run `processor` over the accepted-but-unprocessed (RECEIVED) Inbox
    messages of exactly one `event_type`, oldest first, through
    process_inbox_event() above. Returns how many were attempted.

    This is the public way for the module that owns an event type to
    consume its own accepted events on Central (ADR-016 section 6) without
    reading InboxMessage itself. Calling it again is harmless: a message
    leaves RECEIVED the first time it is processed, whatever the outcome.

    `retry_failed=True` also runs the processor again over that type's
    FAILED messages -- those that failed on an EARLIER call, before the
    RECEIVED ones, so a message is never tried twice in one call -- with a
    limit of their own so that a backlog of failures never starves new
    events. Only an owner
    whose processor is idempotent per event may ask for it: the Node was
    already ACKed and will not resend, so a processing failure caused by a
    transient error is otherwise never recovered (GitHub Issue #6).
    """
    attempted = _process_in_state(event_type, processor, INBOX_FAILED, limit) if retry_failed else 0
    return attempted + _process_in_state(event_type, processor, INBOX_RECEIVED, limit)


def _process_in_state(event_type, processor, processing_state, limit):
    messages = list(
        InboxMessage.objects.filter(event_type=event_type, processing_state=processing_state)
        .select_related("source_node")
        .order_by("id")[:limit]
    )
    for message in messages:
        process_inbox_event(message, processor)
    return len(messages)
