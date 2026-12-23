"""Phase 2 backlog E13 (ADR-017 point 9; ADR-019 point 3; requirement
R43): a Node exports, for one closed session, a self-contained archive --
the frozen paper, the questions, the roster, every variant, the sealed
submissions, every grading and the whole event log -- with a hash per
file and the Node's signature. From the archive alone, with no database,
a candidate's paper, answers and score are rebuilt and the score is
computed again.

Everything under "reading" runs with the database blocked.
"""

import base64
import copy
import hashlib
import io
import json
import zipfile

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection

from linuxlab.exam.attempts import hand_in_attempt
from linuxlab.exam.clock import candidate_paper
from linuxlab.exam.dossier import (
    DOSSIER_FORMAT_VERSION,
    DossierExportError,
    export_session_dossier,
)
from linuxlab.exam.dossier_reader import (
    DossierError,
    read_dossier,
    rebuild_candidate,
    verify_dossier,
)
from linuxlab.exam.events import SYSTEM_ACTOR, record_event, verify_event_chain
from linuxlab.exam.models import ExamEvent, ExamGrading, ExamSession, ExamSubmission
from linuxlab.exam.regrading import regrade_session
from linuxlab.exam.sessions import SessionStateError
from linuxlab.exam.submissions import submission_content_hash, verify_submission
from linuxlab.exam.tests._dossier_world import (
    NODE_ID,
    UNRECORDED_NOTICE,
    World,
    as_json,
    members,
    new_signing_key,
    origin_recorded_as,
    origin_says,
    pack,
    played_session,
    private_pem,
    raw_public,
    readme_conditions,
    signature_file,
    to_json,
    with_log,
    without_conditions,
)
from linuxlab.sync.dossier_keys import (
    NodeSigningKeyConfigurationError,
    signing_key_fingerprint,
    verify_dossier_signature,
)

pytestmark = pytest.mark.django_db

DATA_FILES = {
    "README.txt",
    "attempts.json",
    "events.json",
    "exam-version.json",
    "gradings.json",
    "questions.json",
    "results.csv",
    "roster.json",
    "staff.json",
    "submissions.json",
}
ALL_FILES = DATA_FILES | {"manifest.json", "signature.json"}


@pytest.fixture(autouse=True)
def offline_node(settings):
    """A Node that conducts exams and has no link to Central at all."""
    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_SYNC_ENABLED = False
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def node_key(tmp_path, monkeypatch):
    """This Node's dossier signing key, in its file."""
    key = new_signing_key()
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(private_pem(key))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)
    return key


@pytest.fixture
def world(node_key):
    return played_session()


def _export(world, actor=None):
    return export_session_dossier(
        world.session, actor=actor or world.invigilator, node_id=NODE_ID
    )


@pytest.fixture
def exported(world):
    return _export(world)


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


def _forge(archive, changes=None, *, manifest=None, signing_key=None, fix_manifest=True):
    """The archive with some members changed, as a forger would. `changes`
    maps a JSON member to a function of its parsed content. With
    `fix_manifest` the manifest's hashes follow the changes; with
    `signing_key` the manifest is signed again with that key."""
    files = members(archive)
    for name, change in (changes or {}).items():
        files[name] = to_json(change(as_json(files[name])))
    listing = as_json(files["manifest.json"])
    if manifest is not None:
        listing = manifest(listing)
    if fix_manifest:
        for entry in listing["files"]:
            entry["sha256"] = _sha256(files[entry["name"]])
            entry["bytes"] = len(files[entry["name"]])
    if fix_manifest or manifest is not None:
        files["manifest.json"] = to_json(listing)
    if signing_key is not None:
        files["signature.json"] = signature_file(files["manifest.json"], signing_key)
    return pack(files)


def _problems(archive, **kwargs):
    return list(verify_dossier(read_dossier(archive), **kwargs).problems)


# --- exporting -------------------------------------------------------------------------------


def test_the_archive_holds_exactly_the_files_of_the_format(exported):
    files = members(exported.archive)

    assert set(files) == ALL_FILES
    with zipfile.ZipFile(io.BytesIO(exported.archive)) as bundle:
        assert bundle.testzip() is None


def test_the_manifest_lists_every_file_with_its_hash_and_size(exported):
    files = members(exported.archive)
    manifest = as_json(files["manifest.json"])

    assert {entry["name"] for entry in manifest["files"]} == DATA_FILES
    for entry in manifest["files"]:
        assert entry["sha256"] == _sha256(files[entry["name"]])
        assert entry["bytes"] == len(files[entry["name"]])
    assert exported.manifest_sha256 == _sha256(files["manifest.json"])


def test_the_manifest_is_signed_with_the_nodes_key(exported, node_key):
    files = members(exported.archive)
    signature = as_json(files["signature.json"])

    assert signature["algorithm"] == "ed25519"
    assert base64.b64decode(signature["public_key"]) == raw_public(node_key)
    assert signature["key_fingerprint"] == signing_key_fingerprint(raw_public(node_key))
    assert exported.key_fingerprint == signature["key_fingerprint"]
    verify_dossier_signature(
        files["manifest.json"], base64.b64decode(signature["signature"]), raw_public(node_key)
    )


def test_the_manifest_says_which_session_of_which_node_and_how_much(world, exported):
    manifest = as_json(members(exported.archive)["manifest.json"])
    session = world.session.__class__.objects.get(pk=world.session.pk)
    last = ExamEvent.objects.filter(session=session, action="session.closed").get()

    assert manifest["format_version"] == DOSSIER_FORMAT_VERSION == 1
    assert manifest["type"] == "exam-session-dossier"
    assert manifest["node_id"] == str(NODE_ID)
    assert manifest["session"]["public_id"] == str(session.public_id)
    assert manifest["session"]["name"] == "Ca sáng 10A1"
    assert manifest["session"]["state"] == "closed"
    assert manifest["session"]["closed_at"] == session.closed_at.isoformat()
    assert manifest["exam"] == {
        "exam_public_id": str(world.exam_version.exam.public_id),
        "version": world.exam_version.version,
        "content_hash": world.exam_version.content_hash,
    }
    assert manifest["counts"] == {
        "candidates": 3,
        "attempts": 2,
        "submissions": 2,
        "gradings": 2,
        "events": last.sequence,
        "questions": 8,
        "staff": 3,
    }
    assert manifest["last_event"] == {"sequence": last.sequence, "event_hash": last.event_hash}
    assert manifest["checks_at_export"] == {"event_chain": [], "submissions": []}
    # ADR-020 point 4: the conditions the session was planned under.
    assert manifest["conditions"] == {"protection_level": "supervised", "purpose": "mock"}


def test_the_file_name_names_the_session(world, exported):
    assert exported.file_name.startswith(f"dossier-{world.session.public_id}-")
    assert exported.file_name.endswith(".zip")


def test_the_export_is_recorded_in_the_session_log(world, exported):
    event = ExamEvent.objects.filter(session=world.session).order_by("-sequence").first()

    assert event.action == "dossier.exported"
    assert (event.target_kind, event.target_public_id) == ("session", world.session.public_id)
    assert event.actor_public_id == world.invigilator.public_id
    assert event.role == "exam_invigilator"
    assert event.details == {
        "manifest_sha256": exported.manifest_sha256,
        "key_fingerprint": exported.key_fingerprint,
        "format_version": 1,
        "submissions": 2,
        "events": event.sequence - 1,
    }
    assert verify_event_chain(world.session) == []


def test_a_later_dossier_holds_the_record_of_the_earlier_export(world, exported):
    first = as_json(members(exported.archive)["events.json"])
    assert "dossier.exported" not in {event["action"] for event in first}

    second = as_json(members(_export(world).archive)["events.json"])

    assert second[: len(first)] == first
    assert [event["action"] for event in second[len(first) :]] == ["dossier.exported"]
    assert second[-1]["details"]["manifest_sha256"] == exported.manifest_sha256


def test_exporting_changes_no_submission_and_no_grading(world):
    def state():
        return (
            list(ExamSubmission.objects.order_by("pk").values()),
            list(ExamGrading.objects.order_by("pk").values()),
        )

    before = state()

    _export(world)

    assert state() == before
    for submission in ExamSubmission.objects.all():
        assert verify_submission(submission) == []


def test_the_invigilator_and_the_school_leader_export_and_nobody_else(world):
    _export(world, actor=world.invigilator)
    _export(world, actor=world.supervisor)

    with pytest.raises(PermissionDenied):
        _export(world, actor=world.teacher)
    other = World(
        name="Ca chiều", paper=(world.exam_version, world.key), teacher=world.teacher, suffix="-2"
    )
    with pytest.raises(PermissionDenied):
        _export(world, actor=other.invigilator)

    exports = ExamEvent.objects.filter(session=world.session, action="dossier.exported")
    assert exports.count() == 2


def test_only_a_closed_session_is_exported(node_key):
    world = World().start()
    world.hand_in("001")

    with pytest.raises(SessionStateError, match="not closed"):
        _export(world)

    assert not ExamEvent.objects.filter(action="dossier.exported").exists()


def test_only_a_node_that_conducts_exams_exports(world, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    with pytest.raises(DossierExportError, match="LINUXLAB_CAN_CONDUCT_EXAMS"):
        _export(world)


def test_the_node_id_must_be_a_uuid(world):
    with pytest.raises(DossierExportError, match="node_id"):
        export_session_dossier(world.session, actor=world.invigilator, node_id="phong-may-a")


def test_without_the_signing_key_nothing_is_exported_and_nothing_recorded(world, monkeypatch, tmp_path):
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", tmp_path / "none.key")

    with pytest.raises(NodeSigningKeyConfigurationError):
        _export(world)

    assert not ExamEvent.objects.filter(action="dossier.exported").exists()


def test_the_archive_holds_no_credential_and_no_private_key(world, exported, node_key):
    files = members(exported.archive)
    everything = b"\n".join(files.values())
    text = everything.decode("utf-8")

    assert "access_code_hash" not in text
    assert "password" not in text
    for code in world.codes.values():
        assert code not in text
    for candidate in world.session.candidates.all():
        assert candidate.access_code_hash
        assert candidate.access_code_hash not in text
    assert "PRIVATE KEY" not in text
    assert private_pem(node_key) not in everything
    roster = as_json(files["roster.json"])
    assert [set(candidate) for candidate in roster] == [
        {"public_id", "candidate_number", "display_name", "group_label", "external_ref"}
    ] * 3


def test_the_roster_and_the_staff_are_the_people_of_the_session(world, exported):
    files = members(exported.archive)

    assert [
        (candidate["candidate_number"], candidate["display_name"], candidate["group_label"])
        for candidate in as_json(files["roster.json"])
    ] == [
        ("001", "Nguyễn Văn Thử", "10A1"),
        ("002", "Trần Thị Nghiệm", "10A1"),
        ("003", "Lê Văn Vắng", "10A2"),
    ]
    staff = {member["account_public_id"]: member for member in as_json(files["staff.json"])}
    assert staff[str(world.invigilator.public_id)] == {
        "account_public_id": str(world.invigilator.public_id),
        "display_name": "Phạm Giám Thị",
        "roles": ["exam_invigilator"],
    }
    assert staff[str(world.supervisor.public_id)]["roles"] == ["exam_supervisor"]
    assert str(world.teacher.public_id) in staff


def test_the_records_in_the_archive_are_the_records_of_the_node(world, exported):
    files = members(exported.archive)
    submissions = {row["public_id"]: row for row in as_json(files["submissions.json"])}
    gradings = as_json(files["gradings.json"])

    assert len(submissions) == 2
    for stored in ExamSubmission.objects.all():
        row = submissions[str(stored.public_id)]
        assert row["payload"] == stored.payload
        assert row["content_hash"] == stored.content_hash == submission_content_hash(row["payload"])
        assert row["attempt_public_id"] == str(stored.attempt.public_id)
    assert sorted((row["submission_public_id"], row["number"], row["score"]) for row in gradings) == sorted(
        (str(grading.submission.public_id), grading.number, format(grading.score.normalize(), "f"))
        for grading in ExamGrading.objects.all()
    )
    exam_version = as_json(files["exam-version.json"])
    assert exam_version["payload"] == world.exam_version.payload
    assert exam_version["content_hash"] == world.exam_version.content_hash
    assert len(as_json(files["events.json"])) == as_json(files["manifest.json"])["counts"]["events"]


def test_the_results_table_is_readable_without_any_program_of_ours(exported):
    table = members(exported.archive)["results.csv"].decode("utf-8-sig").splitlines()

    assert table[0] == (
        "so_bao_danh,ho_ten,nhom,trang_thai,diem,diem_toi_da,lan_cham,cach_nop,"
        "thoi_diem_niem_phong,ma_bam_bai_nop"
    )
    assert table[1].startswith("001,Nguyễn Văn Thử,10A1,da_nop,10,10,1,submitted,")
    assert table[2].startswith("002,Trần Thị Nghiệm,10A1,da_nop,6.25,10,1,submitted,")
    assert table[3] == "003,Lê Văn Vắng,10A2,khong_co_bai,,,,,,"


def test_the_readme_states_what_the_dossier_is_and_its_limits(exported):
    readme = members(exported.archive)["README.txt"].decode("utf-8")

    assert "Ca sáng 10A1" in readme
    assert exported.key_fingerprint in readme
    # ADR-019 point 5 and ADR-020 point 2, in plain words.
    assert "quản trị máy chủ" in readme
    assert "tín hiệu" in readme
    assert "đáp án" in readme


def test_the_readme_says_under_which_conditions_the_session_ran(exported):
    # ADR-020 point 4: anyone reading a result knows the conditions, and
    # the dossier claims no more protection than there was.
    readme = members(exported.archive)["README.txt"].decode("utf-8")

    assert "ĐIỀU KIỆN TỔ CHỨC" in readme
    assert "thi thử, không lấy điểm (mock)" in readme
    assert "có giám thị (supervised)" in readme
    assert "Không có chế độ thi ở máy trạm (kiosk)" in readme
    assert "chưa được ghi" not in readme
    assert "CẢNH BÁO" not in readme


def test_the_conditions_in_the_dossier_are_the_ones_stored_with_the_session(world, node_key):
    # A row changed around the software: the dossier states what the
    # Node holds, and the reader says that no session runs under that.
    ExamSession.objects.filter(pk=world.session.pk).update(purpose="graded")

    archive = _export(world).archive

    manifest = as_json(members(archive)["manifest.json"])
    assert manifest["conditions"] == {"protection_level": "supervised", "purpose": "graded"}
    readme = members(archive)["README.txt"].decode("utf-8")
    assert "lấy điểm (graded)" in readme
    assert "thi thử" not in readme
    assert "CẢNH BÁO: phần mềm không tổ chức ca nào" in readme
    problems = _problems(archive, trusted_public_key=raw_public(node_key))
    assert len(problems) == 1
    assert "manifest.json: the conditions of the session" in problems[0]
    assert "ADR-020 point 5" in problems[0]


def test_a_level_the_node_holds_is_stated_as_it_is_held(world, node_key):
    ExamSession.objects.filter(pk=world.session.pk).update(protection_level="kiosk")

    archive = _export(world).archive

    manifest = as_json(members(archive)["manifest.json"])
    assert manifest["conditions"] == {"protection_level": "kiosk", "purpose": "mock"}
    readme = members(archive)["README.txt"].decode("utf-8")
    assert "Mức bảo vệ:    chế độ thi ở máy trạm (kiosk)" in readme
    # What the supervised level means is said of the supervised level only.
    assert "Phần mềm từ chối ca lấy điểm ở mức này" not in readme
    # And no more is said of the kiosk level than the Node can know.
    assert "không chứng minh máy đã thực sự" in readme
    assert "CẢNH BÁO" not in readme
    problems = _problems(archive, trusted_public_key=raw_public(node_key))
    # The level itself is one a session runs under. What gives the changed
    # row away is that the session's own log says otherwise.
    assert len(problems) == 1
    assert problems[0].startswith("events.json: event 1 (session.created) records")


def _verified_offline(archive, node_key, django_db_blocker):
    with django_db_blocker.block():
        return verify_dossier(read_dossier(archive), trusted_public_key=raw_public(node_key))


def test_the_readme_has_no_notice_when_the_log_recorded_the_conditions(
    exported, node_key, django_db_blocker
):
    conditions = readme_conditions(exported.archive)

    assert "Lưu ý" not in conditions
    assert "Mức bảo vệ: có giám thị (supervised)" in conditions
    assert "giám thị có mặt trong phòng" in conditions
    assert _verified_offline(exported.archive, node_key, django_db_blocker).notes == ()


def test_the_readme_says_when_the_log_never_recorded_the_conditions(
    node_key, monkeypatch, django_db_blocker
):
    # A session planned before conditions were recorded: its row holds the
    # defaults of migration 0013, its first event neither value.
    origin_recorded_as(monkeypatch, without_conditions)

    archive = _export(played_session()).archive

    conditions = readme_conditions(archive)
    # Before the values it is about, and nowhere else.
    assert conditions.startswith(UNRECORDED_NOTICE + " Mục đích:")
    assert members(archive)["README.txt"].decode("utf-8").count("Lưu ý:") == 1
    # The values are stated as what they are: stored, not witnessed.
    assert "Mục đích: thi thử, không lấy điểm (mock) -- giá trị Node đang lưu" in conditions
    assert "Mức bảo vệ: supervised -- giá trị Node đang lưu" in conditions
    assert "Hồ sơ không chứng minh ca này đã diễn ra như vậy" in conditions
    # What the level does not do holds whatever was decided.
    assert "Không có chế độ thi ở máy trạm (kiosk)" in conditions
    # The reader, offline, finds the same: nothing wrong, and a note.
    verification = _verified_offline(archive, node_key, django_db_blocker)
    assert verification.problems == ()
    assert verification.trusted is True
    assert len(verification.notes) == 1


@pytest.mark.parametrize(
    "recorded",
    [
        {"purpose": "mock"},
        {"protection_level": "supervised"},
        {"purpose": None, "protection_level": None},
        {"purpose": ["mock"], "protection_level": 1},
        {"purpose": "graded", "protection_level": "kiosk"},
    ],
    ids=["purpose-only", "level-only", "null", "malformed", "contradicts"],
)
def test_the_readme_does_not_pass_a_wrong_record_off_as_a_missing_one(
    node_key, monkeypatch, django_db_blocker, recorded
):
    origin_recorded_as(monkeypatch, lambda details: {**without_conditions(details), **recorded})

    archive = _export(played_session()).archive

    assert "Lưu ý" not in readme_conditions(archive)
    verification = _verified_offline(archive, node_key, django_db_blocker)
    assert len(verification.problems) == 1
    assert verification.notes == ()


def test_the_readme_has_no_notice_when_the_log_has_two_beginnings(
    node_key, monkeypatch, django_db_blocker
):
    origin_recorded_as(monkeypatch, without_conditions)
    world = played_session()
    record_event(world.session, actor=SYSTEM_ACTOR, action="package.unlocked")

    archive = _export(world).archive

    assert "Lưu ý" not in readme_conditions(archive)
    verification = _verified_offline(archive, node_key, django_db_blocker)
    assert len(verification.problems) == 1
    assert verification.notes == ()


def test_the_readme_has_no_notice_when_the_log_has_no_beginning(
    node_key, monkeypatch, django_db_blocker
):
    def renamed(session, *, action, **fields):
        action = "session.planned" if action == "session.created" else action
        return record_event(session, action=action, **fields)

    monkeypatch.setattr("linuxlab.exam.sessions.record_event", renamed)

    archive = _export(played_session()).archive

    assert "Lưu ý" not in readme_conditions(archive)
    verification = _verified_offline(archive, node_key, django_db_blocker)
    assert len(verification.problems) == 1
    assert verification.notes == ()


# --- reading: no database --------------------------------------------------------------------


def test_an_untouched_dossier_verifies_with_no_database(exported, node_key, django_db_blocker):
    with django_db_blocker.block():
        dossier = read_dossier(exported.archive)
        plain = verify_dossier(dossier)
        trusted = verify_dossier(dossier, trusted_public_key=raw_public(node_key))

    assert plain.problems == ()
    assert plain.intact is True
    assert plain.signature_valid is True
    assert plain.trusted is None
    assert plain.key_fingerprint == exported.key_fingerprint
    assert trusted.problems == ()
    assert trusted.trusted is True


def test_a_dossier_signed_by_another_key_is_not_trusted(exported, django_db_blocker):
    other = raw_public(new_signing_key())

    with django_db_blocker.block():
        verification = verify_dossier(read_dossier(exported.archive), trusted_public_key=other)

    assert verification.signature_valid is True
    assert verification.trusted is False
    assert verification.intact is False
    assert verification.problems == ("signature.json: the dossier is not signed by the trusted key",)


def test_a_candidates_paper_answers_and_score_are_rebuilt_with_no_database(
    node_key, django_db_blocker
):
    world = World().start()
    shown = candidate_paper(world.attempt("001"))
    given = world.answer("001", right=5)
    world.hand_in("002", right=8)
    hand_in_attempt(world.attempt("001"))
    world.close()
    variant = world.attempt("001").variant
    grading = ExamGrading.objects.get(submission__attempt=world.attempt("001"))
    archive = _export(world).archive

    with django_db_blocker.block():
        rebuilt = rebuild_candidate(read_dossier(archive), "001")

    assert rebuilt["candidate"]["display_name"] == "Nguyễn Văn Thử"
    assert rebuilt["attempt"]["variant"] == variant
    # The paper is the one the candidate was shown: same questions, same
    # order, same order of choices, same texts.
    questions = [question for section in rebuilt["paper"] for question in section["questions"]]
    shown_questions = [question for section in shown["sections"] for question in section["questions"]]
    assert [
        {name: question[name] for name in shown_questions[0]} for question in questions
    ] == shown_questions
    # The answers are the ones the candidate gave.
    assert {question["question_public_id"]: question["answer"] for question in questions} == {
        question: {"selected_option_id": option} for question, option in given.items()
    }
    # The score is computed again from the dossier, and is the Node's.
    assert rebuilt["score"] == "6.25" == format(grading.score.normalize(), "f")
    assert rebuilt["max_score"] == "10"
    assert [
        (g["number"], g["kind"], g["score"], g["recomputed_score"], g["in_force"])
        for g in rebuilt["gradings"]
    ] == [(1, "initial", "6.25", "6.25", True)]
    assert sum(question["correct"] for question in questions) == 5
    assert rebuilt["submission"]["sealed_how"] == "submitted"


def test_any_candidate_is_rebuilt_including_one_who_never_came(exported, django_db_blocker):
    with django_db_blocker.block():
        dossier = read_dossier(exported.archive)
        scores = {number: rebuild_candidate(dossier, number)["score"] for number in ("001", "002")}
        absent = rebuild_candidate(dossier, "003")
        with pytest.raises(LookupError):
            rebuild_candidate(dossier, "999")

    assert scores == {"001": "10", "002": "6.25"}
    assert absent["candidate"]["display_name"] == "Lê Văn Vắng"
    assert (absent["attempt"], absent["submission"], absent["score"]) == (None, None, None)
    assert absent["paper"] == []
    assert absent["gradings"] == []


def test_the_history_of_a_candidate_is_in_the_dossier(world, exported, django_db_blocker):
    with django_db_blocker.block():
        history = rebuild_candidate(read_dossier(exported.archive), "001")["history"]

    actions = [event["action"] for event in history]
    assert "submission.sealed" in actions
    assert "submission.graded" in actions
    assert actions.index("submission.sealed") < actions.index("submission.graded")
    assert [event["sequence"] for event in history] == sorted(event["sequence"] for event in history)
    for event in history:
        assert set(event) >= {"sequence", "occurred_at", "actor_kind", "action", "workstation", "reason"}
    # Nothing of another candidate.
    other = str(world.attempt("002").candidate.public_id)
    assert other not in json.dumps(history)


def test_a_regrade_is_in_the_dossier_beside_the_first_grading(node_key, django_db_blocker):
    world = played_session()
    question = next(iter(world.key))
    corrected = world.corrected_version(question)
    regrade_session(
        world.session,
        actor=world.teacher,
        reason="Đáp án câu 1 sai",
        corrections={question: corrected},
    )
    archive = _export(world).archive

    with django_db_blocker.block():
        dossier = read_dossier(archive)
        verification = verify_dossier(dossier)
        first = rebuild_candidate(dossier, "001")

    assert verification.problems == ()
    assert [
        (g["number"], g["kind"], g["reason"], g["score"], g["recomputed_score"], g["in_force"])
        for g in first["gradings"]
    ] == [
        (1, "initial", "", "10", "10", False),
        (2, "regrade", "Đáp án câu 1 sai", "8.75", "8.75", True),
    ]
    assert first["score"] == "8.75"
    # The corrected version travels with the dossier: without it the
    # regrade could not be computed again.
    versions = {
        (record["question_public_id"], record["version"])
        for record in as_json(members(archive)["questions.json"])
    }
    assert (question, corrected) in versions
    assert (question, 1) in versions
    table = members(archive)["results.csv"].decode("utf-8-sig").splitlines()
    assert table[1].startswith("001,Nguyễn Văn Thử,10A1,da_nop,8.75,10,2,submitted,")


# --- reading: what is not a dossier ----------------------------------------------------------


def test_what_is_not_an_archive_is_refused(django_db_blocker):
    with django_db_blocker.block():
        for content in (b"", b"not a zip", "text"):
            with pytest.raises(DossierError):
                read_dossier(content)


def test_a_missing_or_an_extra_or_a_repeated_file_is_refused(exported):
    files = members(exported.archive)

    without = dict(files)
    del without["events.json"]
    with pytest.raises(DossierError, match="events.json"):
        read_dossier(pack(without))

    with pytest.raises(DossierError, match="notes.txt"):
        read_dossier(pack({**files, "notes.txt": b"x"}))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
        with pytest.warns(UserWarning):
            bundle.writestr("roster.json", b"[]")
    with pytest.raises(DossierError, match="more than once"):
        read_dossier(buffer.getvalue())


def test_a_manifest_of_another_format_is_refused(exported):
    for change in (
        lambda manifest: {**manifest, "format_version": 2},
        lambda manifest: {**manifest, "type": "exam"},
        lambda manifest: {**manifest, "files": "none"},
        lambda manifest: [],
    ):
        with pytest.raises(DossierError):
            read_dossier(_forge(exported.archive, manifest=change, fix_manifest=False))


def test_a_file_that_is_not_json_is_refused(exported):
    files = members(exported.archive)

    with pytest.raises(DossierError, match="roster.json"):
        read_dossier(pack({**files, "roster.json": b"{"}))
    with pytest.raises(DossierError, match="signature.json"):
        read_dossier(pack({**files, "signature.json": b"[]"}))


def test_an_oversized_archive_is_refused(exported, monkeypatch):
    monkeypatch.setattr("linuxlab.exam.dossier_reader._MAX_TOTAL_BYTES", 1000)

    with pytest.raises(DossierError, match="too large"):
        read_dossier(exported.archive)


# --- reading: tampering ----------------------------------------------------------------------


def _first_answer(submissions):
    answers = submissions[0]["payload"]["answers"]
    question = min(answers)
    current = answers[question]["selected_option_id"]
    answers[question] = {"selected_option_id": "abcd"[("abcd".index(current) + 1) % 4]}
    return submissions


def _rename(roster):
    roster[0]["display_name"] = "Người Khác"
    return roster


def _raise_score(gradings):
    row = next(row for row in gradings if row["score"] != "10")
    row["score"] = "10"
    row["outcome"]["score"] = "10"
    return gradings


def _drop_event(events):
    del events[3]
    return events


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("submissions.json", _first_answer),
        ("roster.json", _rename),
        ("gradings.json", _raise_score),
        ("events.json", _drop_event),
        ("questions.json", lambda questions: questions[:-1]),
        ("attempts.json", lambda attempts: attempts[:1]),
        ("staff.json", lambda staff: staff[:1]),
        ("exam-version.json", lambda version: {**version, "version": 9}),
    ],
)
def test_a_changed_file_no_longer_matches_the_manifest(exported, django_db_blocker, name, change):
    forged = _forge(exported.archive, {name: change}, fix_manifest=False)

    with django_db_blocker.block():
        problems = _problems(forged)

    assert f"{name}: does not match the hash in the manifest" in problems


def test_a_changed_text_file_no_longer_matches_the_manifest(exported):
    files = members(exported.archive)
    for name in ("results.csv", "README.txt"):
        forged = pack({**files, name: files[name] + b"x"})

        assert f"{name}: does not match the hash in the manifest" in _problems(forged)


def _conditions(**values):
    def change(manifest):
        manifest["conditions"] = values
        return manifest

    return change


@pytest.mark.parametrize(
    "conditions",
    [
        {"purpose": "graded", "protection_level": "supervised"},
        {"purpose": "graded", "protection_level": "kiosk"},
        {"purpose": None, "protection_level": None},
        {"purpose": "mock", "protection_level": "high"},
        {"purpose": "mock"},
        {"purpose": "mock", "protection_level": "supervised", "proctored": True},
    ],
)
def test_conditions_no_session_runs_under_are_a_problem_even_when_signed(
    exported, node_key, django_db_blocker, conditions
):
    # Signed again with the Node's own key: only the content gives it away.
    forged = _forge(exported.archive, manifest=_conditions(**conditions), signing_key=node_key)

    with django_db_blocker.block():
        verification = verify_dossier(read_dossier(forged), trusted_public_key=raw_public(node_key))

    assert verification.signature_valid
    assert verification.trusted
    assert len(verification.problems) == 1
    assert verification.problems[0].startswith("manifest.json: the conditions of the session")
    assert not verification.intact


def test_a_manifest_without_conditions_is_a_problem(exported, node_key):
    def without(manifest):
        del manifest["conditions"]
        return manifest

    forged = _forge(exported.archive, manifest=without, signing_key=node_key)

    problems = _problems(forged, trusted_public_key=raw_public(node_key))

    assert problems == ["manifest.json: not what the format says: it could not be checked"]


# The conditions the manifest states against the ones the log recorded when
# the session began (E13 F01). Every dossier here has its log chained again
# and is signed with the Node's own key: only what the log says is wrong.


def _package_log(*, refusals=2):
    """The log of a session that came in a package: the import and every
    refused unlock come before the event that records its conditions."""

    def change(events):
        created = events[0]
        assert created["action"] == "session.created"

        def of_the_package(action, **details):
            return {
                **created,
                "actor_kind": "system",
                "actor_public_id": None,
                "role": "",
                "action": action,
                "details": details,
            }

        return [
            of_the_package("package.imported"),
            *[
                of_the_package("package.unlock_refused", reason="wrong_code")
                for _ in range(refusals)
            ],
            of_the_package("package.unlocked", purpose="mock", protection_level="supervised"),
            *events[1:],
        ]

    return change


def _then(*changes):
    def change(events):
        for one in changes:
            events = one(events)
        return events

    return change


# Both ways a session's log can begin: planned here, or unlocked here.
BEGINNINGS = pytest.mark.parametrize(
    "beginning", [_then(), _package_log()], ids=["planned", "unlocked"]
)


@pytest.fixture
def verified(exported, node_key, django_db_blocker):
    """Verifies the dossier with another log, against the Node's key and
    with the database blocked."""

    def verify(change, conditions=None):
        archive = with_log(exported.archive, change, node_key, conditions=conditions)
        with django_db_blocker.block():
            verification = verify_dossier(
                read_dossier(archive), trusted_public_key=raw_public(node_key)
            )
        # Whatever is wrong with the conditions, the signature is not.
        assert verification.signature_valid is True
        assert verification.trusted is True
        return verification

    return verify


@pytest.mark.parametrize("refusals", [None, 0, 3])
def test_conditions_the_log_recorded_as_the_manifest_states_them_verify(verified, refusals):
    beginning = _then() if refusals is None else _package_log(refusals=refusals)

    verification = verified(beginning)

    assert verification.problems == ()
    assert verification.notes == ()
    assert verification.intact is True


@BEGINNINGS
@pytest.mark.parametrize(
    ("purpose", "level"), [("graded", "supervised"), ("mock", "kiosk"), ("graded", "kiosk")]
)
def test_a_log_that_recorded_other_conditions_than_the_manifest_states_is_a_problem(
    verified, beginning, purpose, level
):
    verification = verified(_then(beginning, origin_says(purpose=purpose, protection_level=level)))

    assert verification.intact is False
    (problem,) = verification.problems
    assert problem.startswith("events.json: event ")
    # Both sides are named, so that an operator knows what to look for.
    assert f"purpose '{purpose}' and protection level '{level}'" in problem
    assert "purpose 'mock' and protection level 'supervised'" in problem


@pytest.mark.parametrize(
    ("purpose", "level"), [("graded", "supervised"), ("graded", "kiosk")]
)
def test_a_refused_pair_is_a_problem_also_when_the_log_and_the_manifest_agree(
    verified, purpose, level
):
    pair = {"purpose": purpose, "protection_level": level}

    verification = verified(origin_says(**pair), conditions=pair)

    assert verification.intact is False
    (problem,) = verification.problems
    assert problem.startswith("manifest.json: the conditions of the session are not ones")


@BEGINNINGS
@pytest.mark.parametrize(
    ("recorded", "missing"),
    [({"purpose": "mock"}, "protection_level"), ({"protection_level": "supervised"}, "purpose")],
)
def test_a_log_that_recorded_one_condition_only_is_a_problem(
    verified, beginning, recorded, missing
):
    # The one that is there agrees with the manifest: that is not enough.
    verification = verified(_then(beginning, origin_says(**recorded)))

    assert verification.intact is False
    assert verification.notes == ()
    (problem,) = verification.problems
    assert f"records no {missing}" in problem


@pytest.mark.parametrize(
    ("purpose", "level"),
    [
        (None, None),
        ("mock", None),
        ("", "supervised"),
        ("MOCK", "supervised"),
        (["mock"], "supervised"),
        ("mock", {"level": "supervised"}),
        (True, 1),
    ],
)
def test_malformed_conditions_in_the_log_are_a_problem_and_no_historical_absence(
    verified, purpose, level
):
    verification = verified(origin_says(purpose=purpose, protection_level=level))

    assert verification.intact is False
    assert verification.notes == ()
    assert len(verification.problems) == 1


def test_details_that_are_no_object_are_a_problem_and_no_historical_absence(verified):
    def no_object(events):
        events[0]["details"] = ["mock", "supervised"]
        return events

    verification = verified(no_object)

    assert verification.intact is False
    assert verification.notes == ()


@pytest.mark.parametrize(
    "second",
    [
        {"purpose": "graded", "protection_level": "kiosk"},
        {"purpose": "mock", "protection_level": "supervised"},
        {},
    ],
    ids=["contradicts", "repeats", "records-nothing"],
)
@pytest.mark.parametrize("contradicting_comes_first", [False, True])
def test_a_log_with_two_beginnings_is_a_problem_whichever_would_fit(
    verified, second, contradicting_comes_first
):
    def twice(events):
        other = copy.deepcopy(events[0])
        other["action"] = "package.unlocked"
        other["details"] = second
        events.insert(0 if contradicting_comes_first else 1, other)
        return events

    verification = verified(twice)

    assert verification.intact is False
    assert verification.notes == ()
    (problem,) = verification.problems
    assert "events 1, 2" in problem


def test_a_log_without_a_beginning_is_a_problem(verified):
    verification = verified(lambda events: events[1:])

    assert verification.intact is False
    assert verification.notes == ()
    (problem,) = verification.problems
    assert "no session.created or package.unlocked event" in problem


@BEGINNINGS
def test_a_log_from_before_conditions_were_recorded_verifies_with_a_note(verified, beginning):
    # A session planned before migration 0013: its event holds neither
    # field, its row got mock/supervised from the migration. Nothing
    # contradicts the manifest, and nothing in the log supports it. A log
    # that ought to hold them and does not looks exactly the same.
    verification = verified(_then(beginning, origin_says()))

    assert verification.problems == ()
    assert verification.intact is True
    (note,) = verification.notes
    assert "records neither the purpose nor the protection level" in note
    assert "not evidence" in note


def test_an_earlier_dossier_that_states_no_conditions_is_signed_trusted_and_a_problem(verified):
    # As exported before the conditions were stored with a session (E13
    # F02): format 1 as well, both values null, nothing in the log.
    verification = verified(
        origin_says(), conditions={"purpose": None, "protection_level": None}
    )

    assert verification.intact is False
    (problem,) = verification.problems
    assert problem.startswith("manifest.json: the conditions of the session")


def test_a_manifest_changed_to_fit_no_longer_matches_the_signature(exported, node_key):
    forged = _forge(exported.archive, {"roster.json": _rename})

    verification = verify_dossier(read_dossier(forged), trusted_public_key=raw_public(node_key))

    assert verification.signature_valid is False
    assert "signature.json: the signature does not match the manifest" in verification.problems


def test_a_dossier_signed_again_by_a_forger_fails_against_the_nodes_key(exported, node_key):
    forged = _forge(exported.archive, {"roster.json": _rename}, signing_key=new_signing_key())

    alone = verify_dossier(read_dossier(forged))
    against_node = verify_dossier(read_dossier(forged), trusted_public_key=raw_public(node_key))

    # Without a key to trust, a forger's signature is a valid signature:
    # the reader says whose key signed, and the caller must compare.
    assert alone.signature_valid is True
    assert alone.trusted is None
    assert alone.key_fingerprint != signing_key_fingerprint(raw_public(node_key))
    assert against_node.trusted is False
    assert "signature.json: the dossier is not signed by the trusted key" in against_node.problems


def test_a_signature_file_that_names_another_key_than_it_holds_is_refused(exported):
    def lie(signature):
        signature["key_fingerprint"] = "0" * 64
        return signature

    forged = _forge(exported.archive, {"signature.json": lie}, fix_manifest=False)

    assert "signature.json: the fingerprint is not that of the key" in _problems(forged)


# The checks below hold even when the forger signs: here the test signs
# the forged dossier with the Node's own key, as someone who had stolen
# it would, and each inner inconsistency still shows.


def _resigned(exported, node_key, changes, manifest=None):
    return _forge(exported.archive, changes, manifest=manifest, signing_key=node_key)


def test_a_changed_answer_breaks_the_content_hash(exported, node_key, django_db_blocker):
    forged = _resigned(exported, node_key, {"submissions.json": _first_answer})

    with django_db_blocker.block():
        problems = _problems(forged, trusted_public_key=raw_public(node_key))

    assert any(
        problem.startswith("submissions.json: candidate ")
        and problem.endswith("the content does not match the content hash")
        for problem in problems
    )


def test_a_changed_answer_with_a_new_hash_disagrees_with_the_sealing_event(exported, node_key):
    def rehash(submissions):
        submissions = _first_answer(submissions)
        submissions[0]["content_hash"] = submission_content_hash(submissions[0]["payload"])
        return submissions

    problems = _problems(_resigned(exported, node_key, {"submissions.json": rehash}))

    assert any(
        problem.endswith("no sealing event with this content hash in the log")
        for problem in problems
    )


def test_a_changed_score_is_found_by_grading_again(exported, node_key):
    problems = _problems(_resigned(exported, node_key, {"gradings.json": _raise_score}))

    assert "gradings.json: candidate 002, grading 1: the recomputed outcome differs" in problems
    assert "results.csv: does not match the records" in problems


def test_rebuilding_shows_the_score_computed_again_not_the_one_written_down(exported, node_key):
    forged = _resigned(exported, node_key, {"gradings.json": _raise_score})

    rebuilt = rebuild_candidate(read_dossier(forged), "002")

    (grading,) = rebuilt["gradings"]
    assert (grading["score"], grading["recomputed_score"]) == ("10", "6.25")
    assert rebuilt["score"] == "6.25"


def test_a_changed_answer_key_is_found_by_grading_again(exported, node_key):
    def flip_keys(questions):
        for record in questions:
            current = record["answer_key"]["correct_option_id"]
            record["answer_key"]["correct_option_id"] = "abcd"[("abcd".index(current) + 1) % 4]
        return questions

    problems = _problems(_resigned(exported, node_key, {"questions.json": flip_keys}))

    assert "gradings.json: candidate 001, grading 1: the recomputed outcome differs" in problems


def test_a_removed_event_breaks_the_chain(exported, node_key):
    problems = _problems(_resigned(exported, node_key, {"events.json": _drop_event}))

    assert "events.json: event 5: events 4 to 4 are missing" in problems


def test_a_changed_event_breaks_its_hash(exported, node_key):
    def change_reason(events):
        events[2]["reason"] = "lý do khác"
        return events

    problems = _problems(_resigned(exported, node_key, {"events.json": change_reason}))

    assert "events.json: event 3: the event's hash does not match its content" in problems


def test_a_log_cut_at_the_end_does_not_end_where_the_manifest_says(exported, node_key):
    problems = _problems(_resigned(exported, node_key, {"events.json": lambda events: events[:-1]}))

    assert "events.json: the log does not end where the manifest says" in problems


def test_events_of_another_session_are_not_this_sessions_log(exported, node_key):
    def other_session(manifest):
        manifest["session"]["public_id"] = "99999999-2222-4333-8444-555555555555"
        return manifest

    problems = _problems(_resigned(exported, node_key, {}, manifest=other_session))

    assert any("the event's hash does not match its content" in problem for problem in problems)


def test_a_variant_that_its_seed_does_not_produce_is_found(exported, node_key):
    def reorder(attempts):
        items = attempts[0]["variant"]["sections"][0]["items"]
        items[0], items[1] = items[1], items[0]
        return attempts

    problems = _problems(_resigned(exported, node_key, {"attempts.json": reorder}))

    assert any(
        problem.startswith("attempts.json: candidate ")
        and problem.endswith("the variant does not rebuild from its seed")
        for problem in problems
    )
    assert any(
        problem.endswith("the variant is not the one of the attempt") for problem in problems
    )


def test_a_paper_that_is_not_the_frozen_one_is_found(exported, node_key):
    def shorten(version):
        version["payload"]["duration_minutes"] = 90
        return version

    problems = _problems(_resigned(exported, node_key, {"exam-version.json": shorten}))

    assert "exam-version.json: the content does not match the content hash" in problems


def test_a_submission_of_nobody_on_the_roster_is_found(exported, node_key):
    problems = _problems(_resigned(exported, node_key, {"roster.json": lambda roster: roster[1:]}))

    assert any("is not on the roster" in problem for problem in problems)
    assert "manifest.json: the counts do not match the records" in problems


def test_a_removed_grading_is_found(exported, node_key):
    problems = _problems(_resigned(exported, node_key, {"gradings.json": lambda gradings: gradings[1:]}))

    assert any(problem.endswith("has no grading") for problem in problems)


def test_a_changed_results_table_is_found(exported, node_key):
    files = members(exported.archive)
    files["results.csv"] = files["results.csv"].replace(b"6.25", b"9.75")
    forged = _forge(pack(files), {}, signing_key=node_key)

    assert "results.csv: does not match the records" in _problems(forged)


def test_records_that_are_not_what_the_format_says_are_problems_not_crashes(exported, node_key):
    for name in sorted(DATA_FILES - {"README.txt", "results.csv"}):
        for junk in ([], {}, [1, "x", None], {"payload": 3}):
            forged = _resigned(exported, node_key, {name: lambda _, junk=junk: copy.deepcopy(junk)})

            assert _problems(forged), (name, junk)


# --- a damaged Node ---------------------------------------------------------------------------


def test_a_submission_changed_behind_the_application_shows_in_the_dossier(world):
    submission = ExamSubmission.objects.order_by("pk").first()
    payload = copy.deepcopy(submission.payload)
    question = min(payload["answers"])
    current = payload["answers"][question]["selected_option_id"]
    payload["answers"][question] = {
        "selected_option_id": "abcd"[("abcd".index(current) + 1) % 4]
    }
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE exam_examsubmission SET payload = %s WHERE id = %s",
            [json.dumps(payload), submission.pk],
        )

    exported = _export(world)

    manifest = as_json(members(exported.archive)["manifest.json"])
    assert manifest["checks_at_export"]["submissions"] == [
        {
            "submission_public_id": str(submission.public_id),
            "problems": ["the content does not match the content hash"],
        }
    ]
    problems = _problems(exported.archive)
    assert any(
        problem.endswith("the content does not match the content hash") for problem in problems
    )
    assert "manifest.json: the Node found problems when it exported" in problems
