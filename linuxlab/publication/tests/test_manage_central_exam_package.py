"""Phase 2 backlog E11, part 2 (ADR-017 point 8; ADR-019 points 1, 3, 4
and 8): Central's operator builds the exam package of one session for
one Node. The command joins the three halves -- linuxlab.exam says what
goes in, linuxlab.sync knows the Node's key, linuxlab.publication
encrypts and signs -- writes the file, and shows the unlock code once.
"""

import datetime
import io
import json
import re
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from django.core.management import call_command
from django.core.management.base import CommandError

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.models import ExamEvent
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import assign_session_staff, create_exam_session, import_roster
from linuxlab.exam.staff import issue_staff_code
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.ops.models import OperationRecord
from linuxlab.publication.exam_crypto import public_key_fingerprint
from linuxlab.publication.exam_package import (
    ExamPackageBuildError,
    open_exam_package,
    verify_exam_package,
)
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.exam_keys import register_node_encryption_key

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
ROSTER = "candidate_number,display_name\nHS-017,Nguyễn Văn An\nHS-002,Trần Thị Bình\n"
OPENS_AT = "2027-03-12T08:00:00+07:00"


@pytest.fixture(autouse=True)
def central(settings):
    settings.LINUXLAB_CAN_PLAN_EXAMS = True
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def signing_key(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "package-signing.key"
    path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    monkeypatch.setattr("linuxlab.publication.signing._SIGNING_KEY_PATH", path)
    return key


@pytest.fixture
def node_key():
    return X25519PrivateKey.generate()


@pytest.fixture
def node_id(node_key):
    node_id = issue_node_registration("Phòng máy A").node_id
    register_node_encryption_key(
        node_id,
        node_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
    )
    return node_id


@pytest.fixture
def teacher():
    account = Account.objects.create_user(username="giao-vien", password="mat-khau-central")
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


@pytest.fixture
def invigilator():
    return Account.objects.create_user(username="gt-01", first_name="Hoa", last_name="Phạm Thị")


@pytest.fixture
def roster_only(teacher, invigilator):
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
    exam_version = freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    return session


@pytest.fixture
def session(roster_only, teacher, invigilator):
    issue_access_codes(roster_only, actor=teacher)
    issue_staff_code(roster_only, invigilator, actor=teacher)
    return roster_only


def _build(session_id, node_id, output, **changes):
    arguments = {
        "--session": str(session_id),
        "--node": str(node_id),
        "--opens-at": OPENS_AT,
        "--actor": "giao-vien",
        "--output": str(output),
        **changes,
    }
    flat = [part for pair in arguments.items() for part in pair]
    out = io.StringIO()
    call_command("manage_central_exam_package", "build", *flat, stdout=out)
    return out.getvalue()


def _printed(output, label):
    return re.search(rf"^{label}: (.+)$", output, re.MULTILINE).group(1)


def _exported(session):
    return list(ExamEvent.objects.filter(session=session, action="package.exported"))


# --- the package that is written ------------------------------------------------------------


def test_the_command_writes_a_package_only_the_node_with_the_code_can_open(
    session, node_id, node_key, signing_key, tmp_path
):
    output = tmp_path / "ca-sang.llpkg"

    printed = _build(session.public_id, node_id, output)

    package_bytes = output.read_bytes()
    verified = verify_exam_package(package_bytes, signing_key.public_key())
    assert verified.manifest.exam_session_public_id == session.public_id
    assert verified.manifest.target_node_id == node_id
    assert verified.manifest.unlock_not_before == datetime.datetime(
        2027, 3, 12, 0, 30, tzinfo=datetime.UTC
    )
    code = _printed(printed, "UnlockCode")
    assert re.fullmatch(r"[A-Z2-7]{5}(-[A-Z2-7]{5}){3}", code)
    payload = json.loads(open_exam_package(verified, node_private_key=node_key, unlock_code=code))
    assert payload["session"]["public_id"] == str(session.public_id)
    assert payload["session"]["planned_opening_at"] == "2027-03-12T01:00:00+00:00"
    assert payload["target_node_id"] == str(node_id)
    assert [c["candidate_number"] for c in payload["candidates"]] == ["HS-002", "HS-017"]
    for secret in ("Nguyễn Văn An", "correct_option_id", "Câu hỏi"):
        assert secret.encode() not in package_bytes


def test_the_command_says_what_it_built_and_shows_the_code_once(
    session, node_id, node_key, signing_key, tmp_path
):
    output = tmp_path / "ca-sang.llpkg"

    printed = _build(session.public_id, node_id, output)

    verified = verify_exam_package(output.read_bytes(), signing_key.public_key())
    assert _printed(printed, "Operation") == "build"
    assert _printed(printed, "Session") == str(session.public_id)
    assert _printed(printed, "Node") == str(node_id)
    assert _printed(printed, "NodeKeyFingerprint") == public_key_fingerprint(node_key.public_key())
    assert _printed(printed, "UnlockNotBefore") == "2027-03-12T00:30:00+00:00"
    assert _printed(printed, "PackageUUID") == str(verified.manifest.package_uuid)
    assert _printed(printed, "Output") == str(output)
    assert printed.count("UnlockCode: ") == 1
    assert "will not be shown again" in printed


def test_the_export_is_recorded_under_the_account_that_was_named(
    session, node_id, signing_key, tmp_path, teacher
):
    _build(session.public_id, node_id, tmp_path / "ca-sang.llpkg")

    (event,) = _exported(session)
    assert event.actor_public_id == teacher.public_id
    assert event.details["target_node_id"] == str(node_id)


def test_the_unlock_code_does_not_reach_the_operations_trace(
    session, node_id, signing_key, tmp_path
):
    printed = _build(session.public_id, node_id, tmp_path / "ca-sang.llpkg")

    code = _printed(printed, "UnlockCode")
    traced = str(list(OperationRecord.objects.values()))
    assert OperationRecord.objects.exists()
    assert code not in traced
    assert code.replace("-", "") not in traced


def test_building_again_gives_another_code(session, node_id, signing_key, tmp_path):
    first = _build(session.public_id, node_id, tmp_path / "one.llpkg")
    second = _build(session.public_id, node_id, tmp_path / "two.llpkg")

    assert _printed(first, "UnlockCode") != _printed(second, "UnlockCode")
    assert _printed(first, "PackageUUID") != _printed(second, "PackageUUID")
    assert len(_exported(session)) == 2


# --- what is refused; nothing is written and nothing recorded -----------------------------------


def _refused(session, tmp_path, message, session_id=None, node=None, **changes):
    output = tmp_path / "refused.llpkg"
    with pytest.raises(CommandError, match=message):
        _build(session_id or session.public_id, node, output, **changes)
    assert not output.exists()
    assert list(tmp_path.glob(".refused*")) == []
    assert _exported(session) == []


def test_packages_are_built_on_central_only(session, node_id, signing_key, tmp_path, settings):
    settings.LINUXLAB_CAN_PLAN_EXAMS = False

    _refused(session, tmp_path, "deployment profile", node=node_id)


def test_the_capability_is_asked_before_anything_else(session, tmp_path, settings):
    settings.LINUXLAB_CAN_PLAN_EXAMS = False

    _refused(session, tmp_path, "deployment profile", session_id="not-a-uuid", node="x")


def test_an_unknown_session_is_refused(session, node_id, signing_key, tmp_path):
    _refused(session, tmp_path, "exam session not found", session_id=uuid.uuid4(), node=node_id)
    _refused(session, tmp_path, "not a valid UUID", session_id="ca-sang", node=node_id)


def test_an_unknown_account_is_refused(session, node_id, signing_key, tmp_path):
    _refused(session, tmp_path, "account not found", node=node_id, **{"--actor": "nguoi-la"})


def test_an_account_that_does_not_plan_the_session_is_refused(
    session, node_id, signing_key, tmp_path
):
    _refused(session, tmp_path, "not allowed", node=node_id, **{"--actor": "gt-01"})


def test_a_node_without_a_registered_key_is_refused(session, signing_key, tmp_path):
    bare_node = issue_node_registration("Phòng máy B").node_id

    _refused(session, tmp_path, "no exam encryption key", node=bare_node)
    _refused(session, tmp_path, "no active registration", node=uuid.uuid4())


@pytest.mark.parametrize("opens_at", ["2027-03-12T08:00:00", "8 giờ sáng", ""])
def test_the_opening_time_must_be_iso_with_its_zone(
    session, node_id, signing_key, tmp_path, opens_at
):
    _refused(session, tmp_path, "--opens-at", node=node_id, **{"--opens-at": opens_at})


def test_a_session_that_is_not_ready_is_refused(roster_only, node_id, signing_key, tmp_path):
    _refused(roster_only, tmp_path, "access codes", node=node_id)


def test_without_the_signing_key_nothing_is_built(session, node_id, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "linuxlab.publication.signing._SIGNING_KEY_PATH", tmp_path / "missing.key"
    )

    _refused(session, tmp_path, "signing configuration unavailable", node=node_id)


def test_an_existing_file_is_never_overwritten(session, node_id, signing_key, tmp_path):
    output = tmp_path / "ca-sang.llpkg"
    output.write_bytes(b"an earlier package")

    with pytest.raises(CommandError, match="output already exists"):
        _build(session.public_id, node_id, output)

    assert output.read_bytes() == b"an earlier package"
    assert _exported(session) == []


COMMAND = "linuxlab.publication.management.commands.manage_central_exam_package"


def test_an_export_whose_package_cannot_be_built_is_not_recorded(
    session, node_id, signing_key, tmp_path, monkeypatch
):
    def refuse(*args, **kwargs):
        raise ExamPackageBuildError("no package today")

    monkeypatch.setattr(f"{COMMAND}.build_exam_package", refuse)

    _refused(session, tmp_path, "package build failed: no package today", node=node_id)


def test_an_export_whose_file_cannot_be_written_is_not_recorded(
    session, node_id, signing_key, tmp_path, monkeypatch
):
    def refuse(destination, data):
        raise CommandError(f"failed to write package output at {destination}: disk full")

    monkeypatch.setattr(f"{COMMAND}._write_new_file_atomically", refuse)

    _refused(session, tmp_path, "failed to write package output", node=node_id)


def test_the_output_directory_must_exist(session, node_id, signing_key, tmp_path):
    with pytest.raises(CommandError, match="output directory does not exist"):
        _build(session.public_id, node_id, tmp_path / "missing" / "ca-sang.llpkg")

    assert _exported(session) == []


def test_planning_exams_is_a_central_capability_and_off_by_default():
    from linuxlab.settings import base, central, node

    assert base.LINUXLAB_CAN_PLAN_EXAMS is False
    assert central.LINUXLAB_CAN_PLAN_EXAMS is True
    assert node.LINUXLAB_CAN_PLAN_EXAMS is False
