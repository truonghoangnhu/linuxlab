"""The bug register: one defect, one record, one Issue, one owner, a history."""

import uuid
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction

from linuxlab.ops import bugs, trace
from linuxlab.ops.models import AppendOnlyError, BugRecord

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _central(settings, github):
    settings.LINUXLAB_PROFILE = "central"


def _crash():
    raise RuntimeError("synthetic defect")


def _occurrence(*, version="0.1.0", node=None, entry_point="POST learn-attempt-submit", settings=None):
    """One more occurrence of the same synthetic defect."""
    if settings is not None:
        settings.LINUXLAB_SOFTWARE_VERSION = version
        settings.LINUXLAB_NODE_ID = str(node) if node else None
    with trace.operation(component="learning", entry_point=entry_point, trigger="test"):
        try:
            _crash()
        except RuntimeError as exc:
            return trace.report_incident("UNEXPECTED_ERROR", exc=exc)


def _open(incident, issue=101, **overrides):
    """A confirmed bug: drafted from the incident and confirmed with a main
    Issue of the fake repository (the `github` fixture)."""
    values = {"title": "Submit crashes", "owner": "maintainer-a", "actor": "tester"}
    values.update(overrides)
    return bugs.open_bug(incident=incident, github_issue=issue, **values)


def test_many_occurrences_on_many_nodes_and_versions_group_under_one_bug(settings):
    node_a, node_b = uuid.uuid4(), uuid.uuid4()
    first = _occurrence(version="0.1.0", node=node_a, settings=settings)
    second = _occurrence(version="0.1.0", node=node_b, settings=settings)

    bug = _open(first)  # confirming once files every waiting occurrence of that signature
    later = _occurrence(version="0.1.1", node=node_b, settings=settings)  # ...and every later one

    bug.refresh_from_db()
    assert BugRecord.objects.count() == 1
    for incident in (first, second, later):
        incident.refresh_from_db()
        assert (incident.bug_id, incident.status) == (bug.pk, "bug_confirmed")
    assert bug.occurrence_count == 3
    assert bug.affected_node_count == 2
    assert bug.affected_versions == ["0.1.0", "0.1.1"]
    assert bug.first_seen_at == first.occurred_at
    assert bug.last_seen_at == later.occurred_at
    assert bug.owner == "maintainer-a"


def test_the_same_defect_cannot_get_a_second_main_record(settings):
    first = _occurrence(settings=settings)
    bug = _open(first)
    other = _occurrence(settings=settings)  # auto-grouped already

    with pytest.raises(bugs.BugError, match=bug.code):
        _open(other, title="Duplicate record")
    assert BugRecord.objects.count() == 1


def test_one_github_issue_is_the_main_record_of_exactly_one_bug(settings):
    bug_a = _open(_occurrence(settings=settings), issue=101)
    draft_b = bugs.open_bug(
        incident=_occurrence(entry_point="POST other-route", settings=settings),
        title="Other defect", owner="maintainer-b", actor="tester",
    )  # fmt: skip

    with pytest.raises(bugs.BugError, match="already the main record"):
        bugs.confirm_bug(draft_b, 101, actor="tester")
    with pytest.raises(bugs.BugError, match="already confirmed with main issue #101"):
        bugs.confirm_bug(bug_a, 102, actor="tester")
    draft_b.refresh_from_db()
    assert (draft_b.status, draft_b.github_issue) == ("draft", None)
    with pytest.raises(IntegrityError), transaction.atomic():
        BugRecord.objects.filter(pk=draft_b.pk).update(github_issue=101)  # the database refuses too


def test_fixed_in_code_and_deployed_are_separate_states_with_required_facts(settings):
    bug = _open(_occurrence(settings=settings))

    with pytest.raises(bugs.BugError, match="next step is in_progress"):
        bugs.set_status(bug, "fixed_in_code", actor="tester")
    bugs.set_status(bug, "in_progress", actor="tester")
    with pytest.raises(bugs.BugError, match="root cause"):
        bugs.set_status(bug, "fixed_in_code", actor="tester", fix_ref="PR #9")
    bugs.set_status(
        bug, "fixed_in_code", actor="tester",
        root_cause="missing None check", fix_ref="PR #9 / abc1234", test_ref="test_submit_none",
    )  # fmt: skip
    with pytest.raises(bugs.BugError, match="deployed version"):
        bugs.set_status(bug, "deployed_verified", actor="tester")
    bugs.set_status(bug, "deployed_verified", actor="tester", deployed_version="0.1.1")
    bugs.set_status(bug, "closed", actor="tester")

    bug.refresh_from_db()
    assert bug.status == "closed"
    events = [entry.event for entry in bug.history.all()]
    assert events == ["drafted", "confirmed", "status", "status", "status", "status"]


def test_recurrence_after_closing_reopens_the_same_record_with_its_history(settings):
    bug = _open(_occurrence(settings=settings))
    bugs.set_status(bug, "in_progress", actor="tester")
    bugs.set_status(bug, "fixed_in_code", actor="tester", root_cause="x", fix_ref="PR #9", test_ref="t")
    bugs.set_status(bug, "deployed_verified", actor="tester", deployed_version="0.1.1")
    bugs.set_status(bug, "closed", actor="tester")

    again = _occurrence(version="0.1.1", settings=settings)

    bug.refresh_from_db()
    again.refresh_from_db()
    assert BugRecord.objects.count() == 1
    assert again.bug_id == bug.pk
    assert (bug.status, bug.reopened_count) == ("confirmed", 1)
    last = bug.history.last()
    assert last.event == "reopened"
    assert again.code in last.detail and "closed" in last.detail
    assert "reopen GitHub issue #101" in last.detail
    assert bug.fix_ref == "PR #9"  # what was tried before stays visible
    assert (bug.owner, bug.github_issue) == ("maintainer-a", 101)  # still one owner, one Issue


def test_owner_changes_are_single_valued_and_recorded(settings):
    bug = _open(_occurrence(settings=settings))
    bugs.assign_owner(bug, "maintainer-b", actor="tester")
    with pytest.raises(bugs.BugError, match="owner is required"):
        bugs.assign_owner(bug, "  ", actor="tester")

    bug.refresh_from_db()
    assert bug.owner == "maintainer-b"
    assert bug.history.last().detail == "maintainer-a -> maintainer-b"
    with pytest.raises(AppendOnlyError):
        bug.history.last().delete()


def test_a_wrong_grouping_can_be_split_and_two_records_can_be_merged(settings):
    first = _occurrence(settings=settings)
    bug = _open(first)
    stray = _occurrence(settings=settings)

    bugs.split_incident(stray, actor="tester", reason="different cause on closer look", release_signature=True)
    stray.refresh_from_db()
    bug.refresh_from_db()
    assert (stray.bug_id, stray.status) == (None, "investigating")
    assert bug.occurrence_count == 1
    assert _occurrence(settings=settings).bug_id is None  # the signature no longer auto-groups

    other = _open(
        _occurrence(entry_point="POST other-route", settings=settings), issue=107, title="Same defect, other route"
    )
    merged = bugs.merge_bugs(other, bug, actor="tester", reason="one root cause")

    other.refresh_from_db()
    assert merged.pk == bug.pk
    assert (other.status, other.merged_into_id) == ("merged", bug.pk)
    assert merged.occurrence_count == 2
    assert "close issue #107 as a duplicate" in other.history.last().detail
    assert merged.github_issue == 101  # the surviving record keeps its one main Issue
    assert _occurrence(entry_point="POST other-route", settings=settings).bug_id == bug.pk


def test_a_node_does_not_keep_bug_records(settings):
    incident = _occurrence(settings=settings)
    settings.LINUXLAB_PROFILE = "node"
    with pytest.raises(bugs.BugError, match="kept on Central"):
        _open(incident)


def test_the_text_for_the_public_issue_carries_no_school_or_person_identity(settings):
    node = uuid.uuid4()
    incident = _occurrence(node=node, settings=settings)
    bugs.triage_incident(incident, actor="tester", cause="happened in room B2, teacher Lan saw it")
    bug = _open(incident)

    body = bugs.issue_body(bug)

    assert bug.code in body and "UNEXPECTED_ERROR" in body and "builtins.RuntimeError" in body
    for private in (str(node), incident.code, str(incident.operation_id), "room B2", "Lan"):
        assert private not in body


def test_public_issue_body_keeps_operator_title_and_feature_internal(settings):
    title = "Submit failed at Synthetic School"
    feature = "Room Synthetic B2"
    bug = _open(_occurrence(settings=settings), title=title, affected_feature=feature)

    output = StringIO()
    call_command("ops_bug", "issue-body", bug.code, stdout=output)
    body = output.getvalue()

    assert bug.code in body
    assert "UNEXPECTED_ERROR" in body
    assert title not in body
    assert feature not in body
    bug.refresh_from_db()
    assert (bug.title, bug.affected_feature) == (title, feature)
