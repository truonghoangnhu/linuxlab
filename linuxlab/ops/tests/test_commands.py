"""Management commands keep their behaviour and gain one trace record."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from linuxlab.ops.models import Incident, OperationRecord

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _central(settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True


def test_a_privileged_command_records_who_what_and_why_but_never_the_secret():
    out = StringIO()
    call_command("manage_sync_node", "issue", "--name", "Synthetic lab", "--reason", "pilot set-up", stdout=out)

    secret = next(line.split(": ", 1)[1] for line in out.getvalue().splitlines() if line.startswith("secret:"))
    node_id = next(line.split(": ", 1)[1] for line in out.getvalue().splitlines() if line.startswith("node_id:"))
    record = OperationRecord.objects.get(step="command.completed")
    assert record.actor_kind == "operator" and record.actor_id
    assert record.entry_point == "manage.py manage_sync_node issue"
    assert (record.action, record.object_type, record.object_id) == ("admin", "node_registration", node_id)
    assert record.reason == "pilot set-up"
    assert record.trigger == "operator_command"
    assert record.outcome == "success"
    assert secret not in repr(OperationRecord.objects.values().get())


def test_an_expected_command_failure_keeps_its_error_and_is_a_coded_failure(settings):
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = False

    with pytest.raises(CommandError, match="not enabled on this deployment profile"):
        call_command("manage_sync_node", "issue", "--name", "Synthetic lab")

    record = OperationRecord.objects.get()
    assert (record.outcome, record.error_code) == ("failure", "COMMAND_FAILED")
    assert not Incident.objects.exists()


def test_an_unexpected_command_failure_still_fails_the_caller_and_names_an_incident():
    err = StringIO()
    with (
        patch(
            "linuxlab.sync.management.commands.manage_sync_node.issue_node_registration",
            side_effect=RuntimeError("SENTINEL boom"),
        ),
        pytest.raises(RuntimeError, match="SENTINEL boom"),  # the caller still sees the real failure
    ):
        call_command("manage_sync_node", "issue", "--name", "Synthetic lab", stderr=err)

    incident = Incident.objects.get()
    assert incident.error_code == "UNEXPECTED_ERROR"
    assert incident.code in err.getvalue()
    record = OperationRecord.objects.get()
    assert (record.outcome, record.incident_id) == ("failure", incident.incident_id)
    assert "SENTINEL" not in repr(Incident.objects.values().get())


def test_the_catalog_is_readable_from_the_lookup_command():
    out = StringIO()
    call_command("ops_lookup", "catalog", "sync_disabled", stdout=out)
    text = out.getvalue()
    assert "SYNC_DISABLED" in text and "thành phần: sync" in text and "xử lý ban đầu" in text
    record = OperationRecord.objects.get()
    assert (record.action, record.object_type) == ("read", "error_catalog")


def test_a_lookup_with_no_reference_and_no_filter_is_refused():
    with pytest.raises(CommandError, match="at least one filter"):
        call_command("ops_lookup")
