"""Shared helpers for ops tests: a real installed quiz on a 'Node', a real
registered Node on 'Central', and a transport that carries the Node's
Outbox to Central's real HTTP ingestion view. All data is synthetic."""

import json
import uuid

from django.test import Client

from linuxlab.learning.models import Attempt
from linuxlab.publication.package import build_package
from linuxlab.sync.contracts import (
    BatchAck,
    EventAck,
    TransientTransportError,
    canonical_event_dict,
)
from linuxlab.sync.services import activate_package, import_package

NODE_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")

NODE_SETTINGS = {
    "LINUXLAB_PROFILE": "node",
    "LINUXLAB_CAN_IMPORT_PACKAGES": True,
    "LINUXLAB_CAN_SERVE_LEARNER_CONTENT": True,
    "LINUXLAB_CAN_RUN_SYNC_WORKER": True,
    "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS": True,  # one test database plays both sides
    "LINUXLAB_SYNC_ENABLED": True,
    "LINUXLAB_NODE_ID": str(NODE_ID),
    "LINUXLAB_SYNC_SECRET": "synthetic-test-secret",
    "LINUXLAB_CENTRAL_URL": "https://central.example.org",
}


def install_quiz(world, keypair):
    private_key, public_key = keypair
    package_bytes = build_package(world["snapshot"], world["activity_registry"], private_key)
    activate_package(import_package(package_bytes, world["activity_registry"], public_key))


def landing_url(world):
    return (
        f"/learn/{world['snapshot'].source_public_id}/activity/"
        f"{world['definition'].public_id}/{world['activity_version'].version}/"
    )


def start_attempt(client, world):
    response = client.post(landing_url(world) + "start/")
    assert response.status_code == 303
    return Attempt.objects.get(public_id=response["Location"].rstrip("/").rsplit("/", 1)[-1])


def submission(world, option="a"):
    return {
        "responses": [
            {
                "question_public_id": str(world["question"].public_id),
                "question_version": world["question_version"].version,
                "selected_option_id": option,
            }
        ]
    }


def submit(client, attempt, world, option="a"):
    return client.post(
        f"/learn/attempt/{attempt.public_id}/submit/",
        data=json.dumps(submission(world, option)),
        content_type="application/json",
    )


class HttpBridgeTransport:
    """Carries a batch to Central's REAL view (middleware included) through
    the Django test client. `offline=True` behaves like an unreachable
    Central; `lose_first_ack=True` / `lose_acks_of_sends={n, ...}` deliver
    the batch but drop that response, as a lost acknowledgement would."""

    def __init__(self, node_id, secret, *, offline=False, lose_first_ack=False, lose_acks_of_sends=()):
        self.node_id = node_id
        self.secret = secret
        self.offline = offline
        self.lose_acks_of_sends = set(lose_acks_of_sends) | ({1} if lose_first_ack else set())
        self.sends = 0

    def send_batch(self, envelopes):
        if self.offline:
            raise TransientTransportError("central unreachable")
        self.sends += 1
        response = Client().post(
            "/api/v1/sync/events/",
            data=json.dumps({"events": [canonical_event_dict(e) for e in envelopes]}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.secret}",
            HTTP_X_LINUXLAB_NODE_ID=str(self.node_id),
        )
        assert response.status_code == 200, response.content
        if self.sends in self.lose_acks_of_sends:
            raise TransientTransportError("acknowledgement lost")
        return BatchAck(
            results=tuple(
                EventAck(
                    event_id=uuid.UUID(item["event_id"]),
                    status=item["status"],
                    code=item["code"],
                    reason=item["reason"],
                )
                for item in response.json()["results"]
            )
        )
