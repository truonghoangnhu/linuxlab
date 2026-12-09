"""Regression for GitHub Issue #6: a Node report that Central accepted
(and ACKed) but failed to PROCESS because of a transient error must not
be lost, and the lookup at Central must not claim it never arrived.

Central stores `ops.operation.reported` in its Inbox and answers
`accepted`; the Node then never resends. If materializing the report
fails once, the Inbox row is `failed`. Before the fix, nothing ever
looked at that row again, and a lookup of the code at Central said
"Central CHƯA NHẬN dữ liệu về mã này từ Node".
"""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import OperationalError, models
from django.test import Client
from django.utils import timezone

from linuxlab.ops import reports
from linuxlab.ops.middleware import OPERATION_CODE_HEADER
from linuxlab.ops.models import NodeOperationReport, OperationRecord
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.configuration import load_sync_configuration
from linuxlab.sync.management.commands.sync_events import flush_cycle
from linuxlab.sync.models import InboxMessage, OutboxMessage

from ._world import NODE_ID, NODE_SETTINGS, HttpBridgeTransport, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)

REPORTED = "ops.operation.reported"


def _as_node(settings):
    for name, value in NODE_SETTINGS.items():
        setattr(settings, name, value)


def _as_central(settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_NODE_ID = None
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = False
    settings.LINUXLAB_CAN_SERVE_LEARNER_CONTENT = False
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True


def _cycle(transport, minutes=0):
    return flush_cycle(
        transport, load_sync_configuration(purpose="worker"), now=timezone.now() + timedelta(minutes=minutes)
    )


def _lookup(code):
    out = StringIO()
    call_command("ops_lookup", code, stdout=out)
    return out.getvalue()


@pytest.fixture
def transient_fault(monkeypatch):
    """While `active`, Central's report processor fails as a database
    hiccup would; afterwards it is the real processor again."""
    state = {"active": True, "failures": 0}
    real = reports.ReportProcessor.process

    def process(self, inbox_message):
        if state["active"]:
            state["failures"] += 1
            raise OperationalError("synthetic transient failure")
        return real(self, inbox_message)

    monkeypatch.setattr(reports.ReportProcessor, "process", process)
    return state


def test_an_accepted_report_that_failed_processing_is_processed_once_after_recovery(
    node, settings, transient_fault
):
    _as_node(settings)
    credential = issue_node_registration("Trường Synthetic — phòng B2", node_id=NODE_ID)
    client = Client()
    response = submit(client, start_attempt(client, node), node)
    code = response[OPERATION_CODE_HEADER]

    transport = HttpBridgeTransport(NODE_ID, credential.secret)
    for minutes in (0, 60, 120):
        _cycle(transport, minutes)
    # Central accepted everything; the Node holds nothing undelivered and will not resend.
    assert not OutboxMessage.objects.exclude(state="delivered").exists()
    sends_before = transport.sends
    assert transient_fault["failures"] >= 1
    assert InboxMessage.objects.get(event_type=REPORTED).processing_state == "failed"
    models.QuerySet.delete(OperationRecord.objects.all())  # Central holds only what crossed over

    # --- while the fault lasts: Central says it HAS the report, not processed yet.
    _as_central(settings)
    during = _lookup(code)
    assert "Central CHƯA NHẬN dữ liệu về mã này" not in during
    assert "Central CHƯA NHẬN dữ liệu nào từ Node này" not in during
    assert "Central ĐÃ NHẬN báo cáo của Node về mã này nhưng CHƯA XỬ LÝ XONG" in during
    assert NodeOperationReport.objects.count() == 0

    # --- the fault clears: the report appears, exactly once, without any resend.
    transient_fault["active"] = False
    after = _lookup(code)
    assert "(theo báo cáo của Node)" in after
    assert "CHƯA XỬ LÝ XONG" not in after
    assert NodeOperationReport.objects.count() == 1
    assert InboxMessage.objects.get(event_type=REPORTED).processing_state == "processed"
    assert _lookup(code) == after  # looking again changes nothing
    assert NodeOperationReport.objects.count() == 1
    assert transport.sends == sends_before
