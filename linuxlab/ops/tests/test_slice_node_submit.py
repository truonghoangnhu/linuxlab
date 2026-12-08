"""The first traced flow (ADR-016 section 7): a learner submits a quiz on a
Node, the Node saves the result and creates the sync event."""

import uuid
from unittest.mock import patch

import pytest
from django.test import Client

from linuxlab.identity.models import Learner
from linuxlab.learning.models import Result
from linuxlab.ops.middleware import INCIDENT_HEADER, OPERATION_HEADER
from linuxlab.ops.models import Incident, OperationRecord
from linuxlab.sync.models import OutboxMessage

from ._world import NODE_ID, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


def _records(response):
    return list(OperationRecord.objects.filter(operation_id=uuid.UUID(response[OPERATION_HEADER])))


def _by_step(records):
    return {record.step: record for record in records}


def test_successful_submit_is_traced_from_who_to_sync_event(node):
    client = Client()
    attempt = start_attempt(client, node)

    response = submit(client, attempt, node)

    assert response.status_code == 200
    steps = _by_step(_records(response))
    assert set(steps) == {"result.saved", "sync.enqueued", "request.completed"}

    saved = steps["result.saved"]
    # Who: the guest learner's pseudonym -- no name is stored anywhere.
    assert (saved.actor_kind, saved.actor_id) == ("guest", str(attempt.learner.public_id))
    # Where
    assert saved.origin_profile == "node"
    assert saved.origin_node_id == NODE_ID
    assert saved.component == "learning"
    assert saved.entry_point == "POST learn-attempt-submit"
    assert saved.software_version
    # What
    assert (saved.action, saved.object_type, saved.object_id) == ("submit", "attempt", str(attempt.public_id))
    # How / outcome
    assert saved.outcome == "success"

    outbox = OutboxMessage.objects.get()
    enqueued = steps["sync.enqueued"]
    assert enqueued.related_event_id == outbox.event_id
    assert enqueued.outcome == "success"

    boundary = steps["request.completed"]
    assert boundary.outcome == "success"
    assert boundary.duration_ms is not None
    assert boundary.scope["http_status"] == 200
    # When: UTC, and stored no earlier than it happened.
    assert boundary.occurred_at.utcoffset().total_seconds() == 0
    assert boundary.recorded_at >= boundary.occurred_at


def test_submit_with_sync_off_says_the_result_stays_on_the_node(node, settings):
    settings.LINUXLAB_SYNC_ENABLED = False
    client = Client()
    attempt = start_attempt(client, node)

    response = submit(client, attempt, node)

    assert response.status_code == 200
    step = _by_step(_records(response))["sync.not_enqueued"]
    assert (step.outcome, step.error_code) == ("skipped", "SYNC_DISABLED")
    assert OutboxMessage.objects.count() == 0


def test_reading_an_attempt_page_is_traced_as_a_read(node):
    client = Client()
    attempt = start_attempt(client, node)

    response = client.get(f"/learn/attempt/{attempt.public_id}/")

    assert response.status_code == 200
    (record,) = _records(response)
    assert (record.action, record.object_type, record.object_id) == ("read", "attempt", str(attempt.public_id))
    assert (record.actor_kind, record.actor_id) == ("guest", str(attempt.learner.public_id))
    assert record.outcome == "success"


def test_submit_from_another_session_is_traced_as_denied_and_changes_nothing(node):
    attempt = start_attempt(Client(), node)
    learners_before = Learner.objects.count()

    response = submit(Client(), attempt, node)

    assert response.status_code == 403
    (record,) = _records(response)
    assert (record.outcome, record.error_code) == ("denied", "PERMISSION_DENIED")
    assert record.object_id == str(attempt.public_id)
    assert record.actor_id == ""  # the denied caller presented no identity; none is invented
    assert Learner.objects.count() == learners_before
    assert not Result.objects.exists()
    assert not Incident.objects.exists()  # a refusal is an operational event, not an incident


def test_unexpected_error_shows_an_incident_code_and_keeps_the_exception_text_out(node):
    client = Client()
    attempt = start_attempt(client, node)

    with patch("linuxlab.sync.views.submit", side_effect=RuntimeError("SENTINEL-secret-9f3")):
        response = submit(client, attempt, node)

    assert response.status_code == 500
    body = response.json()
    incident = Incident.objects.get()
    assert body["incident"] == incident.code == response[INCIDENT_HEADER]
    assert incident.code.startswith("INC-11111111-")  # names the Node it happened on
    assert incident.error_code == "UNEXPECTED_ERROR"
    assert incident.exception_type == "builtins.RuntimeError"
    assert incident.status == "new"
    assert incident.intake_owner == ""  # none configured on this Node...
    assert "chưa cấu hình đầu mối" in body["intake"]  # ...and the screen says so
    assert incident.cause == "under_investigation"
    assert incident.operation_id == uuid.UUID(response[OPERATION_HEADER])

    (record,) = _records(response)
    assert (record.outcome, record.error_code) == ("failure", "UNEXPECTED_ERROR")
    assert record.incident_id == incident.incident_id

    stored = repr(list(Incident.objects.values())) + repr(list(OperationRecord.objects.values()))
    assert "SENTINEL" not in stored
    assert "SENTINEL" not in response.content.decode()


def test_rolled_back_submission_never_appears_as_saved(node):
    """The result.saved record is written inside the submission's own
    transaction: when that transaction is undone, so is the claim."""
    client = Client()
    attempt = start_attempt(client, node)

    with patch("linuxlab.learning.services.enqueue_sync_event", side_effect=RuntimeError("after the save")):
        response = submit(client, attempt, node)

    assert response.status_code == 500
    assert not Result.objects.exists()
    attempt.refresh_from_db()
    assert attempt.submitted_at is None
    assert not OperationRecord.objects.filter(step="result.saved").exists()
    (record,) = _records(response)
    assert (record.step, record.outcome) == ("request.completed", "failure")
    assert Incident.objects.count() == 1


def test_a_refused_submission_is_a_coded_failure_not_an_incident(node):
    client = Client()
    attempt = start_attempt(client, node)
    assert submit(client, attempt, node).status_code == 200

    response = submit(client, attempt, node)  # a second submit of the same attempt

    assert response.status_code == 400
    (record,) = _records(response)
    assert (record.outcome, record.error_code) == ("failure", "SUBMISSION_REJECTED")
    assert not Incident.objects.exists()
    assert Result.objects.count() == 1
