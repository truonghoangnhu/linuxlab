"""Phase 2 backlog E3, exam half (ADR-017 point 1; ADR-018 points 1 and 4;
requirements R08, R09, R10): an exam session with its roster of candidates
read from a file, and the staff assigned to that session only.

Signing in (E5), the event log (E4) and the session's states (E7) are
later tasks.
"""

import uuid

import pytest
from django.core.exceptions import ObjectDoesNotExist

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.models import ExamCandidate, ExamSession
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    EXAM_SESSION_CONTEXT_KIND,
    RosterError,
    assign_session_staff,
    create_exam_session,
    get_candidate,
    get_exam_session,
    import_roster,
    session_allows,
)
from linuxlab.identity.models import Account, Learner, LearningContext, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
HEADER = "candidate_number,display_name,group_label,external_ref"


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


def _teacher():
    """The teacher who plans every session in these tests: allowed to plan
    exams (a global Instructor), and so the teacher of each session they
    create."""
    account, created = Account.objects.get_or_create(username="giao-vien")
    if created:
        assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


def _session(exam_version, name="Ca sáng 10A1"):
    return create_exam_session(exam_version=exam_version, name=name, actor=_teacher())


def _import(session, data):
    return import_roster(session, data, actor=_teacher())


def _assign(session, account, role):
    return assign_session_staff(session, account, role, actor=_teacher())


def _roster(count, start=1, group="10A1"):
    rows = [f"{number:03d},Học sinh {number},{group},HS{number:05d}" for number in range(start, start + count)]
    return "\n".join([HEADER, *rows]) + "\n"


def _staff(username):
    return Account.objects.create_user(username=username)


# --- R09: the session -------------------------------------------------------------


def test_a_session_uses_one_exact_exam_version_and_has_its_own_context(exam_version):
    session = _session(exam_version, name="  Ca sáng 10A1  ")

    stored = ExamSession.objects.get(pk=session.pk)
    assert isinstance(stored.public_id, uuid.UUID)
    assert stored.name == "Ca sáng 10A1"
    assert stored.exam_version_id == exam_version.pk
    context = LearningContext.objects.get(pk=stored.context_id)
    assert context.kind == EXAM_SESSION_CONTEXT_KIND == "exam_session"
    assert context.name == "Ca sáng 10A1"


def test_a_session_is_found_by_its_public_id_or_not_at_all(exam_version):
    session = _session(exam_version)

    assert get_exam_session(session.public_id).pk == session.pk
    assert get_exam_session(str(session.public_id)).pk == session.pk
    assert get_exam_session(uuid.uuid4()) is None
    assert get_exam_session("ca-sang") is None
    assert get_exam_session(None) is None


def test_two_sessions_of_one_exam_version_have_separate_contexts(exam_version):
    first = _session(exam_version, "Ca A")
    second = _session(exam_version, "Ca B")

    assert first.public_id != second.public_id
    assert first.context_id != second.context_id


@pytest.mark.parametrize("name", ["", "   ", "x" * 256, None, 3])
def test_a_session_needs_a_name(exam_version, name):
    with pytest.raises(ValueError, match="name"):
        create_exam_session(exam_version=exam_version, name=name, actor=_teacher())

    assert not ExamSession.objects.exists()
    assert not LearningContext.objects.exists()


# --- R09: the roster comes from a file ---------------------------------------------


def test_a_group_of_45_candidates_is_read_from_a_roster_file(exam_version):
    session = _session(exam_version)

    created = _import(session, _roster(45))

    assert len(created) == 45
    assert ExamCandidate.objects.filter(session=session).count() == 45
    first = get_candidate(session, "001")
    assert isinstance(first.public_id, uuid.UUID)
    assert (first.display_name, first.group_label, first.external_ref) == (
        "Học sinh 1",
        "10A1",
        "HS00001",
    )
    assert len({candidate.public_id for candidate in created}) == 45


def test_a_candidate_who_is_not_on_the_roster_is_not_found(exam_version):
    session = _session(exam_version, "Ca A")
    other = _session(exam_version, "Ca B")
    _import(session, _roster(45))
    _import(other, _roster(1, start=99))

    with pytest.raises(ObjectDoesNotExist):
        get_candidate(session, "046")
    # On another session's roster is not on this one's.
    with pytest.raises(ObjectDoesNotExist):
        get_candidate(session, "099")
    assert get_candidate(other, "099").session_id == other.pk


def test_the_same_number_in_two_sessions_is_two_candidates(exam_version):
    first = _session(exam_version, "Ca A")
    second = _session(exam_version, "Ca B")
    _import(first, _roster(1))
    _import(second, _roster(1))

    assert get_candidate(first, "001").public_id != get_candidate(second, "001").public_id


def test_a_roster_candidate_is_neither_an_account_nor_a_learner(exam_version):
    session = _session(exam_version)

    _import(session, _roster(45))

    # The only account is the teacher who imported the file.
    assert list(Account.objects.values_list("username", flat=True)) == ["giao-vien"]
    assert not Learner.objects.exists()


def test_optional_columns_may_be_left_out_or_empty(exam_version):
    session = _session(exam_version)

    _import(session, "candidate_number,display_name\n001,Nguyễn Văn An\n")
    _import(session, f"{HEADER}\n002,Trần Thị Bình,,\n")

    assert (get_candidate(session, "001").group_label, get_candidate(session, "001").external_ref) == ("", "")
    assert (get_candidate(session, "002").group_label, get_candidate(session, "002").external_ref) == ("", "")


def test_a_file_saved_by_a_spreadsheet_is_accepted(exam_version):
    """UTF-8 bytes with a byte-order mark, CRLF line ends, padded cells,
    a blank line, lower-case letters in the number."""
    session = _session(exam_version)
    data = ("﻿" + HEADER + "\r\n a-01 , Nguyễn Văn An , 10A1 , \r\n\r\nA-02,Trần Thị Bình,10A1,HS2\r\n").encode()

    _import(session, data)

    assert get_candidate(session, "A-01").display_name == "Nguyễn Văn An"
    assert get_candidate(session, "a-02").external_ref == "HS2"


def test_a_second_file_adds_to_the_roster(exam_version):
    session = _session(exam_version)

    _import(session, _roster(20))
    _import(session, _roster(25, start=21))

    assert ExamCandidate.objects.filter(session=session).count() == 45


def _refused(session, text):
    before = ExamCandidate.objects.count()
    with pytest.raises(RosterError) as refused:
        _import(session, text)
    # All or nothing.
    assert ExamCandidate.objects.count() == before
    return refused.value


def test_a_bad_file_is_refused_whole_with_every_problem_and_its_line(exam_version):
    session = _session(exam_version)
    lines = [
        HEADER,
        "001,Nguyễn Văn An,10A1,",
        ",Thiếu số báo danh,10A1,",
        "003,,10A1,",
        "0 04,Số có dấu cách,10A1,",
        "001,Trùng số,10A1,",
        "006,Thừa cột,10A1,,x",
        "007,Thiếu cột",
    ]
    text = "\n".join(lines)

    error = _refused(session, text)

    assert [line for line, _ in error.errors] == [3, 4, 5, 6, 7]
    messages = dict(error.errors)
    assert "candidate_number" in messages[3]
    assert "display_name" in messages[4]
    assert "candidate_number" in messages[5]
    assert "more than once" in messages[6]
    assert "too many" in messages[7]
    assert "line 3" in str(error)


def test_a_short_row_is_accepted_when_only_optional_cells_are_missing(exam_version):
    session = _session(exam_version)

    _import(session, f"{HEADER}\n007,Thiếu cột\n")

    assert get_candidate(session, "007").group_label == ""


def test_a_number_already_on_the_roster_is_refused(exam_version):
    session = _session(exam_version)
    _import(session, _roster(3))

    error = _refused(session, f"{HEADER}\n004,Mới,10A1,\n002,Đã có,10A1,\n")

    assert error.errors == [(3, "candidate_number 002 is already on this session's roster")]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "empty"),
        (HEADER + "\n", "no candidates"),
        ("display_name,group_label\nAn,10A1\n", "candidate_number"),
        ("candidate_number,group_label\n001,10A1\n", "display_name"),
        # Only the listed fields are personal data a roster may hold (ADR-018).
        (HEADER + ",date_of_birth\n001,An,10A1,,2010-01-01\n", "date_of_birth"),
        ("candidate_number,display_name,display_name\n001,An,An\n", "more than once"),
        (b"\xff\xfe\x00\x00", "UTF-8"),
        (12345, "text"),
    ],
)
def test_a_file_with_a_bad_shape_is_refused(exam_version, text, message):
    session = _session(exam_version)

    error = _refused(session, text)

    assert message in str(error)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("0" * 21 + ",An,10A1,", "candidate_number"),
        ("0_1,An,10A1,", "candidate_number"),
        ("001," + "x" * 201 + ",10A1,", "display_name"),
        ("001,An," + "x" * 101 + ",", "group_label"),
        ("001,An,10A1," + "x" * 101, "external_ref"),
    ],
)
def test_a_value_out_of_bounds_is_refused(exam_version, row, message):
    session = _session(exam_version)

    error = _refused(session, f"{HEADER}\n{row}\n")

    assert error.errors[0][0] == 2
    assert message in error.errors[0][1]


# --- R08, R10: staff are assigned to one session ------------------------------------


def test_only_the_invigilator_assigned_to_a_session_acts_on_it(exam_version):
    session_a = _session(exam_version, "Ca A")
    session_b = _session(exam_version, "Ca B")
    assigned = _staff("giam-thi-a")
    other = _staff("giam-thi-b")
    _assign(session_a, assigned, Role.EXAM_INVIGILATOR)
    _assign(session_b, other, Role.EXAM_INVIGILATOR)

    assert session_allows(assigned, "exam.session.open", session_a) is True
    assert session_allows(assigned, "exam.session.open", session_b) is False
    assert session_allows(other, "exam.session.open", session_a) is False
    assert session_allows(other, "exam.session.open", session_b) is True


def test_teacher_invigilator_and_leader_each_get_their_own_actions(exam_version):
    session = _session(exam_version)
    teacher, invigilator, leader = _staff("gv"), _staff("gt"), _staff("ld")
    _assign(session, teacher, Role.INSTRUCTOR)
    _assign(session, invigilator, Role.EXAM_INVIGILATOR)
    _assign(session, leader, Role.EXAM_SUPERVISOR)

    def allowed(account):
        actions = ["exam.session.plan", "exam.session.open", "exam.report.view", "exam.record.confirm"]
        return [action for action in actions if session_allows(account, action, session)]

    assert allowed(teacher) == ["exam.session.plan", "exam.report.view"]
    assert allowed(invigilator) == ["exam.session.open", "exam.report.view"]
    # The school leader sees and confirms, and changes nothing.
    assert allowed(leader) == ["exam.report.view", "exam.record.confirm"]
    for action in ("exam.attempt.extend_time", "exam.session.collect", "exam.candidate.move"):
        assert session_allows(leader, action, session) is False


def test_assigning_staff_twice_keeps_one_assignment(exam_version):
    session = _session(exam_version)
    invigilator = _staff("gt")

    _assign(session, invigilator, Role.EXAM_INVIGILATOR)
    _assign(session, invigilator, Role.EXAM_INVIGILATOR)

    assert RoleAssignment.objects.filter(account=invigilator).count() == 1
    assert RoleAssignment.objects.get(account=invigilator).context_id == session.context_id


@pytest.mark.parametrize(
    "role", [Role.LEARNER, Role.CONTENT_EDITOR, Role.NODE_ADMINISTRATOR, Role.SYSTEM_ADMINISTRATOR, "x"]
)
def test_only_exam_staff_roles_can_be_assigned_to_a_session(exam_version, role):
    session = _session(exam_version)
    account = _staff("ai-do")

    with pytest.raises(ValueError, match="role"):
        _assign(session, account, role)

    assert not RoleAssignment.objects.filter(account=account).exists()


def test_a_node_administrator_holds_no_exam_action(exam_version):
    """ADR-018 point 4: maintaining the Node gives no right over a session."""
    session = _session(exam_version)
    administrator = _staff("quan-tri")
    assign_role(account=administrator, role=Role.NODE_ADMINISTRATOR, context=None)

    for action in ("exam.session.view", "exam.session.open", "exam.dossier.export"):
        assert session_allows(administrator, action, session) is False
