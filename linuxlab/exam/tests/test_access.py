"""Phase 2 backlog E5 (ADR-018 point 2; requirement R11): a candidate signs
in to a session with the session's own credential -- the exam number and
an access code that is worth nothing in another session, before the
session is opened, or after it is closed.
"""

import datetime
import re

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import (
    ACCESS_CODE_ALPHABET,
    SignInRefused,
    issue_access_codes,
    reissue_access_code,
    sign_in_candidate,
)
from linuxlab.exam.models import ExamCandidate, ExamEvent, ExamSession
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
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
ROSTER = "candidate_number,display_name\n001,Nguyễn Văn An\n002,Trần Thị Bình\n003,Lê Văn Cường\n"


@pytest.fixture(autouse=True)
def fast_hasher(settings):
    """Hashing with the production hasher takes a noticeable part of a
    second per code; one test below uses the real one on purpose."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def exam_version():
    registry = QuestionRegistry()
    registry.register(SingleChoiceProvider())
    for level in QUESTION_LEVELS:
        version = create_question_version(
            create_question(name="q"),
            "single_choice",
            {"prompt": "?", "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}]},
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


def _planned(exam_version, teacher, invigilator, name="Ca sáng 10A1"):
    session = create_exam_session(exam_version=exam_version, name=name, actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    return session


@pytest.fixture
def session(exam_version, teacher, invigilator):
    return _planned(exam_version, teacher, invigilator)


@pytest.fixture
def codes(session, teacher):
    """candidate number -> plain access code, as printed on the slips."""
    return {candidate.candidate_number: code for candidate, code in issue_access_codes(session, actor=teacher)}


@pytest.fixture
def open_codes(session, codes, invigilator):
    open_session(session, actor=invigilator)
    return codes


def _actions(session):
    return list(ExamEvent.objects.filter(session=session).order_by("sequence").values_list("action", flat=True))


def _last_event(session):
    return ExamEvent.objects.filter(session=session).order_by("-sequence").first()


def _refusal(session, number, code):
    with pytest.raises(SignInRefused) as refused:
        sign_in_candidate(session, number, code)
    return refused.value.reason


# --- access codes -------------------------------------------------------------------


def test_each_candidate_gets_a_code_shown_once_and_only_its_hash_is_kept(session, teacher):
    issued = issue_access_codes(session, actor=teacher)

    assert [candidate.candidate_number for candidate, _ in issued] == ["001", "002", "003"]
    plain = [code for _, code in issued]
    assert len(set(plain)) == 3
    for code in plain:
        assert re.fullmatch(f"[{ACCESS_CODE_ALPHABET}]{{8}}", code)
    for candidate, code in issued:
        stored = ExamCandidate.objects.get(pk=candidate.pk).access_code_hash
        assert stored
        assert code not in stored
    event = _last_event(session)
    assert (event.action, event.actor_public_id, event.role) == (
        "access_codes.issued",
        teacher.public_id,
        "instructor",
    )
    assert event.details == {"candidates": 3}
    for code in plain:
        assert code not in str(event.details) + event.reason


def test_the_alphabet_has_no_look_alike_characters():
    assert not set("IL1O0") & set(ACCESS_CODE_ALPHABET)
    assert len(set(ACCESS_CODE_ALPHABET)) == len(ACCESS_CODE_ALPHABET) == 31


def test_codes_are_hashed_with_the_password_hasher(session, teacher, settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]

    candidate, _ = issue_access_codes(session, actor=teacher)[0]

    assert ExamCandidate.objects.get(pk=candidate.pk).access_code_hash.startswith("pbkdf2_sha256$")


def test_issuing_codes_freezes_the_roster(session, teacher, codes):
    with pytest.raises(SessionStateError, match="roster"):
        import_roster(session, "candidate_number,display_name\n004,Mới\n", actor=teacher)
    # The codes were shown once; a full second issue is refused.
    with pytest.raises(SessionStateError, match="already"):
        issue_access_codes(session, actor=teacher)

    assert ExamCandidate.objects.filter(session=session).count() == 3


def test_codes_are_issued_by_the_teacher_of_the_session_for_a_non_empty_roster(
    exam_version, session, teacher, invigilator
):
    with pytest.raises(PermissionDenied):
        issue_access_codes(session, actor=invigilator)
    empty = create_exam_session(exam_version=exam_version, name="Ca trống", actor=teacher)
    with pytest.raises(SessionStateError, match="roster"):
        issue_access_codes(empty, actor=teacher)

    assert not ExamCandidate.objects.exclude(access_code_hash="").exists()


# --- the session's window -------------------------------------------------------------


def test_the_invigilator_opens_and_closes_the_session(session, codes, invigilator):
    assert ExamSession.objects.get(pk=session.pk).state == "planned"

    open_session(session, actor=invigilator)
    opened = ExamSession.objects.get(pk=session.pk)
    assert (opened.state, opened.closed_at) == ("open", None)
    assert opened.opened_at is not None

    close_session(session, actor=invigilator)
    closed = ExamSession.objects.get(pk=session.pk)
    assert closed.state == "closed"
    assert closed.closed_at >= closed.opened_at

    assert _actions(session)[-2:] == ["session.opened", "session.closed"]
    event = _last_event(session)
    assert (event.actor_public_id, event.role) == (invigilator.public_id, "exam_invigilator")
    assert (event.target_kind, event.target_public_id) == ("session", session.public_id)


def test_a_session_moves_forward_only(session, codes, invigilator):
    with pytest.raises(SessionStateError):
        close_session(session, actor=invigilator)
    open_session(session, actor=invigilator)
    with pytest.raises(SessionStateError):
        open_session(session, actor=invigilator)
    close_session(session, actor=invigilator)
    with pytest.raises(SessionStateError):
        open_session(session, actor=invigilator)
    with pytest.raises(SessionStateError):
        close_session(session, actor=invigilator)

    assert _actions(session).count("session.opened") == 1
    assert _actions(session).count("session.closed") == 1


def test_a_session_without_access_codes_cannot_be_opened(session, invigilator):
    with pytest.raises(SessionStateError, match="access codes"):
        open_session(session, actor=invigilator)

    assert ExamSession.objects.get(pk=session.pk).state == "planned"


def test_only_the_invigilator_of_the_session_opens_and_closes_it(
    exam_version, session, codes, teacher, invigilator
):
    other = _planned(exam_version, teacher, Account.objects.create_user(username="gt-khac"), "Ca B")
    issue_access_codes(other, actor=teacher)

    with pytest.raises(PermissionDenied):
        open_session(session, actor=teacher)
    with pytest.raises(PermissionDenied):
        open_session(other, actor=invigilator)
    open_session(session, actor=invigilator)
    with pytest.raises(PermissionDenied):
        close_session(session, actor=teacher)

    assert ExamSession.objects.get(pk=session.pk).state == "open"
    assert ExamSession.objects.get(pk=other.pk).state == "planned"


def test_the_roster_and_the_codes_cannot_change_once_the_session_is_open(session, open_codes, teacher):
    with pytest.raises(SessionStateError):
        import_roster(session, "candidate_number,display_name\n004,Mới\n", actor=teacher)
    with pytest.raises(SessionStateError):
        issue_access_codes(session, actor=teacher)


# --- R11: signing in -------------------------------------------------------------------


def test_a_candidate_signs_in_with_the_exam_number_and_the_code_of_the_session(session, open_codes):
    candidate = sign_in_candidate(session, "001", open_codes["001"], workstation="may-07")

    assert candidate.pk == get_candidate(session, "001").pk
    event = _last_event(session)
    assert event.action == "candidate.signed_in"
    assert (event.actor_kind, event.actor_public_id) == ("candidate", candidate.public_id)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert event.workstation == "may-07"


def test_the_number_and_the_code_may_be_typed_in_lower_case_with_spaces_around(session, open_codes):
    candidate = sign_in_candidate(session, " 002 ", f" {open_codes['002'].lower()} ")

    assert candidate.candidate_number == "002"


def test_a_wrong_code_an_unknown_number_and_someone_elses_code_get_the_same_refusal(session, open_codes):
    before = len(_actions(session))

    assert _refusal(session, "001", "AAAAAAAA") == "invalid"
    assert _refusal(session, "999", open_codes["001"]) == "invalid"
    assert _refusal(session, "001", open_codes["002"]) == "invalid"
    assert _refusal(session, "001", "") == "invalid"
    assert _refusal(session, "", "") == "invalid"
    assert _refusal(session, None, None) == "invalid"

    assert len(_actions(session)) == before


def test_a_code_is_worth_nothing_in_another_session(exam_version, session, open_codes, teacher, invigilator):
    other = _planned(exam_version, teacher, invigilator, "Ca chiều 10A2")
    issue_access_codes(other, actor=teacher)
    open_session(other, actor=invigilator)

    assert _refusal(other, "001", open_codes["001"]) == "invalid"
    assert sign_in_candidate(session, "001", open_codes["001"]).session_id == session.pk


def test_nobody_signs_in_before_the_session_is_opened(session, codes):
    assert _refusal(session, "001", codes["001"]) == "not_open"
    assert _refusal(session, "001", "AAAAAAAA") == "not_open"

    assert "candidate.signed_in" not in _actions(session)
    assert get_candidate(session, "001").failed_sign_ins == 0


def test_nobody_signs_in_after_the_session_is_closed(session, open_codes, invigilator):
    sign_in_candidate(session, "001", open_codes["001"])
    close_session(session, actor=invigilator)

    assert _refusal(session, "001", open_codes["001"]) == "not_open"
    assert _refusal(session, "002", open_codes["002"]) == "not_open"
    assert _actions(session)[-1] == "session.closed"


# --- guessing is throttled ---------------------------------------------------------------


def test_repeated_wrong_codes_lock_the_candidate_for_a_while_and_are_recorded(session, open_codes, settings):
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 3
    settings.LINUXLAB_EXAM_SIGN_IN_LOCK_SECONDS = 120

    assert _refusal(session, "001", "AAAAAAAA") == "invalid"
    assert _refusal(session, "001", "BBBBBBBB") == "invalid"
    assert "candidate.sign_in_locked" not in _actions(session)
    assert _refusal(session, "001", "CCCCCCCC") == "locked"

    candidate = get_candidate(session, "001")
    remaining = candidate.locked_until - timezone.now()
    assert datetime.timedelta(seconds=100) < remaining <= datetime.timedelta(seconds=120)
    event = _last_event(session)
    assert event.action == "candidate.sign_in_locked"
    assert (event.actor_kind, event.actor_public_id) == ("system", None)
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert event.details == {"failures": 3, "lock_seconds": 120}
    # While locked even the right code is refused, and nothing more is recorded.
    assert _refusal(session, "001", open_codes["001"]) == "locked"
    assert _actions(session).count("candidate.sign_in_locked") == 1
    # Another candidate is not affected.
    assert sign_in_candidate(session, "002", open_codes["002"]).candidate_number == "002"


def test_the_lock_ends_by_itself(session, open_codes, settings):
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 2
    for _ in range(2):
        _refusal(session, "001", "AAAAAAAA")
    candidate = get_candidate(session, "001")
    ExamCandidate.objects.filter(pk=candidate.pk).update(
        locked_until=timezone.now() - datetime.timedelta(seconds=1)
    )

    assert sign_in_candidate(session, "001", open_codes["001"]).pk == candidate.pk
    after = get_candidate(session, "001")
    assert (after.failed_sign_ins, after.locked_until) == (0, None)


def test_a_successful_sign_in_clears_earlier_failures(session, open_codes, settings):
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 3
    _refusal(session, "001", "AAAAAAAA")
    _refusal(session, "001", "BBBBBBBB")
    assert get_candidate(session, "001").failed_sign_ins == 2

    sign_in_candidate(session, "001", open_codes["001"])

    assert get_candidate(session, "001").failed_sign_ins == 0
    assert _refusal(session, "001", "CCCCCCCC") == "invalid"


# --- a lost slip ----------------------------------------------------------------------------


def test_the_invigilator_reissues_a_code_for_a_lost_slip(session, open_codes, invigilator, settings):
    settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES = 2
    for _ in range(2):
        _refusal(session, "001", "AAAAAAAA")
    candidate = get_candidate(session, "001")

    new_code = reissue_access_code(session, candidate, actor=invigilator, reason="Mất phiếu dự thi")

    assert re.fullmatch(f"[{ACCESS_CODE_ALPHABET}]{{8}}", new_code)
    assert new_code != open_codes["001"]
    event = _last_event(session)
    assert event.action == "access_code.reissued"
    assert (event.actor_public_id, event.role) == (invigilator.public_id, "exam_invigilator")
    assert (event.target_kind, event.target_public_id) == ("candidate", candidate.public_id)
    assert event.reason == "Mất phiếu dự thi"
    assert new_code not in str(event.details) + event.reason
    # The new code works at once -- the lock is lifted -- and the old one is dead.
    assert sign_in_candidate(session, "001", new_code).pk == candidate.pk
    assert _refusal(session, "001", open_codes["001"]) == "invalid"


def test_reissuing_needs_the_invigilator_of_the_session_a_reason_and_a_live_session(
    exam_version, session, open_codes, teacher, invigilator
):
    candidate = get_candidate(session, "001")
    other = _planned(exam_version, teacher, invigilator, "Ca B")
    stranger = get_candidate(other, "001")
    before = ExamCandidate.objects.get(pk=candidate.pk).access_code_hash

    with pytest.raises(PermissionDenied):
        reissue_access_code(session, candidate, actor=teacher, reason="Mất phiếu")
    for reason in ("", "   ", None):
        with pytest.raises(ValueError, match="reason"):
            reissue_access_code(session, candidate, actor=invigilator, reason=reason)
    with pytest.raises(ValueError, match="another session"):
        reissue_access_code(session, stranger, actor=invigilator, reason="Mất phiếu")
    # Codes of a session that has none yet are issued, not reissued.
    with pytest.raises(SessionStateError):
        reissue_access_code(other, stranger, actor=invigilator, reason="Mất phiếu")
    close_session(session, actor=invigilator)
    with pytest.raises(SessionStateError):
        reissue_access_code(session, candidate, actor=invigilator, reason="Mất phiếu")

    assert ExamCandidate.objects.get(pk=candidate.pk).access_code_hash == before
    assert "access_code.reissued" not in _actions(session)
