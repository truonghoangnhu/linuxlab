"""Phase 2 backlog E10, part 2 (ADR-018 point 4; ADR-020 points 2 and 3;
requirements R10, R23, R24, R25, R32; acceptance run section 4, steps 4,
5, 8 and 12): staff sign in on the Node with a code of their session,
workstations are registered and named, and the invigilator has a screen
that shows where every candidate stands and gives the commands of part 1.
"""

import datetime
import json
import uuid

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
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
    ACCESS_CODE_ALPHABET,
    ClientRevoked,
    SignInRefused,
    issue_access_codes,
    sign_in_candidate,
    signed_in_candidate,
)
from linuxlab.exam.attempts import get_attempt, hand_in_attempt
from linuxlab.exam.board import candidate_history, session_board
from linuxlab.exam.clock import advance_clock, release_paper
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.invigilation import allow_move, extend_time, pause_attempt
from linuxlab.exam.models import (
    ExamAttempt,
    ExamCandidate,
    ExamEvent,
    ExamSession,
    ExamStaffAccess,
    ExamWorkstation,
)
from linuxlab.exam.responses import save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    close_session,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.exam.signals import note_contact, record_signal
from linuxlab.exam.staff import issue_staff_code, session_staff, sign_in_staff, signed_in_staff
from linuxlab.exam.workstations import WORKSTATION_COOKIE, register_workstation, workstation_label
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
    return Account.objects.create_user(username="gt-01", first_name="Hoa", last_name="Phạm Thị")


def _plan_session(exam_version, teacher, invigilator, name="Ca sáng 10A1"):
    session = create_exam_session(exam_version=exam_version, name=name, actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    codes = {
        candidate.candidate_number: code
        for candidate, code in issue_access_codes(session, actor=teacher)
    }
    return session, codes


@pytest.fixture
def planned(exam_version, teacher, invigilator):
    """A planned session: roster, invigilator, candidate codes; not open."""
    return _plan_session(exam_version, teacher, invigilator)


@pytest.fixture
def opened(planned, invigilator):
    session, codes = planned
    open_session(session, actor=invigilator)
    return session, codes


@pytest.fixture
def running(opened, invigilator):
    """001 on M12 and 002 on M13 signed in, the paper released; 003 never came."""
    session, codes = opened
    sign_in_candidate(session, "001", codes["001"], workstation="M12")
    sign_in_candidate(session, "002", codes["002"], workstation="M13")
    release_paper(session, actor=invigilator)
    return session, codes


def _fresh(session):
    return ExamSession.objects.get(pk=session.pk)


def _candidate(session, number="001"):
    return ExamCandidate.objects.get(session=session, candidate_number=number)


def _attempt(session, number="001"):
    return get_attempt(get_candidate(session, number))


def _question(attempt, index=0):
    return attempt.variant["sections"][0]["items"][index]["question_public_id"]


def _answer(attempt, option="a", index=0):
    return save_response(
        attempt, _question(attempt, index), {"selected_option_id": option}, save_id=uuid.uuid4()
    )


def _events(session, action):
    return list(ExamEvent.objects.filter(session=session, action=action).order_by("sequence"))


def _url(name, session, **kwargs):
    return reverse(name, kwargs={"session_public_id": session.public_id, **kwargs})


# --- ADR-018 point 4: staff codes of a session -------------------------------------------


def test_a_staff_code_is_given_once_in_plain_and_kept_only_as_a_hash(planned, teacher, invigilator):
    session, _ = planned

    code = issue_staff_code(session, invigilator, actor=teacher)

    assert len(code) == 8
    assert set(code) <= set(ACCESS_CODE_ALPHABET)
    access = ExamStaffAccess.objects.get(session=session, account_public_id=invigilator.public_id)
    assert code not in access.access_code_hash
    (event,) = _events(session, "staff_code.issued")
    assert (event.actor_public_id, event.role) == (teacher.public_id, Role.INSTRUCTOR)
    assert (event.target_kind, event.target_public_id) == ("account", invigilator.public_id)
    assert code not in json.dumps(event.details)


def test_only_the_teacher_issues_staff_codes_and_only_to_staff_of_the_session(
    planned, teacher, invigilator
):
    session, _ = planned
    outsider = Account.objects.create_user(username="nguoi-ngoai")

    with pytest.raises(PermissionDenied):
        issue_staff_code(session, invigilator, actor=invigilator)
    with pytest.raises(ValueError, match="role"):
        issue_staff_code(session, outsider, actor=teacher)

    assert not ExamStaffAccess.objects.exists()


def test_staff_sign_in_with_the_code_of_the_session_before_it_is_even_open(
    planned, teacher, invigilator
):
    session, _ = planned
    code = issue_staff_code(session, invigilator, actor=teacher)

    account = sign_in_staff(session, invigilator.public_id, code.lower())

    assert account.pk == invigilator.pk
    (event,) = _events(session, "staff.signed_in")
    assert (event.actor_kind, event.actor_public_id) == ("account", invigilator.public_id)
    assert event.role == Role.EXAM_INVIGILATOR
    assert signed_in_staff(session, invigilator.public_id).pk == invigilator.pk


def test_a_wrong_code_an_unknown_person_and_the_code_of_another_session_are_all_invalid(
    planned, exam_version, teacher, invigilator
):
    session, _ = planned
    code = issue_staff_code(session, invigilator, actor=teacher)
    other, _ = _plan_session(exam_version, teacher, invigilator, name="Ca chiều")
    other_code = issue_staff_code(other, invigilator, actor=teacher)
    no_code = Account.objects.create_user(username="chua-co-ma")
    assign_session_staff(session, no_code, Role.EXAM_SUPERVISOR, actor=teacher)

    for public_id, attempt in [
        (invigilator.public_id, "SAI-MA-00"),
        (invigilator.public_id, other_code),
        (uuid.uuid4(), code),
        (no_code.public_id, code),
        (teacher.public_id, code),
    ]:
        with pytest.raises(SignInRefused) as refused:
            sign_in_staff(session, public_id, attempt)
        assert refused.value.reason == "invalid"

    assert _events(session, "staff.signed_in") == []
    assert sign_in_staff(other, invigilator.public_id, other_code).pk == invigilator.pk


def test_guessing_a_staff_code_is_throttled_like_a_candidates(
    planned, teacher, invigilator, settings
):
    session, _ = planned
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 3
    code = issue_staff_code(session, invigilator, actor=teacher)

    reasons = []
    for attempt in ("AAAAAAAA", "BBBBBBBB", "CCCCCCCC", code):
        with pytest.raises(SignInRefused) as refused:
            sign_in_staff(session, invigilator.public_id, attempt)
        reasons.append(refused.value.reason)

    assert reasons == ["invalid", "invalid", "locked", "locked"]
    (event,) = _events(session, "staff.sign_in_locked")
    assert (event.actor_kind, event.target_public_id) == ("system", invigilator.public_id)


def test_a_new_staff_code_replaces_the_old_one(planned, teacher, invigilator):
    session, _ = planned
    old = issue_staff_code(session, invigilator, actor=teacher)

    new = issue_staff_code(session, invigilator, actor=teacher)

    with pytest.raises(SignInRefused):
        sign_in_staff(session, invigilator.public_id, old)
    assert sign_in_staff(session, invigilator.public_id, new).pk == invigilator.pk
    assert ExamStaffAccess.objects.filter(session=session).count() == 1


def test_a_staff_code_ends_some_days_after_the_session_is_closed(
    opened, teacher, invigilator, settings
):
    session, _ = opened
    settings.LINUXLAB_EXAM_STAFF_ACCESS_DAYS_AFTER_CLOSE = 7
    code = issue_staff_code(session, invigilator, actor=teacher)
    close_session(session, actor=invigilator)
    closed_at = _fresh(session).closed_at

    # The record is looked at after the session: still good the day after...
    assert sign_in_staff(session, invigilator.public_id, code, now=closed_at + _minutes(60 * 24))
    assert signed_in_staff(session, invigilator.public_id, now=closed_at + _minutes(60 * 24))
    # ...and over a week later it is not.
    late = closed_at + datetime.timedelta(days=7, seconds=1)
    with pytest.raises(SignInRefused) as refused:
        sign_in_staff(session, invigilator.public_id, code, now=late)
    assert refused.value.reason == "not_open"
    assert signed_in_staff(session, invigilator.public_id, now=late) is None


def test_staff_of_a_session_are_listed_with_whether_they_have_a_code(
    planned, teacher, invigilator
):
    session, _ = planned
    issue_staff_code(session, invigilator, actor=teacher)

    staff = {entry["account"].pk: entry for entry in session_staff(session)}

    assert set(staff) == {teacher.pk, invigilator.pk}
    assert staff[invigilator.pk]["roles"] == [Role.EXAM_INVIGILATOR]
    assert staff[invigilator.pk]["name"] == "Phạm Thị Hoa"
    assert staff[teacher.pk]["name"] == "giao-vien"
    assert (staff[invigilator.pk]["has_code"], staff[teacher.pk]["has_code"]) == (True, False)


def test_signed_in_staff_is_only_who_holds_a_role_in_this_session(
    planned, exam_version, teacher, invigilator
):
    session, _ = planned
    elsewhere = Account.objects.create_user(username="gt-02")
    other, _ = _plan_session(exam_version, teacher, elsewhere, name="Ca chiều")

    assert signed_in_staff(session, elsewhere.public_id) is None
    assert signed_in_staff(session, uuid.uuid4()) is None
    assert signed_in_staff(session, None) is None
    assert signed_in_staff(other, elsewhere.public_id).pk == elsewhere.pk


# --- the staff pages -------------------------------------------------------------------


def _staff_sign_in(browser, session, account, code):
    return browser.post(
        _url("exam-staff-sign-in", session),
        {"account": str(account.public_id), "access_code": code},
    )


@pytest.fixture
def desk(planned, teacher, invigilator):
    """The invigilator's own browser -- not a registered workstation --
    signed in to the planned session."""
    session, _ = planned
    browser = Client()
    code = issue_staff_code(session, invigilator, actor=teacher)
    assert _staff_sign_in(browser, session, invigilator, code).status_code == 303
    return browser


def test_the_staff_page_signs_an_invigilator_in_and_leads_to_the_screen(
    planned, teacher, invigilator
):
    session, _ = planned
    browser = Client()
    code = issue_staff_code(session, invigilator, actor=teacher)

    form = browser.get(_url("exam-staff-sign-in", session)).content.decode()
    response = _staff_sign_in(browser, session, invigilator, code)

    assert "Phạm Thị Hoa" in form
    assert "giao-vien" not in form  # no code, nothing to sign in with
    assert (response.status_code, response["Location"]) == (303, _url("exam-invigilate", session))
    assert browser.get(_url("exam-invigilate", session)).status_code == 200


def test_a_wrong_staff_code_is_answered_without_saying_more(planned, teacher, invigilator):
    session, _ = planned
    browser = Client()
    issue_staff_code(session, invigilator, actor=teacher)

    response = _staff_sign_in(browser, session, invigilator, "SAI-MA-00")

    assert response.status_code == 200
    assert "không đúng" in response.content.decode()
    assert browser.get(_url("exam-invigilate", session)).status_code == 302


def test_the_screen_is_closed_to_whoever_is_not_signed_in_as_staff(client, opened, invigilator):
    session, codes = opened
    client.post(_url("exam-check-in", session), {"candidate_number": "001", "access_code": codes["001"]})

    screen = client.get(_url("exam-invigilate", session))
    board = client.get(_url("exam-invigilate-board", session))
    command = client.post(_url("exam-invigilate-command", session), {"command": "release"})
    history = client.get(
        _url("exam-invigilate-history", session, candidate_public_id=_candidate(session).public_id)
    )

    assert (screen.status_code, screen["Location"]) == (302, _url("exam-staff-sign-in", session))
    assert (board.status_code, command.status_code, history.status_code) == (403, 403, 403)
    assert _fresh(session).paper_released_at is None


def test_signing_out_ends_the_staff_sign_in(desk, planned):
    session, _ = planned

    response = desk.post(_url("exam-staff-sign-out", session))

    assert response.status_code == 303
    assert desk.get(_url("exam-invigilate", session)).status_code == 302


def test_the_staff_pages_exist_only_where_exams_are_conducted(desk, planned, settings):
    session, _ = planned
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    for name in ("exam-staff-sign-in", "exam-invigilate", "exam-invigilate-board", "exam-workstation"):
        assert desk.get(_url(name, session)).status_code == 403


# --- ADR-020 point 3: registered workstations ----------------------------------------------


def test_registering_names_the_machine_and_keeps_its_token_only_as_a_hash(planned, invigilator):
    session, _ = planned

    workstation, token = register_workstation(session, "m12", actor=invigilator)

    assert workstation.label == "M12"
    stored = ExamWorkstation.objects.get(label="M12")
    assert token not in stored.token_hash
    assert workstation_label(token) == "M12"
    assert workstation_label("khong-phai-ma") == ""
    assert workstation_label(None) == ""
    (event,) = _events(session, "workstation.registered")
    assert (event.actor_public_id, event.workstation) == (invigilator.public_id, "M12")
    assert event.details == {"label": "M12", "replaced": False}
    assert token not in json.dumps(event.details)


def test_registering_a_label_again_takes_it_from_the_machine_that_had_it(planned, invigilator):
    session, _ = planned
    _, old = register_workstation(session, "M12", actor=invigilator)

    _, new = register_workstation(session, "M12", actor=invigilator)

    assert (workstation_label(old), workstation_label(new)) == ("", "M12")
    assert ExamWorkstation.objects.count() == 1
    assert _events(session, "workstation.registered")[-1].details["replaced"] is True


def test_only_staff_of_the_session_register_and_a_label_is_a_short_code(
    planned, teacher, invigilator
):
    session, _ = planned
    outsider = Account.objects.create_user(username="nguoi-ngoai")

    with pytest.raises(PermissionDenied):
        register_workstation(session, "M12", actor=outsider)
    for label in ("", "máy 12", "M" * 21, None):
        with pytest.raises(ValueError, match="label"):
            register_workstation(session, label, actor=invigilator)
    register_workstation(session, "M12", actor=teacher)

    assert list(ExamWorkstation.objects.values_list("label", flat=True)) == ["M12"]


def test_an_invigilator_registers_a_machine_at_the_machine_and_is_signed_out_of_it(
    opened, teacher, invigilator
):
    session, codes = opened
    machine = Client()
    code = issue_staff_code(session, invigilator, actor=teacher)

    asked = machine.get(_url("exam-workstation", session))
    _staff_sign_in(machine, session, invigilator, code)
    response = machine.post(_url("exam-workstation", session), {"label": "M31"})

    assert (asked.status_code, asked["Location"]) == (302, _url("exam-staff-sign-in", session))
    assert response.status_code == 200
    assert "M31" in response.content.decode()
    cookie = response.cookies[WORKSTATION_COOKIE]
    assert workstation_label(cookie.value) == "M31"
    assert cookie["httponly"]
    # The machine is now a candidate's, not the invigilator's.
    assert machine.get(_url("exam-invigilate", session)).status_code == 302
    signed_in = machine.post(
        _url("exam-check-in", session), {"candidate_number": "001", "access_code": codes["001"]}
    )
    assert signed_in.status_code == 303
    assert _events(session, "candidate.signed_in")[0].workstation == "M31"


def test_a_label_that_cannot_be_one_is_refused_on_the_page(opened, teacher, invigilator):
    session, _ = opened
    machine = Client()
    _staff_sign_in(machine, session, invigilator, issue_staff_code(session, invigilator, actor=teacher))

    response = machine.post(_url("exam-workstation", session), {"label": "máy số 12"})

    assert response.status_code == 200
    assert WORKSTATION_COOKIE not in response.cookies
    assert not ExamWorkstation.objects.exists()
    assert machine.get(_url("exam-invigilate", session)).status_code == 200  # still signed in


def test_a_machine_that_was_not_registered_signs_no_candidate_in(opened):
    session, codes = opened
    machine = Client()

    form = machine.get(_url("exam-check-in", session)).content.decode()
    response = machine.post(
        _url("exam-check-in", session), {"candidate_number": "001", "access_code": codes["001"]}
    )

    assert "chưa được đăng ký" in form
    assert 'name="access_code"' not in form
    assert response.status_code == 200
    assert "chưa được đăng ký" in response.content.decode()
    assert _events(session, "candidate.signed_in") == []
    assert not ExamAttempt.objects.exists()


def test_what_a_candidate_does_is_recorded_with_the_label_of_the_machine(
    client, opened, invigilator
):
    session, codes = opened
    client.post(_url("exam-check-in", session), {"candidate_number": "001", "access_code": codes["001"]})
    release_paper(session, actor=invigilator)

    client.post(
        _url("exam-session-signals", session),
        json.dumps({"kind": "focus_lost"}),
        content_type="application/json",
    )
    client.post(_url("exam-session-hand-in", session))

    assert _candidate(session).workstation == "M01"
    for action in ("candidate.signed_in", "client.signal", "attempt.ended"):
        (event,) = _events(session, action)
        assert event.workstation == "M01", action


def test_a_refused_request_of_the_machine_that_was_left_names_that_machine(running, invigilator):
    session, _ = running
    candidate = _candidate(session)
    old_client = candidate.active_client
    allow_move(candidate, actor=invigilator, reason="Mất điện máy M12")

    with pytest.raises(ClientRevoked):
        signed_in_candidate(session, candidate.public_id, old_client, workstation="M12")

    (event,) = _events(session, "client.revoked_request_refused")
    assert event.workstation == "M12"


# --- the board: where every candidate stands -------------------------------------------------


def _rows(board):
    return {row["candidate_number"]: row for row in board["rows"]}


def test_the_board_lists_every_candidate_of_the_session_with_where_they_stand(
    running, invigilator
):
    session, _ = running
    _answer(_attempt(session, "001"), "b")
    pause_attempt(_attempt(session, "002"), actor=invigilator, reason="ốm")

    board = session_board(session, actor=invigilator)

    rows = _rows(board)
    assert list(rows) == ["001", "002", "003"]
    assert (rows["001"]["display_name"], rows["001"]["workstation"]) == ("Nguyễn Văn An", "M12")
    assert (rows["001"]["status"], rows["001"]["answered"], rows["001"]["questions"]) == (
        "in_progress",
        1,
        4,
    )
    assert 44 * 60 <= rows["001"]["remaining_seconds"] <= 45 * 60
    assert (rows["002"]["status"], rows["002"]["workstation"]) == ("paused", "M13")
    assert (rows["003"]["status"], rows["003"]["remaining_seconds"]) == ("not_signed_in", None)
    assert (rows["003"]["workstation"], rows["003"]["answered"]) == ("", 0)
    assert board["session"]["state"] == "open"
    assert board["session"]["paper_released"] is True


def test_the_board_says_how_each_attempt_ended(running, invigilator):
    session, _ = running
    hand_in_attempt(_attempt(session, "001"))
    deadline = _attempt(session, "002").deadline

    rows = _rows(session_board(session, actor=invigilator, now=deadline))

    assert (rows["001"]["status"], rows["002"]["status"]) == ("submitted", "time_up")
    assert (rows["001"]["remaining_seconds"], rows["002"]["remaining_seconds"]) == (0, 0)


def test_the_board_shows_lost_contact_with_the_time_of_the_last_signal(running, settings):
    session, _ = running
    settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS = 30
    invigilator = Account.objects.get(username="gt-01")
    seen = timezone.now()
    note_contact(_candidate(session, "001"), now=seen)
    note_contact(_candidate(session, "002"), now=seen + _seconds(25))

    # Looking at the board is a look at the clock.
    rows = _rows(session_board(session, actor=invigilator, now=seen + _seconds(31)))

    assert (rows["001"]["contact_lost"], rows["001"]["last_seen_at"]) == (True, seen)
    assert rows["002"]["contact_lost"] is False
    assert len(_events(session, "candidate.contact_lost")) == 1


def test_the_board_counts_the_times_a_page_was_left_and_shows_the_last(running, invigilator):
    session, _ = running
    candidate = _candidate(session)
    record_signal(candidate, "focus_lost", workstation="M12")
    record_signal(candidate, "focus_regained", workstation="M12")
    record_signal(candidate, "focus_lost", workstation="M12")

    rows = _rows(session_board(session, actor=invigilator))

    last = _events(session, "client.signal")[-1]
    assert (rows["001"]["left_page"], rows["001"]["last_left_page_at"]) == (2, last.occurred_at)
    assert rows["001"]["away_now"] is True
    assert (rows["002"]["left_page"], rows["002"]["last_left_page_at"]) == (0, None)
    assert rows["002"]["away_now"] is False


def test_the_board_shows_a_candidate_who_was_allowed_to_move_and_has_not_arrived(
    running, invigilator
):
    session, codes = running
    allow_move(_candidate(session), actor=invigilator, reason="Mất điện máy M12")

    assert _rows(session_board(session, actor=invigilator))["001"]["moving"] is True

    sign_in_candidate(session, "001", codes["001"], workstation="M31")
    row = _rows(session_board(session, actor=invigilator))["001"]
    assert (row["moving"], row["workstation"]) == (False, "M31")


def test_the_board_is_for_the_staff_of_the_session_and_carries_no_key_and_no_score(
    running, teacher, invigilator
):
    session, _ = running
    outsider = Account.objects.create_user(username="nguoi-ngoai")
    hand_in_attempt(_attempt(session, "001"))

    with pytest.raises(PermissionDenied):
        session_board(session, actor=outsider)
    board = session_board(session, actor=teacher)

    text = json.dumps(board, default=str)
    for word in ("correct", "score", "selected_option_id", "access_code"):
        assert word not in text


# --- the screen and its commands --------------------------------------------------------------


def _command(browser, session, command, **fields):
    return browser.post(_url("exam-invigilate-command", session), {"command": command, **fields})


def test_the_screen_shows_the_board_and_says_what_a_signal_is(desk, planned, invigilator):
    session, codes = planned
    open_session(session, actor=invigilator)
    sign_in_candidate(session, "001", codes["001"], workstation="M12")

    screen = desk.get(_url("exam-invigilate", session))
    board = desk.get(_url("exam-invigilate-board", session))

    page = screen.content.decode()
    assert "Ca sáng 10A1" in page
    assert "Phạm Thị Hoa" in page
    assert "không phải bằng chứng gian lận" in page
    assert _url("exam-invigilate-board", session) in page
    for fragment in (page, board.content.decode()):
        assert "Nguyễn Văn An" in fragment
        assert "M12" in fragment
        assert "Lê Văn Cường" in fragment
    assert screen["Cache-Control"] == board["Cache-Control"] == "no-store"


def test_the_screen_says_under_which_conditions_the_session_is_sat(desk, planned):
    # ADR-020 point 4: the level and the purpose are in front of the
    # people running the session, in plain words.
    session, _ = planned

    page = desk.get(_url("exam-invigilate", session)).content.decode()

    assert "Thi thử, không lấy điểm" in page
    assert "Có giám thị, không có chế độ thi ở máy trạm (kiosk)" in page


def test_a_session_under_refused_conditions_is_not_opened_from_the_screen(desk, planned):
    # ADR-020 point 5, at the place where a person would try it.
    session, _ = planned
    ExamSession.objects.filter(pk=session.pk).update(purpose="graded")

    response = _command(desk, session, "open")

    assert response.status_code == 303
    assert _fresh(session).state == ExamSession.State.PLANNED
    page = desk.get(_url("exam-invigilate", session)).content.decode()
    assert "Ca này không mở được" in page
    assert "Ca lấy điểm chưa được phép ở bất kỳ mức nào" in page
    assert "Lấy điểm" in page
    assert not ExamEvent.objects.filter(session=session, action="session.opened").exists()


def test_the_invigilator_runs_a_session_from_the_screen(desk, planned, invigilator):
    session, codes = planned

    assert _command(desk, session, "open").status_code == 303
    assert _fresh(session).state == ExamSession.State.OPEN
    for number, label in (("001", "M12"), ("002", "M13")):
        sign_in_candidate(session, number, codes[number], workstation=label)
    assert _command(desk, session, "release").status_code == 303
    common = _fresh(session).paper_released_at + DURATION

    _command(desk, session, "extend_time", candidate="001", minutes="5", reason="Máy M12 treo")
    assert _attempt(session, "001").deadline == common + _minutes(5)
    assert _attempt(session, "002").deadline == common

    _command(desk, session, "pause", candidate="002", reason="Thí sinh bị ốm")
    assert _attempt(session, "002").state == State.PAUSED
    _command(desk, session, "resume", candidate="002")
    assert _attempt(session, "002").state == State.IN_PROGRESS

    _command(desk, session, "allow_move", candidate="001", reason="Mất điện máy M12")
    assert _candidate(session, "001").active_client is None

    for action in (
        "session.opened",
        "paper.released",
        "attempt.time_extended",
        "attempt.paused",
        "attempt.resumed",
        "candidate.move_allowed",
    ):
        (event,) = _events(session, action)
        assert (event.actor_public_id, event.role) == (invigilator.public_id, Role.EXAM_INVIGILATOR)
    assert _events(session, "attempt.time_extended")[0].reason == "Máy M12 treo"
    assert verify_event_chain(session) == []


def test_a_command_that_cannot_be_carried_out_changes_nothing_and_says_why(
    desk, planned, invigilator
):
    session, codes = planned
    open_session(session, actor=invigilator)
    sign_in_candidate(session, "001", codes["001"], workstation="M12")
    release_paper(session, actor=invigilator)
    deadline = _attempt(session).deadline

    no_reason = _command(desk, session, "extend_time", candidate="001", minutes="5", reason=" ")
    after_no_reason = desk.get(_url("exam-invigilate", session)).content.decode()
    bad_minutes = _command(desk, session, "extend_time", candidate="001", minutes="ba", reason="x")
    after_bad_minutes = desk.get(_url("exam-invigilate", session)).content.decode()
    too_early = _command(desk, session, "close")
    after_too_early = desk.get(_url("exam-invigilate", session)).content.decode()

    assert (no_reason.status_code, bad_minutes.status_code, too_early.status_code) == (303, 303, 303)
    assert "lý do" in after_no_reason
    assert "số phút" in after_bad_minutes
    assert "đang làm bài" in after_too_early
    # Said once, not on every later look at the screen.
    assert "đang làm bài" not in desk.get(_url("exam-invigilate", session)).content.decode()
    assert _attempt(session).deadline == deadline
    assert _events(session, "attempt.time_extended") == []
    assert _fresh(session).state == ExamSession.State.OPEN


def test_a_command_names_a_known_command_and_a_candidate_of_the_session(desk, planned, invigilator):
    session, _ = planned
    open_session(session, actor=invigilator)

    assert _command(desk, session, "grade_everyone_ten").status_code == 400
    assert _command(desk, session, "pause", candidate="999", reason="x").status_code == 400
    assert _command(desk, session, "pause", reason="x").status_code == 400
    assert desk.get(_url("exam-invigilate-command", session)).status_code == 405


def test_a_teacher_sees_the_screen_but_gives_no_command(planned, teacher, invigilator):
    session, _ = planned
    browser = Client()
    _staff_sign_in(browser, session, teacher, issue_staff_code(session, teacher, actor=teacher))

    screen = browser.get(_url("exam-invigilate", session))
    refused = _command(browser, session, "open")

    assert screen.status_code == 200
    assert 'name="command"' not in screen.content.decode()
    assert refused.status_code == 403
    assert _fresh(session).state == ExamSession.State.PLANNED


# --- acceptance run, step 12: the history of one candidate ---------------------------------


def _subsequence(wanted, actual):
    position = 0
    for item in actual:
        if position < len(wanted) and item == wanted[position]:
            position += 1
    return position == len(wanted)


def test_the_history_of_a_candidate_tells_what_happened_in_order_with_who_and_where(
    desk, planned, invigilator, settings
):
    session, codes = planned
    settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS = 30
    open_session(session, actor=invigilator)
    candidate = sign_in_candidate(session, "001", codes["001"], workstation="M12")
    sign_in_candidate(session, "002", codes["002"], workstation="M13")
    old_client = candidate.active_client
    release_paper(session, actor=invigilator)
    advance_clock(session, now=timezone.now() + _seconds(31))
    allow_move(candidate, actor=invigilator, reason="Mất điện máy M12")
    sign_in_candidate(session, "001", codes["001"], workstation="M31")
    extend_time(_attempt(session), 3, actor=invigilator, reason="Thời gian mất do sự cố")
    hand_in_attempt(_attempt(session), workstation="M31")
    with pytest.raises(ClientRevoked):
        signed_in_candidate(session, candidate.public_id, old_client, workstation="M12")

    history = candidate_history(session, candidate, actor=invigilator)

    assert _subsequence(
        [
            ("candidate.signed_in", "M12"),
            ("attempt.started", ""),
            ("candidate.contact_lost", ""),
            ("candidate.move_allowed", ""),
            ("candidate.signed_in", "M31"),
            ("attempt.time_extended", ""),
            ("attempt.ended", "M31"),
            ("client.revoked_request_refused", "M12"),
        ],
        [(entry["action"], entry["workstation"]) for entry in history],
    )
    assert [entry["sequence"] for entry in history] == sorted(entry["sequence"] for entry in history)
    by_action = {entry["action"]: entry for entry in history}
    moved = by_action["candidate.move_allowed"]
    assert (moved["actor"], moved["reason"]) == ("Phạm Thị Hoa", "Mất điện máy M12")
    assert by_action["attempt.time_extended"]["details"]["minutes"] == 3
    assert all(entry["occurred_at"] is not None for entry in history)
    # Nothing of the other candidate.
    other = _candidate(session, "002").public_id
    assert all(
        event.target_public_id != other
        for event in ExamEvent.objects.filter(
            session=session, sequence__in=[entry["sequence"] for entry in history]
        )
    )

    page = desk.get(
        _url("exam-invigilate-history", session, candidate_public_id=candidate.public_id)
    )
    text = page.content.decode()
    assert page.status_code == 200
    for expected in ("Nguyễn Văn An", "Mất điện máy M12", "Phạm Thị Hoa", "M31", "Thời gian mất do sự cố"):
        assert expected in text


def test_the_history_is_for_staff_of_the_session_and_a_candidate_of_it(
    running, exam_version, teacher, invigilator
):
    session, _ = running
    outsider = Account.objects.create_user(username="nguoi-ngoai")
    other, _ = _plan_session(exam_version, teacher, invigilator, name="Ca chiều")

    with pytest.raises(PermissionDenied):
        candidate_history(session, _candidate(session), actor=outsider)
    with pytest.raises(ValueError, match="session"):
        candidate_history(other, _candidate(session), actor=invigilator)
