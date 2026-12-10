"""Phase 2 backlog E9 (ADR-017 point 5; requirements R34, R40): handing
in or running out of time seals exactly one ExamSubmission per attempt;
the sealed record is never changed; it is graded on the Node through the
question types, whatever order the candidate saw; and a regrade after a
corrected answer key adds a result beside the first one.
"""

import datetime
import hashlib
import json
import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.urls import reverse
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
from linuxlab.exam.access import issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import AttemptStateError, get_attempt, hand_in_attempt
from linuxlab.exam.clock import advance_clock, release_paper
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.grading import current_grading
from linuxlab.exam.invigilation import allow_move
from linuxlab.exam.models import (
    ExamAttempt,
    ExamEvent,
    ExamGrading,
    ExamResponse,
    ExamSession,
    ExamSubmission,
)
from linuxlab.exam.regrading import regrade_session
from linuxlab.exam.responses import GENESIS_HASH, SaveRefused, current_answers, save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.exam.submissions import get_submission, submission_content_hash, verify_submission
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
State = ExamAttempt.State
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
DURATION = datetime.timedelta(minutes=45)
QUESTIONS = 8  # two per level, 1.25 points each: a paper of 10 points


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def paper():
    """A frozen exam version of 8 questions and its answer key as the
    teacher wrote it: question public_id (text) -> correct option. The
    correct option differs from question to question."""
    registry = build_default_question_registry()
    key = {}
    number = 0
    for level in QUESTION_LEVELS:
        for _ in range(2):
            correct = "abcd"[number % 4]
            question = create_question(name=f"q{number}")
            version = create_question_version(
                question,
                "single_choice",
                {"prompt": f"Câu hỏi số {number}?", "options": OPTIONS},
                {"correct_option_id": correct},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, registry)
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
def teacher():
    account = Account.objects.create_user(username="giao-vien")
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


@pytest.fixture
def invigilator():
    return Account.objects.create_user(username="giam-thi")


def _running_session(exam_version, teacher, invigilator, candidates, name="Ca sáng 10A1"):
    """A session with `candidates` candidates signed in and the paper
    released; returns it and the plain access codes by exam number."""
    session = create_exam_session(exam_version=exam_version, name=name, actor=teacher)
    rows = [f"{number:03d},Học sinh {number}" for number in range(1, candidates + 1)]
    import_roster(session, "\n".join(["candidate_number,display_name", *rows]), actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    codes = {
        candidate.candidate_number: code
        for candidate, code in issue_access_codes(session, actor=teacher)
    }
    open_session(session, actor=invigilator)
    for number, code in codes.items():
        sign_in_candidate(session, number, code)
    release_paper(session, actor=invigilator)
    return session, codes


@pytest.fixture
def running(paper, teacher, invigilator):
    exam_version, _ = paper
    return _running_session(exam_version, teacher, invigilator, candidates=2)


def _attempt(session, number="001"):
    return get_attempt(get_candidate(session, number))


def _frozen_questions(session):
    """Question public ids in the order of the frozen paper -- the order
    the teacher sees, not the one any candidate saw."""
    return [
        item["question_public_id"]
        for section in session.exam_version.payload["sections"]
        for item in section["items"]
    ]


def _answer(attempt, question, option):
    return save_response(attempt, question, {"selected_option_id": option}, save_id=uuid.uuid4())


def _wrong(correct):
    return "abcd"[("abcd".index(correct) + 1) % 4]


def _deadline(session):
    return ExamSession.objects.get(pk=session.pk).paper_released_at + DURATION


def _events(session, action):
    return list(ExamEvent.objects.filter(session=session, action=action).order_by("sequence"))


def _raw(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


# --- R40: sealing ------------------------------------------------------------------------


def test_handing_in_seals_the_attempt_with_its_variant_and_its_final_answers(running):
    session, _ = running
    attempt = _attempt(session)
    one, two = _frozen_questions(session)[:2]
    _answer(attempt, one, "a")
    _answer(attempt, two, "b")
    last = _answer(attempt, one, "c")
    before = timezone.now()

    submission = hand_in_attempt(attempt)

    attempt = _attempt(session)
    assert (attempt.state, attempt.end_reason) == (State.ENDED, "submitted")
    assert before <= attempt.ended_at <= timezone.now()
    assert submission.attempt_id == attempt.pk
    assert submission.sealed_how == "submitted"
    assert submission.payload == {
        "format_version": 1,
        "session_public_id": str(session.public_id),
        "candidate_public_id": str(attempt.candidate.public_id),
        "attempt_public_id": str(attempt.public_id),
        "variant": attempt.variant,
        "answers": {
            one: {"selected_option_id": "c"},
            two: {"selected_option_id": "b"},
        },
        "saves": {"count": 3, "last_hash": last.chain_hash},
        "started_at": attempt.started_at.isoformat(),
        "deadline": attempt.deadline.isoformat(),
        "ended_at": attempt.ended_at.isoformat(),
        "sealed_at": submission.sealed_at.isoformat(),
        "sealed_how": "submitted",
    }


def test_the_hash_of_a_submission_can_be_recomputed_from_its_content(running):
    session, _ = running
    attempt = _attempt(session)
    _answer(attempt, _frozen_questions(session)[0], "a")

    submission = hand_in_attempt(attempt)

    canonical = json.dumps(
        submission.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert submission.content_hash == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert submission.content_hash == submission_content_hash(submission.payload)
    assert verify_submission(submission) == []


def test_a_submission_names_nobody(running):
    session, _ = running

    submission = hand_in_attempt(_attempt(session))

    serialized = json.dumps(submission.payload, ensure_ascii=False)
    assert "Học sinh" not in serialized
    assert '"001"' not in serialized


def test_when_the_time_is_up_every_unsubmitted_attempt_is_sealed_with_its_saved_answers(running):
    session, _ = running
    busy, idle = _attempt(session, "001"), _attempt(session, "002")
    question = _frozen_questions(session)[0]
    _answer(busy, question, "d")
    deadline = _deadline(session)

    advance_clock(session, now=deadline + datetime.timedelta(seconds=5))

    sealed = get_submission(busy)
    assert sealed.sealed_how == "time_up"
    assert sealed.payload["answers"] == {question: {"selected_option_id": "d"}}
    assert sealed.payload["ended_at"] == deadline.isoformat()
    empty = get_submission(idle)
    assert empty.payload["answers"] == {}
    assert empty.payload["saves"] == {"count": 0, "last_hash": GENESIS_HASH}
    assert ExamSubmission.objects.count() == 2


def test_an_attempt_is_sealed_exactly_once(running):
    session, _ = running
    attempt = _attempt(session)

    first = hand_in_attempt(attempt)
    again = hand_in_attempt(_attempt(session))
    advance_clock(session, now=_deadline(session))

    assert again.pk == first.pk
    assert ExamSubmission.objects.filter(attempt=attempt).count() == 1
    assert get_submission(attempt).sealed_how == "submitted"
    assert len(_events(session, "submission.sealed")) == 2  # one per candidate


def test_handing_in_after_the_time_is_up_gives_the_submission_sealed_by_the_clock(running):
    session, _ = running
    attempt = _attempt(session)
    deadline = _deadline(session)

    # The clock has not been advanced; the hand-in itself arrives late.
    submission = hand_in_attempt(attempt, now=deadline)

    assert submission.sealed_how == "time_up"
    assert _attempt(session).ended_at == deadline


def test_nothing_is_handed_in_before_the_paper_is_released(paper, teacher, invigilator):
    exam_version, _ = paper
    session = create_exam_session(exam_version=exam_version, name="Ca chiều", actor=teacher)
    import_roster(session, "candidate_number,display_name\n001,An\n", actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    ((_, code),) = issue_access_codes(session, actor=teacher)
    open_session(session, actor=invigilator)
    sign_in_candidate(session, "001", code)

    with pytest.raises(AttemptStateError):
        hand_in_attempt(_attempt(session))

    assert ExamSubmission.objects.count() == 0


def test_after_sealing_no_save_is_accepted(running):
    session, _ = running
    attempt = _attempt(session)
    question = _frozen_questions(session)[0]
    _answer(attempt, question, "a")
    submission = hand_in_attempt(attempt)

    with pytest.raises(SaveRefused) as refused:
        _answer(_attempt(session), question, "b")

    assert refused.value.reason == "not_in_progress"
    assert current_answers(attempt) == submission.payload["answers"]


def test_a_sealed_submission_cannot_be_changed_deleted_or_created_by_ordinary_code(running):
    session, _ = running
    attempt = _attempt(session)
    submission = hand_in_attempt(attempt)

    submission.payload = {}
    with pytest.raises(ValueError, match="sealed"):
        submission.save()
    with pytest.raises(ValueError, match="sealed"):
        submission.delete()
    with pytest.raises(ValueError, match="sealed"):
        ExamSubmission.objects.filter(pk=submission.pk).update(content_hash="0" * 64)
    with pytest.raises(ValueError, match="sealed"):
        ExamSubmission.objects.filter(pk=submission.pk).delete()
    with pytest.raises(ValueError, match="sealing"):
        ExamSubmission.objects.bulk_create([ExamSubmission(attempt=_attempt(session, "002"))])
    with pytest.raises(ValueError, match="sealing"):
        ExamSubmission(attempt=_attempt(session, "002")).save()

    assert verify_submission(get_submission(attempt)) == []


def test_a_submission_changed_behind_the_models_no_longer_matches_its_hash(running):
    session, _ = running
    attempt = _attempt(session)
    question = _frozen_questions(session)[0]
    _answer(attempt, question, "a")
    submission = hand_in_attempt(attempt)
    forged = dict(submission.payload, answers={question: {"selected_option_id": "b"}})

    _raw(
        "UPDATE exam_examsubmission SET payload = %s WHERE id = %s",
        [json.dumps(forged), submission.pk],
    )

    problems = verify_submission(get_submission(attempt))
    assert "the content does not match the content hash" in problems


def test_saves_removed_after_sealing_show_against_the_submission(running):
    session, _ = running
    attempt = _attempt(session)
    for question in _frozen_questions(session)[:3]:
        _answer(attempt, question, "a")
    submission = hand_in_attempt(attempt)
    last = ExamResponse.objects.filter(attempt=attempt).order_by("-sequence").first()

    # Cutting the end off the chain leaves a shorter chain that is intact
    # in itself; the sealed count and last hash still give it away.
    _raw("DELETE FROM exam_examresponse WHERE id = %s", [last.pk])

    assert verify_submission(submission) == ["the saves no longer match the sealed submission"]


def test_handing_in_and_sealing_are_in_the_event_log(running):
    session, _ = running
    attempt = _attempt(session)

    submission = hand_in_attempt(attempt)

    (ended,) = _events(session, "attempt.ended")
    assert (ended.actor_kind, ended.actor_public_id) == ("candidate", attempt.candidate.public_id)
    assert ended.details == {"reason": "submitted"}
    (sealed,) = _events(session, "submission.sealed")
    assert (sealed.target_kind, sealed.target_public_id) == ("submission", submission.public_id)
    assert sealed.details == {
        "attempt_public_id": str(attempt.public_id),
        "content_hash": submission.content_hash,
        "sealed_how": "submitted",
    }
    (graded,) = _events(session, "submission.graded")
    assert graded.target_public_id == submission.public_id
    assert graded.details == {"number": 1}
    assert [ended.sequence, sealed.sequence, graded.sequence] == sorted(
        [ended.sequence, sealed.sequence, graded.sequence]
    )
    assert verify_event_chain(session) == []


# --- R34: grading ------------------------------------------------------------------------


def test_a_sealed_submission_is_graded_at_once_by_the_key_of_each_question(running, paper):
    session, _ = running
    _, key = paper
    attempt = _attempt(session)
    questions = _frozen_questions(session)
    for question in questions[:5]:
        _answer(attempt, question, key[question])
    for question in questions[5:7]:
        _answer(attempt, question, _wrong(key[question]))
    # the eighth question is left unanswered

    submission = hand_in_attempt(attempt)

    (grading,) = ExamGrading.objects.filter(submission=submission)
    assert (grading.number, grading.reason) == (1, "")
    assert (grading.score, grading.max_score) == (Decimal("6.25"), Decimal(10))
    outcome = grading.outcome
    assert outcome["scoring_policy"] == "item-points-proportional-v1"
    assert (outcome["score"], outcome["max_score"]) == ("6.25", "10")
    assert outcome["corrections"] == {}
    by_question = {item["question_public_id"]: item for item in outcome["items"]}
    assert [item["question_public_id"] for item in outcome["items"]] == [
        item["question_public_id"]
        for section in attempt.variant["sections"]
        for item in section["items"]
    ]
    for question in questions[:5]:
        assert by_question[question] == {
            "question_public_id": question,
            "question_version": 1,
            "graded_version": 1,
            "points": "1.25",
            "answered": True,
            "correct": True,
            "earned": "1.25",
        }
    for question in questions[5:7]:
        assert (by_question[question]["answered"], by_question[question]["correct"]) == (True, False)
        assert by_question[question]["earned"] == "0"
    assert (by_question[questions[7]]["answered"], by_question[questions[7]]["earned"]) == (False, "0")
    assert current_grading(submission).pk == grading.pk


def test_the_grading_holds_no_answer_key(running, paper):
    session, _ = running
    attempt = _attempt(session)
    _answer(attempt, _frozen_questions(session)[0], "a")

    grading = current_grading(hand_in_attempt(attempt))

    serialized = json.dumps(grading.outcome)
    assert "correct_option_id" not in serialized
    assert "answer_key" not in serialized


def test_45_shuffled_papers_score_what_marking_by_hand_from_the_original_paper_gives(
    paper, teacher, invigilator
):
    exam_version, key = paper
    session, _ = _running_session(exam_version, teacher, invigilator, candidates=45)
    questions = _frozen_questions(session)
    by_hand = {}
    for index in range(1, 46):
        number = f"{index:03d}"
        attempt = _attempt(session, number)
        right = 0
        for position, question in enumerate(questions):
            if (index * 7 + position) % 11 == 0:
                continue  # left unanswered
            if position < index % 9:
                _answer(attempt, question, key[question])
                right += 1
            else:
                _answer(attempt, question, _wrong(key[question]))
        by_hand[number] = Decimal("1.25") * right

    # Everyone runs out of time: the Node seals and grades all 45.
    advance_clock(session, now=_deadline(session))

    scored = {
        number: current_grading(get_submission(_attempt(session, number))).score
        for number in by_hand
    }
    assert scored == by_hand
    assert len(set(by_hand.values())) > 3  # the room really has different scores
    signatures = {_attempt(session, number).variant_signature for number in by_hand}
    assert len(signatures) == 45


def test_a_grading_cannot_be_changed_deleted_or_created_by_ordinary_code(running):
    session, _ = running
    submission = hand_in_attempt(_attempt(session))
    grading = current_grading(submission)

    grading.score = Decimal(10)
    with pytest.raises(ValueError, match="never changed"):
        grading.save()
    with pytest.raises(ValueError, match="never changed"):
        grading.delete()
    with pytest.raises(ValueError, match="never changed"):
        ExamGrading.objects.filter(pk=grading.pk).update(score=Decimal(10))
    with pytest.raises(ValueError, match="never changed"):
        ExamGrading.objects.filter(pk=grading.pk).delete()
    with pytest.raises(ValueError, match="grading"):
        ExamGrading.objects.bulk_create([ExamGrading(submission=submission, number=2)])
    with pytest.raises(ValueError, match="grading"):
        ExamGrading(submission=submission, number=2).save()


# --- R34: a regrade after a corrected answer key --------------------------------------------


def _correct_the_key(question_public_id, correct):
    """The teacher publishes a new version of the question whose key names
    another option; returns its version number."""
    question = Question.objects.get(public_id=question_public_id)
    version = create_question_version(
        question,
        "single_choice",
        {"prompt": "Câu hỏi đã đính chính?", "options": OPTIONS},
        {"correct_option_id": correct},
        {"max_score": 1},
    )
    return publish_question_version(version, build_default_question_registry()).version


@pytest.fixture
def two_sealed(running, paper):
    """001 answered the first question by the key, 002 answered it with
    the option the key SHOULD have named; both are sealed."""
    session, _ = running
    _, key = paper
    question = _frozen_questions(session)[0]
    should_be = _wrong(key[question])
    _answer(_attempt(session, "001"), question, key[question])
    _answer(_attempt(session, "002"), question, should_be)
    advance_clock(session, now=_deadline(session))
    return session, question, should_be


def test_a_regrade_after_a_corrected_key_adds_a_result_and_keeps_the_first(two_sealed, teacher):
    session, question, should_be = two_sealed
    corrected = _correct_the_key(question, should_be)
    first = {
        number: current_grading(get_submission(_attempt(session, number)))
        for number in ("001", "002")
    }
    assert (first["001"].score, first["002"].score) == (Decimal("1.25"), Decimal(0))

    regrade_session(
        session,
        actor=teacher,
        reason="Đính chính đáp án câu 1 theo biên bản tổ chuyên môn",
        corrections={question: corrected},
    )

    for number, new_score in (("001", Decimal(0)), ("002", Decimal("1.25"))):
        submission = get_submission(_attempt(session, number))
        old, new = ExamGrading.objects.filter(submission=submission).order_by("number")
        assert (old.pk, old.score, old.outcome) == (
            first[number].pk,
            first[number].score,
            first[number].outcome,
        )
        assert (new.number, new.score) == (2, new_score)
        assert new.reason == "Đính chính đáp án câu 1 theo biên bản tổ chuyên môn"
        assert new.outcome["corrections"] == {question: corrected}
        regraded = next(i for i in new.outcome["items"] if i["question_public_id"] == question)
        assert (regraded["question_version"], regraded["graded_version"]) == (1, corrected)
        assert current_grading(submission).pk == new.pk


def test_a_regrade_leaves_the_sealed_submissions_untouched(two_sealed, teacher):
    session, question, should_be = two_sealed
    before = {s.pk: (s.payload, s.content_hash) for s in ExamSubmission.objects.all()}

    regrade_session(
        session, actor=teacher, reason="Đính chính", corrections={question: _correct_the_key(question, should_be)}
    )

    assert {s.pk: (s.payload, s.content_hash) for s in ExamSubmission.objects.all()} == before
    assert all(verify_submission(s) == [] for s in ExamSubmission.objects.all())


def test_a_regrade_is_in_the_event_log_with_who_and_why(two_sealed, teacher):
    session, question, should_be = two_sealed
    corrected = _correct_the_key(question, should_be)

    regrade_session(session, actor=teacher, reason="Đính chính đáp án", corrections={question: corrected})

    regrades = [event for event in _events(session, "submission.graded") if event.details["number"] == 2]
    assert len(regrades) == 2
    for event in regrades:
        assert (event.actor_kind, event.actor_public_id) == ("account", teacher.public_id)
        assert event.role == Role.INSTRUCTOR
        assert event.reason == "Đính chính đáp án"
        assert event.details == {"number": 2, "corrections": {question: corrected}}
    assert verify_event_chain(session) == []


def test_only_the_teacher_of_the_session_regrades(two_sealed, invigilator):
    session, question, should_be = two_sealed
    corrected = _correct_the_key(question, should_be)
    elsewhere = Account.objects.create_user(username="giao-vien-khac")
    assign_role(account=elsewhere, role=Role.INSTRUCTOR, context=None)

    for actor in (invigilator, elsewhere):
        with pytest.raises(PermissionDenied):
            regrade_session(session, actor=actor, reason="x", corrections={question: corrected})

    assert ExamGrading.objects.count() == 2


def test_a_regrade_needs_a_reason_and_a_published_correction_of_a_question_on_the_paper(
    two_sealed, teacher
):
    session, question, should_be = two_sealed
    corrected = _correct_the_key(question, should_be)
    foreign = create_question(name="khác")

    refused = [
        {"reason": "  ", "corrections": {question: corrected}},
        {"reason": "Đính chính", "corrections": {}},
        {"reason": "Đính chính", "corrections": {question: corrected + 1}},
        {"reason": "Đính chính", "corrections": {question: 1}},
        {"reason": "Đính chính", "corrections": {str(foreign.public_id): 1}},
        {"reason": "Đính chính", "corrections": {question: "2"}},
    ]
    for arguments in refused:
        with pytest.raises(ValueError):
            regrade_session(session, actor=teacher, **arguments)

    assert ExamGrading.objects.count() == 2


# --- the page -----------------------------------------------------------------------------


def _session_url(session):
    return reverse("exam-session", kwargs={"session_public_id": session.public_id})


def _hand_in_url(session):
    return reverse("exam-session-hand-in", kwargs={"session_public_id": session.public_id})


def _sign_in(client, session, number, code):
    """Sign the candidate in from a browser. The `running` fixture has
    signed everybody in already, without one: a candidate has one client
    at a time (E10), so the browser is the machine they were moved to."""
    invigilator = Account.objects.get(username="giam-thi")
    allow_move(get_candidate(session, number), actor=invigilator, reason="đổi máy")
    url = reverse("exam-check-in", kwargs={"session_public_id": session.public_id})
    return client.post(url, {"candidate_number": number, "access_code": code})


def test_the_paper_has_a_button_to_hand_in(client, running):
    session, codes = running
    _sign_in(client, session, "001", codes["001"])

    page = client.get(_session_url(session)).content.decode()

    assert f'action="{_hand_in_url(session)}"' in page
    assert "Nộp bài" in page


def test_handing_in_on_the_page_seals_and_shows_neither_questions_nor_score(client, running, paper):
    session, codes = running
    _, key = paper
    _sign_in(client, session, "001", codes["001"])
    question = _frozen_questions(session)[0]
    _answer(_attempt(session), question, key[question])

    response = client.post(_hand_in_url(session))
    again = client.post(_hand_in_url(session))

    assert (response.status_code, response["Location"]) == (303, _session_url(session))
    assert again.status_code == 303
    submission = get_submission(_attempt(session))
    assert submission.sealed_how == "submitted"
    assert ExamSubmission.objects.filter(attempt=_attempt(session)).count() == 1
    page = client.get(_session_url(session)).content.decode()
    assert "Em đã nộp bài" in page
    assert "Câu hỏi số" not in page
    assert "1.25" not in page
    assert "1,25" not in page


def test_a_candidate_whose_time_ran_out_is_told_so(client, running):
    session, codes = running
    _sign_in(client, session, "001", codes["001"])
    advance_clock(session, now=_deadline(session))

    page = client.get(_session_url(session)).content.decode()

    assert "Đã hết giờ làm bài" in page
    assert "Em đã nộp bài" not in page


def test_handing_in_is_only_for_a_signed_in_candidate_on_a_node(client, running, settings):
    session, codes = running

    assert client.post(_hand_in_url(session)).status_code == 403
    assert client.get(_hand_in_url(session)).status_code == 405

    _sign_in(client, session, "001", codes["001"])
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    assert client.post(_hand_in_url(session)).status_code == 403
    assert ExamSubmission.objects.count() == 0
