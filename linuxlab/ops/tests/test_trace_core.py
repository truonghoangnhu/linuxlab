"""The recording core: write modes, sanitizing, append-only, de-duplication."""

import logging
import uuid
from unittest.mock import patch

import pytest
from django.db import DatabaseError, transaction

from linuxlab.ops import catalog, trace
from linuxlab.ops.models import AppendOnlyError, Incident, OperationRecord

pytestmark = pytest.mark.django_db


def _open():
    return trace.operation(component="test", entry_point="test:entry", trigger="test")


def test_a_code_names_the_instance_that_issued_it(settings):
    value = uuid.UUID("1a2b3c4d-5e6f-4789-8abc-def012345678")

    settings.LINUXLAB_PROFILE = "central"
    assert trace.operation_code(value) == "OP-C-1A2B-3C4D-5E6F"
    assert trace.incident_code(value) == "INC-C-1A2B-3C4D-5E6F"

    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_NODE_ID = "94b5b5b9-09af-4340-94c7-fdabf584e754"
    assert trace.operation_code(value) == "OP-94B5B5B9-1A2B-3C4D-5E6F"  # the Node id's own first eight digits
    assert trace.incident_code(value) == "INC-94B5B5B9-1A2B-3C4D-5E6F"

    settings.LINUXLAB_NODE_ID = None  # a Node that was never provisioned for sync
    assert trace.operation_code(value) == "OP-L-1A2B-3C4D-5E6F"

    assert trace.bug_code(value) == "BUG-1A2B-3C4D"  # bugs exist on Central only


def test_steps_of_one_operation_share_its_id_and_its_who_where_what():
    with _open() as context:
        trace.annotate(actor_kind="user", actor_id="acct-1", actor_role="staff", object_type="thing", object_id="7")
        first = trace.record_step("one")
        second = trace.record_step("two", action="update", reason="because the owner asked")

    assert first.operation_id == second.operation_id == context.operation_id
    assert (second.actor_kind, second.actor_id, second.actor_role) == ("user", "acct-1", "staff")
    assert (second.object_type, second.object_id) == ("thing", "7")
    assert second.reason == "because the owner asked"
    assert second.origin_profile and second.software_version


def test_scope_keeps_short_facts_and_drops_anything_secret_looking():
    with _open():
        record = trace.record_step(
            "listed",
            scope={
                "class": "10A3",
                "page": 2,
                "password": "hunter2",
                "sync_secret": "s3cr3t",
                "Authorization": "Bearer abc",
                "answer_key": {"a": 1},
                "submission": "full text",
                "note": "x" * 500,
            },
        )
    assert record.scope == {"class": "10A3", "page": 2, "note": "x" * 200}


def test_records_are_append_only():
    with _open():
        record = trace.record_step("one")
    record.outcome = "failure"
    with pytest.raises(AppendOnlyError):
        record.save()
    with pytest.raises(AppendOnlyError):
        record.delete()
    with pytest.raises(AppendOnlyError):
        OperationRecord.objects.filter(pk=record.pk).update(outcome="failure")
    with pytest.raises(AppendOnlyError):
        OperationRecord.objects.filter(pk=record.pk).delete()


def test_best_effort_write_failure_never_breaks_the_operation_and_is_reported(caplog):
    """If the logger itself fails on a best-effort record, the work goes on,
    the caller's transaction stays usable, and the loss is visible on a
    channel that does not need the database."""
    with _open() as context, transaction.atomic():
        with (
            patch.object(OperationRecord, "save", side_effect=DatabaseError("SENTINEL down")),
            caplog.at_level(logging.ERROR, logger="linuxlab.ops.fallback"),
        ):
            assert trace.record_step("read.list") is None
        still_works = trace.record_step("after")  # same transaction, not poisoned

    assert still_works is not None
    line = caplog.records[-1].getMessage()
    assert "TRACE_WRITE_FAILED" in line
    assert str(context.operation_id) in line
    assert "SENTINEL" not in line


def test_required_write_failure_fails_the_change_it_belongs_to():
    with (
        _open(),
        pytest.raises(DatabaseError),
        transaction.atomic(),
        patch.object(OperationRecord, "save", side_effect=DatabaseError("down")),
    ):
        trace.record_step("grade.changed", required=True)


def test_required_record_disappears_with_its_rolled_back_transaction():
    with _open(), pytest.raises(RuntimeError), transaction.atomic():
        trace.record_step("grade.changed", required=True)
        raise RuntimeError("undo")
    assert not OperationRecord.objects.filter(step="grade.changed").exists()


def test_one_incident_per_occurrence_however_many_layers_report_it():
    error = ValueError("SENTINEL detail")
    with _open():
        inner = trace.report_incident("UNEXPECTED_ERROR", exc=error)  # the layer with the context
        outer = trace.report_incident("UNEXPECTED_ERROR", exc=error)  # a boundary seeing it again
        again = trace.report_incident("UNEXPECTED_ERROR")  # same code, same subject

    assert inner.pk == outer.pk == again.pk
    assert Incident.objects.count() == 1
    assert inner.exception_type == "builtins.ValueError"
    assert "SENTINEL" not in repr(Incident.objects.values().get())


def test_a_new_incident_always_has_a_classification_and_shows_the_configured_intake(settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_INCIDENT_INTAKE = "Thầy Minh (synthetic) - 0000 000 000"
    with _open():
        unexpected = trace.report_incident("UNEXPECTED_ERROR")
        operational = trace.report_incident("SYNC_DEAD_LETTER_TRANSIENT", object_id="e1")
    assert (unexpected.status, unexpected.intake_owner, unexpected.cause) == (
        "new", "Thầy Minh (synthetic) - 0000 000 000", "under_investigation",
    )  # fmt: skip
    assert operational.status == "operational"  # an outage is not a defect by itself


def test_an_unconfigured_intake_is_stored_empty_and_shown_as_not_configured(settings):
    settings.LINUXLAB_INCIDENT_INTAKE = ""
    with _open():
        incident = trace.report_incident("UNEXPECTED_ERROR")
    assert incident.intake_owner == ""  # nobody is invented
    assert trace.intake_display(incident.intake_owner) == trace.INTAKE_NOT_CONFIGURED
    assert "chưa cấu hình đầu mối" in trace.INTAKE_NOT_CONFIGURED


def test_same_defect_gets_the_same_fingerprint_and_a_different_one_does_not():
    def fail_here():
        raise KeyError("a")

    fingerprints = []
    for _ in range(2):
        try:
            fail_here()
        except KeyError as exc:
            fingerprints.append(trace.fingerprint_for("UNEXPECTED_ERROR", "learning", "POST x", exc))
    other = trace.fingerprint_for("UNEXPECTED_ERROR", "learning", "POST y", KeyError("a"))
    assert fingerprints[0] == fingerprints[1] != other


def test_every_catalog_entry_is_complete_and_unknown_codes_are_flagged():
    for entry in catalog.all_codes():
        assert entry.code == entry.code.upper()
        assert entry.component and entry.meaning and entry.first_response_vi
        assert entry.severity in {"info", "warning", "error", "critical"}
    unknown = catalog.describe("NEVER_REGISTERED")
    assert unknown.code == "UNCATALOGUED" and unknown.opens_incident


def test_every_error_code_the_code_base_emits_is_in_the_catalog():
    """A code used anywhere in linuxlab/ must be findable in the one catalog."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pattern = re.compile(r"""(?:error_code=|report_incident\(\s*)["']([A-Z][A-Z0-9_]+)["']""")
    used = set()
    for path in root.rglob("*.py"):
        if "/tests/" in str(path) or "/migrations/" in str(path):
            continue
        used |= set(pattern.findall(path.read_text()))
    used |= set(catalog.HTTP_STATUS_CODES.values())
    # Outbox failure evidence codes are sync's own (documented under the
    # SYNC_DEAD_LETTER_* entries), not trace error codes.
    used -= {"BATCH_TOO_LARGE"}
    assert used, "the scan found nothing -- the pattern is stale"
    assert not (used - set(catalog.CATALOG)), sorted(used - set(catalog.CATALOG))
