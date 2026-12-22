"""Phase 2 backlog E11, part 2 (ADR-018 points 2 and 4; ADR-019 points 1,
4, 5 and 8; requirements R07, R17, R41): an exam package on its Node. It
is imported and kept LOCKED -- nothing of the session exists on the Node
-- until someone types the session unlock code, not before the time the
manifest states. Unlocking installs the session: the paper, the roster,
the staff; from then on the codes printed on Central work on the Node.

Every test here plans a session on "Central", builds its package, then
EMPTIES the exam, assessment and identity tables: what is left is a Node
that has never seen the session.
"""

import copy
import datetime
import io
import uuid
from decimal import Decimal
from types import SimpleNamespace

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
from django.db import connection
from django.urls import reverse

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import Question, QuestionVersion
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    get_question_version,
    publish_question_version,
)
from linuxlab.exam.access import SignInRefused, issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import get_attempt, hand_in_attempt
from linuxlab.exam.clock import release_paper
from linuxlab.exam.dossier import export_session_dossier
from linuxlab.exam.dossier_reader import read_dossier, verify_dossier
from linuxlab.exam.events import verify_event_chain
from linuxlab.exam.grading import current_grading
from linuxlab.exam.models import (
    ExamCandidate,
    ExamEvent,
    ExamPackageImport,
    ExamPackageUnlockAttempt,
    ExamSession,
    ExamStaffAccess,
    ExamVersion,
)
from linuxlab.exam.packages import (
    PackageRefused,
    UnlockRefused,
    locked_packages,
    store_exam_package,
    unlock_exam_package,
)
from linuxlab.exam.packaging import export_session_for_node
from linuxlab.exam.responses import save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    close_session,
    create_exam_session,
    import_roster,
    open_session,
)
from linuxlab.exam.staff import issue_staff_code, session_staff, sign_in_staff
from linuxlab.exam.tests._dossier_world import (
    UNRECORDED_NOTICE,
    origin_recorded_as,
    readme_conditions,
    without_conditions,
)
from linuxlab.identity.models import Account, LearningContext, RoleAssignment
from linuxlab.identity.services import assign_role, get_account, role_holders
from linuxlab.publication.exam_crypto import public_key_fingerprint
from linuxlab.publication.exam_package import build_exam_package, verify_exam_package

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
OPENING = datetime.datetime(2027, 3, 12, 1, 0, tzinfo=datetime.UTC)
NOT_BEFORE = datetime.datetime(2027, 3, 12, 0, 30, tzinfo=datetime.UTC)
IN_TIME = datetime.datetime(2027, 3, 12, 0, 45, tzinfo=datetime.UTC)
TOO_EARLY = datetime.datetime(2027, 3, 12, 0, 29, 59, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_NODE_ID = str(NODE_ID)
    settings.LINUXLAB_SYNC_SECRET = "secret-of-this-node"
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def keys(tmp_path, monkeypatch):
    """Central's signing key and this Node's encryption key, with the
    Node's two key files where the loaders read them."""
    signing_key = Ed25519PrivateKey.generate()
    node_key = X25519PrivateKey.generate()
    anchor = tmp_path / "package-signing-public.key"
    anchor.write_bytes(
        signing_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    private = tmp_path / "exam-encryption.key"
    private.write_bytes(node_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    monkeypatch.setattr("linuxlab.sync.trust._TRUST_ANCHOR_PATH", anchor)
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", private)
    return SimpleNamespace(signing=signing_key, node=node_key, private_path=private)


def _empty_the_database():
    """Central and the Node share no database (invariant 4). In a test
    they share one, so what Central wrote is removed before the Node
    begins. Rolled back with the test like everything else."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND "
            "(tablename LIKE 'exam\\_%' OR tablename LIKE 'assessment\\_%' "
            "OR tablename LIKE 'identity\\_%')"
        )
        tables = ", ".join(f'"{row[0]}"' for row in cursor.fetchall())
        cursor.execute(f"TRUNCATE {tables} CASCADE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


def _plan_on_central():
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
    teacher = Account.objects.create_user(
        username="giao-vien", password="mat-khau-central", first_name="Minh", last_name="Đỗ Văn"
    )
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    invigilator = Account.objects.create_user(
        username="gt-01", password="mat-khau-giam-thi", first_name="Hoa", last_name="Phạm Thị"
    )
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    import_roster(session, ROSTER, actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    codes = {
        candidate.candidate_number: code
        for candidate, code in issue_access_codes(session, actor=teacher)
    }
    staff_code = issue_staff_code(session, invigilator, actor=teacher)
    return SimpleNamespace(
        session=session,
        teacher=teacher,
        invigilator=invigilator,
        codes=codes,
        staff_code=staff_code,
        exam_version=exam_version,
    )


def _build(keys, content, payload=None):
    return build_exam_package(
        content.payload if payload is None else payload,
        exam_session_public_id=content.exam_session_public_id,
        target_node_id=content.target_node_id,
        unlock_not_before=content.unlock_not_before,
        node_public_key=keys.node.public_key(),
        signing_private_key=keys.signing,
    )


@pytest.fixture
def central(keys):
    """What left Central for this Node: the package file, the unlock code
    for the person responsible, the slips with the plain codes. And then
    a Node with an empty database."""
    planned = _plan_on_central()
    content = export_session_for_node(
        planned.session, actor=planned.teacher, target_node_id=NODE_ID, planned_opening_at=OPENING
    )
    built = _build(keys, content)
    left = SimpleNamespace(
        package_bytes=built.package_bytes,
        unlock_code=built.unlock_code,
        package_uuid=built.manifest.package_uuid,
        content=content,
        session_public_id=planned.session.public_id,
        context_public_id=planned.session.context.public_id,
        exam_public_id=planned.exam_version.exam.public_id,
        exam_content_hash=planned.exam_version.content_hash,
        teacher_public_id=planned.teacher.public_id,
        invigilator_public_id=planned.invigilator.public_id,
        codes=planned.codes,
        staff_code=planned.staff_code,
    )
    _empty_the_database()
    return left


def _store(keys, package_bytes, **changes):
    verified = verify_exam_package(package_bytes, keys.signing.public_key())
    arguments = {
        "node_id": NODE_ID,
        "node_key_fingerprint": public_key_fingerprint(keys.node.public_key()),
        **changes,
    }
    return store_exam_package(verified, **arguments)


@pytest.fixture
def stored(keys, central):
    return _store(keys, central.package_bytes)


def _wrong(code):
    return ("B" if code[0] == "A" else "A") + code[1:]


def _attempts(package):
    return list(
        ExamPackageUnlockAttempt.objects.filter(package=package)
        .order_by("pk")
        .values_list("outcome", "workstation")
    )


def _nothing_is_installed():
    return not (
        ExamSession.objects.exists()
        or ExamCandidate.objects.exists()
        or ExamVersion.objects.exists()
        or Question.objects.exists()
        or QuestionVersion.objects.exists()
        or Account.objects.exists()
        or LearningContext.objects.exists()
    )


# --- import: verified, for this Node, kept locked ---------------------------------------------


def test_an_imported_package_is_kept_locked_and_installs_nothing(stored, central):
    assert stored.state == ExamPackageImport.State.LOCKED
    assert stored.package_uuid == central.package_uuid
    assert stored.exam_session_public_id == central.session_public_id
    assert stored.target_node_id == NODE_ID
    assert stored.unlock_not_before == NOT_BEFORE
    assert bytes(stored.package_bytes) == central.package_bytes
    assert stored.unlocked_at is None
    assert [package.pk for package in locked_packages()] == [stored.pk]
    assert _nothing_is_installed()


def test_what_the_node_stores_holds_no_readable_paper(stored):
    held = bytes(ExamPackageImport.objects.get(pk=stored.pk).package_bytes)

    for secret in ("Nguyễn Văn An", "HS-017", "Câu hỏi", "correct_option_id"):
        assert secret.encode() not in held


def test_a_package_for_another_node_is_not_imported(keys, central):
    with pytest.raises(PackageRefused) as refused:
        _store(keys, central.package_bytes, node_id=uuid.uuid4())

    assert refused.value.reason == "other_node"
    assert not ExamPackageImport.objects.exists()


def test_a_package_for_another_key_of_the_node_is_not_imported(keys, central):
    with pytest.raises(PackageRefused) as refused:
        _store(keys, central.package_bytes, node_key_fingerprint="0" * 64)

    assert refused.value.reason == "other_node_key"
    assert not ExamPackageImport.objects.exists()


def test_importing_the_same_file_again_changes_nothing(keys, central, stored):
    again = _store(keys, central.package_bytes)

    assert again.pk == stored.pk
    assert ExamPackageImport.objects.count() == 1


def test_a_newer_package_of_the_session_takes_the_place_of_the_older(keys, central, stored):
    """A lost unlock code: Central builds the package again -- with a new
    code -- and the Node imports it. The old file no longer opens."""
    rebuilt = _build(keys, central.content)

    newer = _store(keys, rebuilt.package_bytes)

    older = ExamPackageImport.objects.get(pk=stored.pk)
    assert older.state == ExamPackageImport.State.SUPERSEDED
    assert [package.pk for package in locked_packages()] == [newer.pk]
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(older, central.unlock_code, now=IN_TIME)
    assert refused.value.reason == "not_locked"
    session = unlock_exam_package(newer, rebuilt.unlock_code, now=IN_TIME)
    assert session.public_id == central.session_public_id


# --- the two locks (ADR-019 point 4) ----------------------------------------------------------


def test_the_right_code_before_the_time_opens_nothing(stored, central):
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, central.unlock_code, now=TOO_EARLY, workstation="M01")

    assert refused.value.reason == "too_early"
    assert refused.value.unlock_not_before == NOT_BEFORE
    assert _attempts(stored) == [("too_early", "M01")]
    assert ExamPackageImport.objects.get(pk=stored.pk).state == ExamPackageImport.State.LOCKED
    assert _nothing_is_installed()


def test_before_the_time_nobody_learns_whether_a_code_is_right(stored, central):
    """Too early is the whole answer: the page is no place to try codes
    on a package ahead of its time."""
    for typed in (_wrong(central.unlock_code), "", "1234"):
        with pytest.raises(UnlockRefused) as refused:
            unlock_exam_package(stored, typed, now=TOO_EARLY)
        assert refused.value.reason == "too_early"

    assert _attempts(stored) == [("too_early", "")] * 3


def test_the_time_that_counts_is_the_one_central_signed(stored, central):
    """Someone who can write the Node's database moves the time on the
    row; the signed manifest still says when."""
    ExamPackageImport.objects.filter(pk=stored.pk).update(
        unlock_not_before=TOO_EARLY - datetime.timedelta(days=1)
    )

    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, central.unlock_code, now=TOO_EARLY)

    assert refused.value.reason == "too_early"
    assert refused.value.unlock_not_before == NOT_BEFORE
    assert _nothing_is_installed()


def test_a_wrong_code_at_the_right_time_opens_nothing(stored, central):
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, _wrong(central.unlock_code), now=IN_TIME)

    assert refused.value.reason == "wrong_code"
    assert _attempts(stored) == [("wrong_code", "")]
    assert _nothing_is_installed()


@pytest.mark.parametrize("typed", ["", "1234", None])
def test_what_cannot_be_a_code_opens_nothing(stored, typed):
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, typed, now=IN_TIME)

    assert refused.value.reason == "malformed_code"
    assert _attempts(stored) == [("malformed_code", "")]


def test_the_package_opens_at_the_stated_time_exactly(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=NOT_BEFORE)

    assert session.public_id == central.session_public_id


def test_a_package_changed_on_the_node_does_not_open(stored, central):
    held = bytearray(bytes(stored.package_bytes))
    held[len(held) // 2] ^= 0x01
    ExamPackageImport.objects.filter(pk=stored.pk).update(package_bytes=bytes(held))

    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    assert refused.value.reason == "invalid_package"
    assert _nothing_is_installed()


def test_a_stored_package_swapped_for_another_does_not_open(keys, stored, central):
    """The bytes on the row are another genuine package of the same
    session -- with its own code -- than the one that was imported."""
    other = _build(keys, central.content)
    ExamPackageImport.objects.filter(pk=stored.pk).update(package_bytes=other.package_bytes)

    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, other.unlock_code, now=IN_TIME)

    assert refused.value.reason == "invalid_package"
    assert _nothing_is_installed()


def test_without_the_nodes_key_file_nothing_opens(stored, central, keys):
    keys.private_path.unlink()

    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    assert refused.value.reason == "configuration"
    assert _attempts(stored) == [("configuration", "")]


# --- unlocking installs the session ---------------------------------------------------------


def test_unlocking_installs_the_session_as_it_was_planned(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME, workstation="M01")

    assert session.public_id == central.session_public_id
    assert session.name == "Ca sáng 10A1"
    assert session.state == ExamSession.State.PLANNED
    assert session.codes_issued_at is not None
    # ADR-020 point 4: the conditions it was planned under come with it.
    assert (session.purpose, session.protection_level) == ("mock", "supervised")
    assert session.context.public_id == central.context_public_id
    assert session.context.kind == "exam_session"
    assert session.exam_version.content_hash == central.exam_content_hash
    assert session.exam_version.payload == central.content.payload["exam_version"]["payload"]
    assert session.exam_version.exam.public_id == central.exam_public_id
    assert session.exam_version.exam.name == "Kiểm tra giữa kỳ I"

    package = ExamPackageImport.objects.get(pk=stored.pk)
    assert package.state == ExamPackageImport.State.UNLOCKED
    assert package.unlocked_at == IN_TIME
    assert locked_packages() == []


def test_unlocking_installs_the_roster_with_the_same_identities_and_hashes(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    exported = central.content.payload["candidates"]
    installed = [
        {
            "public_id": str(candidate.public_id),
            "candidate_number": candidate.candidate_number,
            "display_name": candidate.display_name,
            "group_label": candidate.group_label,
            "external_ref": candidate.external_ref,
            "access_code_hash": candidate.access_code_hash,
        }
        for candidate in ExamCandidate.objects.filter(session=session).order_by("candidate_number")
    ]
    assert installed == exported
    assert len(installed) == 3


def test_unlocking_installs_every_question_of_the_paper(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    items = session.exam_version.payload["sections"][0]["items"]
    assert QuestionVersion.objects.count() == len(items) == 4
    for item in items:
        question = get_question_version(item["question_public_id"], item["question_version"])
        assert question.answer_key == {"correct_option_id": "a"}
        assert question.subject == "Tin học"


def test_unlocking_installs_the_staff_without_any_password(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    holders = {account.public_id: roles for account, roles in role_holders(session.context)}
    assert holders == {
        central.teacher_public_id: ["instructor"],
        central.invigilator_public_id: ["exam_invigilator"],
    }
    assert Account.objects.count() == 2
    for account in Account.objects.all():
        assert not account.has_usable_password()
        assert account.email == ""
    named = {entry["account"].public_id: entry for entry in session_staff(session)}
    assert named[central.invigilator_public_id]["name"] == "Phạm Thị Hoa"
    assert named[central.invigilator_public_id]["has_code"] is True
    assert named[central.teacher_public_id]["name"] == "Đỗ Văn Minh"
    assert named[central.teacher_public_id]["has_code"] is False
    assert ExamStaffAccess.objects.filter(session=session).count() == 1
    # A role in this session and nowhere else.
    assert not RoleAssignment.objects.filter(context__isnull=True).exists()


def test_a_package_opens_once(stored, central):
    unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    assert refused.value.reason == "not_locked"
    assert ExamSession.objects.count() == 1


def test_a_package_of_a_session_that_is_installed_is_not_imported_again(keys, stored, central):
    unlock_exam_package(stored, central.unlock_code, now=IN_TIME)
    rebuilt = _build(keys, central.content)

    with pytest.raises(PackageRefused) as refused:
        _store(keys, rebuilt.package_bytes)

    assert refused.value.reason == "session_installed"


# --- the record (ADR-019 point 8) ---------------------------------------------------------


def test_import_every_refusal_and_the_unlock_are_in_the_sessions_log(stored, central):
    for code, now, machine in (
        (central.unlock_code, TOO_EARLY, "M01"),
        (_wrong(central.unlock_code), IN_TIME, "M02"),
        ("1234", IN_TIME, ""),
    ):
        with pytest.raises(UnlockRefused):
            unlock_exam_package(stored, code, now=now, workstation=machine)

    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME, workstation="M01")

    events = list(ExamEvent.objects.filter(session=session).order_by("sequence"))
    assert [(event.action, event.workstation) for event in events] == [
        ("package.imported", ""),
        ("package.unlock_refused", "M01"),
        ("package.unlock_refused", "M02"),
        ("package.unlock_refused", ""),
        ("package.unlocked", "M01"),
    ]
    assert [event.details.get("reason") for event in events[1:4]] == [
        "too_early",
        "wrong_code",
        "malformed_code",
    ]
    assert all(event.actor_kind == "system" for event in events)
    assert events[0].details["package_uuid"] == str(central.package_uuid)
    assert events[0].details["imported_at"] == stored.imported_at.isoformat()
    assert events[1].details["attempted_at"] == TOO_EARLY.isoformat()
    assert events[4].details == {
        "package_uuid": str(central.package_uuid),
        "unlock_not_before": NOT_BEFORE.isoformat(),
        "candidates": 3,
        "staff": 2,
        "questions": 4,
        # ADR-020 point 4: on the Node the log of a session begins here,
        # and so does the record of its conditions.
        "purpose": "mock",
        "protection_level": "supervised",
    }
    assert verify_event_chain(session) == []
    assert _attempts(stored)[-1] == ("unlocked", "M01")


def test_no_code_that_was_typed_is_kept_anywhere(stored, central):
    typed = _wrong(central.unlock_code)
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(stored, typed, now=IN_TIME)
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    kept = str(list(ExamPackageUnlockAttempt.objects.values())) + str(
        list(ExamEvent.objects.filter(session=session).values())
    )
    assert typed not in kept
    assert central.unlock_code not in kept
    assert typed not in str(refused.value)


def test_the_packages_tables_are_written_only_by_their_functions(stored, central):
    with pytest.raises(UnlockRefused):
        unlock_exam_package(stored, "1234", now=IN_TIME)
    attempt = ExamPackageUnlockAttempt.objects.get()

    with pytest.raises(ValueError, match="append-only"):
        ExamPackageUnlockAttempt.objects.filter(pk=attempt.pk).update(outcome="unlocked")
    with pytest.raises(ValueError, match="append-only"):
        ExamPackageUnlockAttempt.objects.filter(pk=attempt.pk).delete()
    with pytest.raises(ValueError, match="append-only"):
        attempt.save()
    with pytest.raises(ValueError, match="append-only"):
        attempt.delete()
    with pytest.raises(ValueError, match="never deleted"):
        stored.delete()
    with pytest.raises(ValueError, match="never deleted"):
        ExamPackageImport.objects.filter(pk=stored.pk).delete()


# --- a payload that cannot be installed leaves nothing behind -----------------------------------


def _unlock_changed(keys, central, change):
    payload = copy.deepcopy(central.content.payload)
    change(payload)
    built = _build(keys, central.content, payload=payload)
    package = _store(keys, built.package_bytes)
    with pytest.raises(UnlockRefused) as refused:
        unlock_exam_package(package, built.unlock_code, now=IN_TIME)
    return package, refused.value


def _other_node(payload):
    payload["target_node_id"] = str(uuid.uuid4())


def _other_session(payload):
    payload["session"]["public_id"] = str(uuid.uuid4())


def _changed_paper(payload):
    payload["exam_version"]["payload"]["duration_minutes"] = 90


def _question_missing(payload):
    payload["questions"].pop()


def _unknown_role(payload):
    payload["staff"][0]["roles"] = ["node_administrator"]


def _candidate_without_code(payload):
    payload["candidates"][0]["access_code_hash"] = ""


def _later_format(payload):
    payload["format_version"] = 3


def _earlier_format(payload):
    # Format 1 did not state the purpose and the protection level.
    payload["format_version"] = 1


def _graded(payload):
    payload["session"]["purpose"] = "graded"


def _kiosk(payload):
    payload["session"]["protection_level"] = "kiosk"


def _graded_at_kiosk(payload):
    payload["session"]["purpose"] = "graded"
    payload["session"]["protection_level"] = "kiosk"


def _unknown_purpose(payload):
    payload["session"]["purpose"] = "practice"


def _unknown_level(payload):
    payload["session"]["protection_level"] = "open"


def _purpose_missing(payload):
    del payload["session"]["purpose"]


def _level_missing(payload):
    del payload["session"]["protection_level"]


def _field_missing(payload):
    del payload["candidates"][1]["display_name"]


def _same_number_twice(payload):
    payload["candidates"][1]["candidate_number"] = payload["candidates"][0]["candidate_number"]


@pytest.mark.parametrize(
    "change",
    [
        _other_node,
        _other_session,
        _changed_paper,
        _question_missing,
        _unknown_role,
        _candidate_without_code,
        _later_format,
        _earlier_format,
        _graded,
        _kiosk,
        _graded_at_kiosk,
        _unknown_purpose,
        _unknown_level,
        _purpose_missing,
        _level_missing,
        _field_missing,
        _same_number_twice,
    ],
)
def test_a_payload_that_does_not_hold_together_installs_nothing(keys, central, change):
    package, refused = _unlock_changed(keys, central, change)

    assert refused.reason == "install_failed"
    assert _attempts(package) == [("install_failed", "")]
    assert ExamPackageImport.objects.get(pk=package.pk).state == ExamPackageImport.State.LOCKED
    assert _nothing_is_installed()


def test_a_graded_session_in_a_package_is_refused_with_the_reason(keys, central):
    _, refused = _unlock_changed(keys, central, _graded)

    assert "ADR-020 point 5" in str(refused)


def test_the_conditions_installed_are_the_ones_of_the_package(keys, central, monkeypatch):
    # The exam-mode profile of backlog E19 does not exist; this test
    # pretends it does, because while a mock at the supervised level is
    # the only pair accepted, an installed value cannot be told from a
    # default.
    monkeypatch.setattr(
        "linuxlab.exam.conditions.AVAILABLE_PROTECTION_LEVELS",
        frozenset({"supervised", "kiosk"}),
    )
    payload = copy.deepcopy(central.content.payload)
    _graded_at_kiosk(payload)
    built = _build(keys, central.content, payload=payload)
    package = _store(keys, built.package_bytes)

    session = unlock_exam_package(package, built.unlock_code, now=IN_TIME)

    stored = ExamSession.objects.get(pk=session.pk)
    assert (stored.purpose, stored.protection_level) == ("graded", "kiosk")
    unlocked = ExamEvent.objects.get(session=session, action="package.unlocked")
    assert unlocked.details["purpose"] == "graded"
    assert unlocked.details["protection_level"] == "kiosk"


# --- after unlocking: the session runs on the Node with Central's codes ---------------------------


def test_the_codes_printed_on_central_work_on_the_node(stored, central):
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)

    invigilator = sign_in_staff(session, central.invigilator_public_id, central.staff_code)
    assert invigilator.public_id == central.invigilator_public_id
    with pytest.raises(SignInRefused):
        sign_in_staff(session, central.teacher_public_id, central.staff_code)
    open_session(session, actor=invigilator)
    with pytest.raises(SignInRefused):
        sign_in_candidate(session, "HS-017", central.codes["HS-002"], workstation="M01")
    candidate = sign_in_candidate(session, "HS-017", central.codes["HS-017"], workstation="M01")
    assert candidate.display_name == "Nguyễn Văn An"
    release_paper(session, actor=invigilator)

    attempt = get_attempt(candidate)
    for item in attempt.variant["sections"][0]["items"][:3]:
        save_response(
            attempt, item["question_public_id"], {"selected_option_id": "a"}, save_id=uuid.uuid4()
        )
    submission = hand_in_attempt(attempt)

    grading = current_grading(submission)
    assert grading.score == Decimal("7.5")
    assert grading.max_score == Decimal(10)
    assert verify_event_chain(session) == []


@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "never-recorded"])
def test_the_dossier_of_an_unlocked_session_verifies_after_refused_unlocks(
    stored, central, tmp_path, monkeypatch, django_db_blocker, recorded
):
    # On the Node the conditions are recorded by package.unlocked, after
    # the import and every refusal: the README and the reader have to
    # look for them there.
    if not recorded:
        origin_recorded_as(monkeypatch, without_conditions)
    signing_key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "dossier-signing.key"
    key_path.write_bytes(
        signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", key_path)
    for _ in range(2):
        with pytest.raises(UnlockRefused):
            unlock_exam_package(stored, _wrong(central.unlock_code), now=IN_TIME)
    session = unlock_exam_package(stored, central.unlock_code, now=IN_TIME)
    invigilator = sign_in_staff(session, central.invigilator_public_id, central.staff_code)
    open_session(session, actor=invigilator)
    candidate = sign_in_candidate(session, "HS-017", central.codes["HS-017"])
    release_paper(session, actor=invigilator)
    hand_in_attempt(get_attempt(candidate))
    close_session(session, actor=invigilator)
    archive = export_session_dossier(session, actor=invigilator, node_id=NODE_ID).archive

    with django_db_blocker.block():
        dossier = read_dossier(archive)
        verification = verify_dossier(
            dossier,
            trusted_public_key=signing_key.public_key().public_bytes(
                Encoding.Raw, PublicFormat.Raw
            ),
        )

    assert [event["action"] for event in dossier.data("events.json")[:4]] == [
        "package.imported",
        "package.unlock_refused",
        "package.unlock_refused",
        "package.unlocked",
    ]
    assert verification.problems == ()
    assert verification.trusted is True
    assert len(verification.notes) == (0 if recorded else 1)
    conditions = readme_conditions(archive)
    assert conditions.startswith("Mục đích:" if recorded else UNRECORDED_NOTICE + " Mục đích:")
    assert ("Lưu ý" in conditions) is not recorded


# --- the page where the code is typed ---------------------------------------------------------


def test_the_unlock_page_lists_the_locked_packages(stored, client):
    response = client.get(reverse("exam-unlock"))

    assert response.status_code == 200
    page = response.content.decode()
    assert str(stored.exam_session_public_id) in page
    assert 'name="unlock_code"' in page
    assert "no-store" in response["Cache-Control"]
    # Nothing of the session is known before it is unlocked.
    assert "Ca sáng 10A1" not in page


def test_the_unlock_page_says_when_there_is_nothing_to_unlock(client, db):
    response = client.get(reverse("exam-unlock"))

    assert response.status_code == 200
    assert "Không có gói đề nào đang chờ mở" in response.content.decode()


def test_the_unlock_page_exists_only_on_a_node(stored, client, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    assert client.get(reverse("exam-unlock")).status_code == 403
    assert client.post(reverse("exam-unlock"), {"package": "x", "unlock_code": "y"}).status_code == 403


def test_typing_the_code_on_the_page_opens_the_paper_and_leads_to_staff_sign_in(
    stored, central, client, monkeypatch
):
    monkeypatch.setattr("linuxlab.exam.packages._now", lambda: IN_TIME)

    response = client.post(
        reverse("exam-unlock"),
        {"package": str(stored.package_uuid), "unlock_code": central.unlock_code.lower()},
    )

    assert response.status_code == 303
    assert response["Location"] == reverse(
        "exam-staff-sign-in", kwargs={"session_public_id": central.session_public_id}
    )
    assert ExamSession.objects.get().public_id == central.session_public_id
    # The page is opened on a registered machine: its label is in the log.
    assert ExamEvent.objects.get(action="package.unlocked").workstation == "M01"


def test_the_page_says_why_the_paper_did_not_open_and_never_repeats_the_code(
    stored, central, client, monkeypatch
):
    typed = _wrong(central.unlock_code)
    monkeypatch.setattr("linuxlab.exam.packages._now", lambda: TOO_EARLY)
    early = client.post(
        reverse("exam-unlock"),
        {"package": str(stored.package_uuid), "unlock_code": central.unlock_code},
    )
    monkeypatch.setattr("linuxlab.exam.packages._now", lambda: IN_TIME)
    wrong = client.post(
        reverse("exam-unlock"), {"package": str(stored.package_uuid), "unlock_code": typed}
    )
    malformed = client.post(
        reverse("exam-unlock"), {"package": str(stored.package_uuid), "unlock_code": "1234"}
    )
    unknown = client.post(
        reverse("exam-unlock"), {"package": str(uuid.uuid4()), "unlock_code": typed}
    )
    garbage = client.post(reverse("exam-unlock"), {"package": "x", "unlock_code": typed})

    assert early.status_code == wrong.status_code == malformed.status_code == 200
    assert "Chưa đến giờ được mở đề" in early.content.decode()
    assert "Mã mở đề không đúng" in wrong.content.decode()
    assert "Mã mở đề gồm 20 ký tự" in malformed.content.decode()
    assert unknown.status_code == garbage.status_code == 404
    for response in (early, wrong, malformed):
        assert typed not in response.content.decode()
        assert central.unlock_code not in response.content.decode()
    assert not ExamSession.objects.exists()


# --- the operator's commands on the Node ------------------------------------------------------


def test_the_operator_imports_a_package_file(keys, central, tmp_path):
    path = tmp_path / "ca-sang.llpkg"
    path.write_bytes(central.package_bytes)
    out = io.StringIO()

    call_command("manage_node_exam_package", "import", "--file", str(path), stdout=out)

    package = ExamPackageImport.objects.get()
    assert package.state == ExamPackageImport.State.LOCKED
    printed = out.getvalue()
    assert f"Session: {central.session_public_id}" in printed
    assert f"PackageUUID: {central.package_uuid}" in printed
    assert "UnlockNotBefore: 2027-03-12T00:30:00+00:00" in printed
    assert "State: locked" in printed
    assert central.unlock_code not in printed


def test_the_command_refuses_a_file_that_is_not_centrals(keys, central, tmp_path):
    forged = build_exam_package(
        central.content.payload,
        exam_session_public_id=central.session_public_id,
        target_node_id=NODE_ID,
        unlock_not_before=NOT_BEFORE,
        node_public_key=keys.node.public_key(),
        signing_private_key=Ed25519PrivateKey.generate(),
    )
    path = tmp_path / "forged.llpkg"
    path.write_bytes(forged.package_bytes)

    with pytest.raises(CommandError, match="package rejected"):
        call_command("manage_node_exam_package", "import", "--file", str(path))
    with pytest.raises(CommandError, match="cannot read"):
        call_command("manage_node_exam_package", "import", "--file", str(tmp_path / "none.llpkg"))
    assert not ExamPackageImport.objects.exists()


def test_the_command_refuses_a_package_built_for_another_node(keys, central, tmp_path, settings):
    settings.LINUXLAB_NODE_ID = str(uuid.uuid4())
    path = tmp_path / "ca-sang.llpkg"
    path.write_bytes(central.package_bytes)

    with pytest.raises(CommandError, match="another Node"):
        call_command("manage_node_exam_package", "import", "--file", str(path))
    assert not ExamPackageImport.objects.exists()


def test_the_commands_exist_only_on_a_node(keys, central, tmp_path, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    path = tmp_path / "ca-sang.llpkg"
    path.write_bytes(central.package_bytes)

    with pytest.raises(CommandError, match="deployment profile"):
        call_command("manage_node_exam_package", "import", "--file", str(path))
    with pytest.raises(CommandError, match="deployment profile"):
        call_command("manage_node_exam_package", "key")


def test_the_operator_sees_the_nodes_public_key_and_fingerprint(keys, db):
    out = io.StringIO()

    call_command("manage_node_exam_package", "key", stdout=out)

    printed = out.getvalue()
    assert f"fingerprint: {public_key_fingerprint(keys.node.public_key())}" in printed
    assert "-----BEGIN PUBLIC KEY-----" in printed
    assert "PRIVATE" not in printed


def test_a_node_without_its_key_file_says_so(keys, db):
    keys.private_path.unlink()

    with pytest.raises(CommandError, match="exam encryption key"):
        call_command("manage_node_exam_package", "key")


def test_the_staff_account_of_a_package_cannot_be_looked_up_before_unlock(stored, central):
    assert get_account(central.invigilator_public_id) is None
