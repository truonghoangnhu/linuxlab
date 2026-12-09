"""The intake contact people are shown, and the routes that stay write-free."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import Client

from linuxlab.ops.models import Incident, OperationDigest, OperationRecord

from ._world import start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


def _fail_on_a_page(node):
    client = Client()
    attempt = start_attempt(client, node)
    with patch("linuxlab.sync.views.AttemptView.get", side_effect=RuntimeError("synthetic")):
        return client.get(f"/learn/attempt/{attempt.public_id}/")


def test_the_error_page_tells_the_teacher_whom_to_tell(node, settings):
    settings.LINUXLAB_INCIDENT_INTAKE = "Cô Lan (synthetic) - 0000 000 001"

    page = _fail_on_a_page(node).content.decode()

    incident = Incident.objects.get()
    assert incident.code in page and "Mã tác vụ" in page
    assert "Báo cho: <strong id=\"linuxlab-intake\">Cô Lan (synthetic) - 0000 000 001</strong>" in page
    assert incident.intake_owner == "Cô Lan (synthetic) - 0000 000 001"


def test_an_unconfigured_deployment_says_so_on_the_page_and_in_the_check_command(node, settings):
    settings.LINUXLAB_INCIDENT_INTAKE = ""

    page = _fail_on_a_page(node).content.decode()
    assert "chưa cấu hình đầu mối tiếp nhận (đặt LINUXLAB_INCIDENT_INTAKE)" in page
    assert Incident.objects.get().intake_owner == ""

    out = StringIO()
    call_command("ops_lookup", "intake", stdout=out)
    assert "Đầu mối tiếp nhận (LINUXLAB_INCIDENT_INTAKE): chưa cấu hình đầu mối tiếp nhận" in out.getvalue()
    assert "/etc/linuxlab/node.env" in out.getvalue()

    settings.LINUXLAB_INCIDENT_INTAKE = "Cô Lan (synthetic)"
    out = StringIO()
    call_command("ops_lookup", "intake", stdout=out)
    assert "Đầu mối tiếp nhận (LINUXLAB_INCIDENT_INTAKE): Cô Lan (synthetic)" in out.getvalue()


def test_a_successful_submit_shows_a_code_that_names_the_node_and_owes_central_one_report(node):
    client = Client()
    response = submit(client, start_attempt(client, node), node)

    assert response["X-LinuxLab-Operation-Code"].startswith("OP-11111111-")
    digest = OperationDigest.objects.get()
    assert digest.code == response["X-LinuxLab-Operation-Code"]
    assert (digest.last_step, digest.outcome, digest.revision, digest.closed) == ("sync.enqueued", "success", 0, False)


@pytest.mark.parametrize("mode", ["local", "release"])
def test_diagnose_deployment_still_writes_no_trace_record(settings, mode):
    """Corrective B: diagnostics are read-only. The operator who runs them
    is recorded, if at all, by the tool that called them -- never here."""
    settings.LINUXLAB_PROFILE = "central"
    before = OperationRecord.objects.count()
    try:
        call_command("diagnose_deployment", "--mode", mode, stdout=StringIO(), stderr=StringIO())
    except Exception:  # noqa: BLE001, S110 -- a FAIL report raises CommandError; only the write-freeness matters here
        pass
    assert OperationRecord.objects.count() == before
    assert not Incident.objects.exists() and not OperationDigest.objects.exists()
