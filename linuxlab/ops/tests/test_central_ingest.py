"""Central side of the first traced flow: every hand-over of an event is
counted, and the routes that must write nothing still write nothing."""

import json
import uuid

import pytest
from django.db import OperationalError
from django.test import Client
from django.utils import timezone

from linuxlab.ops.models import Incident, OperationRecord
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.contracts import WireEventEnvelope, canonical_event_dict
from linuxlab.sync.models import InboxMessage

pytestmark = pytest.mark.django_db


@pytest.fixture
def central(settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    return issue_node_registration("Synthetic lab")


def _envelope(node_id, **payload_overrides):
    attempt = uuid.uuid4()
    payload = {
        "attempt_public_id": str(attempt),
        "learner_public_id": str(uuid.uuid4()),
        "activity_definition_public_id": str(uuid.uuid4()),
        "activity_version": 1,
        "score": 1,
        "max_score": 1,
    }
    payload.update(payload_overrides)
    return WireEventEnvelope(
        event_id=uuid.uuid4(),
        event_type="activity.completed",
        occurred_at=timezone.now(),
        source_node_id=node_id,
        aggregate_type="attempt",
        aggregate_public_id=attempt,
        schema_version=1,
        payload=payload,
    )


def _post(credential, envelopes):
    return Client().post(
        "/api/v1/sync/events/",
        data=json.dumps({"events": [canonical_event_dict(e) for e in envelopes]}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {credential.secret}",
        HTTP_X_LINUXLAB_NODE_ID=str(credential.node_id),
    )


def test_each_time_central_is_handed_an_event_is_counted_but_stored_once(central):
    envelope = _envelope(central.node_id)

    assert _post(central, [envelope]).json()["results"][0]["status"] == "accepted"
    assert _post(central, [envelope]).json()["results"][0]["status"] == "duplicate"
    assert _post(central, [envelope]).json()["results"][0]["status"] == "duplicate"

    assert InboxMessage.objects.filter(event_id=envelope.event_id).count() == 1
    receipts = OperationRecord.objects.filter(related_event_id=envelope.event_id)
    assert sorted(receipts.values_list("step", flat=True)) == [
        "central.accepted", "central.duplicate", "central.duplicate",
    ]  # fmt: skip
    receipt = receipts.first()
    # Who handed it over: the authenticated Node principal, not a person.
    assert (receipt.actor_kind, receipt.actor_id) == ("node", str(central.node_id))
    assert receipt.origin_profile == "central"
    boundary = OperationRecord.objects.filter(step="request.completed").first()
    assert (boundary.action, boundary.object_count) == ("sync", 1)


def test_ops_materialization_failure_preserves_learning_ack(central, monkeypatch, caplog):
    envelope = _envelope(central.node_id)

    def fail_processing(*args, **kwargs):
        raise OperationalError("synthetic ops Inbox query failure")

    monkeypatch.setattr("linuxlab.ops.sync_bridge.process_received_events", fail_processing)
    response = _post(central, [envelope])

    assert InboxMessage.objects.filter(event_id=envelope.event_id).exists()
    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "accepted"
    assert _post(central, [envelope]).json()["results"][0]["status"] == "duplicate"
    assert any(record.name == "linuxlab.ops.fallback" for record in caplog.records)
    assert "synthetic ops Inbox query failure" not in caplog.text


def test_a_rejection_that_points_at_a_defect_files_an_incident_on_central(central):
    envelope = _envelope(central.node_id, score=5, max_score=1)  # violates the contract

    result = _post(central, [envelope]).json()["results"][0]

    assert (result["status"], result["code"]) == ("rejected", "INVALID_PAYLOAD")
    incident = Incident.objects.get()
    assert (incident.error_code, incident.related_event_id) == ("INVALID_PAYLOAD", envelope.event_id)
    assert (incident.origin_profile, incident.origin_node_id) == ("central", central.node_id)  # found here, about that Node
    receipt = OperationRecord.objects.get(step="central.rejected")
    assert (receipt.outcome, receipt.error_code, receipt.incident_id) == (
        "failure", "INVALID_PAYLOAD", incident.incident_id,
    )  # fmt: skip


def test_a_wrong_credential_is_a_denied_operation_not_an_incident(central):
    response = Client().post(
        "/api/v1/sync/events/",
        data="{}",
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer wrong-secret-value",
        HTTP_X_LINUXLAB_NODE_ID=str(central.node_id),
    )

    assert response.status_code == 401
    record = OperationRecord.objects.get()
    assert (record.outcome, record.error_code) == ("denied", "AUTHENTICATION_FAILED")
    assert "wrong-secret-value" not in repr(OperationRecord.objects.values().get())
    assert not Incident.objects.exists()


@pytest.mark.parametrize("path", ["/healthz", "/readyz", "/api/v1/sync/probe/"])
def test_routes_defined_as_writing_nothing_are_not_traced(central, path):
    """Health checks, and the probe that Corrective B spec section 7 defines
    as leaving no audit record, stay write-free."""
    response = Client().get(
        path,
        HTTP_AUTHORIZATION=f"Bearer {central.secret}",
        HTTP_X_LINUXLAB_NODE_ID=str(central.node_id),
    )

    assert response.status_code == 200
    assert "X-LinuxLab-Operation-Id" not in response
    assert not OperationRecord.objects.exists()


def test_central_finds_a_result_by_the_attempt_it_is_about_without_holding_the_attempt(central):
    """Central never has the Attempt row (it lives on the Node); the lookup
    still goes from the attempt id to the event and its receipts."""
    from io import StringIO

    from django.core.management import call_command

    envelope = _envelope(central.node_id)
    _post(central, [envelope])
    _post(central, [envelope])

    out = StringIO()
    call_command("ops_lookup", f"attempt:{envelope.aggregate_public_id}", stdout=out)
    report = out.getvalue()

    assert f"== Sự kiện đồng bộ {envelope.event_id}" in report
    assert f"nhận từ Node {central.node_id}" in report
    assert "Số lần máy này (Central) được gửi sự kiện: 2 (nhận mới 1, trùng 1, từ chối 0)" in report
    assert "Central ĐÃ xác nhận sự kiện" in report
    assert "Bài làm (attempt)" not in report  # nothing invented about a row Central does not hold


def test_a_node_points_to_central_for_the_receipt_count(settings):
    """A Node cannot know how often Central was handed an event; it says
    where to ask instead of printing a misleading zero."""
    from io import StringIO

    from django.core.management import call_command

    from linuxlab.ops import trace

    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = False
    event_id = uuid.uuid4()
    with trace.operation(component="sync", entry_point="test:entry", trigger="test"):
        trace.record_step("sync.enqueued", related_event_id=event_id)

    out = StringIO()
    call_command("ops_lookup", str(event_id), stdout=out)

    assert f"tra trên Central bằng `manage.py ops_lookup {event_id}`" in out.getvalue()
    assert "Số lần máy này (Central)" not in out.getvalue()
