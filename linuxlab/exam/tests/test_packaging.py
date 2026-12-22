"""Phase 2 backlog E11, part 1 (ADR-017 point 8; ADR-018 points 1, 2 and
4; ADR-019 points 1, 4 and 8; requirements R07, R17, R41): what a Node
needs to run one session, handed over as plain data for the package
builder in linuxlab.publication to encrypt. linuxlab.exam decides what
goes in -- by allow-list -- and never touches a key.
"""

import datetime
import inspect
import io
import json
import uuid
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from django.core.exceptions import PermissionDenied

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    get_question_version,
    publish_question_version,
)
from linuxlab.exam import packaging
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.conditions import SessionConditionsError
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.models import ExamCandidate, ExamEvent, ExamSession, ExamStaffAccess
from linuxlab.exam.packaging import (
    PAYLOAD_FORMAT_VERSION,
    ExamPackageContent,
    export_session_for_node,
)
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    SessionStateError,
    assign_session_staff,
    close_session,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.exam.staff import issue_staff_code
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.publication.exam_package import (
    build_exam_package,
    open_exam_package,
    verify_exam_package,
)

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
ROSTER = (
    "candidate_number,display_name,group_label,external_ref\n"
    "HS-017,Nguyễn Văn An,10A1,079201001234\n"
    "HS-002,Trần Thị Bình,10A1,\n"
    "HS-031,Lê Văn Cường,,\n"
)
NODE_ID = uuid.UUID("6a1d2c9b-8e47-4f27-b3a1-2d5c7e9f0b22")
HANOI = datetime.timezone(datetime.timedelta(hours=7))
OPENING = datetime.datetime(2027, 3, 12, 8, 0, tzinfo=HANOI)


@pytest.fixture(autouse=True)
def fast_hashing(settings):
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
            classification={
                "subject": "Tin học",
                "grade": "10",
                "topic": "T",
                "outcome": "Y1",
                "level": level,
            },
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
    account = Account.objects.create_user(
        username="giao-vien",
        password="mat-khau-central",
        email="giao-vien@truong.example",
        first_name="Minh",
        last_name="Đỗ Văn",
    )
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


@pytest.fixture
def invigilator():
    return Account.objects.create_user(
        username="gt-01", password="mat-khau-giam-thi", first_name="Hoa", last_name="Phạm Thị"
    )


@pytest.fixture
def supervisor():
    return Account.objects.create_user(username="hieu-truong", first_name="Lan", last_name="Vũ")


@pytest.fixture
def roster_only(exam_version, teacher, invigilator, supervisor):
    """A session with its roster and staff, before any code is issued."""
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    assign_session_staff(session, supervisor, Role.EXAM_SUPERVISOR, actor=teacher)
    return session


@pytest.fixture
def planned(roster_only, teacher, invigilator):
    """Ready for a Node: candidate codes and the invigilator's staff code
    issued. Returns (session, every plain code that was shown)."""
    session = roster_only
    codes = [code for _, code in issue_access_codes(session, actor=teacher)]
    codes.append(issue_staff_code(session, invigilator, actor=teacher))
    return session, codes


def _export(session, actor, **changes):
    arguments = {"target_node_id": NODE_ID, "planned_opening_at": OPENING, **changes}
    return export_session_for_node(session, actor=actor, **arguments)


def _exported_events(session):
    return list(ExamEvent.objects.filter(session=session, action="package.exported"))


# --- what is handed over -------------------------------------------------------------------


def test_the_export_names_the_session_the_node_and_the_time_lock(planned, teacher):
    session, _ = planned

    content = _export(session, teacher)

    assert isinstance(content, ExamPackageContent)
    assert content.exam_session_public_id == session.public_id
    assert content.target_node_id == NODE_ID
    # ADR-019 point 4: the opening time minus 30 minutes.
    assert content.unlock_not_before == datetime.datetime(2027, 3, 12, 0, 30, tzinfo=datetime.UTC)
    assert set(content.payload) == {
        "format_version",
        "target_node_id",
        "session",
        "exam_version",
        "questions",
        "candidates",
        "staff",
    }
    # Format 2: the session carries its purpose and its protection level
    # (ADR-020 points 4 and 5).
    assert content.payload["format_version"] == PAYLOAD_FORMAT_VERSION == 2
    assert content.payload["target_node_id"] == str(NODE_ID)
    assert content.payload["session"] == {
        "public_id": str(session.public_id),
        "name": "Ca sáng 10A1",
        "context_public_id": str(session.context.public_id),
        "planned_opening_at": "2027-03-12T01:00:00+00:00",
        "unlock_not_before": "2027-03-12T00:30:00+00:00",
        "purpose": "mock",
        "protection_level": "supervised",
    }


@pytest.mark.parametrize(
    ("purpose", "level"),
    [("graded", "supervised"), ("graded", "kiosk"), ("mock", "kiosk"), ("mock", "")],
)
def test_a_session_whose_conditions_are_refused_does_not_leave_central(
    planned, teacher, purpose, level
):
    # ADR-020 point 5: a session that the Node would refuse to open is
    # not handed to the package builder at all.
    session, _ = planned
    ExamSession.objects.filter(pk=session.pk).update(purpose=purpose, protection_level=level)

    with pytest.raises(SessionConditionsError):
        _export(session, teacher)

    assert _exported_events(session) == []


def test_the_margin_of_the_time_lock_is_a_setting(planned, teacher, settings):
    session, _ = planned
    settings.LINUXLAB_EXAM_UNLOCK_MARGIN_MINUTES = 10

    content = _export(session, teacher)

    assert content.unlock_not_before == datetime.datetime(2027, 3, 12, 0, 50, tzinfo=datetime.UTC)


def test_the_export_holds_the_frozen_paper_exactly(planned, teacher, exam_version):
    session, _ = planned

    payload = _export(session, teacher).payload

    assert payload["exam_version"] == {
        "content_hash": exam_version.content_hash,
        "payload": exam_version.payload,
    }


def test_the_export_holds_every_question_of_the_paper_with_its_key(planned, teacher, exam_version):
    session, _ = planned
    items = exam_version.payload["sections"][0]["items"]

    questions = _export(session, teacher).payload["questions"]

    assert len(questions) == len(items) == 4
    assert [(q["question_public_id"], q["version"]) for q in questions] == sorted(
        (item["question_public_id"], item["question_version"]) for item in items
    )
    for question in questions:
        stored = get_question_version(question["question_public_id"], question["version"])
        assert question == {
            "question_public_id": str(stored.question.public_id),
            "version": stored.version,
            "type_key": "single_choice",
            "content": stored.content,
            "answer_key": {"correct_option_id": "a"},
            "scoring": {"max_score": 1},
            "classification": {
                "subject": "Tin học",
                "grade": "10",
                "topic": "T",
                "outcome": "Y1",
                "level": stored.level,
            },
        }


def test_the_export_holds_the_roster_by_allow_list_with_code_hashes(planned, teacher):
    session, _ = planned

    candidates = _export(session, teacher).payload["candidates"]

    stored = {
        candidate.candidate_number: candidate
        for candidate in ExamCandidate.objects.filter(session=session)
    }
    assert [candidate["candidate_number"] for candidate in candidates] == [
        "HS-002",
        "HS-017",
        "HS-031",
    ]
    for candidate in candidates:
        assert set(candidate) == {
            "public_id",
            "candidate_number",
            "display_name",
            "group_label",
            "external_ref",
            "access_code_hash",
        }
        row = stored[candidate["candidate_number"]]
        assert candidate["public_id"] == str(row.public_id)
        assert candidate["access_code_hash"] == row.access_code_hash != ""
    assert candidates[1] == {
        "public_id": str(stored["HS-017"].public_id),
        "candidate_number": "HS-017",
        "display_name": "Nguyễn Văn An",
        "group_label": "10A1",
        "external_ref": "079201001234",
        "access_code_hash": stored["HS-017"].access_code_hash,
    }


def test_the_export_holds_the_staff_with_roles_and_code_hashes(
    planned, teacher, invigilator, supervisor
):
    session, _ = planned
    invigilator_hash = ExamStaffAccess.objects.get(
        session=session, account_public_id=invigilator.public_id
    ).access_code_hash

    staff = _export(session, teacher).payload["staff"]

    by_account = {member["account_public_id"]: member for member in staff}
    assert len(staff) == len(by_account) == 3
    assert by_account[str(invigilator.public_id)] == {
        "account_public_id": str(invigilator.public_id),
        "display_name": "Phạm Thị Hoa",
        "roles": ["exam_invigilator"],
        "access_code_hash": invigilator_hash,
    }
    # No code was issued for these two: they are named, and cannot sign in.
    assert by_account[str(teacher.public_id)] == {
        "account_public_id": str(teacher.public_id),
        "display_name": "Đỗ Văn Minh",
        "roles": ["instructor"],
        "access_code_hash": "",
    }
    assert by_account[str(supervisor.public_id)]["roles"] == ["exam_supervisor"]
    assert by_account[str(supervisor.public_id)]["access_code_hash"] == ""


def test_no_password_and_no_plain_code_is_in_the_export(planned, teacher, invigilator):
    """Invariant 14 and ADR-018 points 2 and 4: a hash of a session code
    travels; a plain code, a Central password, its hash, a sign-in name or
    an e-mail address never does."""
    session, codes = planned

    text = json.dumps(_export(session, teacher).payload, ensure_ascii=False)

    assert len(codes) == 4
    for code in codes:
        assert code not in text
    for account in (teacher, invigilator):
        assert account.password not in text
        assert account.username not in text
    assert "mat-khau" not in text
    assert "password" not in text
    assert "giao-vien@truong.example" not in text
    assert "email" not in text
    assert "username" not in text


def test_the_export_is_plain_json_and_the_same_every_time(planned, teacher):
    session, _ = planned

    first = _export(session, teacher).payload
    second = _export(session, teacher).payload

    assert json.loads(json.dumps(first)) == first
    assert first == second


def test_the_export_module_touches_no_key_material():
    """ADR-019, consequences: linuxlab.exam supplies the payload and
    leaves every key to linuxlab.publication."""
    source = inspect.getsource(packaging)

    assert "cryptography" not in source
    assert "linuxlab.publication" not in source


# --- the record (ADR-019 point 8) ---------------------------------------------------------


def test_every_export_is_written_to_the_sessions_log(planned, teacher):
    session, _ = planned

    _export(session, teacher)
    _export(session, teacher, target_node_id=uuid.UUID(int=7))

    first, second = _exported_events(session)
    assert first.actor_public_id == teacher.public_id
    assert first.role == "instructor"
    assert first.target_kind == "session"
    assert first.target_public_id == session.public_id
    assert first.details == {
        "target_node_id": str(NODE_ID),
        "unlock_not_before": "2027-03-12T00:30:00+00:00",
        "candidates": 3,
        "staff": 3,
        "questions": 4,
    }
    assert second.details["target_node_id"] == str(uuid.UUID(int=7))
    assert verify_event_chain(session) == []


# --- who, and when ----------------------------------------------------------------------


def test_only_the_one_who_plans_the_session_may_export_it(planned, invigilator, supervisor):
    session, _ = planned
    stranger = Account.objects.create_user(username="nguoi-la")

    for account in (invigilator, supervisor, stranger):
        with pytest.raises(PermissionDenied):
            _export(session, account)

    assert _exported_events(session) == []


def test_a_session_without_candidate_codes_is_not_exported(roster_only, teacher, invigilator):
    issue_staff_code(roster_only, invigilator, actor=teacher)

    with pytest.raises(SessionStateError, match="access codes"):
        _export(roster_only, teacher)

    assert _exported_events(roster_only) == []


def test_a_session_nobody_could_open_on_the_node_is_not_exported(roster_only, teacher):
    """Staff sign in on a Node with a session code and with nothing else.
    With no invigilator holding one, nobody there could open the session."""
    issue_access_codes(roster_only, actor=teacher)
    issue_staff_code(roster_only, teacher, actor=teacher)

    with pytest.raises(SessionStateError, match="invigilator"):
        _export(roster_only, teacher)

    assert _exported_events(roster_only) == []


def test_a_session_that_was_opened_here_is_not_exported(planned, teacher, invigilator, settings):
    session, _ = planned
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    open_session(session, actor=invigilator)

    with pytest.raises(SessionStateError, match="not planned"):
        _export(session, teacher)

    close_session(session, actor=invigilator)
    with pytest.raises(SessionStateError, match="not planned"):
        _export(session, teacher)
    assert _exported_events(session) == []


@pytest.mark.parametrize("target", ["node-1", "", None, 7])
def test_the_node_is_named_by_its_uuid(planned, teacher, target):
    session, _ = planned

    with pytest.raises(ValueError, match="target_node_id"):
        _export(session, teacher, target_node_id=target)


def test_the_node_may_be_named_by_the_text_of_its_uuid(planned, teacher):
    session, _ = planned

    assert _export(session, teacher, target_node_id=str(NODE_ID)).target_node_id == NODE_ID


@pytest.mark.parametrize(
    "opening", [datetime.datetime(2027, 3, 12, 8, 0), "2027-03-12T08:00:00+07:00", None]
)
def test_the_planned_opening_time_must_carry_its_zone(planned, teacher, opening):
    session, _ = planned

    with pytest.raises(ValueError, match="planned_opening_at"):
        _export(session, teacher, planned_opening_at=opening)


# --- through the builder and back (ADR-019 points 1, 2 and 4) ------------------------------


def test_an_export_goes_through_the_package_builder_and_comes_back_whole(planned, teacher):
    """The two halves together, as the operator command will join them:
    linuxlab.exam says what, linuxlab.publication locks it. Nothing of the
    session can be read in the file; the Node's key and the code give
    back exactly what was exported."""
    session, codes = planned
    signing_key = Ed25519PrivateKey.generate()
    node_key = X25519PrivateKey.generate()
    content = _export(session, teacher)

    built = build_exam_package(
        content.payload,
        exam_session_public_id=content.exam_session_public_id,
        target_node_id=content.target_node_id,
        unlock_not_before=content.unlock_not_before,
        node_public_key=node_key.public_key(),
        signing_private_key=signing_key,
    )

    with zipfile.ZipFile(io.BytesIO(built.package_bytes)) as archive:
        readable = built.package_bytes + b"".join(
            archive.read(name) for name in archive.namelist()
        )
    hashes = list(
        ExamCandidate.objects.filter(session=session).values_list("access_code_hash", flat=True)
    )
    for secret in ["Nguyễn Văn An", "HS-017", "Câu hỏi", "correct_option_id", "Ca sáng", *hashes]:
        assert secret.encode() not in readable
    for code in codes:
        assert code.encode() not in readable

    verified = verify_exam_package(built.package_bytes, signing_key.public_key())
    assert verified.manifest.exam_session_public_id == session.public_id
    assert verified.manifest.target_node_id == NODE_ID
    assert verified.manifest.unlock_not_before == content.unlock_not_before
    opened = open_exam_package(verified, node_private_key=node_key, unlock_code=built.unlock_code)
    assert json.loads(opened) == content.payload
