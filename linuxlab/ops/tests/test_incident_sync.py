"""Node incidents reach Central once, with their original identity."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import Client
from django.utils import timezone

from linuxlab.ops.models import Incident
from linuxlab.ops.sync_bridge import EVENT_TYPE, materialize_received_incidents
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.models import InboxMessage, OutboxMessage
from linuxlab.sync.outbox import flush_outbox

from ._world import NODE_ID, HttpBridgeTransport, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


def _flush(transport, minutes=0):
    return flush_outbox(
        transport, max_events=100, max_bytes=1_000_000, lease_seconds=300,
        now=timezone.now() + timedelta(minutes=minutes),
    )  # fmt: skip


def _crash_on_node(node):
    client = Client()
    attempt = start_attempt(client, node)
    with patch("linuxlab.sync.views.submit", side_effect=RuntimeError("synthetic")):
        assert submit(client, attempt, node).status_code == 500
    return Incident.objects.get()


def test_an_offline_node_keeps_the_incident_and_central_gets_exactly_one_copy(node):
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    incident = _crash_on_node(node)
    original = (incident.incident_id, incident.code, incident.occurred_at, incident.operation_id)
    assert OutboxMessage.objects.filter(event_type=EVENT_TYPE).count() == 1

    # No Internet: the incident is still served and searchable locally.
    assert _flush(HttpBridgeTransport(NODE_ID, credential.secret, offline=True)).released_transient == 1
    assert Incident.objects.count() == 1

    # Back online, but the first acknowledgement is lost -> the Node resends.
    transport = HttpBridgeTransport(NODE_ID, credential.secret, lose_first_ack=True)
    _flush(transport, minutes=10)
    summary = _flush(transport, minutes=120)
    materialize_received_incidents()
    materialize_received_incidents()  # and asking again changes nothing

    assert transport.sends == 2
    assert summary.delivered == 1
    assert InboxMessage.objects.filter(event_type=EVENT_TYPE).count() == 1
    assert Incident.objects.count() == 1
    stored = Incident.objects.get()
    assert (stored.incident_id, stored.code, stored.occurred_at, stored.operation_id) == original


def test_central_materializes_a_node_incident_it_has_never_seen(node, settings):
    settings.LINUXLAB_INCIDENT_INTAKE = "Cô Lan (synthetic)"
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    incident = _crash_on_node(node)
    occurred_at, code, incident_id = incident.occurred_at, incident.code, incident.incident_id
    Incident.objects.filter(pk=incident.pk).delete()  # "Central" starts with no such row

    _flush(HttpBridgeTransport(NODE_ID, credential.secret))

    received = Incident.objects.get()
    assert (received.incident_id, received.code, received.occurred_at) == (incident_id, code, occurred_at)
    assert received.received_from_node is True
    assert received.origin_node_id == NODE_ID
    assert received.recorded_at >= occurred_at  # when Central learned of it, kept apart from when it happened
    assert received.status == "new"
    assert received.intake_owner == "Cô Lan (synthetic)"  # the contact configured on that Node


def test_an_outage_dead_letter_is_a_local_incident_and_queues_nothing_new(node, settings):
    settings.LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS = 2
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    client = Client()
    assert submit(client, start_attempt(client, node), node).status_code == 200
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)

    _flush(offline)
    summary = _flush(offline, minutes=60)

    assert summary.dead_lettered == 1
    incident = Incident.objects.get()
    assert (incident.error_code, incident.status) == ("SYNC_DEAD_LETTER_TRANSIENT", "operational")
    assert incident.related_event_id == OutboxMessage.objects.get().event_id
    assert OutboxMessage.objects.count() == 1  # the report about the channel did not enter the channel
