"""Regression tests for the two review findings on PR #5 at e015d0a.

1. An operator who starts at CENTRAL with nothing but the code from the
   teacher's screen must learn which Node it came from, even when Central
   has never received anything about it.
2. A bug recorded as `confirmed` must have exactly one owner and exactly
   one main GitHub Issue -- at that moment, not later.
"""

import uuid
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import models
from django.test import Client

from linuxlab.ops import bugs, trace
from linuxlab.ops.middleware import OPERATION_HEADER
from linuxlab.ops.models import BugRecord, Incident, OperationRecord
from linuxlab.sync.authentication import issue_node_registration

from ._world import NODE_ID, start_attempt, submit

pytestmark = pytest.mark.django_db(transaction=True)


def test_central_names_the_source_node_from_the_code_alone(node, settings):
    issue_node_registration("Synthetic lab B2", node_id=NODE_ID)
    client = Client()
    response = submit(client, start_attempt(client, node), node)
    # The code the page shows to the teacher (the server sends it; the page prints it).
    code = response.get("X-LinuxLab-Operation-Code") or trace.operation_code(uuid.UUID(response[OPERATION_HEADER]))

    # Central has never received anything from that Node.
    models.QuerySet.delete(OperationRecord.objects.all())
    Incident.objects.all().delete()
    for name, value in {
        "LINUXLAB_PROFILE": "central",
        "LINUXLAB_NODE_ID": None,
        "LINUXLAB_CAN_RUN_SYNC_WORKER": False,
        "LINUXLAB_CAN_SERVE_LEARNER_CONTENT": False,
        "LINUXLAB_SYNC_ENABLED": False,
    }.items():
        setattr(settings, name, value)

    out = StringIO()
    call_command("ops_lookup", code, stdout=out)
    report = out.getvalue()

    assert str(NODE_ID) in report, report
    assert "Synthetic lab B2" in report
    assert "chưa nhận dữ liệu" in report.lower()


def test_a_bug_is_never_confirmed_without_a_main_github_issue(settings):
    settings.LINUXLAB_PROFILE = "central"
    with trace.operation(component="learning", entry_point="POST x", trigger="test"):
        incident = trace.report_incident("UNEXPECTED_ERROR")

    try:
        bugs.open_bug(incident=incident, title="Synthetic defect", owner="maintainer-a", actor="tester")
    except bugs.BugError:
        pass  # refusing outright is acceptable; a confirmed record without an Issue is not

    confirmed_like = ["confirmed", "in_progress", "fixed_in_code", "deployed_verified", "closed"]
    assert not BugRecord.objects.filter(status__in=confirmed_like, github_issue__isnull=True).exists()
