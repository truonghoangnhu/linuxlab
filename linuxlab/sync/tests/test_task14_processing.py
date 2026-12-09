"""Task 14 Central processor boundary (T14-D12): RECEIVED -> PROCESSED |
FAILED, never touching Attempt/Result/Progress or Node ACK/delivery
semantics.
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import connections
from django.test import override_settings
from django.utils import timezone

from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.models import INBOX_FAILED, INBOX_PROCESSED, INBOX_RECEIVED, InboxMessage
from linuxlab.sync.processing import process_inbox_event, process_received_events

pytestmark = pytest.mark.django_db


def _make_inbox_message(**overrides):
    # Node registration provisioning is Central-only; enable the
    # capability just for this explicit issue call and let it restore
    # immediately after (never enabled globally in conftest).
    with override_settings(LINUXLAB_CAN_RECEIVE_SYNC_EVENTS=True):
        credential = issue_node_registration("Test Node")
    from linuxlab.sync.models import NodeRegistration, _insert_immutable_row

    node = NodeRegistration.objects.get(node_id=credential.node_id)
    now = timezone.now()
    fields = {
        "event_id": uuid.uuid4(),
        "source_node": node,
        "event_type": "activity.completed",
        "schema_version": 1,
        "occurred_at": now,
        "aggregate_type": "attempt",
        "aggregate_public_id": uuid.uuid4(),
        "payload": {"score": 1, "max_score": 1},
    }
    fields.update(overrides)
    return _insert_immutable_row(InboxMessage, **fields)


class _SucceedingProcessor:
    def __init__(self):
        self.seen = []

    def process(self, inbox_message):
        self.seen.append(inbox_message.pk)


class _FailingProcessor:
    def process(self, inbox_message):
        raise ValueError("simulated processor failure")


def test_accepted_inbox_message_begins_received():
    row = _make_inbox_message()

    assert row.processing_state == INBOX_RECEIVED


def test_successful_processor_marks_processed_with_timestamp():
    row = _make_inbox_message()
    now = timezone.now()
    processor = _SucceedingProcessor()

    result = process_inbox_event(row, processor, now=now)

    assert result == INBOX_PROCESSED
    refreshed = InboxMessage.objects.get(pk=row.pk)
    assert refreshed.processing_state == INBOX_PROCESSED
    assert refreshed.processed_at == now
    assert processor.seen == [row.pk]


def test_failing_processor_marks_failed_with_safe_error_metadata():
    row = _make_inbox_message()

    result = process_inbox_event(row, _FailingProcessor())

    assert result == INBOX_FAILED
    refreshed = InboxMessage.objects.get(pk=row.pk)
    assert refreshed.processing_state == INBOX_FAILED
    assert "simulated processor failure" in refreshed.processing_error
    assert refreshed.processed_at is None


def test_processing_failure_leaves_event_envelope_unchanged():
    row = _make_inbox_message()

    process_inbox_event(row, _FailingProcessor())

    refreshed = InboxMessage.objects.get(pk=row.pk)
    assert refreshed.event_id == row.event_id
    assert refreshed.event_type == row.event_type
    assert refreshed.payload == row.payload
    assert refreshed.aggregate_public_id == row.aggregate_public_id


def test_processing_does_not_mutate_learning_domain_models():
    from linuxlab.learning.models import Attempt, Result

    row = _make_inbox_message()
    before_attempts = Attempt.objects.count()
    before_results = Result.objects.count()

    process_inbox_event(row, _SucceedingProcessor())
    process_inbox_event(row, _FailingProcessor())

    assert Attempt.objects.count() == before_attempts
    assert Result.objects.count() == before_results


def test_failed_messages_are_left_alone_unless_the_owner_asks_for_a_retry():
    row = _make_inbox_message(event_type="ops.operation.reported")
    process_inbox_event(row, _FailingProcessor())
    processor = _SucceedingProcessor()

    assert process_received_events("ops.operation.reported", processor) == 0
    assert InboxMessage.objects.get(pk=row.pk).processing_state == INBOX_FAILED

    assert process_received_events("ops.operation.reported", processor, retry_failed=True) == 1
    refreshed = InboxMessage.objects.get(pk=row.pk)
    assert refreshed.processing_state == INBOX_PROCESSED
    assert refreshed.processing_error == ""
    assert refreshed.processed_at is not None
    assert processor.seen == [row.pk]
    # Processed now: a further retry does not run the processor again.
    assert process_received_events("ops.operation.reported", processor, retry_failed=True) == 0


def test_unprocessed_inbox_events_reports_received_and_failed_but_never_the_payload():
    from linuxlab.sync.status import unprocessed_inbox_events

    aggregate = uuid.UUID("abcdef01-2345-4000-8000-000000000001")
    failed = _make_inbox_message(event_type="ops.operation.reported", aggregate_public_id=aggregate)
    process_inbox_event(failed, _FailingProcessor())
    node_id = failed.source_node.node_id
    low = uuid.UUID("abcdef012345" + "0" * 20)
    high = uuid.UUID("abcdef012345" + "f" * 20)

    found = unprocessed_inbox_events(
        "ops.operation.reported", aggregate_id_range=(low, high), source_node_id=node_id
    )
    assert [item["event_id"] for item in found] == [failed.event_id]
    assert found[0]["processing_state"] == INBOX_FAILED
    assert "payload" not in found[0]
    assert "processing_error" not in found[0]

    process_inbox_event(failed, _SucceedingProcessor())
    assert unprocessed_inbox_events(
        "ops.operation.reported", aggregate_id_range=(low, high), source_node_id=node_id
    ) == []


def test_retry_batch_moves_a_still_failing_legacy_row_behind_other_failures():
    first = _make_inbox_message(processing_state=INBOX_FAILED)
    second = _make_inbox_message(processing_state=INBOX_FAILED)

    class Processor:
        def process(self, inbox_message):
            if inbox_message.event_id == first.event_id:
                raise ValueError("report still unavailable")

    processor = Processor()
    assert process_received_events(first.event_type, processor, limit=1, retry_failed=True) == 1
    assert process_received_events(first.event_type, processor, limit=1, retry_failed=True) == 1

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.processing_state == INBOX_FAILED
    assert second.processing_state == INBOX_PROCESSED


@pytest.mark.django_db(transaction=True)
def test_concurrent_retry_does_not_process_an_inbox_message_twice():
    row = _make_inbox_message(processing_state=INBOX_FAILED)
    processing = Event()
    release = Event()

    class BlockingProcessor:
        def process(self, inbox_message):
            processing.set()
            if not release.wait(timeout=10):
                raise TimeoutError("test did not release the processor")

    def retry_in_worker():
        try:
            return process_received_events(row.event_type, BlockingProcessor(), retry_failed=True)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(retry_in_worker)
        try:
            assert processing.wait(timeout=10)
            second = process_received_events(row.event_type, _SucceedingProcessor(), retry_failed=True)
        finally:
            release.set()
        assert first.result(timeout=10) == 1

    assert second == 0
    row.refresh_from_db()
    assert row.processing_state == INBOX_PROCESSED
