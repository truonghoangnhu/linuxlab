"""From `confirmed` until closed a bug has exactly one owner and exactly
one main GitHub Issue (review finding 2 on PR #5). GitHub is a fixture
here; no test creates or reads a real Issue.
"""

import threading
import urllib.error
import uuid
from datetime import UTC, datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, close_old_connections, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor

from linuxlab.ops import bugs, github, trace
from linuxlab.ops.models import BugRecord, Incident
from linuxlab.sync.tests._migration_db import scratch_database

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _central(settings, github):
    settings.LINUXLAB_PROFILE = "central"
    return github


def _incident(entry_point="POST learn-attempt-submit"):
    with trace.operation(component="learning", entry_point=entry_point, trigger="test"):
        try:
            raise RuntimeError("synthetic defect")
        except RuntimeError as exc:
            return trace.report_incident("UNEXPECTED_ERROR", exc=exc)


def _draft(entry_point="POST learn-attempt-submit", owner="maintainer-a"):
    return bugs.open_bug(incident=_incident(entry_point), title="Synthetic defect", owner=owner, actor="tester")


# --- intake without GitHub ---------------------------------------------------


def test_incidents_are_received_classified_and_assigned_while_github_is_down(_central):
    _central.go_down()
    incident = _incident()

    bugs.triage_incident(incident, actor="tester", status="investigating", assigned_to="maintainer-a")
    draft = bugs.open_bug(incident=incident, title="Synthetic defect", owner="maintainer-a", actor="tester")

    incident.refresh_from_db()
    assert (incident.status, incident.assigned_to, incident.bug_id) == ("investigating", "maintainer-a", draft.pk)
    assert (draft.status, draft.owner, draft.github_issue) == ("draft", "maintainer-a", None)
    assert _central.asked == []  # a draft asks GitHub nothing

    with pytest.raises(bugs.BugError, match="GitHub could not be asked"):
        bugs.confirm_bug(draft, 101, actor="tester")
    draft.refresh_from_db()
    assert draft.status == "draft"  # nothing recorded on trust
    assert not BugRecord.objects.filter(status__in=BugRecord.CONFIRMED_STATUSES).exists()


# --- the rule at the moment of confirmation -----------------------------------


def test_confirmation_records_one_owner_and_one_verified_issue_together(_central):
    draft = _draft()
    bug = bugs.confirm_bug(draft, 101, actor="tester")

    assert (bug.status, bug.owner, bug.github_issue) == ("confirmed", "maintainer-a", 101)
    assert _central.asked == [101]
    assert Incident.objects.get().status == "bug_confirmed"
    assert [entry.event for entry in bug.history.all()] == ["drafted", "confirmed"]


def test_cli_triage_cannot_confirm_an_incident_linked_to_a_draft(_central):
    draft = _draft()
    incident = draft.incidents.get()
    triage_args = ("ops_bug", "triage", incident.code, "--status", "bug_confirmed")

    with pytest.raises(CommandError):
        call_command(*triage_args, stdout=StringIO())

    incident.refresh_from_db()
    draft.refresh_from_db()
    assert incident.status == "investigating"
    assert (draft.status, draft.github_issue) == ("draft", None)
    assert _central.asked == []

    bugs.confirm_bug(draft, 101, actor="tester")
    call_command(*triage_args, stdout=StringIO())
    incident.refresh_from_db()
    assert incident.status == "bug_confirmed"


def test_triage_checks_the_current_bug_link_before_confirming_an_incident(_central):
    bug = bugs.confirm_bug(_draft(), 101, actor="tester")
    stale_incident = bug.incidents.select_related("bug").get()
    current_incident = bug.incidents.get()
    bugs.split_incident(current_incident, actor="other-operator", reason="wrong grouping")

    with pytest.raises(bugs.BugError):
        bugs.triage_incident(stale_incident, actor="tester", status="bug_confirmed")

    current_incident.refresh_from_db()
    assert (current_incident.bug_id, current_incident.status) == (None, "investigating")


def test_a_bug_without_an_owner_is_refused_by_the_service_and_by_the_database():
    with pytest.raises(bugs.BugError, match="owner is required"):
        bugs.open_bug(incident=_incident(), title="Synthetic defect", owner="   ", actor="tester")
    assert not BugRecord.objects.exists()

    bug = bugs.confirm_bug(_draft(), 101, actor="tester")
    with pytest.raises(bugs.BugError, match="owner is required"):
        bugs.assign_owner(bug, "", actor="tester")
    with pytest.raises(IntegrityError), transaction.atomic():
        BugRecord.objects.filter(pk=bug.pk).update(owner="")  # even a stray write cannot remove the owner


def test_a_bug_without_an_issue_cannot_be_or_become_confirmed():
    draft = _draft()

    for status in ("in_progress", "fixed_in_code", "closed"):
        with pytest.raises(bugs.BugError, match="confirm it with its main GitHub Issue first"):
            bugs.set_status(draft, status, actor="tester")
    for status in BugRecord.CONFIRMED_STATUSES:
        with pytest.raises(IntegrityError), transaction.atomic():
            BugRecord.objects.filter(pk=draft.pk).update(status=status)  # the constraint, not just the service

    bug = bugs.confirm_bug(draft, 101, actor="tester")
    with pytest.raises(IntegrityError), transaction.atomic():
        BugRecord.objects.filter(pk=bug.pk).update(github_issue=None)  # and it stays in force afterwards
    bugs.set_status(bug, "in_progress", actor="tester")
    with pytest.raises(IntegrityError), transaction.atomic():
        BugRecord.objects.filter(pk=bug.pk).update(github_issue=None)


@pytest.mark.parametrize(
    ("prepare", "number", "message"),
    [
        (lambda gh: None, 999, "not an Issue of truonghoangnhu/linuxlab"),
        (lambda gh: gh.add_pull_request(5), 5, "is a pull request, not an Issue"),
        (lambda gh: gh.add_issue(77, state_="closed"), 77, "is not open"),
    ],
)
def test_only_an_open_issue_of_this_repository_can_be_the_main_record(_central, prepare, number, message):
    prepare(_central)
    draft = _draft()
    with pytest.raises(bugs.BugError, match=message):
        bugs.confirm_bug(draft, number, actor="tester")
    draft.refresh_from_db()
    assert (draft.status, draft.github_issue) == ("draft", None)


def test_two_bugs_cannot_take_the_same_issue():
    first = bugs.confirm_bug(_draft("POST route-a"), 101, actor="tester")
    second = _draft("POST route-b")

    with pytest.raises(bugs.BugError, match=f"already the main record of {first.code}"):
        bugs.confirm_bug(second, 101, actor="tester")
    with pytest.raises(bugs.BugError, match=f"already the main record of {first.code}"):
        bugs.open_bug(incident=_incident("POST route-c"), title="x", owner="maintainer-c", actor="tester", github_issue=101)

    assert BugRecord.objects.filter(github_issue=101).count() == 1
    # The record opened by the failed one-step call stays a draft; it did not vanish and was not half-confirmed.
    assert sorted(BugRecord.objects.values_list("status", flat=True)) == ["confirmed", "draft", "draft"]


# --- concurrency --------------------------------------------------------------


def _race(*jobs):
    """Run the jobs at the same instant, each on its own connection."""
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def run(index, job):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                results[index] = ("ok", job())
            except bugs.BugError as error:
                results[index] = ("refused", str(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(index, job)) for index, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_two_operators_confirming_the_same_draft_at_once_yield_one_confirmation():
    draft = _draft()

    results = _race(
        lambda: bugs.confirm_bug(BugRecord.objects.get(pk=draft.pk), 101, actor="operator-1"),
        lambda: bugs.confirm_bug(BugRecord.objects.get(pk=draft.pk), 102, actor="operator-2"),
    )

    assert sorted(outcome for outcome, _detail in results) == ["ok", "refused"]
    draft.refresh_from_db()
    assert draft.status == "confirmed" and draft.github_issue in (101, 102)
    assert [entry.event for entry in draft.history.all()].count("confirmed") == 1


def test_two_operators_confirming_two_drafts_with_one_issue_at_once_yield_one_owner_of_it():
    first, second = _draft("POST route-a"), _draft("POST route-b")

    results = _race(
        lambda: bugs.confirm_bug(BugRecord.objects.get(pk=first.pk), 101, actor="operator-1"),
        lambda: bugs.confirm_bug(BugRecord.objects.get(pk=second.pk), 101, actor="operator-2"),
    )

    assert sorted(outcome for outcome, _detail in results) == ["ok", "refused"]
    assert BugRecord.objects.filter(github_issue=101).count() == 1
    assert sorted(BugRecord.objects.values_list("status", flat=True)) == ["confirmed", "draft"]


def test_two_operators_opening_a_record_for_the_same_defect_at_once_yield_one_record():
    incident_a, incident_b = _incident(), _incident()  # two occurrences, one signature
    assert incident_a.fingerprint == incident_b.fingerprint

    results = _race(
        lambda: bugs.open_bug(incident=incident_a, title="x", owner="operator-1", actor="operator-1"),
        lambda: bugs.open_bug(incident=incident_b, title="x", owner="operator-2", actor="operator-2"),
    )

    assert sorted(outcome for outcome, _detail in results) == ["ok", "refused"]
    assert BugRecord.objects.count() == 1


# --- lifecycle keeps the rule ------------------------------------------------


def test_owner_history_is_kept_and_reopening_keeps_owner_and_issue():
    bug = bugs.confirm_bug(_draft(), 101, actor="tester")
    bugs.assign_owner(bug, "maintainer-b", actor="tester")
    bugs.assign_owner(bug, "maintainer-c", actor="tester")
    bugs.set_status(bug, "in_progress", actor="tester")
    bugs.set_status(bug, "fixed_in_code", actor="tester", root_cause="x", fix_ref="PR #9", test_ref="t")
    bugs.set_status(bug, "deployed_verified", actor="tester", deployed_version="0.1.1")
    bugs.set_status(bug, "closed", actor="tester")

    recurrence = _incident()  # the same defect, after closing

    bug.refresh_from_db()
    assert (bug.status, bug.owner, bug.github_issue, bug.reopened_count) == ("confirmed", "maintainer-c", 101, 1)
    assert recurrence.bug_id == bug.pk and BugRecord.objects.count() == 1
    assignments = [entry.detail for entry in bug.history.filter(event="assigned")]
    assert assignments == ["maintainer-a -> maintainer-b", "maintainer-b -> maintainer-c"]
    assert "reopen GitHub issue #101" in bug.history.filter(event="reopened").get().detail


def test_merge_and_withdraw_never_leave_a_confirmed_bug_without_its_issue():
    confirmed = bugs.confirm_bug(_draft("POST route-a"), 101, actor="tester")
    draft = _draft("POST route-b")

    with pytest.raises(bugs.BugError, match="merge the draft into the confirmed record"):
        bugs.merge_bugs(confirmed, draft, actor="tester", reason="same cause")
    merged = bugs.merge_bugs(draft, confirmed, actor="tester", reason="same cause")
    assert (merged.status, merged.github_issue, merged.occurrence_count) == ("confirmed", 101, 2)
    assert Incident.objects.filter(status="bug_confirmed").count() == 2

    with pytest.raises(bugs.BugError, match="only a draft can be withdrawn"):
        bugs.withdraw_bug(merged, actor="tester", reason="x")
    other = _draft("POST route-c")
    bugs.withdraw_bug(other, actor="tester", reason="turned out to be a wrong setting")
    other.refresh_from_db()
    assert other.status == "withdrawn" and not other.incidents.exists()
    assert _incident("POST route-c").bug_id is None  # its signature is free again


# --- records of the earlier version -----------------------------------------------


def _migrate(alias, target):
    executor = MigrationExecutor(connections[alias])
    executor.migrate(target)
    return executor.loader.project_state(target).apps


def test_migration_keeps_bugs_the_earlier_version_confirmed_without_an_issue(django_db_blocker):
    """Data written by the version reviewed at e015d0a: `confirmed` (and
    later states) with no Issue was valid there. Migrating must not fail,
    not delete, not invent a number, not change status or owner -- only
    flag the record so it can be listed and reconciled."""
    with django_db_blocker.unblock(), scratch_database() as alias:
        old = _migrate(alias, [("ops", "0001_initial")])
        Bug = old.get_model("ops", "BugRecord")
        rows = {
            "no_issue": Bug.objects.using(alias).create(
                bug_id=uuid.uuid4(), code="BUG-AAAA-0001", title="old confirmed", owner="maintainer-a", status="confirmed"
            ),
            "later_state": Bug.objects.using(alias).create(
                bug_id=uuid.uuid4(), code="BUG-AAAA-0002", title="old fixed", owner="maintainer-b",
                status="fixed_in_code", root_cause="x", fix_ref="PR #1", test_ref="t",
            ),
            "complete": Bug.objects.using(alias).create(
                bug_id=uuid.uuid4(), code="BUG-AAAA-0003", title="old with issue", owner="maintainer-c",
                status="confirmed", github_issue=41,
            ),
        }  # fmt: skip
        Old_Incident = old.get_model("ops", "Incident")
        Old_Incident.objects.using(alias).create(
            incident_id=uuid.uuid4(), code="INC-1A2B-3C4D-5E6F", operation_id=uuid.uuid4(), error_code="UNEXPECTED_ERROR",
            fingerprint="0" * 32, severity="error", component="learning", entry_point="POST x", summary="s",
            origin_profile="node", software_version="0.1.0", occurred_at=datetime(2026, 12, 7, tzinfo=UTC),
            intake_owner="node-administrator", bug=rows["no_issue"],
        )  # fmt: skip

        new = _migrate(alias, [("ops", "0003_bug_confirmed_requires_owner_and_issue")])  # must not raise

        Bug = new.get_model("ops", "BugRecord")
        after = {row.code: row for row in Bug.objects.using(alias).all()}
        assert len(after) == 3
        assert (after["BUG-AAAA-0001"].status, after["BUG-AAAA-0001"].owner) == ("confirmed", "maintainer-a")
        assert after["BUG-AAAA-0001"].github_issue is None and after["BUG-AAAA-0001"].legacy_missing_issue is True
        assert (after["BUG-AAAA-0002"].status, after["BUG-AAAA-0002"].legacy_missing_issue) == ("fixed_in_code", True)
        assert after["BUG-AAAA-0002"].github_issue is None  # no number was invented
        assert (after["BUG-AAAA-0003"].github_issue, after["BUG-AAAA-0003"].legacy_missing_issue) == (41, False)
        History = new.get_model("ops", "BugHistoryEntry")
        flagged = History.objects.using(alias).filter(event="legacy_flagged")
        assert sorted(entry.bug.code for entry in flagged) == ["BUG-AAAA-0001", "BUG-AAAA-0002"]
        # The old incident and its old-format code survive; the old code still fits the longer column.
        incident = new.get_model("ops", "Incident").objects.using(alias).get()
        assert (incident.code, incident.intake_owner, incident.assigned_to) == ("INC-1A2B-3C4D-5E6F", "node-administrator", "")

        # From here on the database enforces the rule for everything that is not such a legacy record.
        with pytest.raises(IntegrityError), transaction.atomic(using=alias):
            Bug.objects.using(alias).create(
                bug_id=uuid.uuid4(), code="BUG-AAAA-0004", title="new", owner="x", status="confirmed"
            )


def test_legacy_records_are_listed_and_reconciled_with_a_real_issue_only(_central):
    bug_id = uuid.UUID("aaaa0001-0000-4000-8000-000000000000")
    legacy = BugRecord.objects.create(
        bug_id=bug_id, code=trace.bug_code(bug_id), title="old confirmed", owner="maintainer-a",
        status="confirmed", legacy_missing_issue=True,
    )  # fmt: skip
    assert legacy.code == "BUG-AAAA-0001"
    healthy = bugs.confirm_bug(_draft(), 102, actor="tester")

    assert [bug.code for bug in bugs.reconcile_list()] == ["BUG-AAAA-0001"]
    out = StringIO()
    call_command("ops_bug", "reconcile", stdout=out)
    assert "BUG-AAAA-0001" in out.getvalue() and "thiếu GitHub Issue" in out.getvalue()
    assert healthy.code not in out.getvalue()
    out = StringIO()
    call_command("ops_bug", "show", "BUG-AAAA-0001", stdout=out)
    assert "hồ sơ của phiên bản cũ, CHƯA CÓ GitHub Issue" in out.getvalue()

    with pytest.raises(bugs.BugError, match="not an Issue of"):
        bugs.attach_issue(legacy, 999, actor="owner")  # a number that does not exist is refused
    with pytest.raises(bugs.BugError, match="already the main record"):
        bugs.attach_issue(legacy, 102, actor="owner")
    legacy.refresh_from_db()
    assert legacy.github_issue is None and legacy.legacy_missing_issue is True

    call_command("ops_bug", "issue", "BUG-AAAA-0001", "--number", "103", stdout=StringIO())
    legacy.refresh_from_db()
    assert (legacy.github_issue, legacy.legacy_missing_issue, legacy.status) == (103, False, "confirmed")
    assert bugs.reconcile_list() == []
    out = StringIO()
    call_command("ops_bug", "reconcile", stdout=out)
    assert "Không có hồ sơ bug đã xác nhận nào thiếu" in out.getvalue()


@pytest.mark.parametrize("issue_number", [41, None])
def test_assign_reconciles_a_legacy_bug_once_it_has_both_owner_and_issue(_central, issue_number):
    bug_id = uuid.UUID("aaaa0001-0000-4000-8000-000000000000")
    legacy = BugRecord.objects.create(
        bug_id=bug_id,
        code=trace.bug_code(bug_id),
        title="old confirmed",
        owner="",
        github_issue=issue_number,
        status="confirmed",
        legacy_missing_issue=True,
    )

    output = StringIO()
    call_command("ops_bug", "reconcile", stdout=output)
    assert f"ops_bug assign {legacy.code}" in output.getvalue()
    assert (f"ops_bug issue {legacy.code}" in output.getvalue()) is (issue_number is None)

    call_command("ops_bug", "assign", legacy.code, "--owner", "maintainer-a", stdout=StringIO())

    legacy.refresh_from_db()
    assert (legacy.owner, legacy.github_issue) == ("maintainer-a", issue_number)
    assert legacy.legacy_missing_issue is (issue_number is None)
    assert bugs.reconcile_list() == ([legacy] if issue_number is None else [])
    assert _central.asked == []


# --- the real verifier's rule, with recorded answers (no network) ------------------


def test_the_real_verifier_accepts_only_an_open_issue_and_fails_closed_when_github_is_unreachable():
    assert github.check_issue_payload(7, {"number": 7, "state": "open"}) == {"number": 7, "state": "open"}
    with pytest.raises(github.IssueRejected, match="pull request"):
        github.check_issue_payload(5, {"number": 5, "state": "open", "pull_request": {}})
    with pytest.raises(github.IssueRejected, match="not open"):
        github.check_issue_payload(7, {"number": 7, "state": "closed"})
    with pytest.raises(github.IssueCheckUnavailable):
        github.check_issue_payload(7, {"message": "rate limited"})

    with (
        patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")) as urlopen,
        pytest.raises(github.IssueCheckUnavailable),
    ):
        github.verify_issue(7)
    request = urlopen.call_args.args[0]
    assert request.full_url == "https://api.github.com/repos/truonghoangnhu/linuxlab/issues/7"
    assert request.data is None and "Authorization" not in request.headers  # only the number leaves

    not_found = urllib.error.HTTPError("u", 404, "Not Found", {}, None)
    with patch("urllib.request.urlopen", side_effect=not_found), pytest.raises(github.IssueRejected):
        github.verify_issue(7)
    throttled = urllib.error.HTTPError("u", 403, "rate limit", {}, None)
    with patch("urllib.request.urlopen", side_effect=throttled), pytest.raises(github.IssueCheckUnavailable):
        github.verify_issue(7)


def test_the_test_settings_refuse_to_reach_github_without_a_fixture(settings):
    settings.LINUXLAB_GITHUB_ISSUE_VERIFIER = "linuxlab.ops.github.refuse_network_in_tests"
    with pytest.raises(AssertionError, match="without a fixture"):
        bugs.confirm_bug(_draft(), 101, actor="tester")
