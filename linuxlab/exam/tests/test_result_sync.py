"""Phase 2 backlog E12 (ADR-017 point 8; requirements R28, R29): a sealed
submission travels from the Node to Central over the existing Outbox and
Inbox. The Outbox row is written in the transaction of the seal; Central
keeps exactly one read-only copy per submission, whatever is resent; and
after a long outage the results that stopped being retried go back in
the queue with one action.

One test database plays both the Node and Central: the Node's records are
ExamSubmission and ExamGrading, Central's copy is ExamReceivedSubmission.
All data is synthetic.
"""

import copy
import datetime
import io
import json
import uuid
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import Question
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.core.events import publish_event
from linuxlab.core.models import DomainEvent
from linuxlab.exam import results
from linuxlab.exam.access import issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import get_attempt, hand_in_attempt
from linuxlab.exam.clock import advance_clock, release_paper
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.grading import current_grading
from linuxlab.exam.models import (
    ExamEvent,
    ExamGrading,
    ExamReceivedSubmission,
    ExamSession,
    ExamSubmission,
)
from linuxlab.exam.regrading import regrade_session
from linuxlab.exam.responses import save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.exam.submissions import submission_content_hash
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.ops import catalog
from linuxlab.ops.models import Incident
from linuxlab.ops.tests._world import HttpBridgeTransport
from linuxlab.sync import registry
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.dead_letters import dead_letter_summary
from linuxlab.sync.enqueue import enqueue_sync_event
from linuxlab.sync.models import (
    INBOX_FAILED,
    INBOX_PROCESSED,
    INBOX_RECEIVED,
    OUTBOX_DEAD_LETTER,
    OUTBOX_DELIVERED,
    OUTBOX_PENDING,
    InboxMessage,
    OutboxMessage,
)
from linuxlab.sync.outbox import flush_outbox, requeue_dead_letters

pytestmark = pytest.mark.django_db(transaction=True)

Role = RoleAssignment.Role
EVENT_TYPE = "exam.submission.sealed"
NODE_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
DURATION = datetime.timedelta(minutes=45)


@pytest.fixture(autouse=True)
def node_and_central(settings):
    """This process conducts exams as a sync-enabled Node, and -- the one
    test database playing both sides -- receives results as Central."""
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


def _paper(option_ids=("a", "b", "c", "d"), correct_index=None):
    """A frozen paper of 8 questions worth 1.25 points each, and its
    answer key: question public_id (text) -> correct option. The options
    carry `option_ids`; the correct one differs from question to question
    unless `correct_index` fixes it."""
    question_registry = build_default_question_registry()
    options = [{"id": option_id, "text": f"phương án {n}"} for n, option_id in enumerate(option_ids)]
    key = {}
    number = 0
    for level in QUESTION_LEVELS:
        for _ in range(2):
            correct = option_ids[number % 4 if correct_index is None else correct_index]
            question = create_question(name=f"q{number}")
            version = create_question_version(
                question,
                "single_choice",
                {"prompt": f"Câu hỏi số {number}?", "options": options},
                {"correct_option_id": correct},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, question_registry)
            key[str(question.public_id)] = correct
            number += 1
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": 2, "points_each": "1.25"}
            for level in QUESTION_LEVELS
        ],
    )
    exam_version = freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )
    return exam_version, key


@pytest.fixture
def paper():
    return _paper()


@pytest.fixture
def teacher():
    account = Account.objects.create_user(username="giao-vien")
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


def _run_session(paper, teacher):
    """A session with two candidates signed in and the paper released;
    with it, the plain access codes and the answer key."""
    exam_version, key = paper
    invigilator = Account.objects.create_user(username="giam-thi")
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(
        session,
        "candidate_number,display_name\n001,Nguyễn Văn Thử\n002,Trần Thị Nghiệm",
        actor=teacher,
    )
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    codes = {
        candidate.candidate_number: code
        for candidate, code in issue_access_codes(session, actor=teacher)
    }
    open_session(session, actor=invigilator)
    for number, code in codes.items():
        sign_in_candidate(session, number, code)
    release_paper(session, actor=invigilator)
    return session, codes, key


@pytest.fixture
def running(paper, teacher):
    return _run_session(paper, teacher)


def _attempt(session, number="001"):
    return get_attempt(get_candidate(session, number))


def _hand_in(session, key, number="001", right=8):
    """The candidate answers every question, `right` of them correctly,
    and hands in. Returns the sealed submission."""
    attempt = _attempt(session, number)
    for index, (question, correct) in enumerate(key.items()):
        option = correct if index < right else "abcd"[("abcd".index(correct) + 1) % 4]
        save_response(attempt, question, {"selected_option_id": option}, save_id=uuid.uuid4())
    return hand_in_attempt(attempt)


def _corrected_version(question, correct):
    """The teacher publishes a new version of the question whose key names
    the next option; returns its version number."""
    version = create_question_version(
        Question.objects.get(public_id=question),
        "single_choice",
        {"prompt": "Câu hỏi đã đính chính?", "options": OPTIONS},
        {"correct_option_id": "abcd"[("abcd".index(correct) + 1) % 4]},
        {"max_score": 1},
    )
    return publish_question_version(version, build_default_question_registry()).version


def _outbox():
    return list(OutboxMessage.objects.filter(event_type=EVENT_TYPE).order_by("id"))


def _queued_events(session):
    return list(
        ExamEvent.objects.filter(session=session, action="result.queued").order_by("sequence")
    )


def _flush(transport, minutes=0):
    return flush_outbox(
        transport,
        max_events=100,
        max_bytes=1_000_000,
        lease_seconds=300,
        now=timezone.now() + datetime.timedelta(minutes=minutes),
    )


def _online():
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    return HttpBridgeTransport(NODE_ID, credential.secret)


def _wire(submission):
    return results.result_payload(submission, current_grading(submission))


def _send_crafted(payload):
    """A Node queues `payload` as an exam.submission.sealed event, as a
    faulty or dishonest Node could. Returns the event id."""
    with transaction.atomic():
        event = publish_event(
            EVENT_TYPE, payload, aggregate_id=uuid.UUID(payload["submission_public_id"])
        )
        enqueue_sync_event(event, node_id=str(NODE_ID), sync_enabled=True)
    return event.event_id


# --- the Node: the result is queued with the seal -----------------------------------------


def test_handing_in_queues_the_result_for_central(running):
    session, _, key = running

    submission = _hand_in(session, key, right=6)

    (row,) = _outbox()
    grading = ExamGrading.objects.get(submission=submission)
    assert row.state == OUTBOX_PENDING
    assert (row.schema_version, row.aggregate_type) == (1, "exam_submission")
    assert row.aggregate_public_id == submission.public_id
    assert row.source_node_id == NODE_ID
    assert row.payload == {
        "submission_public_id": str(submission.public_id),
        "content_hash": submission.content_hash,
        "sealed": submission.payload,
        "grading": {
            "number": 1,
            "graded_at": grading.graded_at.isoformat(),
            "outcome": grading.outcome,
        },
    }
    assert row.payload["grading"]["outcome"]["score"] == "7.5"


def test_the_session_log_says_the_result_was_queued(running):
    session, _, key = running

    submission = _hand_in(session, key)

    (event,) = _queued_events(session)
    (row,) = _outbox()
    assert (event.target_kind, event.target_public_id) == ("submission", submission.public_id)
    assert event.actor_kind == "system"
    assert event.details == {"event_id": str(row.event_id), "grading_number": 1}
    assert verify_event_chain(session) == []


def test_running_out_of_time_queues_every_result(running):
    session, _, _ = running
    deadline = ExamSession.objects.get(pk=session.pk).paper_released_at + DURATION

    advance_clock(session, now=deadline)

    assert sorted(row.aggregate_public_id for row in _outbox()) == sorted(
        ExamSubmission.objects.values_list("public_id", flat=True)
    )
    assert len(_outbox()) == 2


def test_a_seal_that_is_rolled_back_leaves_nothing_in_the_queue(running):
    session, _, key = running

    with pytest.raises(RuntimeError), transaction.atomic():
        _hand_in(session, key)
        raise RuntimeError("the transaction of the seal fails")

    assert not ExamSubmission.objects.exists()
    assert _outbox() == []
    assert not DomainEvent.objects.filter(event_type=EVENT_TYPE).exists()


def test_what_travels_names_nobody_and_holds_no_answer_key(running):
    session, codes, key = running

    _hand_in(session, key)

    text = json.dumps(_outbox()[0].payload, ensure_ascii=False)
    for forbidden in ("Nguyễn Văn Thử", "Trần Thị Nghiệm", "display_name", "candidate_number"):
        assert forbidden not in text
    assert "correct_option_id" not in text
    assert "answer_key" not in text
    for code in codes.values():
        assert code not in text


# --- the Node: handing in never depends on sync --------------------------------------------


def _nothing_queued(session):
    return (
        _outbox() == []
        and not DomainEvent.objects.filter(event_type=EVENT_TYPE).exists()
        and _queued_events(session) == []
    )


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("LINUXLAB_SYNC_ENABLED", False),
        ("LINUXLAB_SYNC_ENABLED", "perhaps"),
        ("LINUXLAB_NODE_ID", None),
        ("LINUXLAB_CAN_RUN_SYNC_WORKER", False),
    ],
)
def test_without_working_sync_the_attempt_is_still_sealed_and_graded(
    running, settings, setting, value
):
    session, _, key = running
    setattr(settings, setting, value)

    submission = _hand_in(session, key)

    assert current_grading(submission).score == Decimal(10)
    assert _nothing_queued(session)
    assert verify_event_chain(session) == []


def test_a_failure_while_queueing_does_not_stop_the_seal(running, monkeypatch):
    session, _, key = running

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(results, "enqueue_sync_event", broken)

    submission = _hand_in(session, key)

    assert ExamSubmission.objects.filter(pk=submission.pk).exists()
    assert _nothing_queued(session)


# --- the Node: results sealed while sync was off are queued later --------------------------


def test_results_sealed_while_sync_was_off_are_queued_in_one_action(running, settings):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    first = _hand_in(session, key, "001")
    second = _hand_in(session, key, "002", right=4)
    settings.LINUXLAB_SYNC_ENABLED = True

    assert results.queue_unsent_results(session) == 2

    assert [row.payload for row in _outbox()] == [_wire(first), _wire(second)]
    assert len(_queued_events(session)) == 2
    assert results.queue_unsent_results(session) == 0
    assert len(_outbox()) == 2


def test_only_results_not_yet_queued_are_queued(running, settings):
    session, _, key = running
    _hand_in(session, key, "001")
    settings.LINUXLAB_SYNC_ENABLED = False
    late = _hand_in(session, key, "002")
    settings.LINUXLAB_SYNC_ENABLED = True

    assert results.queue_unsent_results(session) == 1

    assert [row.aggregate_public_id for row in _outbox()][-1] == late.public_id
    assert len(_outbox()) == 2


def test_a_result_queued_later_carries_the_grading_in_force(running, settings, teacher):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    submission = _hand_in(session, key, right=0)
    question, correct = next(iter(key.items()))
    regrade_session(
        session,
        actor=teacher,
        reason="Đính chính đáp án",
        corrections={question: _corrected_version(question, correct)},
    )
    settings.LINUXLAB_SYNC_ENABLED = True

    results.queue_unsent_results(session)

    (row,) = _outbox()
    assert row.payload["grading"]["number"] == 2
    assert row.payload["grading"]["outcome"]["score"] == "1.25"
    assert row.payload == _wire(submission)


def test_queueing_later_says_so_when_sync_still_does_not_work(running, settings):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    _hand_in(session, key)

    with pytest.raises(results.ResultsNotQueued):
        results.queue_unsent_results(session)

    assert _nothing_queued(session)


def _queue_command(*arguments):
    out = io.StringIO()
    call_command("manage_node_exam_results", "queue", *arguments, stdout=out)
    return out.getvalue()


def test_the_operator_queues_the_results_of_a_session(running, settings):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    _hand_in(session, key, "001")
    _hand_in(session, key, "002")
    settings.LINUXLAB_SYNC_ENABLED = True

    assert _queue_command("--session", str(session.public_id)) == "queued 2 sealed submissions\n"
    assert _queue_command("--session", str(session.public_id)) == "queued 0 sealed submissions\n"
    assert len(_outbox()) == 2


def test_the_queue_command_refuses_what_it_cannot_do(running, settings):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    _hand_in(session, key)

    with pytest.raises(CommandError, match="sync"):
        _queue_command("--session", str(session.public_id))
    settings.LINUXLAB_SYNC_ENABLED = True
    with pytest.raises(CommandError, match="no exam session"):
        _queue_command("--session", str(uuid.uuid4()))
    with pytest.raises(CommandError, match="no exam session"):
        _queue_command("--session", "not-a-uuid")
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    with pytest.raises(CommandError, match="LINUXLAB_CAN_CONDUCT_EXAMS"):
        _queue_command("--session", str(session.public_id))

    assert _outbox() == []


# --- the contract --------------------------------------------------------------------------


def test_both_versions_of_the_contract_are_registered_with_sync_by_the_exam_module():
    for version, contract in ((1, results.SUBMISSION_SEALED_V1), (2, results.SUBMISSION_SEALED_V2)):
        assert registry.get_sync_event_contract(EVENT_TYPE, version) is contract
        assert (contract.schema_version, contract.expected_aggregate_type) == (
            version,
            "exam_submission",
        )


def test_the_contract_accepts_what_a_node_sends(running):
    session, _, key = running
    payload = _wire(_hand_in(session, key))

    results.SUBMISSION_SEALED_V1.validate_payload(payload)

    assert results.SUBMISSION_SEALED_V1.payload_aggregate_public_id(payload) == uuid.UUID(
        payload["submission_public_id"]
    )


def _set(path, value):
    def change(payload):
        target = payload
        for name in path[:-1]:
            target = target[name]
        target[path[-1]] = value

    return change


def _drop(path):
    def change(payload):
        target = payload
        for name in path[:-1]:
            target = target[name]
        del target[path[-1]]

    return change


@pytest.mark.parametrize(
    "change",
    [
        _drop(["content_hash"]),
        _set(["display_name"], "Nguyễn Văn Thử"),
        _set(["submission_public_id"], "not-a-uuid"),
        _set(["submission_public_id"], 7),
        _set(["content_hash"], "abc"),
        _set(["content_hash"], "G" * 64),
        _set(["sealed"], []),
        _drop(["sealed", "saves"]),
        _set(["sealed", "display_name"], "Nguyễn Văn Thử"),
        _set(["sealed", "format_version"], 2),
        _set(["sealed", "session_public_id"], "x"),
        _set(["sealed", "candidate_public_id"], "x"),
        _set(["sealed", "attempt_public_id"], None),
        _set(["sealed", "variant"], "x"),
        _set(["sealed", "answers"], []),
        _set(["sealed", "sealed_at"], "yesterday"),
        _set(["sealed", "sealed_at"], "2026-12-21T08:00:00"),
        _set(["sealed", "sealed_how"], "x" * 21),
        _set(["grading"], "x"),
        _drop(["grading", "graded_at"]),
        _set(["grading", "reason"], "x"),
        _set(["grading", "number"], 0),
        _set(["grading", "number"], True),
        _set(["grading", "number"], "1"),
        _set(["grading", "graded_at"], "2026-12-21T08:00:00"),
        _set(["grading", "outcome"], []),
        _drop(["grading", "outcome", "score"]),
        _set(["grading", "outcome", "score"], 7.5),
        _set(["grading", "outcome", "score"], "NaN"),
        _set(["grading", "outcome", "score"], "-1"),
        _set(["grading", "outcome", "score"], "10.5"),
        _set(["grading", "outcome", "max_score"], "many"),
        _set(["grading", "outcome", "max_score"], "1234567"),
        _set(["grading", "outcome", "max_score"], "10.00001"),
    ],
)
def test_the_contract_refuses_anything_else(running, change):
    session, _, key = running
    payload = copy.deepcopy(_wire(_hand_in(session, key)))
    change(payload)

    with pytest.raises(ValueError, match=r"exam\.submission\.sealed"):
        results.SUBMISSION_SEALED_V1.validate_payload(payload)


_ITEM = ["sealed", "variant", "sections", 0, "items", 0]
_GRADED = ["grading", "outcome", "items", 0]


@pytest.mark.parametrize(
    "change",
    [
        # the grading outcome
        _set(["grading", "outcome", "candidate_name"], "Nguyễn Văn Thử"),
        _drop(["grading", "outcome", "scoring_policy"]),
        _set(["grading", "outcome", "format_version"], 2),
        _set(["grading", "outcome", "scoring_policy"], "x" * 101),
        _set(["grading", "outcome", "corrections"], []),
        _set(["grading", "outcome", "corrections", "note"], 2),
        _set(["grading", "outcome", "corrections", str(uuid.uuid4())], 2),
        _set(["grading", "outcome", "items"], {}),
        _set(["grading", "outcome", "items"], []),
        _set([*_GRADED, "candidate_name"], "Nguyễn Văn Thử"),
        _drop([*_GRADED, "earned"]),
        _set([*_GRADED, "question_public_id"], str(uuid.uuid4())),
        _set([*_GRADED, "question_version"], 99),
        _set([*_GRADED, "graded_version"], 0),
        _set([*_GRADED, "graded_version"], "1"),
        _set([*_GRADED, "points"], "5"),
        _set([*_GRADED, "answered"], "yes"),
        _set([*_GRADED, "answered"], False),
        _set([*_GRADED, "correct"], 1),
        _set([*_GRADED, "earned"], "2"),
        _set([*_GRADED, "earned"], "0.5"),
        _set(["grading", "outcome", "score"], "9"),
        _set(["grading", "outcome", "max_score"], "20"),
        # the variant
        _set(["sealed", "variant", "candidate_name"], "Nguyễn Văn Thử"),
        _drop(["sealed", "variant", "seed"]),
        _set(["sealed", "variant", "format_version"], 2),
        _set(["sealed", "variant", "algorithm"], 7),
        _set(["sealed", "variant", "seed"], "x" * 101),
        _set(["sealed", "variant", "exam_public_id"], "x"),
        _set(["sealed", "variant", "exam_version"], 0),
        _set(["sealed", "variant", "scoring_policy"], None),
        _set(["sealed", "variant", "sections"], {}),
        _set(["sealed", "variant", "sections", 0, "title"], "Phần của Nguyễn Văn Thử"),
        _set(["sealed", "variant", "sections", 0, "items"], "x"),
        _set([*_ITEM, "answer_key"], {"correct_option_id": "a"}),
        _drop([*_ITEM, "choice_order"]),
        _set([*_ITEM, "question_public_id"], "x"),
        _set([*_ITEM, "question_version"], True),
        _set([*_ITEM, "points"], 1.25),
        _set([*_ITEM, "choice_order"], "abcd"),
        _set([*_ITEM, "choice_order"], ["a", 2]),
        _set([*_ITEM, "choice_order"], ["a", "a"]),
        _set([*_ITEM, "choice_order"], [" "]),
        # the answers
        _set(["sealed", "answers", "candidate_name"], {"selected_option_id": "a"}),
        _set(["sealed", "answers", str(uuid.uuid4())], {"selected_option_id": "a"}),
        # the saves
        _set(["sealed", "saves", "candidate_name"], "Nguyễn Văn Thử"),
        _drop(["sealed", "saves", "last_hash"]),
        _set(["sealed", "saves", "count"], -1),
        _set(["sealed", "saves", "count"], "8"),
        _set(["sealed", "saves", "last_hash"], "abc"),
    ],
)
def test_the_allow_list_holds_at_every_depth(running, change):
    session, _, key = running
    payload = copy.deepcopy(_wire(_hand_in(session, key)))
    change(payload)

    with pytest.raises(ValueError, match=r"exam\.submission\.sealed"):
        results.SUBMISSION_SEALED_V1.validate_payload(payload)


def _first_answer(payload):
    question = payload["sealed"]["variant"]["sections"][0]["items"][0]["question_public_id"]
    return payload["sealed"]["answers"][question]


@pytest.mark.parametrize(
    "change",
    [
        lambda answer: answer.update(candidate_name="Nguyễn Văn Thử"),
        lambda answer: answer.update(selected_option_id="z"),
        lambda answer: answer.update(selected_option_id=1),
        lambda answer: answer.clear(),
    ],
)
def test_an_answer_is_one_of_the_choices_of_its_question_and_nothing_else(running, change):
    session, _, key = running
    payload = copy.deepcopy(_wire(_hand_in(session, key)))
    change(_first_answer(payload))

    with pytest.raises(ValueError, match=r"exam\.submission\.sealed"):
        results.SUBMISSION_SEALED_V1.validate_payload(payload)


def test_the_contract_accepts_a_paper_left_partly_unanswered_and_a_regrade(
    running, settings, teacher
):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    attempt = _attempt(session)
    question, correct = next(iter(key.items()))
    save_response(attempt, question, {"selected_option_id": correct}, save_id=uuid.uuid4())
    submission = hand_in_attempt(attempt)
    regrade_session(
        session,
        actor=teacher,
        reason="Đính chính đáp án",
        corrections={question: _corrected_version(question, correct)},
    )

    results.SUBMISSION_SEALED_V1.validate_payload(_wire(submission))


def test_central_does_not_store_a_name_slipped_into_the_grading(running, settings):
    """Regression (review of 0edda85, F01): `grading.outcome.candidate_name`
    used to be accepted and stored on Central."""
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    submission = _hand_in(session, key)
    settings.LINUXLAB_SYNC_ENABLED = True
    payload = copy.deepcopy(_wire(submission))
    payload["grading"]["outcome"]["candidate_name"] = "Nguyễn Văn Thử"

    event_id = _send_crafted(payload)
    _flush(_online())

    assert not InboxMessage.objects.filter(event_id=event_id).exists()
    assert not ExamReceivedSubmission.objects.exists()
    assert OutboxMessage.objects.get(event_id=event_id).state == OUTBOX_DEAD_LETTER
    # ... and a bulk requeue does not send the same refused data again (F06).
    assert dead_letter_summary() == {"invalid_payload": 1}
    assert requeue_dead_letters(event_type_prefix="exam.") == 0
    assert OutboxMessage.objects.get(event_id=event_id).state == OUTBOX_DEAD_LETTER


# --- choice ids are whatever a published question holds (review F05) -----------------------


def _long_id_session(teacher, length):
    """Every question's first option has an id of `length` characters and
    is the correct one; the others are "b", "c", "d"."""
    long_id = "x" * length
    return (*_run_session(_paper((long_id, "b", "c", "d"), correct_index=0), teacher), long_id)


@pytest.mark.parametrize("length", [100, 101, 255, 1000])
@pytest.mark.parametrize("picked", [True, False])
def test_a_paper_whose_choice_ids_are_long_reaches_central(teacher, length, picked):
    """Regression (review of de6d690, F05): assessment sets no length for
    an option id, and the sync contract refused one of 101 characters --
    INVALID_PAYLOAD, a dead letter and no copy on Central. The whole way:
    question, publication, frozen paper, session, answers, seal, grading,
    Outbox, Inbox, Central's copy."""
    session, _, key, long_id = _long_id_session(teacher, length)
    attempt = _attempt(session)
    for question in key:
        save_response(
            attempt,
            question,
            {"selected_option_id": long_id if picked else "b"},
            save_id=uuid.uuid4(),
        )
    submission = hand_in_attempt(attempt)

    summary = _flush(_online())

    assert (summary.delivered, summary.dead_lettered) == (1, 0)
    assert _outbox()[0].state == OUTBOX_DELIVERED
    copy_ = ExamReceivedSubmission.objects.get()
    assert copy_.sealed == submission.payload
    assert copy_.content_hash == submission.content_hash == submission_content_hash(copy_.sealed)
    assert copy_.score == (Decimal(10) if picked else Decimal(0))
    assert set(copy_.sealed["answers"][next(iter(key))].values()) == {long_id if picked else "b"}
    assert long_id in copy_.sealed["variant"]["sections"][0]["items"][0]["choice_order"]
    assert "correct_option_id" not in json.dumps(_outbox()[0].payload)


def test_long_choice_ids_do_not_loosen_the_contract(teacher):
    session, _, key, long_id = _long_id_session(teacher, 101)
    wire = _wire(_hand_in(session, key))
    results.SUBMISSION_SEALED_V1.validate_payload(wire)

    def refused(change):
        payload = copy.deepcopy(wire)
        change(payload)
        with pytest.raises(ValueError, match=r"exam\.submission\.sealed"):
            results.SUBMISSION_SEALED_V1.validate_payload(payload)

    # an option that is not one of the question's, however like one it looks
    refused(lambda payload: _first_answer(payload).update(selected_option_id=long_id + "x"))
    refused(lambda payload: _first_answer(payload).update(selected_option_id="y" * 101))
    # a field outside the allow-list
    refused(lambda payload: _first_answer(payload).update(candidate_name="Nguyễn Văn Thử"))
    refused(_set([*_ITEM, "answer_key"], {"correct_option_id": long_id}))
    refused(_set(["grading", "outcome", "candidate_name"], "Nguyễn Văn Thử"))
    # what assessment itself would not publish as an option id
    refused(_set([*_ITEM, "choice_order"], [long_id, "b", "c", " "]))
    refused(_set([*_ITEM, "choice_order"], [long_id, "b", "c", ""]))
    refused(_set([*_ITEM, "choice_order"], [long_id, "b", "c", 4]))
    refused(_set([*_ITEM, "choice_order"], [long_id, "b", "c", "b"]))


def test_the_contract_refuses_what_is_not_an_object():
    with pytest.raises(ValueError, match=r"exam\.submission\.sealed"):
        results.SUBMISSION_SEALED_V1.validate_payload(["x"])


# --- Central: exactly one read-only copy per submission (R28) ------------------------------


def test_a_session_held_offline_reaches_central_once_per_submission_with_the_same_score(running):
    session, _, key = running
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    first = _hand_in(session, key, "001", right=6)
    second = _hand_in(session, key, "002", right=3)

    # No Internet during the session: everything is collected on the Node.
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)
    assert _flush(offline).released_transient == 2
    assert not ExamReceivedSubmission.objects.exists()

    # Back online; the first acknowledgement is lost, so the Node resends.
    transport = HttpBridgeTransport(NODE_ID, credential.secret, lose_first_ack=True)
    _flush(transport, minutes=10)
    summary = _flush(transport, minutes=120)

    assert (transport.sends, summary.delivered) == (2, 2)
    assert [row.state for row in _outbox()] == [OUTBOX_DELIVERED, OUTBOX_DELIVERED]
    assert ExamReceivedSubmission.objects.count() == 2
    for submission, score in ((first, "7.5"), (second, "3.75")):
        grading = current_grading(submission)
        copy_ = ExamReceivedSubmission.objects.get(submission_public_id=submission.public_id)
        assert copy_.sealed == submission.payload
        assert copy_.content_hash == submission.content_hash
        assert copy_.session_public_id == session.public_id
        assert copy_.candidate_public_id == submission.attempt.candidate.public_id
        assert copy_.attempt_public_id == submission.attempt.public_id
        assert copy_.source_node_id == NODE_ID
        assert (copy_.sealed_at, copy_.sealed_how) == (submission.sealed_at, "submitted")
        assert (copy_.grading_number, copy_.graded_at) == (1, grading.graded_at)
        assert copy_.grading == grading.outcome
        assert (copy_.score, copy_.max_score) == (Decimal(score), Decimal(10))
        assert (copy_.score, copy_.max_score) == (grading.score, grading.max_score)
        assert copy_.event_id in [row.event_id for row in _outbox()]
    assert set(
        InboxMessage.objects.filter(event_type=EVENT_TYPE).values_list(
            "processing_state", flat=True
        )
    ) == {INBOX_PROCESSED}


def test_central_stores_results_as_they_arrive_without_anyone_asking():
    assert results.receive_results in registry._RECEIVED_EVENTS_HANDLERS


def test_receiving_again_changes_nothing(running):
    session, _, key = running
    _hand_in(session, key)
    _flush(_online())
    before = list(ExamReceivedSubmission.objects.values())

    assert results.receive_results().tried == 0

    assert list(ExamReceivedSubmission.objects.values()) == before


def test_the_same_submission_sent_as_another_event_is_still_one_copy(running):
    session, _, key = running
    submission = _hand_in(session, key)
    transport = _online()
    _flush(transport)
    stored = ExamReceivedSubmission.objects.values().get()

    again = _send_crafted(_wire(submission))
    _flush(transport, minutes=1)

    assert InboxMessage.objects.get(event_id=again).processing_state == INBOX_PROCESSED
    assert ExamReceivedSubmission.objects.values().get() == stored


def _tampered(submission):
    payload = copy.deepcopy(_wire(submission))
    question = next(iter(payload["sealed"]["answers"]))
    payload["sealed"]["answers"][question] = {"selected_option_id": "d"}
    return payload


def test_content_that_does_not_match_its_hash_is_kept_as_evidence_and_not_stored(
    running, settings
):
    session, _, key = running
    settings.LINUXLAB_SYNC_ENABLED = False
    submission = _hand_in(session, key, right=0)
    settings.LINUXLAB_SYNC_ENABLED = True

    event_id = _send_crafted(_tampered(submission))
    _flush(_online())

    message = InboxMessage.objects.get(event_id=event_id)
    assert message.processing_state == INBOX_FAILED
    assert "content hash" in message.processing_error
    assert not ExamReceivedSubmission.objects.exists()


def test_central_never_replaces_the_copy_it_holds(running):
    session, _, key = running
    submission = _hand_in(session, key, right=0)
    transport = _online()
    _flush(transport)
    stored = ExamReceivedSubmission.objects.values().get()

    other = _tampered(submission)
    other["content_hash"] = submission_content_hash(other["sealed"])
    event_id = _send_crafted(other)
    _flush(transport, minutes=1)

    message = InboxMessage.objects.get(event_id=event_id)
    assert message.processing_state == INBOX_FAILED
    assert "differs from the copy" in message.processing_error
    assert ExamReceivedSubmission.objects.values().get() == stored


def _regraded_in_place(submission):
    """The same submission and the same grading number, but another
    outcome: the first question, answered wrongly, now counts as right."""
    payload = copy.deepcopy(_wire(submission))
    outcome = payload["grading"]["outcome"]
    outcome["items"][0].update(correct=True, earned=outcome["items"][0]["points"])
    outcome["score"] = outcome["items"][0]["points"]
    return payload


@pytest.mark.parametrize(
    "change",
    [
        _regraded_in_place,
        lambda submission: _set(["grading", "graded_at"], "2026-12-21T08:00:00+07:00")(
            payload := copy.deepcopy(_wire(submission))
        )
        or payload,
    ],
)
def test_the_same_grading_sent_with_another_result_is_a_conflict(running, change):
    """Regression (review of 0edda85, F02): same submission, same Node,
    same content hash, same grading number, another score or outcome."""
    session, _, key = running
    submission = _hand_in(session, key, right=0)
    transport = _online()
    _flush(transport)
    stored = ExamReceivedSubmission.objects.values().get()

    event_id = _send_crafted(change(submission))
    _flush(transport, minutes=1)

    message = InboxMessage.objects.get(event_id=event_id)
    assert message.processing_state == INBOX_FAILED
    assert "grading differs from the copy" in message.processing_error
    assert ExamReceivedSubmission.objects.values().get() == stored
    assert stored["score"] == Decimal(0)


def test_a_later_grading_of_a_held_submission_changes_nothing(running, teacher):
    """Regrades are not synced yet: a later grading number for a copy
    Central holds is accepted and stored nowhere."""
    session, _, key = running
    submission = _hand_in(session, key, right=0)
    transport = _online()
    _flush(transport)
    stored = ExamReceivedSubmission.objects.values().get()
    question, correct = next(iter(key.items()))
    regrade_session(
        session,
        actor=teacher,
        reason="Đính chính đáp án",
        corrections={question: _corrected_version(question, correct)},
    )

    event_id = _send_crafted(_wire(submission))
    _flush(transport, minutes=1)

    assert InboxMessage.objects.get(event_id=event_id).processing_state == INBOX_PROCESSED
    assert ExamReceivedSubmission.objects.values().get() == stored


def test_an_attempt_has_one_submission_on_central(running):
    session, _, key = running
    submission = _hand_in(session, key)
    transport = _online()
    _flush(transport)

    other = copy.deepcopy(_wire(submission))
    other["submission_public_id"] = str(uuid.uuid4())
    event_id = _send_crafted(other)
    _flush(transport, minutes=1)

    message = InboxMessage.objects.get(event_id=event_id)
    assert message.processing_state == INBOX_FAILED
    assert "attempt" in message.processing_error
    assert ExamReceivedSubmission.objects.count() == 1


def test_the_copy_on_central_cannot_be_edited_or_deleted(running):
    session, _, key = running
    _hand_in(session, key)
    _flush(_online())
    copy_ = ExamReceivedSubmission.objects.get()

    copy_.score = Decimal(10)
    with pytest.raises(ValueError, match="read-only"):
        copy_.save()
    with pytest.raises(ValueError, match="read-only"):
        copy_.delete()
    with pytest.raises(ValueError, match="read-only"):
        ExamReceivedSubmission.objects.update(score=Decimal(10))
    with pytest.raises(ValueError, match="read-only"):
        ExamReceivedSubmission.objects.all().delete()
    with pytest.raises(ValueError, match="read-only"):
        ExamReceivedSubmission.objects.bulk_update([copy_], ["score"])
    with pytest.raises(ValueError, match="only by"):
        ExamReceivedSubmission.objects.bulk_create([ExamReceivedSubmission()])
    with pytest.raises(ValueError, match="only by"):
        ExamReceivedSubmission().save()

    assert ExamReceivedSubmission.objects.get().score == Decimal("10.0000")


@pytest.mark.parametrize("flag", ["LINUXLAB_CAN_PLAN_EXAMS", "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS"])
def test_an_instance_that_does_not_plan_exams_stores_no_result(running, settings, flag):
    session, _, key = running
    _hand_in(session, key)
    transport = _online()
    settings.LINUXLAB_CAN_PLAN_EXAMS = False

    _flush(transport)

    assert InboxMessage.objects.get().processing_state == INBOX_RECEIVED
    assert results.receive_results() == results.ReceiveSummary(tried=0, stored=0, already_held=0)
    assert not ExamReceivedSubmission.objects.exists()

    settings.LINUXLAB_CAN_PLAN_EXAMS = True
    setattr(settings, flag, False)
    assert results.receive_results().tried == 0
    setattr(settings, flag, True)
    assert results.receive_results() == results.ReceiveSummary(tried=1, stored=1, already_held=0)
    assert ExamReceivedSubmission.objects.count() == 1


def test_a_result_that_failed_to_store_is_tried_again(running, monkeypatch):
    session, _, key = running
    _hand_in(session, key)

    def broken(payload):
        raise RuntimeError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(results, "submission_content_hash", broken)
        _flush(_online())
    assert InboxMessage.objects.get().processing_state == INBOX_FAILED
    assert not ExamReceivedSubmission.objects.exists()

    assert results.receive_results().stored == 1

    assert InboxMessage.objects.get().processing_state == INBOX_PROCESSED
    assert ExamReceivedSubmission.objects.count() == 1


def test_the_central_operator_can_ask_for_received_results_to_be_stored(running, settings):
    session, _, key = running
    _hand_in(session, key)
    settings.LINUXLAB_CAN_PLAN_EXAMS = False
    _flush(_online())
    settings.LINUXLAB_CAN_PLAN_EXAMS = True
    out = io.StringIO()

    call_command("manage_central_exam_results", "receive", stdout=out)

    assert out.getvalue() == (
        "tried 1 received exam results: 1 stored, 0 already held, 0 not stored\n"
    )
    assert ExamReceivedSubmission.objects.count() == 1
    settings.LINUXLAB_CAN_PLAN_EXAMS = False
    with pytest.raises(CommandError, match="LINUXLAB_CAN_PLAN_EXAMS"):
        call_command("manage_central_exam_results", "receive")


def _received_but_not_stored(session, key, settings, tamper=(), again=()):
    """Both candidates hand in and the Node delivers while this instance
    does not plan exams: two results wait in the Inbox. The ones named in
    `tamper` do not match their hash; the ones named in `again` are sent
    a second time, as another event."""
    settings.LINUXLAB_SYNC_ENABLED = False
    submissions = {number: _hand_in(session, key, number) for number in ("001", "002")}
    settings.LINUXLAB_SYNC_ENABLED = True
    for number, submission in submissions.items():
        _send_crafted(_tampered(submission) if number in tamper else _wire(submission))
        if number in again:
            _send_crafted(_wire(submission))
    settings.LINUXLAB_CAN_PLAN_EXAMS = False
    _flush(_online())
    settings.LINUXLAB_CAN_PLAN_EXAMS = True


def test_the_receive_command_says_what_became_of_what_it_tried(running, settings):
    session, _, key = running
    _received_but_not_stored(session, key, settings, tamper={"002"})
    out = io.StringIO()

    call_command("manage_central_exam_results", "receive", stdout=out)
    call_command("manage_central_exam_results", "receive", stdout=out)

    assert out.getvalue() == (
        "tried 2 received exam results: 1 stored, 0 already held, 1 not stored\n"
        "tried 1 received exam results: 0 stored, 0 already held, 1 not stored\n"
    )


def test_every_newly_received_result_is_stored_however_many_arrived(
    running, settings, monkeypatch
):
    session, _, key = running
    monkeypatch.setattr(results, "BATCH_LIMIT", 1)
    _received_but_not_stored(session, key, settings, again={"002"})

    summary = results.receive_results()

    assert summary == results.ReceiveSummary(tried=3, stored=2, already_held=1)
    assert summary.not_stored == 0
    assert ExamReceivedSubmission.objects.count() == 2


def test_failed_results_are_retried_a_batch_at_a_time_the_longest_waiting_first(
    running, settings, monkeypatch
):
    session, _, key = running
    _received_but_not_stored(session, key, settings, tamper={"001", "002"})
    assert results.receive_results().tried == 2
    monkeypatch.setattr(results, "BATCH_LIMIT", 1)

    def last_attempts():
        return dict(InboxMessage.objects.values_list("event_id", "last_processing_attempt_at"))

    before = last_attempts()
    assert results.receive_results().tried == 1
    middle = last_attempts()
    assert results.receive_results().tried == 1
    after = last_attempts()

    first = {event for event in before if middle[event] != before[event]}
    second = {event for event in middle if after[event] != middle[event]}
    assert len(first) == len(second) == 1
    assert first != second


# --- a long outage (R29) -------------------------------------------------------------------


def test_after_a_long_outage_every_result_goes_back_with_one_action(running):
    session, _, key = running
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    _hand_in(session, key, "001", right=8)
    _hand_in(session, key, "002", right=2)

    # Four hours without Internet: the worker keeps trying and gives up.
    offline = HttpBridgeTransport(NODE_ID, credential.secret, offline=True)
    for minutes in range(0, 241, 5):
        _flush(offline, minutes=minutes)
    assert [row.state for row in _outbox()] == [OUTBOX_DEAD_LETTER, OUTBOX_DEAD_LETTER]
    # The Node's administrator is told, once per result that stopped.
    warnings = Incident.objects.filter(error_code="SYNC_DEAD_LETTER_TRANSIENT")
    assert sorted(warnings.values_list("object_type", "object_id")) == sorted(
        ("exam_submission", str(row.aggregate_public_id)) for row in _outbox()
    )
    assert "requeue --all" in catalog.describe("SYNC_DEAD_LETTER_TRANSIENT").first_response_vi

    # Back online: one action for all exam results, none per record.
    assert requeue_dead_letters(event_type_prefix="exam.") == 2
    summary = _flush(HttpBridgeTransport(NODE_ID, credential.secret), minutes=241)

    assert summary.delivered == 2
    assert [row.state for row in _outbox()] == [OUTBOX_DELIVERED, OUTBOX_DELIVERED]
    assert sorted(ExamReceivedSubmission.objects.values_list("score", flat=True)) == [
        Decimal("2.5"),
        Decimal(10),
    ]
