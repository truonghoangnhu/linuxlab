"""Phase 2 backlog E12 (ADR-017 point 8; requirement R29): after a long
outage an operator puts every dead-lettered result back in the queue with
one action, not one per record. requeue_dead_letters() is a loop over the
sole requeue authority, requeue_outbox_message(): it adds no rule of its
own.
"""

import io
import uuid
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from linuxlab.sync.models import (
    OUTBOX_DEAD_LETTER,
    OUTBOX_DELIVERED,
    OUTBOX_IN_FLIGHT,
    OUTBOX_PENDING,
    OutboxMessage,
    _insert_immutable_row,
)
from linuxlab.sync.outbox import OutboxRequeueError, requeue_dead_letters

pytestmark = pytest.mark.django_db


@pytest.fixture
def worker(settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = True
    settings.LINUXLAB_SYNC_ENABLED = True
    settings.LINUXLAB_NODE_ID = str(uuid.uuid4())
    settings.LINUXLAB_SYNC_SECRET = "the-secret"
    settings.LINUXLAB_CENTRAL_URL = "https://central.example.org"


def _row(event_type="exam.submission.sealed", state=OUTBOX_DEAD_LETTER):
    now = timezone.now()
    dead = state == OUTBOX_DEAD_LETTER
    return _insert_immutable_row(
        OutboxMessage,
        event_id=uuid.uuid4(),
        domain_event=None,
        event_type=event_type,
        schema_version=1,
        source_node_id=uuid.uuid4(),
        occurred_at=now,
        aggregate_type="x",
        aggregate_public_id=uuid.uuid4(),
        payload={},
        state=state,
        attempts=10 if dead else 0,
        first_failure_at=now - timedelta(hours=4) if dead else None,
        last_failure_category="TRANSIENT_FAILURE" if dead else "",
        rejection_code="",
        rejection_reason="delivery failure" if dead else "",
        next_attempt_at=now,
        claimed_at=now if state == OUTBOX_IN_FLIGHT else None,
        lease_until=now + timedelta(minutes=5) if state == OUTBOX_IN_FLIGHT else None,
        claim_token=uuid.uuid4() if state == OUTBOX_IN_FLIGHT else None,
        delivered_at=now if state == OUTBOX_DELIVERED else None,
    )


def _state(row):
    return OutboxMessage.objects.get(pk=row.pk).state


def test_every_dead_letter_goes_back_in_the_queue_with_a_fresh_budget(worker):
    dead = [_row(), _row(), _row(event_type="activity.completed")]

    assert requeue_dead_letters() == 3

    for row in dead:
        stored = OutboxMessage.objects.get(pk=row.pk)
        assert (stored.state, stored.attempts, stored.first_failure_at) == (OUTBOX_PENDING, 0, None)
        assert stored.last_failure_category == ""


def test_rows_that_are_not_dead_letters_are_left_alone(worker):
    others = [_row(state=state) for state in (OUTBOX_PENDING, OUTBOX_IN_FLIGHT, OUTBOX_DELIVERED)]
    before = [(row.state, row.claim_token, row.delivered_at) for row in others]

    assert requeue_dead_letters() == 0

    stored = [OutboxMessage.objects.get(pk=row.pk) for row in others]
    assert [(row.state, row.claim_token, row.delivered_at) for row in stored] == before


def test_the_requeue_can_be_kept_to_one_family_of_events(worker):
    exam = _row()
    lesson = _row(event_type="activity.completed")

    assert requeue_dead_letters(event_type_prefix="exam.") == 1

    assert _state(exam) == OUTBOX_PENDING
    assert _state(lesson) == OUTBOX_DEAD_LETTER


@pytest.mark.parametrize("prefix", ["", 7, "x" * 256])
def test_a_prefix_that_cannot_be_one_is_refused(worker, prefix):
    row = _row()

    with pytest.raises(OutboxRequeueError):
        requeue_dead_letters(event_type_prefix=prefix)

    assert _state(row) == OUTBOX_DEAD_LETTER


def test_nothing_is_requeued_where_the_worker_is_not_configured(settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = False
    row = _row()

    with pytest.raises(OutboxRequeueError, match="requeue configuration unavailable"):
        requeue_dead_letters()

    assert _state(row) == OUTBOX_DEAD_LETTER


def test_an_unconfigured_worker_is_refused_even_with_nothing_to_requeue(settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = False

    with pytest.raises(OutboxRequeueError, match="requeue configuration unavailable"):
        requeue_dead_letters()


def test_requeueing_creates_no_row_and_sends_nothing(worker, monkeypatch):
    _row()
    monkeypatch.setattr(
        "linuxlab.sync.transports.HttpSyncTransport.send_batch",
        lambda *args, **kwargs: pytest.fail("a requeue must not send"),
    )

    requeue_dead_letters()

    assert OutboxMessage.objects.count() == 1


# --- the operator's command ---------------------------------------------------------------


def _requeue(*arguments):
    out = io.StringIO()
    call_command("sync_events", "requeue", *arguments, stdout=out)
    return out.getvalue()


def test_the_operator_requeues_all_dead_letters_in_one_command(worker):
    rows = [_row(), _row(event_type="activity.completed")]

    assert _requeue("--all") == "requeued 2 dead-lettered events\n"

    assert [_state(row) for row in rows] == [OUTBOX_PENDING, OUTBOX_PENDING]


def test_the_operator_requeues_only_exam_results(worker):
    exam = _row()
    lesson = _row(event_type="activity.completed")

    assert _requeue("--all", "--event-type-prefix", "exam.") == "requeued 1 dead-lettered events\n"

    assert (_state(exam), _state(lesson)) == (OUTBOX_PENDING, OUTBOX_DEAD_LETTER)


def test_all_and_one_event_id_do_not_go_together(worker):
    row = _row()

    with pytest.raises(CommandError, match="--all"):
        _requeue("--all", "--event-id", str(row.event_id))

    assert _state(row) == OUTBOX_DEAD_LETTER


def test_a_prefix_is_only_for_requeueing_all(worker):
    row = _row()

    with pytest.raises(CommandError, match="--event-type-prefix"):
        _requeue("--event-id", str(row.event_id), "--event-type-prefix", "exam.")
    with pytest.raises(CommandError, match="requeue"):
        call_command("sync_events", "--all")
    with pytest.raises(CommandError, match="requeue"):
        call_command("sync_events", "--event-type-prefix", "exam.")

    assert _state(row) == OUTBOX_DEAD_LETTER


def test_the_command_says_why_nothing_was_requeued(settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = False
    _row()

    with pytest.raises(CommandError, match="requeue configuration unavailable"):
        _requeue("--all")
