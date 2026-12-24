"""ADR-020 points 4 and 5 (Phase 2; the debt left open by backlog E13):
every session has a purpose -- `mock` or `graded` -- and a protection
level -- `supervised` or `kiosk` -- set when it is planned and stored
with it, and the software refuses a graded session at the supervised
level.

The kiosk level needs the credential of the workstation exam-mode
profile (ADR-020 point 6, backlog E19). Until that exists no session can
be planned at it, so a graded session cannot be planned or opened at all
(Owner decision 1 of ADR-020).
"""

import pytest

from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.conditions import (
    AVAILABLE_PROTECTION_LEVELS,
    SessionConditionsError,
    conditions_problem,
)
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.models import ExamEvent, ExamSession
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.exam.tests._dossier_world import ROSTER, make_paper, make_teacher
from linuxlab.identity.models import Account, LearningContext, RoleAssignment

pytestmark = pytest.mark.django_db

Purpose = ExamSession.Purpose
Level = ExamSession.ProtectionLevel


@pytest.fixture
def exam_version():
    return make_paper()[0]


@pytest.fixture
def teacher():
    return make_teacher()


@pytest.fixture(autouse=True)
def any_paper(monkeypatch):
    """These tests are about the conditions alone. That a graded session
    also needs an approved paper is tested in test_paper_review.py."""
    monkeypatch.setattr("linuxlab.exam.sessions.paper_problem", lambda *args: None)


def _plan(exam_version, teacher, **conditions):
    return create_exam_session(
        exam_version=exam_version, name="Ca sáng 10A1", actor=teacher, **conditions
    )


# --- the rule ----------------------------------------------------------------------------------


def test_the_two_purposes_and_the_two_levels_are_the_ones_of_the_adr():
    assert set(Purpose.values) == {"mock", "graded"}
    assert set(Level.values) == {"supervised", "kiosk"}


def test_a_mock_session_at_the_supervised_level_is_allowed():
    assert conditions_problem("mock", "supervised") is None


def test_a_graded_session_is_refused_at_the_supervised_level_and_the_rule_says_why():
    problem = conditions_problem("graded", "supervised")

    assert "graded" in problem
    assert "supervised" in problem
    assert "ADR-020" in problem


@pytest.mark.parametrize("purpose", ["mock", "graded"])
def test_the_kiosk_level_is_not_available_before_the_exam_mode_profile_exists(purpose):
    assert AVAILABLE_PROTECTION_LEVELS == {"supervised"}
    problem = conditions_problem(purpose, "kiosk")

    assert "kiosk" in problem
    assert "E19" in problem


@pytest.mark.parametrize(
    ("purpose", "level", "named"),
    [
        ("", "supervised", "purpose"),
        ("exam", "supervised", "purpose"),
        (None, "supervised", "purpose"),
        (1, "supervised", "purpose"),
        ("MOCK", "supervised", "purpose"),
        ("mock", "", "protection level"),
        ("mock", "locked", "protection level"),
        ("mock", None, "protection level"),
        ("mock", ["supervised"], "protection level"),
    ],
)
def test_a_value_that_is_not_one_of_the_adr_is_refused(purpose, level, named):
    assert named in conditions_problem(purpose, level)


# --- planning ---------------------------------------------------------------------------------


def test_a_session_is_a_mock_at_the_supervised_level_unless_planned_otherwise(
    exam_version, teacher
):
    session = _plan(exam_version, teacher)

    stored = ExamSession.objects.get(pk=session.pk)
    assert (stored.purpose, stored.protection_level) == ("mock", "supervised")


def test_the_conditions_named_when_planning_are_stored_with_the_session(exam_version, teacher):
    session = _plan(exam_version, teacher, purpose="mock", protection_level="supervised")

    stored = ExamSession.objects.get(pk=session.pk)
    assert (stored.purpose, stored.protection_level) == ("mock", "supervised")


def test_the_conditions_are_in_the_log_from_its_first_event(exam_version, teacher):
    session = _plan(exam_version, teacher)

    created = ExamEvent.objects.get(session=session, sequence=1)
    assert created.action == "session.created"
    assert created.details["purpose"] == "mock"
    assert created.details["protection_level"] == "supervised"
    assert verify_event_chain(session) == []


@pytest.mark.parametrize(
    "conditions",
    [
        {"purpose": "graded"},
        {"purpose": "graded", "protection_level": "supervised"},
        {"purpose": "graded", "protection_level": "kiosk"},
        {"protection_level": "kiosk"},
        {"purpose": "practice"},
        {"protection_level": "none"},
        {"purpose": None},
        {"protection_level": None},
    ],
)
def test_a_session_under_refused_conditions_is_not_planned_and_leaves_nothing(
    exam_version, teacher, conditions
):
    with pytest.raises(SessionConditionsError):
        _plan(exam_version, teacher, **conditions)

    assert not ExamSession.objects.exists()
    assert not ExamEvent.objects.exists()
    assert not LearningContext.objects.filter(kind="exam_session").exists()
    assert not RoleAssignment.objects.filter(context__isnull=False).exists()


def test_planning_a_graded_session_says_that_it_waits_for_the_kiosk_level(exam_version, teacher):
    with pytest.raises(SessionConditionsError, match="ADR-020 point 5"):
        _plan(exam_version, teacher, purpose="graded")


# --- the day the kiosk level exists ---------------------------------------------------------------


@pytest.fixture
def kiosk_exists(monkeypatch):
    """The exam-mode profile of backlog E19 does not exist. These tests
    pretend it does, for one reason: while a mock at the supervised level
    is the only pair accepted, a value that is stored cannot be told from
    a default."""
    monkeypatch.setattr(
        "linuxlab.exam.conditions.AVAILABLE_PROTECTION_LEVELS",
        frozenset({"supervised", "kiosk"}),
    )


@pytest.mark.parametrize(("purpose", "level"), [("graded", "kiosk"), ("mock", "kiosk")])
def test_the_purpose_and_the_level_given_are_the_ones_stored_and_recorded(
    exam_version, teacher, kiosk_exists, purpose, level
):
    session = _plan(exam_version, teacher, purpose=purpose, protection_level=level)

    stored = ExamSession.objects.get(pk=session.pk)
    assert (stored.purpose, stored.protection_level) == (purpose, level)
    created = ExamEvent.objects.get(session=session, sequence=1)
    assert (created.details["purpose"], created.details["protection_level"]) == (purpose, level)


def test_even_then_a_graded_session_is_refused_at_the_supervised_level(
    exam_version, teacher, kiosk_exists
):
    with pytest.raises(SessionConditionsError, match="ADR-020 point 5"):
        _plan(exam_version, teacher, purpose="graded", protection_level="supervised")

    assert not ExamSession.objects.exists()


# --- opening ----------------------------------------------------------------------------------


@pytest.fixture
def ready(exam_version, teacher):
    """A planned session that could be opened: roster, invigilator, codes."""
    session = _plan(exam_version, teacher)
    invigilator = Account.objects.create_user(username="giam-thi")
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, RoleAssignment.Role.EXAM_INVIGILATOR, actor=teacher)
    issue_access_codes(session, actor=teacher)
    return session, invigilator


@pytest.mark.parametrize(
    ("purpose", "level"),
    [("graded", "supervised"), ("graded", "kiosk"), ("mock", "kiosk"), ("mock", "none")],
)
def test_a_session_whose_stored_conditions_are_refused_does_not_open(ready, purpose, level):
    # The guard of ADR-020 point 5 is at the opening itself: it holds
    # even for a session row that did not come through planning.
    session, invigilator = ready
    ExamSession.objects.filter(pk=session.pk).update(purpose=purpose, protection_level=level)
    events_before = ExamEvent.objects.filter(session=session).count()

    with pytest.raises(SessionConditionsError):
        open_session(session, actor=invigilator)

    stored = ExamSession.objects.get(pk=session.pk)
    assert stored.state == ExamSession.State.PLANNED
    assert stored.opened_at is None
    assert ExamEvent.objects.filter(session=session).count() == events_before


def test_the_guard_reads_the_stored_session_not_the_object_in_hand(ready):
    session, invigilator = ready
    ExamSession.objects.filter(pk=session.pk).update(purpose="graded")
    assert session.purpose == "mock"

    with pytest.raises(SessionConditionsError):
        open_session(session, actor=invigilator)


def test_a_mock_session_at_the_supervised_level_opens_and_keeps_its_conditions(ready):
    session, invigilator = ready

    opened = open_session(session, actor=invigilator)

    assert opened.state == ExamSession.State.OPEN
    stored = ExamSession.objects.get(pk=session.pk)
    assert (stored.purpose, stored.protection_level) == ("mock", "supervised")
