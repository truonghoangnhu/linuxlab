"""Phase 2 backlog E12, review finding F06: what the operator is told to
do about a dead letter depends on why the event stopped. An outage is
followed by a requeue; data Central refuses is investigated, not sent
again; a refused request points at the protocol; a refused credential at
the Node's configuration. A bulk requeue takes one cause at a time and
never the events Central permanently rejected.
"""

import io
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from linuxlab.sync.dead_letters import (
    CAUSE_AUTHENTICATION,
    CAUSE_INVALID_PAYLOAD,
    CAUSE_OUTAGE,
    CAUSE_PROTOCOL,
    CAUSE_REJECTED,
    classify_dead_letter,
    dead_letter_guidance,
    dead_letter_summary,
)
from linuxlab.sync.management.commands.sync_events import Command
from linuxlab.sync.models import (
    OUTBOX_DEAD_LETTER,
    OUTBOX_PENDING,
    OutboxMessage,
    _insert_immutable_row,
)
from linuxlab.sync.outbox import FlushSummary, OutboxRequeueError, requeue_dead_letters

pytestmark = pytest.mark.django_db

OUTAGE = ("TRANSIENT_FAILURE", None, "")
RATE_LIMITED = ("RATE_LIMITED", 429, "")
AUTH = ("AUTH_OR_REGISTRATION_FAILURE", 401, "")
PROTOCOL = ("PERMANENT_REJECTION", 400, "")
INVALID_PAYLOAD = ("PERMANENT_REJECTION", None, "INVALID_PAYLOAD")
TOO_LARGE = ("PERMANENT_REJECTION", 413, "EVENT_TOO_LARGE")
OTHER_REJECTION = ("PERMANENT_REJECTION", None, "SOURCE_MISMATCH")


@pytest.fixture
def worker(settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = True
    settings.LINUXLAB_SYNC_ENABLED = True
    settings.LINUXLAB_NODE_ID = str(uuid.uuid4())
    settings.LINUXLAB_SYNC_SECRET = "the-secret"
    settings.LINUXLAB_CENTRAL_URL = "https://central.example.org"


def _dead(cause, event_type="exam.submission.sealed", state=OUTBOX_DEAD_LETTER):
    category, http_status, code = cause
    now = timezone.now()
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
        attempts=1,
        first_failure_at=now - timedelta(hours=4),
        last_failure_category=category,
        last_http_status=http_status,
        rejection_code=code,
        rejection_reason="delivery failure",
        next_attempt_at=now,
    )


def _state(row):
    return OutboxMessage.objects.get(pk=row.pk).state


# --- why an event stopped ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence", "cause"),
    [
        (OUTAGE, CAUSE_OUTAGE),
        (RATE_LIMITED, CAUSE_OUTAGE),
        (AUTH, CAUSE_AUTHENTICATION),
        (("AUTH_OR_REGISTRATION_FAILURE", 403, ""), CAUSE_AUTHENTICATION),
        (PROTOCOL, CAUSE_PROTOCOL),
        (INVALID_PAYLOAD, CAUSE_INVALID_PAYLOAD),
        (TOO_LARGE, CAUSE_REJECTED),
        (OTHER_REJECTION, CAUSE_REJECTED),
        (("", None, ""), CAUSE_REJECTED),
        (("SOMETHING_NEW", None, ""), CAUSE_REJECTED),
    ],
)
def test_a_dead_letter_is_put_in_one_group_by_its_failure_evidence(evidence, cause):
    assert classify_dead_letter(*evidence) == cause


def test_the_summary_counts_waiting_dead_letters_by_cause():
    for cause in (OUTAGE, OUTAGE, RATE_LIMITED, AUTH, INVALID_PAYLOAD, PROTOCOL, TOO_LARGE):
        _dead(cause)
    _dead(OUTAGE, state=OUTBOX_PENDING)
    _dead(OUTAGE, event_type="ops.incident.recorded")

    assert dead_letter_summary(exclude_event_type_prefix="ops.") == {
        CAUSE_OUTAGE: 3,
        CAUSE_AUTHENTICATION: 1,
        CAUSE_PROTOCOL: 1,
        CAUSE_INVALID_PAYLOAD: 1,
        CAUSE_REJECTED: 1,
    }
    assert dead_letter_summary()[CAUSE_OUTAGE] == 4
    assert dead_letter_summary(event_type_prefix="ops.") == {CAUSE_OUTAGE: 1}


def test_only_an_outage_is_answered_with_an_unconditional_requeue():
    outage = dead_letter_guidance(CAUSE_OUTAGE)
    assert "sync_events requeue --all" in outage
    assert "connection" in outage

    authentication = dead_letter_guidance(CAUSE_AUTHENTICATION)
    assert "LINUXLAB_SYNC_SECRET" in authentication
    assert authentication.index("credential") < authentication.index("requeue --all --cause authentication")

    protocol = dead_letter_guidance(CAUSE_PROTOCOL)
    assert "HTTP 400" in protocol
    assert "version" in protocol

    invalid = dead_letter_guidance(CAUSE_INVALID_PAYLOAD)
    assert "INVALID_PAYLOAD" in invalid
    assert "contract" in invalid

    rejected = dead_letter_guidance(CAUSE_REJECTED)
    assert "cause" in rejected

    for permanent in (protocol, invalid, rejected):
        assert "requeue --all" not in permanent
        assert "do not requeue" in permanent.lower()
        assert "--event-id" in permanent


# --- the worker's warning ------------------------------------------------------------------


def _warning_after(summary, settings):
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = True
    settings.LINUXLAB_SYNC_ENABLED = True
    settings.LINUXLAB_NODE_ID = str(uuid.uuid4())
    settings.LINUXLAB_SYNC_SECRET = "the-secret"
    settings.LINUXLAB_CENTRAL_URL = "https://central.example.org"
    out, err = io.StringIO(), io.StringIO()
    with (
        patch(
            "linuxlab.sync.management.commands.sync_events.flush_outbox",
            return_value=summary,
        ),
        patch.object(Command, "_build_transport", return_value=object()),
    ):
        call_command("sync_events", "--once", stdout=out, stderr=err)
    return err.getvalue()


def test_after_an_outage_the_worker_says_restore_the_connection_and_requeue(settings):
    _dead(OUTAGE)
    _dead(OUTAGE)

    warning = _warning_after(FlushSummary(claimed=2, dead_lettered=2), settings)

    assert "2 event(s)" in warning
    assert "sync_events requeue --all" in warning
    assert "INVALID_PAYLOAD" not in warning


def test_the_worker_does_not_tell_the_operator_to_requeue_refused_data(settings):
    """Regression (review of de6d690, F06): the warning named
    `sync_events requeue --all` for every dead letter, permanent
    rejections included."""
    _dead(INVALID_PAYLOAD)

    warning = _warning_after(FlushSummary(claimed=1, dead_lettered=1), settings)

    assert "INVALID_PAYLOAD" in warning
    assert "requeue --all" not in warning
    assert "do not requeue" in warning.lower()


def test_a_refused_request_points_at_the_protocol_and_the_versions(settings):
    _dead(PROTOCOL)

    warning = _warning_after(
        FlushSummary(claimed=1, dead_lettered=1, protocol_fault=True), settings
    )

    assert "HTTP 400" in warning
    assert "version" in warning
    assert "requeue --all" not in warning


def test_a_refused_credential_points_at_the_configuration(settings):
    _dead(AUTH)

    warning = _warning_after(FlushSummary(claimed=1, dead_lettered=1, auth_fault=True), settings)

    assert "LINUXLAB_SYNC_SECRET" in warning
    assert "requeue --all --cause authentication" in warning


def test_a_cycle_with_several_causes_gets_guidance_for_each(settings):
    _dead(OUTAGE)
    _dead(OUTAGE)
    _dead(INVALID_PAYLOAD)
    _dead(AUTH)
    _dead(OUTAGE, event_type="ops.incident.recorded")  # re-armed by ops itself

    warning = _warning_after(FlushSummary(claimed=4, dead_lettered=4), settings)

    lines = [line for line in warning.splitlines() if "event(s)" in line]
    assert len(lines) == 3
    assert any("2 event(s)" in line and "restore the connection" in line for line in lines)
    assert any("1 event(s)" in line and "INVALID_PAYLOAD" in line for line in lines)
    assert any("1 event(s)" in line and "LINUXLAB_SYNC_SECRET" in line for line in lines)


def test_the_worker_says_nothing_of_dead_letters_when_the_cycle_made_none(settings):
    _dead(INVALID_PAYLOAD)

    assert "event(s)" not in _warning_after(FlushSummary(claimed=3, delivered=3), settings)


# --- the bulk requeue takes one cause ------------------------------------------------------


def test_a_bulk_requeue_takes_the_outage_and_leaves_the_rest(worker):
    outage = [_dead(OUTAGE), _dead(RATE_LIMITED)]
    others = [_dead(cause) for cause in (AUTH, PROTOCOL, INVALID_PAYLOAD, TOO_LARGE, OTHER_REJECTION)]

    assert requeue_dead_letters() == 2

    assert [_state(row) for row in outage] == [OUTBOX_PENDING, OUTBOX_PENDING]
    assert {_state(row) for row in others} == {OUTBOX_DEAD_LETTER}


def test_a_bulk_requeue_after_a_fixed_credential_takes_those_events_only(worker):
    auth = _dead(AUTH)
    others = [_dead(cause) for cause in (OUTAGE, PROTOCOL, INVALID_PAYLOAD)]

    assert requeue_dead_letters(cause=CAUSE_AUTHENTICATION) == 1

    assert _state(auth) == OUTBOX_PENDING
    assert {_state(row) for row in others} == {OUTBOX_DEAD_LETTER}


@pytest.mark.parametrize(
    "cause", [CAUSE_PROTOCOL, CAUSE_INVALID_PAYLOAD, CAUSE_REJECTED, "everything", "", None, 7]
)
def test_permanent_rejections_are_never_requeued_in_bulk(worker, cause):
    rows = [_dead(evidence) for evidence in (OUTAGE, PROTOCOL, INVALID_PAYLOAD, TOO_LARGE)]

    with pytest.raises(OutboxRequeueError, match="cause"):
        requeue_dead_letters(cause=cause)

    assert {_state(row) for row in rows} == {OUTBOX_DEAD_LETTER}


def test_one_rejected_event_can_still_be_requeued_by_its_id_once_the_cause_is_fixed(worker):
    row = _dead(INVALID_PAYLOAD)
    out = io.StringIO()

    call_command("sync_events", "requeue", "--event-id", str(row.event_id), stdout=out)

    assert _state(row) == OUTBOX_PENDING


def test_the_requeue_command_says_what_it_left_and_why(worker):
    outage = _dead(OUTAGE)
    invalid = _dead(INVALID_PAYLOAD)
    auth = _dead(AUTH)
    out, err = io.StringIO(), io.StringIO()

    call_command("sync_events", "requeue", "--all", stdout=out, stderr=err)

    assert out.getvalue() == "requeued 1 dead-lettered events\n"
    assert (_state(outage), _state(invalid), _state(auth)) == (
        OUTBOX_PENDING,
        OUTBOX_DEAD_LETTER,
        OUTBOX_DEAD_LETTER,
    )
    left = err.getvalue()
    assert "not requeued" in left
    assert "INVALID_PAYLOAD" in left
    assert "LINUXLAB_SYNC_SECRET" in left
    assert "restore the connection" not in left


def test_the_requeue_command_is_quiet_when_nothing_is_left(worker):
    _dead(OUTAGE)
    out, err = io.StringIO(), io.StringIO()

    call_command("sync_events", "requeue", "--all", stdout=out, stderr=err)

    assert err.getvalue() == ""


def test_the_requeue_command_takes_a_cause(worker):
    auth = _dead(AUTH)
    outage = _dead(OUTAGE)
    out = io.StringIO()

    call_command(
        "sync_events", "requeue", "--all", "--cause", "authentication", stdout=out, stderr=io.StringIO()
    )

    assert out.getvalue() == "requeued 1 dead-lettered events\n"
    assert (_state(auth), _state(outage)) == (OUTBOX_PENDING, OUTBOX_DEAD_LETTER)


def test_a_cause_is_only_for_requeueing_all(worker):
    row = _dead(OUTAGE)

    with pytest.raises(CommandError, match="--cause"):
        call_command("sync_events", "requeue", "--event-id", str(row.event_id), "--cause", "outage")
    with pytest.raises(CommandError, match="requeue"):
        call_command("sync_events", "--cause", "outage")
    with pytest.raises(CommandError):
        call_command("sync_events", "requeue", "--all", "--cause", "invalid_payload")

    assert _state(row) == OUTBOX_DEAD_LETTER
