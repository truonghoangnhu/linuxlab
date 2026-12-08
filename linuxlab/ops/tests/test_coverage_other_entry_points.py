"""Evidence for the remaining rows of the coverage inventory
(docs/development/OPS_TRACEABILITY.md section 2)."""

import uuid
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from linuxlab.activities.models import ActivityDefinition
from linuxlab.activities.services import create_activity_version, publish_activity_version
from linuxlab.identity.models import Account
from linuxlab.identity.services import ensure_learner
from linuxlab.learning.models import Result
from linuxlab.learning.services import claim_activity_completion
from linuxlab.ops.models import Incident, OperationRecord
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.models import OutboxMessage

from ._world import NODE_ID, HttpBridgeTransport, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


class _Provider:
    type_key = "fake"

    def validate_config(self, config):
        pass


class _Registry:
    def get(self, type_key):
        return _Provider()


def test_a_guest_claim_is_traced_inside_its_transaction():
    learner = ensure_learner(Account.objects.create_user(username="synthetic-user", password="x"))
    definition = ActivityDefinition.objects.create(name="Fake", type_key="fake")
    version = publish_activity_version(create_activity_version(definition, config={}), _Registry())

    assert claim_activity_completion(learner, version) is not None

    steps = {record.step: record for record in OperationRecord.objects.all()}
    assert set(steps) == {"completion.claimed", "sync.not_enqueued"}
    assert steps["completion.claimed"].operation_id == steps["sync.not_enqueued"].operation_id
    assert steps["completion.claimed"].object_type == "attempt"

    # ...and a claim whose transaction is undone leaves no "claimed" behind.
    other = ensure_learner(Account.objects.create_user(username="synthetic-user-2", password="x"))
    with (
        patch("linuxlab.learning.services.enqueue_sync_event", side_effect=RuntimeError("undo")),
        pytest.raises(RuntimeError),
    ):
        claim_activity_completion(other, version)
    assert OperationRecord.objects.filter(step="completion.claimed").count() == 1
    assert Result.objects.count() == 1


def test_a_sync_cycle_with_work_is_traced_and_an_idle_one_is_not(node):
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    client = Client()
    assert submit(client, start_attempt(client, node), node).status_code == 200
    command = "linuxlab.sync.management.commands.sync_events.Command._build_transport"

    with patch(command, return_value=HttpBridgeTransport(NODE_ID, credential.secret, offline=True)):
        call_command("sync_events", "--once", stdout=StringIO())
    offline_cycle = OperationRecord.objects.get(step="sync.cycle")
    assert (offline_cycle.outcome, offline_cycle.error_code) == ("failure", "SYNC_DELIVERY_DEFERRED")
    assert (offline_cycle.actor_kind, offline_cycle.actor_id) == ("service", str(NODE_ID))
    # The cycle record -- like the summary line -- counts the business event only; this Node's
    # report about it waits for its own pass, which is skipped while Central is unreachable.
    assert offline_cycle.object_count == 1 and offline_cycle.scope["released_transient"] == 1
    assert OutboxMessage.objects.filter(event_type="ops.operation.reported", attempts=0).count() == 1
    assert offline_cycle.trigger == "worker_cycle"

    with patch(command, return_value=HttpBridgeTransport(NODE_ID, credential.secret)):
        call_command("sync_events", "--once", stdout=StringIO())  # nothing is due yet: an idle cycle
    assert OperationRecord.objects.filter(step="sync.cycle").count() == 1


def test_requeue_is_traced_with_the_event_it_names(node):
    event_id = uuid.uuid4()

    with pytest.raises(CommandError):
        call_command("sync_events", "requeue", "--event-id", str(event_id), stdout=StringIO())

    record = OperationRecord.objects.get(step="command.completed")
    assert record.entry_point == "manage.py sync_events requeue"
    assert (record.object_type, record.object_id) == ("sync_event", str(event_id))
    assert (record.actor_kind, record.outcome, record.error_code) == ("operator", "failure", "COMMAND_FAILED")
    assert not Incident.objects.exists()


@pytest.mark.parametrize(
    ("command", "arguments", "entry_point"),
    [
        (
            "manage_central_package",
            ["publish", "--learning-path", str(uuid.UUID(int=7))],
            "manage.py manage_central_package publish",
        ),
        (
            "manage_node_package",
            ["activate", "--package-type", "learning_path", "--source-public-id", str(uuid.UUID(int=7)),
             "--package-version", "1"],
            "manage.py manage_node_package activate",
        ),
    ],
)  # fmt: skip
def test_package_commands_are_traced_at_their_boundary(settings, command, arguments, entry_point):
    settings.LINUXLAB_CAN_AUTHOR = True
    settings.LINUXLAB_CAN_IMPORT_PACKAGES = True

    with pytest.raises(CommandError):  # nothing with that id exists: an expected, reported failure
        call_command(command, *arguments, stdout=StringIO())

    record = OperationRecord.objects.get(step="command.completed")
    assert record.entry_point == entry_point
    assert record.object_id == str(uuid.UUID(int=7))
    assert (record.actor_kind, record.action, record.outcome) == ("operator", "admin", "failure")


def test_an_undescribed_route_is_still_traced_generically():
    response = Client().get("/admin/login/")

    assert response.status_code == 200
    record = OperationRecord.objects.get()
    assert record.component == "wagtail-admin"
    assert record.entry_point.startswith("GET ")
    assert (record.action, record.outcome, record.object_type) == ("read", "success", "")
    assert record.duration_ms is not None
