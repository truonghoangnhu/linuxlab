"""Purging is explicit, class-scoped, reasoned -- and leaves its own trace."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from linuxlab.ops import trace
from linuxlab.ops.models import Incident, OperationRecord

pytestmark = pytest.mark.django_db


@pytest.fixture
def old_records():
    long_ago = timezone.now() - timedelta(days=400)
    with trace.operation(component="learning", entry_point="test:entry", trigger="test"):
        trace.record_step("page.read", action="read", occurred_at=long_ago)
        trace.record_step("list.searched", action="search", occurred_at=long_ago)
        trace.record_step("result.saved", action="submit", occurred_at=long_ago)
        trace.record_step("page.read", action="read", outcome="denied", occurred_at=long_ago)
        trace.record_step("page.read", action="read")  # recent
        trace.report_incident("UNEXPECTED_ERROR", occurred_at=long_ago)


def _cutoff():
    return (timezone.now() - timedelta(days=180)).date().isoformat()


def test_without_confirm_nothing_is_deleted(old_records):
    out = StringIO()
    call_command("ops_retention", "--class", "routine", "--before", _cutoff(), stdout=out)
    assert out.getvalue().startswith("2 bản ghi")
    assert OperationRecord.objects.filter(step__in=["page.read", "list.searched", "result.saved"]).count() == 5


def test_purge_removes_only_old_routine_reads_and_records_itself(old_records):
    with pytest.raises(CommandError, match="reason is required"):
        call_command("ops_retention", "--class", "routine", "--before", _cutoff(), "--confirm", stdout=StringIO())

    call_command(
        "ops_retention", "--class", "routine", "--before", _cutoff(),
        "--reason", "past the 180-day period", "--confirm", stdout=StringIO(),
    )  # fmt: skip

    remaining = sorted(OperationRecord.objects.exclude(component="ops").values_list("step", "outcome"))
    assert remaining == [("page.read", "denied"), ("page.read", "success"), ("result.saved", "success")]
    purged = OperationRecord.objects.get(step="trace.purged")
    assert (purged.action, purged.object_count, purged.reason) == ("delete", 2, "past the 180-day period")
    assert purged.scope["class"] == "routine" and purged.actor_kind == "operator" and purged.actor_id
    assert Incident.objects.count() == 1  # incidents are never purged
