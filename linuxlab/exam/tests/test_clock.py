"""Phase 2 backlog E7 (ADR-017 point 6; requirements R13, R21 clock, R27):
the paper is released by the invigilator's command or at a set time, the
Node's clock is the only clock, and the Node ends an attempt by itself
when its time is up.
"""

import datetime
import json
import re
import types

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam import sessions
from linuxlab.exam.access import issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import get_attempt
from linuxlab.exam.clock import (
    PaperNotAvailable,
    advance_clock,
    candidate_paper,
    release_paper,
    remaining_seconds,
    schedule_paper_release,
)
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.invigilation import allow_move
from linuxlab.exam.models import ExamAttempt, ExamEvent, ExamSession
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    SessionStateError,
    assign_session_staff,
    close_session,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
State = ExamAttempt.State
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
DURATION = datetime.timedelta(minutes=45)
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n002,Trần Thị Bình\n003,Lê Văn Cường\n"


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def exam_version():
    registry = build_default_question_registry()
    for level in QUESTION_LEVELS:
        for number in range(2):
            version = create_question_version(
                create_question(name="q"),
                "single_choice",
                {"prompt": f"Câu hỏi {level} {number}?", "options": OPTIONS},
                {"correct_option_id": "a"},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, registry)
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": 2, "points_each": "1.25"}
            for level in QUESTION_LEVELS
        ],
    )
    return freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )


@pytest.fixture
def teacher():
    account = Account.objects.create_user(username="giao-vien")
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


@pytest.fixture
def invigilator():
    return Account.objects.create_user(username="giam-thi")


@pytest.fixture
def planned(exam_version, teacher, invigilator):
    """A planned session with codes issued; returns it and the plain
    access codes by exam number."""
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    issued = issue_access_codes(session, actor=teacher)
    return session, {candidate.candidate_number: code for candidate, code in issued}


@pytest.fixture
def opened(planned, invigilator):
    session, codes = planned
    open_session(session, actor=invigilator)
    return session, codes


@pytest.fixture
def two_signed_in(opened):
    """An open session where 001 and 002 have signed in and 003 has not."""
    session, codes = opened
    for number in ("001", "002"):
        sign_in_candidate(session, number, codes[number])
    return session, codes


def _fresh(session):
    return ExamSession.objects.get(pk=session.pk)


def _attempt(session, number):
    return get_attempt(sessions.get_candidate(session, number))


def _events(session, action):
    return list(ExamEvent.objects.filter(session=session, action=action).order_by("sequence"))


def _released(session, invigilator):
    release_paper(session, actor=invigilator)
    return _fresh(session).paper_released_at


# --- R13: nothing of the paper before it is released ------------------------------------


def test_an_attempt_waits_until_the_paper_is_released(two_signed_in):
    session, _ = two_signed_in

    attempt = _attempt(session, "001")

    assert attempt.state == State.WAITING
    assert (attempt.started_at, attempt.deadline, attempt.ended_at) == (None, None, None)
    assert remaining_seconds(attempt) is None
    assert _fresh(session).paper_released_at is None


def test_before_the_release_the_paper_is_refused(two_signed_in):
    session, _ = two_signed_in

    with pytest.raises(PaperNotAvailable):
        candidate_paper(_attempt(session, "001"))


# --- R13: release by the invigilator's command -------------------------------------------


def test_the_invigilator_releases_the_paper_and_every_signed_in_candidate_starts(
    two_signed_in, invigilator
):
    session, _ = two_signed_in
    before = timezone.now()

    release_paper(session, actor=invigilator)

    released_at = _fresh(session).paper_released_at
    assert before <= released_at <= timezone.now()
    for number in ("001", "002"):
        attempt = _attempt(session, number)
        assert attempt.state == State.IN_PROGRESS
        assert attempt.started_at == released_at
        assert attempt.deadline == released_at + DURATION
        assert attempt.ended_at is None


def test_the_release_and_every_start_are_in_the_event_log(two_signed_in, invigilator):
    session, _ = two_signed_in

    released_at = _released(session, invigilator)

    (release,) = _events(session, "paper.released")
    assert (release.actor_kind, release.actor_public_id) == ("account", invigilator.public_id)
    assert release.role == Role.EXAM_INVIGILATOR
    assert release.details == {
        "trigger": "command",
        "released_at": released_at.isoformat(),
        "deadline": (released_at + DURATION).isoformat(),
    }
    starts = _events(session, "attempt.started")
    assert {start.target_public_id for start in starts} == {
        _attempt(session, "001").public_id,
        _attempt(session, "002").public_id,
    }
    assert all(start.actor_kind == "system" for start in starts)
    assert all(start.details == {"deadline": (released_at + DURATION).isoformat()} for start in starts)
    assert verify_event_chain(session) == []


def test_only_someone_allowed_to_release_the_paper_can_release_it(two_signed_in, teacher):
    session, _ = two_signed_in
    stranger = Account.objects.create_user(username="nguoi-la")

    for actor in (teacher, stranger):
        with pytest.raises(PermissionDenied):
            release_paper(session, actor=actor)

    assert _fresh(session).paper_released_at is None
    assert _attempt(session, "001").state == State.WAITING


def test_the_paper_is_released_only_in_an_open_session_and_only_once(planned, invigilator):
    session, _ = planned

    with pytest.raises(SessionStateError):
        release_paper(session, actor=invigilator)

    open_session(session, actor=invigilator)
    released_at = _released(session, invigilator)
    with pytest.raises(SessionStateError):
        release_paper(session, actor=invigilator)

    assert _fresh(session).paper_released_at == released_at
    assert len(_events(session, "paper.released")) == 1


def test_after_the_release_a_candidate_gets_the_questions_in_the_order_of_their_own_variant(
    two_signed_in, invigilator
):
    session, _ = two_signed_in
    _released(session, invigilator)
    attempt = _attempt(session, "001")

    paper = candidate_paper(attempt)

    variant_items = [item for section in attempt.variant["sections"] for item in section["items"]]
    questions = [question for section in paper["sections"] for question in section["questions"]]
    assert [question["number"] for question in questions] == list(range(1, 9))
    assert [question["question_public_id"] for question in questions] == [
        item["question_public_id"] for item in variant_items
    ]
    assert [[choice["id"] for choice in question["choices"]] for question in questions] == [
        item["choice_order"] for item in variant_items
    ]
    assert all(question["prompt"].startswith("Câu hỏi ") for question in questions)
    assert all(choice["text"] == f"phương án {choice['id']}" for choice in questions[0]["choices"])


def test_the_paper_of_a_candidate_holds_no_answer_key_and_no_scoring(two_signed_in, invigilator):
    session, _ = two_signed_in
    _released(session, invigilator)

    serialized = json.dumps(candidate_paper(_attempt(session, "002")))

    for forbidden in ("correct_option_id", "answer_key", "max_score", "scoring"):
        assert forbidden not in serialized


def test_a_candidate_who_signs_in_after_the_release_starts_at_once_with_the_common_deadline(
    two_signed_in, invigilator
):
    session, codes = two_signed_in
    released_at = _released(session, invigilator)

    sign_in_candidate(session, "003", codes["003"])

    late = _attempt(session, "003")
    assert late.state == State.IN_PROGRESS
    assert released_at <= late.started_at <= timezone.now()
    assert late.deadline == released_at + DURATION
    assert late.public_id in {start.target_public_id for start in _events(session, "attempt.started")}


def test_signing_in_again_after_the_release_does_not_restart_the_clock(two_signed_in, invigilator):
    session, codes = two_signed_in
    released_at = _released(session, invigilator)

    # One client at a time (E10): signing in again follows a move.
    allow_move(sessions.get_candidate(session, "001"), actor=invigilator, reason="Máy M12 hỏng")
    sign_in_candidate(session, "001", codes["001"], workstation="may-12")

    attempt = _attempt(session, "001")
    assert (attempt.started_at, attempt.deadline) == (released_at, released_at + DURATION)
    assert len(_events(session, "attempt.started")) == 2


# --- R13: release at a set time ----------------------------------------------------------


def test_the_teacher_sets_the_time_of_the_release(planned, teacher):
    session, _ = planned
    at = timezone.now() + datetime.timedelta(hours=1)

    schedule_paper_release(session, at, actor=teacher)

    assert _fresh(session).paper_release_scheduled_at == at
    (event,) = _events(session, "paper.release_scheduled")
    assert (event.actor_kind, event.actor_public_id) == ("account", teacher.public_id)
    assert event.role == Role.INSTRUCTOR
    assert event.details == {"at": at.isoformat()}


def test_a_set_time_can_be_changed_or_removed_until_the_paper_is_released(
    opened, teacher, invigilator
):
    session, _ = opened
    first = timezone.now() + datetime.timedelta(hours=1)
    schedule_paper_release(session, first, actor=teacher)

    schedule_paper_release(session, None, actor=teacher)

    assert _fresh(session).paper_release_scheduled_at is None
    assert [event.details for event in _events(session, "paper.release_scheduled")] == [
        {"at": first.isoformat()},
        {"at": None},
    ]

    _released(session, invigilator)
    with pytest.raises(SessionStateError):
        schedule_paper_release(session, first, actor=teacher)


def test_setting_the_time_needs_the_right_to_plan_the_session_and_a_time_with_a_zone(
    planned, teacher, invigilator
):
    session, _ = planned
    at = timezone.now() + datetime.timedelta(hours=1)

    with pytest.raises(PermissionDenied):
        schedule_paper_release(session, at, actor=invigilator)
    with pytest.raises(ValueError, match="time zone"):
        schedule_paper_release(session, at.replace(tzinfo=None), actor=teacher)

    assert _fresh(session).paper_release_scheduled_at is None


def test_a_closed_session_takes_no_release_time(opened, teacher, invigilator):
    session, _ = opened
    close_session(session, actor=invigilator)

    with pytest.raises(SessionStateError):
        schedule_paper_release(session, timezone.now(), actor=teacher)


def test_at_the_set_time_the_node_releases_the_paper_by_itself(two_signed_in, teacher):
    session, _ = two_signed_in
    at = timezone.now() + datetime.timedelta(minutes=10)
    schedule_paper_release(session, at, actor=teacher)

    advance_clock(session, now=at - datetime.timedelta(seconds=1))
    assert _fresh(session).paper_released_at is None

    # The Node notices twenty seconds late; the release still counts from
    # the set time, so nobody's deadline depends on who asked first.
    advance_clock(session, now=at + datetime.timedelta(seconds=20))

    assert _fresh(session).paper_released_at == at
    (release,) = _events(session, "paper.released")
    assert (release.actor_kind, release.actor_public_id, release.role) == ("system", None, "")
    assert release.details["trigger"] == "schedule"
    attempt = _attempt(session, "001")
    assert (attempt.state, attempt.started_at, attempt.deadline) == (
        State.IN_PROGRESS,
        at,
        at + DURATION,
    )


def test_a_set_time_does_nothing_while_the_session_is_not_open(planned, teacher, invigilator):
    session, _ = planned
    at = timezone.now() - datetime.timedelta(minutes=5)
    schedule_paper_release(session, at, actor=teacher)

    advance_clock(session)
    assert _fresh(session).paper_released_at is None

    # Opened after the set time: the paper is released from the opening,
    # never from a moment when nobody could sign in.
    open_session(session, actor=invigilator)
    advance_clock(session)

    fresh = _fresh(session)
    assert fresh.paper_released_at == fresh.opened_at


def test_advancing_the_clock_twice_releases_once(two_signed_in, teacher):
    session, _ = two_signed_in
    at = timezone.now() - datetime.timedelta(seconds=1)
    schedule_paper_release(session, at, actor=teacher)

    advance_clock(session)
    advance_clock(session)

    assert len(_events(session, "paper.released")) == 1
    assert len(_events(session, "attempt.started")) == 2


# --- R21: the clock is the Node's ---------------------------------------------------------


def test_the_remaining_time_is_what_the_node_computes_from_the_deadline(two_signed_in, invigilator):
    session, _ = two_signed_in
    released_at = _released(session, invigilator)
    attempt = _attempt(session, "001")

    assert remaining_seconds(attempt, now=released_at) == 45 * 60
    assert remaining_seconds(attempt, now=released_at + datetime.timedelta(minutes=10)) == 35 * 60
    # A started second still counts: the page never shows 0 while time is left.
    assert remaining_seconds(attempt, now=attempt.deadline - datetime.timedelta(milliseconds=400)) == 1
    assert remaining_seconds(attempt, now=attempt.deadline) == 0
    assert remaining_seconds(attempt, now=attempt.deadline + datetime.timedelta(hours=1)) == 0


# --- R27: the Node ends an attempt when its time is up ------------------------------------


def test_when_the_time_is_up_the_node_ends_the_attempt(two_signed_in, invigilator):
    session, _ = two_signed_in
    released_at = _released(session, invigilator)
    deadline = released_at + DURATION

    advance_clock(session, now=deadline - datetime.timedelta(seconds=1))
    assert _attempt(session, "001").state == State.IN_PROGRESS

    advance_clock(session, now=deadline + datetime.timedelta(seconds=30))

    for number in ("001", "002"):
        attempt = _attempt(session, number)
        assert (attempt.state, attempt.end_reason) == (State.ENDED, "time_up")
        # The end is the deadline itself, not the moment the Node noticed.
        assert attempt.ended_at == deadline
        assert remaining_seconds(attempt) == 0
    ends = _events(session, "attempt.ended")
    assert {end.target_public_id for end in ends} == {
        _attempt(session, "001").public_id,
        _attempt(session, "002").public_id,
    }
    assert all(end.actor_kind == "system" for end in ends)
    assert all(end.details == {"reason": "time_up", "deadline": deadline.isoformat()} for end in ends)
    assert verify_event_chain(session) == []


def test_an_attempt_ends_once(two_signed_in, invigilator):
    session, _ = two_signed_in
    deadline = _released(session, invigilator) + DURATION

    advance_clock(session, now=deadline)
    advance_clock(session, now=deadline + datetime.timedelta(minutes=1))

    assert len(_events(session, "attempt.ended")) == 2


def test_an_ended_attempt_gives_no_paper_any_more(two_signed_in, invigilator):
    session, _ = two_signed_in
    deadline = _released(session, invigilator) + DURATION
    advance_clock(session, now=deadline)

    with pytest.raises(PaperNotAvailable):
        candidate_paper(_attempt(session, "001"))


def test_the_variant_is_untouched_by_starting_and_ending(two_signed_in, invigilator):
    session, _ = two_signed_in
    before = _attempt(session, "001")

    deadline = _released(session, invigilator) + DURATION
    advance_clock(session, now=deadline)

    after = _attempt(session, "001")
    assert (after.variant, after.variant_signature) == (before.variant, before.variant_signature)
    with pytest.raises(ValueError, match="fixed"):
        after.save()


def test_a_candidate_who_came_late_ends_at_the_common_deadline_too(two_signed_in, invigilator):
    session, codes = two_signed_in
    deadline = _released(session, invigilator) + DURATION
    sign_in_candidate(session, "003", codes["003"])

    advance_clock(session, now=deadline)

    late = _attempt(session, "003")
    assert (late.state, late.ended_at) == (State.ENDED, deadline)


def test_a_session_cannot_be_closed_while_an_attempt_is_in_progress(two_signed_in, invigilator):
    session, _ = two_signed_in
    _released(session, invigilator)

    with pytest.raises(SessionStateError, match="in progress"):
        close_session(session, actor=invigilator)

    assert _fresh(session).state == ExamSession.State.OPEN


def test_closing_after_the_deadline_ends_the_attempts_first(two_signed_in, invigilator, monkeypatch):
    session, _ = two_signed_in
    deadline = _released(session, invigilator) + DURATION
    later = deadline + datetime.timedelta(minutes=2)
    monkeypatch.setattr(sessions, "timezone", types.SimpleNamespace(now=lambda: later))

    close_session(session, actor=invigilator)

    assert _fresh(session).state == ExamSession.State.CLOSED
    assert _attempt(session, "001").state == State.ENDED
    actions = list(
        ExamEvent.objects.filter(session=session).order_by("sequence").values_list("action", flat=True)
    )
    # Each attempt is ended, sealed and graded (E9) before the session closes.
    assert actions[-7:] == [
        "attempt.ended",
        "submission.sealed",
        "submission.graded",
        "attempt.ended",
        "submission.sealed",
        "submission.graded",
        "session.closed",
    ]


# --- the candidate's page and its status --------------------------------------------------


def _session_url(session):
    return reverse("exam-session", kwargs={"session_public_id": session.public_id})


def _status_url(session):
    return reverse("exam-session-status", kwargs={"session_public_id": session.public_id})


def _sign_in(client, session, number, code):
    url = reverse("exam-check-in", kwargs={"session_public_id": session.public_id})
    return client.post(url, {"candidate_number": number, "access_code": code})


def test_before_the_release_no_request_of_a_candidate_returns_question_content(client, opened):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])

    page = client.get(_session_url(session))
    status = client.get(_status_url(session))

    assert page.status_code == 200
    assert "chờ giám thị phát đề" in page.content.decode()
    assert status.json() == {"state": "waiting", "remaining_seconds": None}
    for body in (page.content.decode(), status.content.decode()):
        assert "Câu hỏi" not in body
        assert "phương án" not in body


def test_after_the_release_every_signed_in_candidate_sees_their_paper(
    client, opened, invigilator, register_machine
):
    session, codes = opened
    other = register_machine(client.__class__(), "M02")
    _sign_in(client, session, "001", codes["001"])
    _sign_in(other, session, "002", codes["002"])

    release_paper(session, actor=invigilator)

    for browser, number in ((client, "001"), (other, "002")):
        page = browser.get(_session_url(session)).content.decode()
        prompts = [
            question["prompt"]
            for section in candidate_paper(_attempt(session, number))["sections"]
            for question in section["questions"]
        ]
        positions = [page.index(prompt) for prompt in prompts]
        assert positions == sorted(positions)
        assert "correct_option_id" not in page


def test_the_status_gives_the_remaining_time_of_the_node(client, opened, invigilator):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)

    response = client.get(_status_url(session))

    status = response.json()
    assert status["state"] == "in_progress"
    assert 45 * 60 - 10 <= status["remaining_seconds"] <= 45 * 60
    assert "no-store" in response["Cache-Control"]
    # The page starts its countdown from the same number, given by the Node.
    page = client.get(_session_url(session)).content.decode()
    shown = int(re.search(r'data-remaining-seconds="(\d+)"', page).group(1))
    assert 45 * 60 - 10 <= shown <= status["remaining_seconds"]


def test_a_request_of_a_candidate_is_enough_to_release_a_paper_whose_time_has_come(
    client, planned, teacher, invigilator
):
    session, codes = planned
    schedule_paper_release(session, timezone.now() - datetime.timedelta(minutes=1), actor=teacher)
    open_session(session, actor=invigilator)
    _sign_in(client, session, "001", codes["001"])

    status = client.get(_status_url(session)).json()

    assert status["state"] == "in_progress"
    assert _fresh(session).paper_released_at is not None


def test_when_the_time_is_up_the_page_says_so_and_shows_no_question(client, opened, invigilator):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    deadline = _released(session, invigilator) + DURATION
    advance_clock(session, now=deadline)

    page = client.get(_session_url(session)).content.decode()
    status = client.get(_status_url(session)).json()

    assert "Đã hết giờ làm bài" in page
    assert "Câu hỏi" not in page
    assert status == {"state": "ended", "remaining_seconds": 0}


def test_the_status_is_only_for_a_signed_in_candidate_on_a_node(client, opened, settings):
    session, codes = opened

    assert client.get(_status_url(session)).status_code == 403

    _sign_in(client, session, "001", codes["001"])
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    assert client.get(_status_url(session)).status_code == 403


# --- the periodic command ------------------------------------------------------------------


def test_the_clock_command_releases_and_ends_without_any_request(two_signed_in, teacher, capsys):
    session, _ = two_signed_in
    schedule_paper_release(session, timezone.now() - datetime.timedelta(seconds=1), actor=teacher)

    call_command("run_exam_clock", "--once")

    assert _fresh(session).paper_released_at is not None
    assert _attempt(session, "001").state == State.IN_PROGRESS
    assert "released=1 ended=0" in capsys.readouterr().out


def test_the_clock_command_runs_only_where_exams_are_conducted(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    with pytest.raises(CommandError, match="LINUXLAB_CAN_CONDUCT_EXAMS"):
        call_command("run_exam_clock", "--once")
