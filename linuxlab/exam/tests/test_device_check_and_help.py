"""Phase 2 backlog E17 (requirements R15, R16, R26): before the paper a
candidate's machine is checked -- one that does not meet a condition is
not given the paper, and says why -- the candidate tries mouse and
keyboard in a trial that earns nothing, and a candidate can ask for help
at any moment. The invigilator sees all three on the board, and each is
in the session's event log. All data is synthetic.
"""

import datetime
import json

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from linuxlab.exam.access import sign_in_candidate
from linuxlab.exam.attempts import hand_in_attempt
from linuxlab.exam.board import candidate_history, session_board
from linuxlab.exam.clock import release_paper
from linuxlab.exam.device_checks import (
    REQUIRED_FEATURES,
    check_device,
    record_device_trial,
)
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.help_requests import request_help, resolve_help
from linuxlab.exam.invigilation import allow_move, pause_attempt
from linuxlab.exam.models import ExamEvent
from linuxlab.exam.sessions import SessionStateError, close_session, open_session
from linuxlab.exam.staff import issue_staff_code
from linuxlab.exam.tests._dossier_world import World

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 12, 24, 1, 0, tzinfo=datetime.UTC)
CHECKED = "client.device_checked"
TRIED = "client.device_trial_completed"
ASKED = "candidate.help_requested"
HELPED = "candidate.help_resolved"


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_SYNC_ENABLED = False
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH = 1024
    settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT = 720
    settings.LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS = 1000
    settings.LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS = 300


@pytest.fixture(autouse=True)
def machines_pass_the_check():
    """Here the machines are really checked: this takes the place of the
    fixture of conftest.py that spares the older tests the check."""


def _ms(moment):
    return int(moment.timestamp() * 1000)


def _report(**changes):
    """What the page of a fit machine reports at NOW."""
    report = {
        "screen_width": 1366,
        "screen_height": 768,
        "round_trip_ms": 12,
        "client_time_ms": _ms(NOW),
        "features": dict.fromkeys(REQUIRED_FEATURES, True),
    }
    report.update(changes)
    return report


def _without(feature):
    return {**dict.fromkeys(REQUIRED_FEATURES, True), feature: False}


def _events(world, action):
    return list(ExamEvent.objects.filter(session=world.session, action=action).order_by("sequence"))


def _candidate(world, number="001"):
    return world.attempt(number).candidate


@pytest.fixture
def waiting():
    """An open session; 001 and 002 are signed in (on M12 and M13) and
    wait for the paper."""
    world = World()
    open_session(world.session, actor=world.invigilator)
    for number, machine in (("001", "M12"), ("002", "M13")):
        sign_in_candidate(world.session, number, world.codes[number], workstation=machine)
    return world


@pytest.fixture
def running(waiting):
    release_paper(waiting.session, actor=waiting.invigilator)
    return waiting


# --- R15: the machine is checked ---------------------------------------------------------------


def test_a_fit_machine_passes_and_the_check_is_in_the_log(waiting):
    candidate = _candidate(waiting)

    check = check_device(candidate, _report(), workstation="M12", now=NOW)

    assert (check.passed, check.problems) == (True, ())
    (event,) = _events(waiting, CHECKED)
    assert (event.actor_kind, event.actor_public_id) == ("candidate", candidate.public_id)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert event.workstation == "M12"
    assert event.details == {
        "passed": True,
        "problems": [],
        "screen": [1366, 768],
        "round_trip_ms": 12,
        "clock_skew_seconds": 0,
        "missing_features": [],
    }
    assert verify_event_chain(waiting.session) == []


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"screen_width": 1023}, "screen"),
        ({"screen_height": 719}, "screen"),
        ({"round_trip_ms": 1001}, "connection"),
        ({"client_time_ms": _ms(NOW + datetime.timedelta(seconds=301))}, "clock"),
        ({"client_time_ms": _ms(NOW - datetime.timedelta(seconds=301))}, "clock"),
        *[({"features": _without(feature)}, "browser") for feature in REQUIRED_FEATURES],
    ],
)
def test_a_machine_that_misses_one_condition_fails_for_that_reason(waiting, changes, problem):
    check = check_device(_candidate(waiting), _report(**changes), workstation="M12", now=NOW)

    assert (check.passed, check.problems) == (False, (problem,))
    (event,) = _events(waiting, CHECKED)
    assert (event.details["passed"], event.details["problems"]) == (False, [problem])


@pytest.mark.parametrize(
    "changes",
    [
        {"screen_width": 1024, "screen_height": 720},
        {"round_trip_ms": 1000},
        {"round_trip_ms": 0},
        {"client_time_ms": _ms(NOW + datetime.timedelta(seconds=300))},
        {"client_time_ms": _ms(NOW - datetime.timedelta(seconds=300))},
    ],
)
def test_a_machine_exactly_at_a_limit_passes(waiting, changes):
    assert check_device(_candidate(waiting), _report(**changes), now=NOW).passed is True


def test_every_condition_that_is_missed_is_named_and_measured(waiting):
    report = _report(
        screen_width=800,
        screen_height=600,
        round_trip_ms=2500,
        client_time_ms=_ms(NOW + datetime.timedelta(hours=1)),
        features=_without("fetch"),
    )

    check = check_device(_candidate(waiting), report, now=NOW)

    assert check.problems == ("browser", "screen", "connection", "clock")
    (event,) = _events(waiting, CHECKED)
    assert event.details == {
        "passed": False,
        "problems": ["browser", "screen", "connection", "clock"],
        "screen": [800, 600],
        "round_trip_ms": 2500,
        "clock_skew_seconds": 3600,
        "missing_features": ["fetch"],
    }


def test_the_limits_are_the_ones_of_the_settings(waiting, settings):
    settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH = 1280
    settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT = 800
    settings.LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS = 10
    settings.LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS = 1
    report = _report(client_time_ms=_ms(NOW + datetime.timedelta(seconds=2)))

    check = check_device(_candidate(waiting), report, now=NOW)

    assert check.problems == ("screen", "connection", "clock")


@pytest.mark.parametrize(
    "report",
    [
        None,
        [],
        "fit",
        {},
        {name: value for name, value in _report().items() if name != "round_trip_ms"},
        _report(user_agent="Mozilla/5.0"),
        _report(screen_width="1366"),
        _report(screen_width=1366.0),
        _report(screen_height=True),
        _report(screen_width=-1),
        _report(screen_width=100_001),
        _report(round_trip_ms=-1),
        _report(round_trip_ms=3_600_001),
        _report(client_time_ms=None),
        _report(client_time_ms=-1),
        _report(client_time_ms=10**15),
        _report(features=None),
        _report(features=list(REQUIRED_FEATURES)),
        _report(features={}),
        _report(features={**dict.fromkeys(REQUIRED_FEATURES, True), "webgl": True}),
        _report(features=dict.fromkeys(REQUIRED_FEATURES, 1)),
        _report(features=dict.fromkeys(REQUIRED_FEATURES, "yes")),
    ],
)
def test_a_report_that_is_not_one_is_refused_and_nothing_is_written(waiting, report):
    """The page does not get to write what it likes into the event log."""
    with pytest.raises(ValueError, match="report"):
        check_device(_candidate(waiting), report, now=NOW)

    assert _events(waiting, CHECKED) == []


def test_a_machine_is_checked_before_the_paper_while_it_is_out_and_during_a_pause(waiting):
    candidate = _candidate(waiting)
    assert check_device(candidate, _report(), now=NOW) is not None
    release_paper(waiting.session, actor=waiting.invigilator)
    assert check_device(candidate, _report(), now=NOW) is not None
    pause_attempt(waiting.attempt("001"), actor=waiting.invigilator, reason="Đổi bàn phím")
    assert check_device(candidate, _report(), now=NOW) is not None

    assert len(_events(waiting, CHECKED)) == 3


def test_there_is_nothing_to_check_once_the_attempt_has_ended(running):
    hand_in_attempt(running.attempt("001"))

    assert check_device(_candidate(running), _report(), now=NOW) is None
    assert _events(running, CHECKED) == []


# --- R16: the trial of mouse and keyboard ------------------------------------------------------


def test_a_completed_trial_is_in_the_log_with_the_machine(waiting):
    candidate = _candidate(waiting)

    assert record_device_trial(candidate, workstation="M12") is True

    (event,) = _events(waiting, TRIED)
    assert (event.actor_kind, event.actor_public_id) == ("candidate", candidate.public_id)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert (event.workstation, event.details) == ("M12", {})


def test_the_trial_is_for_before_the_paper_only(running):
    assert record_device_trial(_candidate(running), workstation="M12") is False
    hand_in_attempt(running.attempt("001"))
    assert record_device_trial(_candidate(running), workstation="M12") is False

    assert _events(running, TRIED) == []


# --- R26: asking for help ----------------------------------------------------------------------


def test_a_request_for_help_is_in_the_log_with_the_machine(waiting):
    candidate = _candidate(waiting)

    assert request_help(candidate, workstation="M12") is True

    (event,) = _events(waiting, ASKED)
    assert (event.actor_kind, event.actor_public_id) == ("candidate", candidate.public_id)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert (event.workstation, event.details) == ("M12", {})


def test_asking_again_while_a_request_is_open_adds_nothing(waiting):
    candidate = _candidate(waiting)
    request_help(candidate, workstation="M12")

    assert request_help(candidate, workstation="M12") is False
    # Another candidate's request is their own.
    assert request_help(_candidate(waiting, "002"), workstation="M13") is True

    assert len(_events(waiting, ASKED)) == 2


def test_the_invigilator_closes_a_request_and_the_candidate_can_ask_again(waiting):
    candidate = _candidate(waiting)
    request_help(candidate, workstation="M12")

    resolve_help(candidate, actor=waiting.invigilator)

    (event,) = _events(waiting, HELPED)
    assert (event.actor_kind, event.actor_public_id) == ("account", waiting.invigilator.public_id)
    assert event.role == "exam_invigilator"
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert request_help(candidate, workstation="M12") is True
    assert len(_events(waiting, ASKED)) == 2
    assert verify_event_chain(waiting.session) == []


def test_only_an_invigilator_of_the_session_closes_a_request(waiting):
    candidate = _candidate(waiting)
    request_help(candidate)
    other = World(paper=(waiting.exam_version, waiting.key), teacher=waiting.teacher, suffix="-b")

    for account in (waiting.teacher, waiting.supervisor, other.invigilator):
        with pytest.raises(PermissionDenied):
            resolve_help(candidate, actor=account)

    assert _events(waiting, HELPED) == []


def test_there_is_nothing_to_close_without_an_open_request(waiting):
    candidate = _candidate(waiting)

    with pytest.raises(SessionStateError):
        resolve_help(candidate, actor=waiting.invigilator)
    request_help(candidate)
    resolve_help(candidate, actor=waiting.invigilator)
    with pytest.raises(SessionStateError):
        resolve_help(candidate, actor=waiting.invigilator)

    assert len(_events(waiting, HELPED)) == 1


def test_help_can_be_asked_for_while_working_and_during_a_pause_but_not_after_the_end(running):
    candidate = _candidate(running)
    assert request_help(candidate) is True
    resolve_help(candidate, actor=running.invigilator)
    pause_attempt(running.attempt("002"), actor=running.invigilator, reason="Đổi chuột")
    assert request_help(_candidate(running, "002")) is True

    hand_in_attempt(running.attempt("001"))

    assert request_help(candidate) is None
    assert len(_events(running, ASKED)) == 2


def test_a_request_left_open_can_still_be_closed_after_the_attempt_ended(running):
    candidate = _candidate(running)
    request_help(candidate)
    hand_in_attempt(running.attempt("001"))

    resolve_help(candidate, actor=running.invigilator)

    assert len(_events(running, HELPED)) == 1


# --- the board ---------------------------------------------------------------------------------


def _row(world, number="001"):
    board = session_board(world.session, actor=world.invigilator)
    return next(row for row in board["rows"] if row["candidate_number"] == number)


def _readiness(row):
    return (
        row["device_check"],
        row["device_problems"],
        row["device_trial_at"] is not None,
        row["help_requested_at"] is not None,
    )


def test_the_board_starts_with_nothing_checked_tried_or_asked(waiting):
    assert _readiness(_row(waiting)) == ("", [], False, False)
    assert _readiness(_row(waiting, "003")) == ("", [], False, False)


def test_the_board_shows_the_check_the_trial_and_the_request_of_each_candidate(waiting):
    candidate = _candidate(waiting)
    check_device(candidate, _report(screen_width=800, round_trip_ms=5000), now=NOW)
    assert _readiness(_row(waiting)) == ("failed", ["screen", "connection"], False, False)

    check_device(candidate, _report(), now=NOW)
    record_device_trial(candidate)
    asked = request_help(candidate) and _events(waiting, ASKED)[0]

    row = _row(waiting)
    assert _readiness(row) == ("passed", [], True, True)
    assert row["device_trial_at"] == _events(waiting, TRIED)[0].occurred_at
    assert row["help_requested_at"] == asked.occurred_at
    assert _readiness(_row(waiting, "002")) == ("", [], False, False)


def test_a_closed_request_leaves_the_board(waiting):
    candidate = _candidate(waiting)
    request_help(candidate)
    resolve_help(candidate, actor=waiting.invigilator)

    assert _row(waiting)["help_requested_at"] is None


def test_the_board_speaks_of_the_machine_the_candidate_sits_at_now(waiting):
    candidate = _candidate(waiting)
    check_device(candidate, _report(), workstation="M12", now=NOW)
    record_device_trial(candidate, workstation="M12")
    request_help(candidate, workstation="M12")

    allow_move(candidate, actor=waiting.invigilator, reason="Chuột của M12 hỏng")
    sign_in_candidate(waiting.session, "001", waiting.codes["001"], workstation="M31")

    # The other machine is neither checked nor tried; the request stands.
    assert _readiness(_row(waiting)) == ("", [], False, True)


def test_the_history_of_a_candidate_holds_all_three(waiting):
    candidate = _candidate(waiting)
    check_device(candidate, _report(), workstation="M12", now=NOW)
    record_device_trial(candidate, workstation="M12")
    request_help(candidate, workstation="M12")
    resolve_help(candidate, actor=waiting.invigilator)

    history = candidate_history(waiting.session, candidate, actor=waiting.invigilator)

    assert [entry["action"] for entry in history][-4:] == [CHECKED, TRIED, ASKED, HELPED]


# --- the pages ---------------------------------------------------------------------------------


def _url(name, world):
    return reverse(name, kwargs={"session_public_id": world.session.public_id})


def _post_json(browser, name, world, body=None):
    return browser.post(_url(name, world), json.dumps(body), content_type="application/json")


def _sign_in(browser, world, number="001"):
    response = browser.post(
        _url("exam-check-in", world),
        {"candidate_number": number, "access_code": world.codes[number]},
    )
    assert response.status_code == 303
    return browser


def _fit_report(**changes):
    """A fit machine's report at the moment of the request."""
    return _report(client_time_ms=_ms(timezone.now()), **changes)


def _check(browser, world, **changes):
    return _post_json(browser, "exam-session-device-check", world, _fit_report(**changes))


def _page(browser, world):
    response = browser.get(_url("exam-session", world))
    assert response.status_code == 200
    return response.content.decode()


@pytest.fixture
def world():
    world = World()
    open_session(world.session, actor=world.invigilator)
    return world


@pytest.fixture
def browser(client, world):
    """The browser of M01, signed in as 001; the paper is not out."""
    return _sign_in(client, world)


def _shows_the_check(page):
    return 'id="linuxlab-exam-device-check"' in page


def _shows_the_trial(page):
    return 'id="linuxlab-exam-device-trial"' in page


def _shows_the_paper(page):
    return 'id="linuxlab-exam-paper"' in page


def test_the_page_checks_the_machine_first(browser, world):
    page = _page(browser, world)

    assert _shows_the_check(page)
    assert _url("exam-session-device-check", world) in page
    assert not _shows_the_trial(page)
    assert "<noscript>" in page


def test_a_machine_that_passes_goes_on_to_the_trial_and_then_to_the_paper(browser, world):
    response = _check(browser, world)

    assert response.status_code == 200
    assert response.json() == {"passed": True, "problems": []}
    assert "no-store" in response["Cache-Control"]
    page = _page(browser, world)
    assert not _shows_the_check(page)
    assert _shows_the_trial(page)
    assert _url("exam-session-device-trial", world) in page

    release_paper(world.session, actor=world.invigilator)
    page = _page(browser, world)
    assert _shows_the_paper(page)
    assert not _shows_the_check(page)
    assert not _shows_the_trial(page)


def test_a_machine_that_was_not_checked_is_not_given_the_paper(browser, world):
    release_paper(world.session, actor=world.invigilator)

    page = _page(browser, world)

    assert _shows_the_check(page)
    assert not _shows_the_paper(page)
    assert "Câu hỏi số" not in page
    assert "phương án" not in page


def test_the_paper_is_not_even_handed_to_the_page_of_a_machine_that_was_not_checked(
    browser, world
):
    release_paper(world.session, actor=world.invigilator)

    unchecked = browser.get(_url("exam-session", world))
    assert unchecked.context["needs_check"] is True
    assert "paper" not in unchecked.context
    assert "responses_url" not in unchecked.context

    _check(browser, world)
    assert "paper" in browser.get(_url("exam-session", world)).context


def test_a_machine_that_fails_is_told_why_and_is_not_given_the_paper(browser, world):
    release_paper(world.session, actor=world.invigilator)

    response = _check(browser, world, screen_width=800, screen_height=600, round_trip_ms=2400)

    assert response.status_code == 200
    answer = response.json()
    assert answer["passed"] is False
    assert [problem["code"] for problem in answer["problems"]] == ["screen", "connection"]
    screen, connection = (problem["text"] for problem in answer["problems"])
    assert "800×600" in screen
    assert "1024×720" in screen
    assert "2400" in connection
    assert "1000" in connection
    page = _page(browser, world)
    assert _shows_the_check(page)
    assert not _shows_the_paper(page)
    assert "Câu hỏi số" not in page
    (event,) = _events(world, CHECKED)
    assert (event.workstation, event.details["passed"]) == ("M01", False)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"features": _without("fetch")}, "Trình duyệt"),
        ({"client_time_ms": 0}, "Đồng hồ"),
    ],
)
def test_every_reason_is_said_in_words(browser, world, changes, words):
    response = _post_json(
        browser, "exam-session-device-check", world, {**_fit_report(), **changes}
    )

    (problem,) = response.json()["problems"]
    assert words in problem["text"]


def test_a_machine_that_failed_passes_once_it_is_put_right(browser, world):
    release_paper(world.session, actor=world.invigilator)
    _check(browser, world, screen_width=800)

    assert _check(browser, world).json()["passed"] is True

    assert _shows_the_paper(_page(browser, world))
    assert [event.details["passed"] for event in _events(world, CHECKED)] == [False, True]


def test_a_machine_that_passed_is_not_checked_again(browser, world):
    _check(browser, world)

    again = _check(browser, world, screen_width=800)

    assert again.json() == {"passed": True, "problems": []}
    assert len(_events(world, CHECKED)) == 1


def test_the_check_of_one_machine_does_not_count_for_the_next(
    browser, world, register_machine
):
    release_paper(world.session, actor=world.invigilator)
    _check(browser, world)
    assert _shows_the_paper(_page(browser, world))

    allow_move(_candidate(world), actor=world.invigilator, reason="Máy M01 treo")
    other = _sign_in(register_machine(Client(), "M31"), world)

    assert not _shows_the_paper(_page(other, world))
    _check(other, world)
    assert _shows_the_paper(_page(other, world))
    assert [event.workstation for event in _events(world, CHECKED)] == ["M01", "M31"]


@pytest.mark.parametrize("body", [None, [], {"screen_width": 1366}, "x"])
def test_a_report_that_is_not_one_is_answered_400(browser, world, body):
    response = _post_json(browser, "exam-session-device-check", world, body)

    assert response.status_code == 400
    assert _events(world, CHECKED) == []
    assert _shows_the_check(_page(browser, world))


def test_a_check_after_the_end_is_answered_409(browser, world):
    release_paper(world.session, actor=world.invigilator)
    hand_in_attempt(world.attempt("001"))

    assert _check(browser, world).status_code == 409


def test_the_trial_is_done_once_and_then_leaves_the_page(browser, world):
    _check(browser, world)

    first = _post_json(browser, "exam-session-device-trial", world)
    again = _post_json(browser, "exam-session-device-trial", world)

    assert (first.status_code, first.json()) == (200, {"recorded": True})
    assert again.json() == {"recorded": False}
    (event,) = _events(world, TRIED)
    assert event.workstation == "M01"
    page = _page(browser, world)
    assert not _shows_the_trial(page)
    assert "Em đã hoàn thành bài thử thiết bị" in page


def test_the_trial_is_not_taken_from_a_machine_that_was_not_checked(browser, world):
    response = _post_json(browser, "exam-session-device-trial", world)

    assert response.json() == {"recorded": False}
    assert _events(world, TRIED) == []


def test_the_trial_is_not_on_the_page_of_the_paper_and_not_taken_then(browser, world):
    _check(browser, world)
    release_paper(world.session, actor=world.invigilator)

    response = _post_json(browser, "exam-session-device-trial", world)

    assert response.json() == {"recorded": False}
    assert _events(world, TRIED) == []


def test_the_trial_carries_no_question_of_the_paper(browser, world):
    _check(browser, world)

    page = _page(browser, world)

    assert "Câu hỏi số" not in page
    assert "phương án" not in page
    assert "không tính điểm" in page


def test_the_help_button_is_on_the_page_until_the_attempt_ends(browser, world):
    def has_the_button():
        return 'id="linuxlab-exam-help"' in _page(browser, world)

    assert has_the_button()  # the machine is being checked
    _check(browser, world)
    assert has_the_button()  # waiting
    release_paper(world.session, actor=world.invigilator)
    assert has_the_button()  # at work
    pause_attempt(world.attempt("001"), actor=world.invigilator, reason="Đổi chuột")
    assert has_the_button()  # paused


def test_the_help_button_is_gone_after_the_end(browser, world):
    _check(browser, world)
    release_paper(world.session, actor=world.invigilator)
    hand_in_attempt(world.attempt("001"))

    assert 'id="linuxlab-exam-help"' not in _page(browser, world)
    assert _post_json(browser, "exam-session-help", world).status_code == 409


def test_asking_for_help_is_answered_at_once_and_changes_nothing_of_the_attempt(browser, world):
    _check(browser, world)
    release_paper(world.session, actor=world.invigilator)
    before = world.attempt("001")

    first = _post_json(browser, "exam-session-help", world)
    again = _post_json(browser, "exam-session-help", world)

    assert (first.status_code, first.json()) == (200, {"requested": True})
    assert again.json() == {"requested": True}
    assert "no-store" in first["Cache-Control"]
    (event,) = _events(world, ASKED)
    assert event.workstation == "M01"
    after = world.attempt("001")
    assert (after.state, after.deadline) == (before.state, before.deadline)


def _help_note(browser, world):
    page = _page(browser, world)
    return page.split('id="linuxlab-exam-help-note" role="status">')[1].split("</span>")[0]


def test_the_page_says_that_help_was_asked_for_until_the_request_is_closed(browser, world):
    assert _help_note(browser, world) == ""

    _post_json(browser, "exam-session-help", world)
    assert "Em đã báo cần trợ giúp" in _help_note(browser, world)

    resolve_help(_candidate(world), actor=world.invigilator)
    assert _help_note(browser, world) == ""


# --- the invigilator's screen ------------------------------------------------------------------


@pytest.fixture
def desk(world):
    """The invigilator's browser, signed in."""
    code = issue_staff_code(world.session, world.invigilator, actor=world.teacher)
    desk = Client()
    response = desk.post(
        _url("exam-staff-sign-in", world),
        {"account": str(world.invigilator.public_id), "access_code": code},
    )
    assert response.status_code == 303
    return desk


def _board(desk, world):
    response = desk.get(_url("exam-invigilate-board", world))
    assert response.status_code == 200
    return " ".join(response.content.decode().split())


def _board_row(desk, world, name="Nguyễn Văn Thử"):
    (row,) = [row for row in _board(desk, world).split("<tr>") if name in row]
    return row


def test_the_screen_shows_the_result_of_the_check_and_of_the_trial(browser, world, desk):
    assert "Chưa kiểm tra" in _board_row(desk, world)

    _check(browser, world, screen_width=800, screen_height=600)
    row = _board_row(desk, world)
    assert "Không đạt" in row
    assert "màn hình" in row

    _check(browser, world)
    row = _board_row(desk, world)
    assert "Đạt" in row
    assert "Không đạt" not in row
    assert "Đã thử xong" not in row

    _post_json(browser, "exam-session-device-trial", world)
    assert "Đã thử xong" in _board_row(desk, world)
    # 002 has not signed in: nothing to say about a machine.
    other = _board_row(desk, world, "Trần Thị Nghiệm")
    assert "Chưa kiểm tra" not in other
    assert "Đã thử xong" not in other


def test_a_request_for_help_is_on_the_screen_at_the_next_look(browser, world, desk):
    assert "Cần trợ giúp" not in _board(desk, world)

    _post_json(browser, "exam-session-help", world)

    assert "Cần trợ giúp" in _board_row(desk, world)
    assert "Cần trợ giúp" not in _board_row(desk, world, "Trần Thị Nghiệm")


def test_the_invigilator_closes_the_request_from_the_screen(browser, world, desk):
    _post_json(browser, "exam-session-help", world)

    response = desk.post(
        _url("exam-invigilate-command", world), {"command": "resolve_help", "candidate": "001"}
    )

    assert response.status_code == 303
    assert "Cần trợ giúp" not in _board(desk, world)
    (event,) = _events(world, HELPED)
    assert event.actor_public_id == world.invigilator.public_id
    assert 'role="alert"' not in desk.get(_url("exam-invigilate", world)).content.decode()


def test_closing_a_request_that_is_not_open_says_so_and_changes_nothing(world, desk, browser):
    desk.post(
        _url("exam-invigilate-command", world), {"command": "resolve_help", "candidate": "001"}
    )

    screen = desk.get(_url("exam-invigilate", world)).content.decode()
    assert 'role="alert">Thí sinh này không có yêu cầu trợ giúp nào đang chờ.' in screen
    assert _events(world, HELPED) == []


def test_the_history_page_says_all_three_in_words(browser, world, desk):
    _check(browser, world, screen_width=800, screen_height=600)
    _check(browser, world)
    _post_json(browser, "exam-session-device-trial", world)
    _post_json(browser, "exam-session-help", world)
    desk.post(
        _url("exam-invigilate-command", world), {"command": "resolve_help", "candidate": "001"}
    )
    url = reverse(
        "exam-invigilate-history",
        kwargs={
            "session_public_id": world.session.public_id,
            "candidate_public_id": _candidate(world).public_id,
        },
    )

    page = desk.get(url).content.decode()

    for words in (
        "Kiểm tra máy",
        "không đạt: màn hình",
        "đạt",
        "Hoàn thành bài thử thiết bị",
        "Yêu cầu trợ giúp",
        "Đã trợ giúp",
    ):
        assert words in page


# --- who may ask ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["exam-session-device-check", "exam-session-device-trial", "exam-session-help"]
)
def test_only_a_signed_in_candidate_on_a_node_is_heard(name, world, client, settings):
    assert _post_json(client, name, world, _fit_report()).status_code == 403
    _sign_in(client, world)
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    assert _post_json(client, name, world, _fit_report()).status_code == 403

    assert ExamEvent.objects.filter(action__in=(CHECKED, TRIED, ASKED)).count() == 0


@pytest.mark.parametrize(
    ("name", "request_kind"),
    [
        ("exam-session-device-check", "device_check"),
        ("exam-session-device-trial", "device_trial"),
        ("exam-session-help", "help"),
    ],
)
def test_the_machine_that_was_left_is_refused_and_that_is_recorded(
    name, request_kind, browser, world, register_machine
):
    allow_move(_candidate(world), actor=world.invigilator, reason="Máy M01 treo")
    _sign_in(register_machine(Client(), "M31"), world)

    response = _post_json(browser, name, world, _fit_report())

    assert response.status_code == 403
    (refused,) = _events(world, "client.revoked_request_refused")
    assert (refused.workstation, refused.details) == ("M01", {"request": request_kind})
    assert ExamEvent.objects.filter(action__in=(CHECKED, TRIED, ASKED)).count() == 0


def test_nothing_is_heard_once_the_session_is_closed(browser, world):
    _check(browser, world)
    release_paper(world.session, actor=world.invigilator)
    hand_in_attempt(world.attempt("001"))
    close_session(world.session, actor=world.invigilator)

    assert _post_json(browser, "exam-session-help", world).status_code == 403
