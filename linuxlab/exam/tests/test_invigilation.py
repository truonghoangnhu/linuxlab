"""Phase 2 backlog E10, part 1 (ADR-017 point 6; ADR-018 point 3; ADR-020
points 2 and 7; requirements R23, R24, R25, R32): what an invigilator can
do to one candidate's attempt -- extra time, pause and resume, a move to
another machine -- and what the Node notes by itself: one active client
per candidate, lost contact, and a page that loses focus.
"""

import datetime
import json
import uuid

import pytest
from django.core.exceptions import PermissionDenied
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
from linuxlab.exam.access import (
    ClientRevoked,
    SignInRefused,
    issue_access_codes,
    sign_in_candidate,
    signed_in_candidate,
)
from linuxlab.exam.attempts import AttemptStateError, get_attempt, hand_in_attempt
from linuxlab.exam.clock import (
    PaperNotAvailable,
    advance_clock,
    candidate_paper,
    release_paper,
    remaining_seconds,
)
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.invigilation import allow_move, extend_time, pause_attempt, resume_attempt
from linuxlab.exam.models import ExamAttempt, ExamCandidate, ExamEvent, ExamSession, ExamSubmission
from linuxlab.exam.responses import SaveRefused, current_answers, save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    SessionStateError,
    assign_session_staff,
    close_session,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.exam.signals import note_contact, record_signal
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
State = ExamAttempt.State
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
DURATION = datetime.timedelta(minutes=45)
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n002,Trần Thị Bình\n003,Lê Văn Cường\n"


def _minutes(count):
    return datetime.timedelta(minutes=count)


def _seconds(count):
    return datetime.timedelta(seconds=count)


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def exam_version():
    registry = build_default_question_registry()
    for level in QUESTION_LEVELS:
        version = create_question_version(
            create_question(name="q"),
            "single_choice",
            {"prompt": f"Câu hỏi {level}?", "options": OPTIONS},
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
            {"topic": "T", "level": level, "count": 1, "points_each": "2.5"}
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


def _open_session(exam_version, teacher, invigilator, name="Ca sáng 10A1"):
    session = create_exam_session(exam_version=exam_version, name=name, actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    codes = {
        candidate.candidate_number: code
        for candidate, code in issue_access_codes(session, actor=teacher)
    }
    open_session(session, actor=invigilator)
    return session, codes


@pytest.fixture
def opened(exam_version, teacher, invigilator):
    """An open session, nobody signed in, paper not released."""
    return _open_session(exam_version, teacher, invigilator)


@pytest.fixture
def running(opened, invigilator):
    """001 and 002 signed in and the paper released; 003 never came."""
    session, codes = opened
    for number in ("001", "002"):
        sign_in_candidate(session, number, codes[number])
    release_paper(session, actor=invigilator)
    return session, codes


def _attempt(session, number="001"):
    return get_attempt(get_candidate(session, number))


def _candidate(session, number="001"):
    return ExamCandidate.objects.get(session=session, candidate_number=number)


def _question(attempt):
    return attempt.variant["sections"][0]["items"][0]["question_public_id"]


def _answer(attempt, option="a", **kwargs):
    return save_response(
        attempt, _question(attempt), {"selected_option_id": option}, save_id=uuid.uuid4(), **kwargs
    )


def _released_at(session):
    return ExamSession.objects.get(pk=session.pk).paper_released_at


def _events(session, action):
    return list(ExamEvent.objects.filter(session=session, action=action).order_by("sequence"))


# --- R24: extra time -------------------------------------------------------------------


def test_five_extra_minutes_move_the_deadline_of_that_candidate_by_exactly_five_minutes(
    running, invigilator
):
    session, _ = running
    common = _released_at(session) + DURATION

    extend_time(_attempt(session, "001"), 5, actor=invigilator, reason="Máy M12 treo 5 phút")

    extended, other = _attempt(session, "001"), _attempt(session, "002")
    assert extended.deadline == common + _minutes(5)
    assert other.deadline == common
    now = timezone.now()
    assert remaining_seconds(extended, now=now) - remaining_seconds(other, now=now) == 300


def test_extra_time_is_recorded_with_who_when_how_much_and_why(running, invigilator):
    session, _ = running
    attempt = _attempt(session)
    before = attempt.deadline

    extend_time(attempt, 5, actor=invigilator, reason="Máy M12 treo 5 phút")

    (event,) = _events(session, "attempt.time_extended")
    assert (event.actor_kind, event.actor_public_id) == ("account", invigilator.public_id)
    assert event.role == Role.EXAM_INVIGILATOR
    assert (event.target_kind, event.target_public_id) == ("attempt", attempt.public_id)
    assert event.reason == "Máy M12 treo 5 phút"
    assert event.details == {
        "minutes": 5,
        "deadline_before": before.isoformat(),
        "deadline_after": (before + _minutes(5)).isoformat(),
    }
    assert event.occurred_at <= timezone.now()
    assert verify_event_chain(session) == []


def test_a_candidate_with_extra_time_works_on_while_the_others_are_collected(running, invigilator):
    session, _ = running
    common = _released_at(session) + DURATION
    extend_time(_attempt(session, "001"), 5, actor=invigilator, reason="bù giờ")

    advance_clock(session, now=common + _seconds(1))

    assert _attempt(session, "002").state == State.ENDED
    extended = _attempt(session, "001")
    assert extended.state == State.IN_PROGRESS
    _answer(extended, "b", now=common + _minutes(4))
    advance_clock(session, now=common + _minutes(5))
    assert _attempt(session, "001").ended_at == common + _minutes(5)


def test_only_an_invigilator_of_the_session_gives_extra_time(
    running, exam_version, teacher, invigilator
):
    session, _ = running
    attempt = _attempt(session)
    elsewhere = Account.objects.create_user(username="giam-thi-khac")
    other_session = create_exam_session(exam_version=exam_version, name="Ca khác", actor=teacher)
    assign_session_staff(other_session, elsewhere, Role.EXAM_INVIGILATOR, actor=teacher)

    for actor in (teacher, elsewhere):
        with pytest.raises(PermissionDenied):
            extend_time(attempt, 5, actor=actor, reason="bù giờ")

    assert _attempt(session).deadline == attempt.deadline


@pytest.mark.parametrize("minutes", [0, -5, 181, 2.5, "5", True, None])
def test_extra_time_is_a_whole_number_of_minutes_within_bounds(running, invigilator, minutes):
    session, _ = running

    with pytest.raises(ValueError, match="minutes"):
        extend_time(_attempt(session), minutes, actor=invigilator, reason="bù giờ")


def test_extra_time_needs_a_reason(running, invigilator):
    session, _ = running

    with pytest.raises(ValueError, match="reason"):
        extend_time(_attempt(session), 5, actor=invigilator, reason="  ")

    assert _events(session, "attempt.time_extended") == []


def test_there_is_no_extra_time_before_the_paper_or_after_the_end(opened, invigilator):
    session, codes = opened
    sign_in_candidate(session, "001", codes["001"])

    with pytest.raises(AttemptStateError):
        extend_time(_attempt(session), 5, actor=invigilator, reason="bù giờ")

    release_paper(session, actor=invigilator)
    submission = hand_in_attempt(_attempt(session))
    with pytest.raises(AttemptStateError):
        extend_time(_attempt(session), 5, actor=invigilator, reason="bù giờ")
    assert ExamSubmission.objects.get(pk=submission.pk).payload == submission.payload


def test_extra_time_given_after_the_deadline_comes_too_late(running, invigilator):
    session, _ = running
    common = _released_at(session) + DURATION

    # The clock has not been advanced yet, but the time is up all the same.
    with pytest.raises(AttemptStateError):
        extend_time(_attempt(session), 5, actor=invigilator, reason="bù giờ", now=common)

    assert _attempt(session).state == State.ENDED
    assert _attempt(session).deadline == common


# --- R25: pause and resume ---------------------------------------------------------------


def test_while_paused_the_node_takes_no_answer_and_the_remaining_time_stands_still(
    running, invigilator
):
    session, _ = running
    released = _released_at(session)
    attempt = _attempt(session)

    pause_attempt(attempt, actor=invigilator, reason="Thí sinh bị ốm", now=released + _minutes(10))

    paused = _attempt(session)
    assert paused.state == State.PAUSED
    assert remaining_seconds(paused, now=released + _minutes(10)) == 35 * 60
    assert remaining_seconds(paused, now=released + _minutes(30)) == 35 * 60
    with pytest.raises(SaveRefused) as refused:
        _answer(paused, "a", now=released + _minutes(11))
    assert refused.value.reason == "not_in_progress"
    with pytest.raises(PaperNotAvailable):
        candidate_paper(paused)
    with pytest.raises(AttemptStateError):
        hand_in_attempt(paused, now=released + _minutes(11))
    assert current_answers(paused) == {}


def test_resuming_gives_back_exactly_the_time_that_was_left(running, invigilator):
    session, _ = running
    released = _released_at(session)
    common = released + DURATION
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm", now=released + _minutes(10))

    resume_attempt(_attempt(session), actor=invigilator, now=released + _minutes(14))

    resumed = _attempt(session)
    assert resumed.state == State.IN_PROGRESS
    assert resumed.deadline == common + _minutes(4)
    assert remaining_seconds(resumed, now=released + _minutes(14)) == 35 * 60
    assert _attempt(session, "002").deadline == common
    _answer(resumed, "c", now=released + _minutes(15))
    assert current_answers(resumed) != {}


def test_pausing_and_resuming_are_recorded(running, invigilator):
    session, _ = running
    released = _released_at(session)
    attempt = _attempt(session)

    pause_attempt(attempt, actor=invigilator, reason="Thí sinh bị ốm", now=released + _minutes(10))
    resume_attempt(_attempt(session), actor=invigilator, now=released + _minutes(14))

    (paused,) = _events(session, "attempt.paused")
    assert (paused.actor_public_id, paused.role) == (invigilator.public_id, Role.EXAM_INVIGILATOR)
    assert (paused.target_public_id, paused.reason) == (attempt.public_id, "Thí sinh bị ốm")
    (resumed,) = _events(session, "attempt.resumed")
    assert resumed.actor_public_id == invigilator.public_id
    assert resumed.details == {
        "paused_seconds": 240,
        "deadline_after": (released + DURATION + _minutes(4)).isoformat(),
    }
    assert verify_event_chain(session) == []


def test_a_paused_attempt_is_not_collected_when_the_common_time_is_up(running, invigilator):
    session, _ = running
    released = _released_at(session)
    common = released + DURATION
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm", now=released + _minutes(40))

    advance_clock(session, now=common + _minutes(1))

    assert _attempt(session, "002").state == State.ENDED
    assert _attempt(session, "001").state == State.PAUSED
    resume_attempt(_attempt(session), actor=invigilator, now=common + _minutes(2))
    assert remaining_seconds(_attempt(session), now=common + _minutes(2)) == 5 * 60


def test_extra_time_can_be_given_to_a_paused_attempt(running, invigilator):
    session, _ = running
    released = _released_at(session)
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm", now=released + _minutes(10))

    extend_time(_attempt(session), 3, actor=invigilator, reason="bù giờ", now=released + _minutes(12))

    assert remaining_seconds(_attempt(session), now=released + _minutes(20)) == 38 * 60


def test_only_an_attempt_in_progress_is_paused_and_only_a_paused_one_resumed(
    opened, invigilator
):
    session, codes = opened
    sign_in_candidate(session, "001", codes["001"])

    with pytest.raises(AttemptStateError):
        pause_attempt(_attempt(session), actor=invigilator, reason="x")
    release_paper(session, actor=invigilator)
    with pytest.raises(AttemptStateError):
        resume_attempt(_attempt(session), actor=invigilator)
    pause_attempt(_attempt(session), actor=invigilator, reason="x")
    with pytest.raises(AttemptStateError):
        pause_attempt(_attempt(session), actor=invigilator, reason="x")

    assert len(_events(session, "attempt.paused")) == 1


def test_pausing_needs_a_reason_and_the_right_to_pause(running, teacher, invigilator):
    session, _ = running

    with pytest.raises(ValueError, match="reason"):
        pause_attempt(_attempt(session), actor=invigilator, reason="")
    with pytest.raises(PermissionDenied):
        pause_attempt(_attempt(session), actor=teacher, reason="ốm")
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm")
    with pytest.raises(PermissionDenied):
        resume_attempt(_attempt(session), actor=teacher)

    assert _attempt(session).state == State.PAUSED


def test_a_session_cannot_be_closed_over_a_paused_attempt(running, invigilator):
    session, _ = running
    common = _released_at(session) + DURATION
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm")
    advance_clock(session, now=common)

    with pytest.raises(SessionStateError, match="paused"):
        close_session(session, actor=invigilator)


# --- R23: one active client, and the move to another machine --------------------------------


def test_a_second_sign_in_while_the_first_is_active_is_refused_and_recorded(running):
    session, codes = running
    attempt = _attempt(session)

    with pytest.raises(SignInRefused) as refused:
        sign_in_candidate(session, "001", codes["001"], workstation="may-31")

    assert refused.value.reason == "already_signed_in"
    (event,) = _events(session, "candidate.second_sign_in_refused")
    assert (event.target_kind, event.target_public_id) == (
        "candidate",
        attempt.candidate.public_id,
    )
    assert event.workstation == "may-31"
    assert len(_events(session, "candidate.signed_in")) == 2  # 001 and 002, once each


def test_a_wrong_code_does_not_tell_whether_the_candidate_is_signed_in(running):
    session, _ = running

    with pytest.raises(SignInRefused) as refused:
        sign_in_candidate(session, "001", "SAI-MA-00")

    assert refused.value.reason == "invalid"
    assert _events(session, "candidate.second_sign_in_refused") == []


def test_signing_in_gives_the_candidate_one_client(opened):
    session, codes = opened

    candidate = sign_in_candidate(session, "001", codes["001"])

    assert candidate.active_client is not None
    assert _candidate(session).active_client == candidate.active_client
    assert signed_in_candidate(session, candidate.public_id, candidate.active_client).pk == candidate.pk
    assert signed_in_candidate(session, candidate.public_id, str(candidate.active_client)).pk == (
        candidate.pk
    )


def test_after_the_invigilator_allows_a_move_the_candidate_goes_on_elsewhere_with_everything(
    running, invigilator
):
    session, codes = running
    before = _attempt(session)
    old_client = _candidate(session).active_client
    _answer(before, "b")

    allow_move(_candidate(session), actor=invigilator, reason="Mất điện máy M12")
    moved = sign_in_candidate(session, "001", codes["001"], workstation="may-31")

    after = _attempt(session)
    assert ExamAttempt.objects.filter(candidate=moved).count() == 1
    assert after.pk == before.pk
    assert (after.variant, after.variant_signature) == (before.variant, before.variant_signature)
    assert (after.started_at, after.deadline) == (before.started_at, before.deadline)
    assert current_answers(after) == {_question(after): {"selected_option_id": "b"}}
    assert moved.active_client not in (None, old_client)


def test_a_move_is_recorded_with_who_and_why(running, invigilator):
    session, _ = running
    candidate = _candidate(session)

    allow_move(candidate, actor=invigilator, reason="Mất điện máy M12")

    (event,) = _events(session, "candidate.move_allowed")
    assert (event.actor_public_id, event.role) == (invigilator.public_id, Role.EXAM_INVIGILATOR)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert event.reason == "Mất điện máy M12"


def test_a_request_from_the_machine_that_was_left_is_refused_and_recorded(running, invigilator):
    session, codes = running
    candidate = _candidate(session)
    old_client = candidate.active_client
    allow_move(candidate, actor=invigilator, reason="Mất điện máy M12")

    # Refused already before the candidate has signed in elsewhere...
    with pytest.raises(ClientRevoked):
        signed_in_candidate(session, candidate.public_id, old_client)
    # ...and after.
    sign_in_candidate(session, "001", codes["001"])
    with pytest.raises(ClientRevoked):
        signed_in_candidate(session, candidate.public_id, old_client)

    events = _events(session, "client.revoked_request_refused")
    assert len(events) == 2
    assert all(event.target_public_id == candidate.public_id for event in events)


def test_a_move_is_allowed_once(running, invigilator):
    session, codes = running
    allow_move(_candidate(session), actor=invigilator, reason="Mất điện máy M12")
    sign_in_candidate(session, "001", codes["001"])

    with pytest.raises(SignInRefused) as refused:
        sign_in_candidate(session, "001", codes["001"])

    assert refused.value.reason == "already_signed_in"


def test_a_move_needs_a_reason_the_right_to_move_and_a_client_to_leave(
    running, teacher, invigilator
):
    session, _ = running

    with pytest.raises(ValueError, match="reason"):
        allow_move(_candidate(session), actor=invigilator, reason=" ")
    with pytest.raises(PermissionDenied):
        allow_move(_candidate(session), actor=teacher, reason="mất điện")
    with pytest.raises(SessionStateError):
        allow_move(_candidate(session, "003"), actor=invigilator, reason="mất điện")

    assert _events(session, "candidate.move_allowed") == []
    assert _candidate(session).active_client is not None


# --- signals: lost contact and a page that loses focus --------------------------------------


def test_a_candidate_whose_machine_falls_silent_is_noted_once_with_the_last_contact(
    running, settings
):
    session, _ = running
    settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS = 30
    seen = timezone.now()
    note_contact(_candidate(session, "001"), now=seen)
    note_contact(_candidate(session, "002"), now=seen + _seconds(25))

    advance_clock(session, now=seen + _seconds(29))
    assert _events(session, "candidate.contact_lost") == []

    advance_clock(session, now=seen + _seconds(31))
    advance_clock(session, now=seen + _seconds(40))

    (event,) = _events(session, "candidate.contact_lost")
    assert event.actor_kind == "system"
    assert (event.target_kind, event.target_public_id) == (
        "candidate",
        _candidate(session, "001").public_id,
    )
    assert event.details == {"last_seen_at": seen.isoformat()}
    assert _candidate(session, "001").contact_lost_at is not None
    assert _candidate(session, "002").contact_lost_at is None


def test_contact_coming_back_is_noted_too(running, settings):
    session, _ = running
    settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS = 30
    seen = timezone.now()
    for number in ("001", "002"):
        note_contact(_candidate(session, number), now=seen)
    advance_clock(session, now=seen + _seconds(60))

    note_contact(_candidate(session, "001"), now=seen + _seconds(70))

    (event,) = _events(session, "candidate.contact_restored")
    assert event.target_public_id == _candidate(session, "001").public_id
    assert _candidate(session, "001").contact_lost_at is None
    assert _candidate(session, "002").contact_lost_at is not None


def test_silence_before_the_paper_or_after_the_end_is_not_lost_contact(opened, invigilator, settings):
    session, codes = opened
    settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS = 30
    sign_in_candidate(session, "001", codes["001"])

    advance_clock(session, now=timezone.now() + _minutes(5))
    release_paper(session, actor=invigilator)
    hand_in_attempt(_attempt(session))
    advance_clock(session, now=timezone.now() + _minutes(5))

    assert _events(session, "candidate.contact_lost") == []


def test_a_page_that_loses_focus_is_recorded_as_a_signal(running):
    session, _ = running
    candidate = _candidate(session)

    assert record_signal(candidate, "focus_lost", workstation="may-12") is True
    assert record_signal(candidate, "focus_regained") is True

    lost, regained = _events(session, "client.signal")
    assert (lost.actor_kind, lost.actor_public_id) == ("candidate", candidate.public_id)
    assert (lost.details, lost.workstation) == ({"kind": "focus_lost"}, "may-12")
    assert regained.details == {"kind": "focus_regained"}


def test_only_known_signals_of_an_attempt_in_progress_are_recorded(opened, invigilator):
    session, codes = opened
    sign_in_candidate(session, "001", codes["001"])
    candidate = _candidate(session)

    assert record_signal(candidate, "focus_lost") is False  # the paper is not out
    release_paper(session, actor=invigilator)
    with pytest.raises(ValueError, match="signal"):
        record_signal(candidate, "caught_cheating")
    hand_in_attempt(_attempt(session))
    assert record_signal(candidate, "focus_lost") is False

    assert _events(session, "client.signal") == []


# --- the pages ----------------------------------------------------------------------------


def _url(name, session):
    return reverse(name, kwargs={"session_public_id": session.public_id})


def _sign_in(client, session, number, code):
    return client.post(_url("exam-check-in", session), {"candidate_number": number, "access_code": code})


def _post_json(client, url, body):
    return client.post(url, json.dumps(body), content_type="application/json")


def test_a_paused_candidate_sees_that_and_no_question(client, opened, invigilator):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    pause_attempt(_attempt(session), actor=invigilator, reason="ốm")

    page = client.get(_url("exam-session", session)).content.decode()
    status = client.get(_url("exam-session-status", session)).json()
    save = _post_json(
        client,
        _url("exam-session-responses", session),
        {
            "question_public_id": _question(_attempt(session)),
            "value": {"selected_option_id": "a"},
            "save_id": str(uuid.uuid4()),
        },
    )

    assert "tạm dừng" in page
    assert "Câu hỏi" not in page
    assert status["state"] == "paused"
    assert 44 * 60 <= status["remaining_seconds"] <= 45 * 60
    assert (save.status_code, save.json()["reason"]) == (409, "not_in_progress")


def test_a_second_machine_is_told_to_call_the_invigilator(client, opened, register_machine):
    session, codes = opened
    second = register_machine(client.__class__(), "M02")
    _sign_in(client, session, "001", codes["001"])

    response = _sign_in(second, session, "001", codes["001"])

    assert response.status_code == 200
    assert "đang đăng nhập ở một máy khác" in response.content.decode()
    assert second.get(_url("exam-session", session)).status_code == 302


def test_the_machine_the_candidate_is_signed_in_on_is_not_a_second_machine(client, opened):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])

    form = client.get(_url("exam-check-in", session))
    again = _sign_in(client, session, "001", codes["001"])

    for response in (form, again):
        assert (response.status_code, response["Location"]) == (303, _url("exam-session", session))
    assert _events(session, "candidate.second_sign_in_refused") == []
    assert client.get(_url("exam-session", session)).status_code == 200


def test_after_a_move_the_new_machine_shows_the_saved_answers_and_the_old_one_is_shut_out(
    client, opened, invigilator, register_machine
):
    session, codes = opened
    new_machine = register_machine(client.__class__(), "M31")
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    question = _question(_attempt(session))
    save = {
        "question_public_id": question,
        "value": {"selected_option_id": "c"},
        "save_id": str(uuid.uuid4()),
    }
    assert _post_json(client, _url("exam-session-responses", session), save).status_code == 200

    allow_move(_candidate(session), actor=invigilator, reason="Mất điện máy M12")
    assert _sign_in(new_machine, session, "001", codes["001"]).status_code == 303

    page = new_machine.get(_url("exam-session", session)).content.decode()
    assert f'name="{question}" value="c" checked' in page
    # The machine that was left: nothing works any more. Whatever it tries to
    # do to the attempt is on record each time (acceptance run, 4.4 point 5).
    late = dict(save, save_id=str(uuid.uuid4()), value={"selected_option_id": "d"})
    assert _post_json(client, _url("exam-session-responses", session), late).status_code == 403
    assert _post_json(client, _url("exam-session-responses", session), late).status_code == 403
    assert client.get(_url("exam-session-status", session)).status_code == 403
    assert client.post(_url("exam-session-hand-in", session)).status_code == 403
    signal = _post_json(client, _url("exam-session-signals", session), {"kind": "focus_lost"})
    assert signal.status_code == 403
    assert client.get(_url("exam-session", session)).status_code == 302
    assert [
        event.details["request"] for event in _events(session, "client.revoked_request_refused")
    ] == ["save", "save", "hand_in", "signal"]
    assert current_answers(_attempt(session)) == {question: {"selected_option_id": "c"}}


def test_a_page_left_open_on_the_old_machine_is_noted_once_however_often_it_asks(
    client, opened, invigilator
):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    allow_move(_candidate(session), actor=invigilator, reason="Mất điện máy M12")

    for _ in range(3):
        assert client.get(_url("exam-session-status", session)).status_code == 403
    assert client.get(_url("exam-session", session)).status_code == 302

    (event,) = _events(session, "client.revoked_request_refused")
    assert event.details == {"request": "page"}


def test_the_old_machine_can_be_signed_in_on_again_and_that_is_no_refused_request(
    client, opened, invigilator
):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    allow_move(_candidate(session), actor=invigilator, reason="Đổi chỗ")

    assert client.get(_url("exam-check-in", session)).status_code == 200
    before = len(_events(session, "client.revoked_request_refused"))
    assert _sign_in(client, session, "001", codes["001"]).status_code == 303

    assert client.get(_url("exam-session", session)).status_code == 200
    assert len(_events(session, "client.revoked_request_refused")) == before == 1


def test_every_request_of_the_candidate_counts_as_contact(client, opened, invigilator):
    session, codes = opened
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    before = timezone.now()

    client.get(_url("exam-session-status", session))

    assert _candidate(session).last_seen_at >= before - _seconds(5)


def test_the_page_reports_a_signal_to_the_node(client, opened, invigilator):
    session, codes = opened
    stranger = client.__class__()
    _sign_in(client, session, "001", codes["001"])
    release_paper(session, actor=invigilator)
    url = _url("exam-session-signals", session)

    recorded = _post_json(client, url, {"kind": "focus_lost"})
    unknown = _post_json(client, url, {"kind": "something_else"})
    not_json = client.post(url, "focus_lost", content_type="application/json")

    assert (recorded.status_code, recorded.json()) == (200, {"recorded": True})
    assert unknown.status_code == 400
    assert not_json.status_code == 400
    assert _post_json(stranger, url, {"kind": "focus_lost"}).status_code == 403
    (event,) = _events(session, "client.signal")
    assert event.details == {"kind": "focus_lost"}
    assert _url("exam-session-signals", session) in client.get(_url("exam-session", session)).content.decode()
