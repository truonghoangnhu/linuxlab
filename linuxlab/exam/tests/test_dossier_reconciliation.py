"""Phase 2 backlog E13, the reconciliation debts of E12 (ADR-017 points 8
and 9; requirements R28, R43; acceptance step 11 "đối chiếu Node --
Central: không thiếu, không trùng"): Central lists the results it holds
and the received results it could not store, and compares a Node's
signed dossier with its own copies -- sealed, received, missing,
conflicting -- telling a first grading from a regrade.

One test database plays both the Node and Central. All data is synthetic.
"""

import copy
import datetime
import io
import uuid

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from linuxlab.core.events import publish_event
from linuxlab.exam import results
from linuxlab.exam.dossier import export_session_dossier
from linuxlab.exam.dossier_reader import read_dossier
from linuxlab.exam.grading import current_grading
from linuxlab.exam.models import ExamReceivedSubmission, ExamSubmission
from linuxlab.exam.reconciliation import (
    failed_result_events,
    received_results,
    reconcile_dossier,
)
from linuxlab.exam.regrading import regrade_session
from linuxlab.exam.results import queue_unsent_results
from linuxlab.exam.submissions import submission_content_hash
from linuxlab.exam.tests._dossier_world import (
    NODE_ID,
    World,
    as_json,
    members,
    new_signing_key,
    origin_recorded_as,
    origin_says,
    pack,
    played_session,
    private_pem,
    public_pem,
    to_json,
    with_log,
    without_conditions,
)
from linuxlab.ops.tests._world import HttpBridgeTransport
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.dossier_keys import register_node_signing_key
from linuxlab.sync.enqueue import enqueue_sync_event
from linuxlab.sync.outbox import flush_outbox

pytestmark = pytest.mark.django_db(transaction=True)

EVENT_TYPE = "exam.submission.sealed"


@pytest.fixture(autouse=True)
def node_and_central(settings):
    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = True
    settings.LINUXLAB_SYNC_ENABLED = True
    settings.LINUXLAB_NODE_ID = str(NODE_ID)
    settings.LINUXLAB_SYNC_SECRET = "synthetic-test-secret"
    settings.LINUXLAB_CENTRAL_URL = "https://central.example.org"
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    settings.LINUXLAB_CAN_PLAN_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def node_key(tmp_path, monkeypatch):
    key = new_signing_key()
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(private_pem(key))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)
    return key


@pytest.fixture
def transport(db):
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    return HttpBridgeTransport(NODE_ID, credential.secret)


@pytest.fixture
def registered(transport, node_key):
    """Central knows this Node's dossier signing key."""
    return register_node_signing_key(NODE_ID, public_pem(node_key))


_clock = iter(range(1, 1000))


def _flush(transport):
    return flush_outbox(
        transport,
        max_events=100,
        max_bytes=1_000_000,
        lease_seconds=300,
        now=timezone.now() + datetime.timedelta(minutes=next(_clock)),
    )


def _dossier(world, node_id=NODE_ID):
    return read_dossier(
        export_session_dossier(world.session, actor=world.invigilator, node_id=node_id).archive
    )


def _send_crafted(payload):
    with transaction.atomic():
        event = publish_event(
            EVENT_TYPE, payload, aggregate_id=uuid.UUID(payload["submission_public_id"])
        )
        enqueue_sync_event(event, node_id=str(NODE_ID), sync_enabled=True)
    return event.event_id


def _wire(submission):
    return copy.deepcopy(results.result_payload(submission, current_grading(submission)))


def _change_an_answer(payload):
    """Another option than the one sealed, for the first question."""
    answers = payload["sealed"]["answers"]
    question = min(answers)
    current = answers[question]["selected_option_id"]
    answers[question] = {"selected_option_id": "abcd"[("abcd".index(current) + 1) % 4]}
    return payload


def _submission(world, number):
    return ExamSubmission.objects.get(attempt=world.attempt(number))


# --- everything arrived ----------------------------------------------------------------------


def test_a_session_whose_results_all_arrived_reconciles(registered, transport):
    world = played_session()
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    assert report.session_public_id == world.session.public_id
    assert report.node_id == NODE_ID
    assert report.key_state == "active"
    assert report.verification.problems == ()
    assert report.compared is True
    assert report.counts == {
        "sealed": 2,
        "received": 2,
        "matched": 2,
        "missing": 0,
        "conflicting": 0,
        "only_on_central": 0,
        "regraded": 0,
        "failed_events": 0,
    }
    assert [(row["candidate_number"], row["status"], row["reasons"]) for row in report.rows] == [
        ("001", "matched", []),
        ("002", "matched", []),
    ]
    assert report.agrees is True


def test_reconciling_changes_nothing_on_central_and_stores_no_name(registered, transport):
    world = played_session()
    _flush(transport)
    before = list(ExamReceivedSubmission.objects.order_by("pk").values())

    report = reconcile_dossier(_dossier(world))

    assert list(ExamReceivedSubmission.objects.order_by("pk").values()) == before
    assert "Nguyễn Văn Thử" not in repr(report)


# --- who signed ------------------------------------------------------------------------------


def test_a_dossier_signed_by_a_key_central_does_not_hold_for_the_node_does_not_agree(
    transport, node_key
):
    world = played_session()
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    assert report.key_state is None
    assert report.compared is True
    assert report.counts["matched"] == 2
    assert report.agrees is False


def test_a_dossier_signed_by_a_key_registered_for_another_node_does_not_agree(
    transport, node_key
):
    other = issue_node_registration("Phòng máy B").node_id
    register_node_signing_key(other, public_pem(node_key))
    world = played_session()
    _flush(transport)

    assert reconcile_dossier(_dossier(world)).key_state is None


def test_a_dossier_signed_before_the_key_was_replaced_still_reconciles(
    registered, transport, node_key
):
    world = played_session()
    _flush(transport)
    dossier = _dossier(world)
    register_node_signing_key(NODE_ID, public_pem(new_signing_key()))

    report = reconcile_dossier(dossier)

    assert report.key_state == "retired"
    assert report.agrees is True


def test_a_dossier_that_does_not_verify_is_not_compared(registered, transport):
    world = played_session()
    _flush(transport)
    archive = export_session_dossier(
        world.session, actor=world.invigilator, node_id=NODE_ID
    ).archive
    files = members(archive)
    roster = as_json(files["roster.json"])
    roster[0]["display_name"] = "Người Khác"
    files["roster.json"] = to_json(roster)

    report = reconcile_dossier(read_dossier(pack(files)))

    assert report.verification.problems
    assert report.compared is False
    assert report.rows == []
    assert report.agrees is False


# --- missing, conflicting, extra -------------------------------------------------------------


def test_a_dossier_whose_log_contradicts_its_conditions_is_not_compared(
    registered, transport, node_key
):
    # Signed with the key Central holds for the Node, and every result
    # arrived: only the conditions disagree (E13 F01).
    world = played_session()
    _flush(transport)
    archive = export_session_dossier(
        world.session, actor=world.invigilator, node_id=NODE_ID
    ).archive
    contradicting = with_log(
        archive, origin_says(purpose="graded", protection_level="supervised"), node_key
    )

    report = reconcile_dossier(read_dossier(contradicting))

    assert report.key_state == "active"
    assert report.verification.signature_valid is True
    assert report.verification.trusted is True
    assert len(report.verification.problems) == 1
    assert report.compared is False
    assert report.agrees is False


def test_a_result_that_never_arrived_is_missing(registered, transport, settings):
    world = World().start()
    world.hand_in("001")
    _flush(transport)
    settings.LINUXLAB_SYNC_ENABLED = False
    world.hand_in("002", right=5)
    settings.LINUXLAB_SYNC_ENABLED = True
    world.close()

    report = reconcile_dossier(_dossier(world))

    assert [(row["candidate_number"], row["status"]) for row in report.rows] == [
        ("001", "matched"),
        ("002", "missing"),
    ]
    assert report.counts["sealed"] == 2
    assert report.counts["received"] == 1
    assert report.counts["missing"] == 1
    assert report.agrees is False

    # Once the Node queues and delivers it, the session reconciles.
    queue_unsent_results(world.session)
    _flush(transport)
    assert reconcile_dossier(_dossier(world)).agrees is True


def test_a_copy_on_central_that_differs_from_the_sealed_submission_is_a_conflict(
    registered, transport, settings
):
    settings.LINUXLAB_SYNC_ENABLED = False
    world = played_session()
    settings.LINUXLAB_SYNC_ENABLED = True
    submission = _submission(world, "001")
    forged = _change_an_answer(_wire(submission))
    forged["content_hash"] = submission_content_hash(forged["sealed"])
    _send_crafted(forged)
    _flush(transport)
    # The Node's true results arrive afterwards: 001 is refused, 002 stored.
    queue_unsent_results(world.session)
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    first, second = report.rows
    assert (first["candidate_number"], first["status"]) == ("001", "conflict")
    assert first["reasons"] == ["Central holds another content hash for this submission"]
    assert second["status"] == "matched"
    assert report.counts["conflicting"] == 1
    assert report.counts["failed_events"] == 1
    (failed,) = report.failed_events
    assert failed["aggregate_public_id"] == submission.public_id
    assert "differs from the copy" in failed["processing_error"]
    assert report.agrees is False


def test_a_grading_on_central_that_differs_from_the_nodes_same_grading_is_a_conflict(
    registered, transport, settings
):
    settings.LINUXLAB_SYNC_ENABLED = False
    world = played_session()
    settings.LINUXLAB_SYNC_ENABLED = True
    forged = _wire(_submission(world, "002"))
    outcome = forged["grading"]["outcome"]
    wrong = next(item for item in outcome["items"] if not item["correct"])
    wrong["correct"] = True
    wrong["earned"] = wrong["points"]
    outcome["score"] = "7.5"
    _send_crafted(forged)
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    row = next(row for row in report.rows if row["candidate_number"] == "002")
    assert row["status"] == "conflict"
    assert row["reasons"] == ["Central's grading 1 differs from the Node's grading 1"]
    assert (row["node_score"], row["central_score"]) == ("6.25", "7.5")


def test_a_result_central_holds_that_the_dossier_does_not_is_reported(registered, transport):
    world = played_session()
    extra = _wire(_submission(world, "001"))
    extra["submission_public_id"] = str(uuid.uuid4())
    extra["sealed"]["attempt_public_id"] = str(uuid.uuid4())
    extra["sealed"]["candidate_public_id"] = str(uuid.uuid4())
    extra["content_hash"] = submission_content_hash(extra["sealed"])
    _send_crafted(extra)
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    assert report.counts["matched"] == 2
    assert report.counts["received"] == 3
    assert [row["submission_public_id"] for row in report.only_on_central] == [
        uuid.UUID(extra["submission_public_id"])
    ]
    assert report.agrees is False


def test_a_result_received_from_another_node_than_the_dossiers_is_a_conflict(
    registered, transport, node_key
):
    other = issue_node_registration("Phòng máy B").node_id
    register_node_signing_key(other, public_pem(node_key))
    world = played_session()
    _flush(transport)

    report = reconcile_dossier(_dossier(world, node_id=other))

    assert report.key_state == "active"
    assert {row["status"] for row in report.rows} == {"conflict"}
    assert report.rows[0]["reasons"] == ["Central received this submission from another Node"]


def test_results_of_another_session_play_no_part(registered, transport):
    world = played_session()
    other = World(
        name="Ca chiều", paper=(world.exam_version, world.key), teacher=world.teacher, suffix="-2"
    ).start()
    other.hand_in("001")
    other.hand_in("002")
    other.close()
    _flush(transport)

    report = reconcile_dossier(_dossier(world))

    assert report.counts["received"] == 2
    assert report.only_on_central == []
    assert report.agrees is True


def test_a_failed_result_of_another_session_is_not_this_sessions(
    registered, transport, settings
):
    world = played_session()
    _flush(transport)
    settings.LINUXLAB_SYNC_ENABLED = False
    other = World(
        name="Ca chiều", paper=(world.exam_version, world.key), teacher=world.teacher, suffix="-2"
    ).start()
    other.hand_in("001")
    settings.LINUXLAB_SYNC_ENABLED = True
    _send_crafted(_change_an_answer(_wire(_submission(other, "001"))))
    _flush(transport)
    assert len(failed_result_events()) == 1

    report = reconcile_dossier(_dossier(world))

    assert report.failed_events == []
    assert report.agrees is True


# --- first grading and regrade ---------------------------------------------------------------


def test_a_regrade_made_after_sending_is_told_apart_from_a_conflict(registered, transport):
    world = played_session()
    _flush(transport)
    question = next(iter(world.key))
    regrade_session(
        world.session,
        actor=world.teacher,
        reason="Đáp án câu 1 sai",
        corrections={question: world.corrected_version(question)},
    )

    report = reconcile_dossier(_dossier(world))

    assert [(row["status"], row["node_grading"], row["central_grading"]) for row in report.rows] == [
        ("matched", 2, 1),
        ("matched", 2, 1),
    ]
    assert [row["regraded_on_node"] for row in report.rows] == [True, True]
    first = report.rows[0]
    assert (first["node_score"], first["central_score"]) == ("8.75", "10")
    assert report.counts["regraded"] == 2
    assert report.counts["conflicting"] == 0
    # Sealed content and the grading Central holds both agree with the
    # Node; what Central lacks is the regrade, which does not travel yet.
    assert report.agrees is True


# --- what Central holds ----------------------------------------------------------------------


def test_central_lists_the_results_it_holds_for_a_session(transport):
    world = played_session()
    _flush(transport)

    rows = received_results(world.session.public_id)

    assert [row["score"] for row in rows] == ["10", "6.25"]
    first = rows[0]
    submission = _submission(world, "001")
    assert first["submission_public_id"] == submission.public_id
    assert first["candidate_public_id"] == submission.attempt.candidate.public_id
    assert first["content_hash"] == submission.content_hash
    assert first["source_node_id"] == NODE_ID
    assert (first["grading_number"], first["grading_kind"]) == (1, "initial")
    assert first["max_score"] == "10"
    assert first["sealed_how"] == "submitted"
    assert "display_name" not in first
    assert received_results(uuid.uuid4()) == []
    assert received_results("not-a-uuid") == []


def test_central_lists_the_received_results_it_could_not_store_with_the_reason(
    transport, settings
):
    settings.LINUXLAB_SYNC_ENABLED = False
    world = played_session()
    settings.LINUXLAB_SYNC_ENABLED = True
    submission = _submission(world, "001")
    tampered = _change_an_answer(_wire(submission))
    event_id = _send_crafted(tampered)
    _flush(transport)

    (failed,) = failed_result_events()

    assert failed["event_id"] == event_id
    assert failed["aggregate_public_id"] == submission.public_id
    assert failed["source_node_id"] == NODE_ID
    assert "content hash" in failed["processing_error"]
    assert failed["last_processing_attempt_at"] is not None
    assert "sealed" not in failed
    assert "payload" not in failed


# --- the operator command --------------------------------------------------------------------


def _run(*args):
    out = io.StringIO()
    call_command("manage_central_exam_results", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def dossier_file(tmp_path):
    def write(world):
        path = tmp_path / f"dossier-{uuid.uuid4()}.zip"
        path.write_bytes(
            export_session_dossier(world.session, actor=world.invigilator, node_id=NODE_ID).archive
        )
        return path

    return write


def test_the_list_action_prints_what_central_holds(transport):
    world = played_session()
    _flush(transport)

    out = _run("list", "--session", str(world.session.public_id))

    assert f"submission {_submission(world, '001').public_id}" in out
    assert "score 10/10 grading 1 (initial)" in out
    assert "score 6.25/10 grading 1 (initial)" in out
    assert "2 results held for this session" in out
    assert "Nguyễn" not in out


def test_the_failed_action_prints_each_failure_with_its_reason(transport, settings):
    settings.LINUXLAB_SYNC_ENABLED = False
    world = played_session()
    settings.LINUXLAB_SYNC_ENABLED = True
    tampered = _change_an_answer(_wire(_submission(world, "001")))
    event_id = _send_crafted(tampered)
    _flush(transport)

    out = _run("failed")

    assert f"event {event_id}" in out
    assert "content hash" in out
    assert "1 received exam result not stored" in out


def test_the_reconcile_action_reports_agreement(registered, transport, dossier_file):
    world = played_session()
    _flush(transport)

    out = _run("reconcile", "--dossier", str(dossier_file(world)))

    assert f"session: {world.session.public_id}" in out
    assert f"node: {NODE_ID}" in out
    assert "signed by a key registered for this Node (active)" in out
    assert "sealed on the Node: 2" in out
    assert "received by Central: 2" in out
    assert "matched: 2, missing: 0, conflicting: 0, only on Central: 0" in out
    assert "OK: the dossier and Central agree" in out
    assert "NOTE:" not in out


def test_the_reconcile_action_notes_conditions_the_log_never_recorded_and_still_compares(
    registered, transport, dossier_file, monkeypatch
):
    origin_recorded_as(monkeypatch, without_conditions)
    world = played_session()
    _flush(transport)

    out = _run("reconcile", "--dossier", str(dossier_file(world)))

    assert out.count("NOTE:") == 1
    assert "NOTE: events.json: event 1 (session.created) records neither" in out
    assert "PROBLEM:" not in out
    assert "matched: 2, missing: 0, conflicting: 0, only on Central: 0" in out
    assert "OK: the dossier and Central agree" in out


def test_the_reconcile_action_refuses_contradicting_conditions_before_comparing(
    registered, transport, dossier_file, monkeypatch
):
    origin_recorded_as(
        monkeypatch,
        lambda details: {**details, "purpose": "graded", "protection_level": "kiosk"},
    )
    world = played_session()
    _flush(transport)
    out = io.StringIO()

    with pytest.raises(CommandError, match="do not agree"):
        call_command(
            "manage_central_exam_results",
            "reconcile",
            "--dossier",
            str(dossier_file(world)),
            stdout=out,
        )

    assert "signed by a key registered for this Node (active)" in out.getvalue()
    assert out.getvalue().count("PROBLEM:") == 1
    assert "NOTE:" not in out.getvalue()
    assert "nothing was compared" in out.getvalue()
    assert "matched:" not in out.getvalue()


def test_the_reconcile_action_fails_and_names_what_is_missing(
    registered, transport, dossier_file, settings
):
    settings.LINUXLAB_SYNC_ENABLED = False
    world = played_session()
    settings.LINUXLAB_SYNC_ENABLED = True
    out = io.StringIO()

    with pytest.raises(CommandError, match="do not agree"):
        call_command(
            "manage_central_exam_results",
            "reconcile",
            "--dossier",
            str(dossier_file(world)),
            stdout=out,
        )

    assert "MISSING: candidate 001" in out.getvalue()
    assert "MISSING: candidate 002" in out.getvalue()
    assert "matched: 0, missing: 2" in out.getvalue()


def test_the_reconcile_action_says_when_the_key_is_not_the_nodes(
    transport, node_key, dossier_file
):
    world = played_session()
    _flush(transport)
    out = io.StringIO()

    with pytest.raises(CommandError, match="do not agree"):
        call_command(
            "manage_central_exam_results",
            "reconcile",
            "--dossier",
            str(dossier_file(world)),
            stdout=out,
        )

    assert "NOT signed by a key registered for this Node" in out.getvalue()


def test_the_reconcile_action_notes_a_regrade(registered, transport, dossier_file):
    world = played_session()
    _flush(transport)
    question = next(iter(world.key))
    regrade_session(
        world.session,
        actor=world.teacher,
        reason="Đáp án câu 1 sai",
        corrections={question: world.corrected_version(question)},
    )

    out = _run("reconcile", "--dossier", str(dossier_file(world)))

    assert (
        "REGRADED: candidate 001: the Node's grading in force is 2 (8.75); "
        "Central holds grading 1 (10)"
    ) in out
    assert "OK: the dossier and Central agree" in out


def test_the_new_actions_run_on_central_only(settings, tmp_path):
    settings.LINUXLAB_CAN_PLAN_EXAMS = False

    for args in (
        ("list", "--session", str(uuid.uuid4())),
        ("failed",),
        ("reconcile", "--dossier", str(tmp_path / "x.zip")),
    ):
        with pytest.raises(CommandError, match="does not receive exam results"):
            _run(*args)


def test_the_reconcile_action_refuses_what_is_not_a_dossier(transport, tmp_path):
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")

    with pytest.raises(CommandError, match="not a readable ZIP"):
        _run("reconcile", "--dossier", str(junk))
    with pytest.raises(CommandError, match="cannot read"):
        _run("reconcile", "--dossier", str(tmp_path / "missing.zip"))
