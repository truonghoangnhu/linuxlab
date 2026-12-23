"""Phase 2 backlog E12 (ADR-017 point 8): a module that registers a sync
contract may also register what Central does once events have arrived --
through sync's public registry, so that sync never has to know the
module. A handler's failure never changes what the Node is told.
"""

import json
import uuid

import pytest
from django.test import Client
from django.utils import timezone

from linuxlab.sync import registry
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.contracts import SyncEventContract
from linuxlab.sync.models import InboxMessage
from linuxlab.sync.registry import (
    register_received_events_handler,
    register_sync_event_contract,
    run_received_events_handlers,
)

pytestmark = pytest.mark.django_db

EVENT_TYPE = "synthetic.thing.happened"


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    monkeypatch.setattr(registry, "_RECEIVED_EVENTS_HANDLERS", [])


@pytest.fixture
def central(settings):
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    register_sync_event_contract(
        SyncEventContract(
            event_type=EVENT_TYPE,
            schema_version=1,
            serialize_domain_event=lambda event: ("thing", event.aggregate_id, {}),
        )
    )
    return issue_node_registration("Phòng máy A")


def _send(credential, events=1):
    body = {
        "events": [
            {
                "event_id": str(uuid.uuid4()),
                "event_type": EVENT_TYPE,
                "occurred_at": timezone.now().isoformat(),
                "source_node_id": str(credential.node_id),
                "aggregate_type": "thing",
                "aggregate_public_id": str(uuid.uuid4()),
                "schema_version": 1,
                "payload": {},
            }
            for _ in range(events)
        ]
    }
    return Client().post(
        "/api/v1/sync/events/",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {credential.secret}",
        HTTP_X_LINUXLAB_NODE_ID=str(credential.node_id),
    )


def test_every_registered_handler_runs():
    calls = []
    register_received_events_handler(lambda: calls.append("one"))
    register_received_events_handler(lambda: calls.append("two"))

    run_received_events_handlers()

    assert calls == ["one", "two"]


def test_registering_the_same_handler_again_changes_nothing():
    calls = []

    def handler():
        calls.append(1)

    register_received_events_handler(handler)
    register_received_events_handler(handler)
    run_received_events_handlers()

    assert calls == [1]


def test_a_handler_must_be_callable():
    with pytest.raises(TypeError):
        register_received_events_handler("linuxlab.exam.results.receive_results")


def test_a_failing_handler_does_not_stop_the_others():
    calls = []

    def broken():
        raise RuntimeError("synthetic")

    register_received_events_handler(broken)
    register_received_events_handler(lambda: calls.append("after"))

    run_received_events_handlers()

    assert calls == ["after"]


def test_handlers_run_once_central_has_accepted_a_batch(central):
    seen = []
    register_received_events_handler(lambda: seen.append(InboxMessage.objects.count()))

    response = _send(central, events=2)

    assert response.status_code == 200
    assert seen == [2]  # once per batch, after both events were stored


def test_a_failing_handler_does_not_change_the_answer_to_the_node(central):
    def broken():
        raise RuntimeError("synthetic")

    register_received_events_handler(broken)

    response = _send(central)

    assert response.status_code == 200
    assert [result["status"] for result in response.json()["results"]] == ["accepted"]
    assert InboxMessage.objects.count() == 1


def test_handlers_do_not_run_when_nothing_was_accepted(central):
    calls = []
    register_received_events_handler(lambda: calls.append(1))

    response = Client().post(
        "/api/v1/sync/events/",
        data=json.dumps({"events": []}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {central.secret}",
        HTTP_X_LINUXLAB_NODE_ID=str(central.node_id),
    )

    assert response.status_code == 200
    assert calls == []
