"""A small exam session played from planning to closing, for the tests of
the session dossier (Phase 2 backlog E13). All data is synthetic.
"""

import base64
import hashlib
import io
import json
import uuid
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import Question
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import get_attempt, hand_in_attempt
from linuxlab.exam.clock import release_paper
from linuxlab.exam.events import GENESIS_HASH, _hash_fields, record_event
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
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.sync.dossier_keys import signing_key_fingerprint

Role = RoleAssignment.Role
NODE_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
ROSTER = (
    "candidate_number,display_name,group_label\n"
    "001,Nguyễn Văn Thử,10A1\n"
    "002,Trần Thị Nghiệm,10A1\n"
    "003,Lê Văn Vắng,10A2"
)


def private_pem(private_key):
    return private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def public_pem(private_key):
    return private_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)


def raw_public(private_key):
    return private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def new_signing_key():
    return Ed25519PrivateKey.generate()


def make_paper():
    """A frozen paper of 8 questions worth 1.25 points each, and its
    answer key: question public_id (text) -> correct option."""
    registry = build_default_question_registry()
    key = {}
    number = 0
    for level in QUESTION_LEVELS:
        for _ in range(2):
            correct = "abcd"[number % 4]
            question = create_question(name=f"q{number}")
            version = create_question_version(
                question,
                "single_choice",
                {"prompt": f"Câu hỏi số {number}?", "options": OPTIONS},
                {"correct_option_id": correct},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, registry)
            key[str(question.public_id)] = correct
            number += 1
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": 2, "points_each": "1.25"}
            for level in QUESTION_LEVELS
        ],
    )
    exam_version = freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )
    return exam_version, key


def make_teacher(username="giao-vien"):
    account = Account.objects.create_user(username=username)
    assign_role(account=account, role=Role.INSTRUCTOR, context=None)
    return account


class World:
    """One session and the people around it."""

    def __init__(
        self,
        *,
        name="Ca sáng 10A1",
        paper=None,
        teacher=None,
        suffix="",
        protection_level="supervised",
    ):
        self.exam_version, self.key = paper or make_paper()
        self.teacher = teacher or make_teacher()
        self.invigilator = Account.objects.create_user(
            username=f"giam-thi{suffix}", last_name="Phạm", first_name="Giám Thị"
        )
        self.supervisor = Account.objects.create_user(username=f"hieu-truong{suffix}")
        self.session = create_exam_session(
            exam_version=self.exam_version,
            name=name,
            actor=self.teacher,
            protection_level=protection_level,
        )
        import_roster(self.session, ROSTER, actor=self.teacher)
        assign_session_staff(
            self.session, self.invigilator, Role.EXAM_INVIGILATOR, actor=self.teacher
        )
        assign_session_staff(
            self.session, self.supervisor, Role.EXAM_SUPERVISOR, actor=self.teacher
        )
        self.codes = {
            candidate.candidate_number: code
            for candidate, code in issue_access_codes(self.session, actor=self.teacher)
        }

    def start(self, numbers=("001", "002")):
        """The session opens, the named candidates sign in, the paper is
        released. 003 stays away."""
        open_session(self.session, actor=self.invigilator)
        for number in numbers:
            sign_in_candidate(self.session, number, self.codes[number])
        release_paper(self.session, actor=self.invigilator)
        return self

    def attempt(self, number):
        return get_attempt(get_candidate(self.session, number))

    def answer(self, number, right):
        """The candidate answers every question, `right` of them
        correctly. Returns the answers given: question -> option."""
        attempt = self.attempt(number)
        given = {}
        for index, (question, correct) in enumerate(self.key.items()):
            option = correct if index < right else "abcd"[("abcd".index(correct) + 1) % 4]
            save_response(attempt, question, {"selected_option_id": option}, save_id=uuid.uuid4())
            given[question] = option
        return given

    def hand_in(self, number, right=8):
        self.answer(number, right)
        return hand_in_attempt(self.attempt(number))

    def close(self):
        return close_session(self.session, actor=self.invigilator)

    def corrected_version(self, question):
        """The teacher publishes a new version of the question whose key
        names the next option; returns its version number."""
        correct = self.key[question]
        version = create_question_version(
            Question.objects.get(public_id=question),
            "single_choice",
            {"prompt": "Câu hỏi đã đính chính?", "options": OPTIONS},
            {"correct_option_id": "abcd"[("abcd".index(correct) + 1) % 4]},
            {"max_score": 1},
        )
        return publish_question_version(version, build_default_question_registry()).version


def played_session(**kwargs):
    """001 hands in everything right (10 points), 002 five right (6.25),
    003 never comes; the session is closed."""
    world = World(**kwargs).start()
    world.hand_in("001", right=8)
    world.hand_in("002", right=5)
    world.close()
    return world


# --- taking an archive apart and putting it together again ----------------------------------


def members(archive):
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


def pack(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def as_json(content):
    return json.loads(content.decode("utf-8"))


def to_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def signature_file(manifest_bytes, signing_key):
    """The signature.json of a manifest signed with this key."""
    public_key = raw_public(signing_key)
    return to_json(
        {
            "algorithm": "ed25519",
            "key_fingerprint": signing_key_fingerprint(public_key),
            "public_key": base64.b64encode(public_key).decode("ascii"),
            "signature": base64.b64encode(signing_key.sign(manifest_bytes)).decode("ascii"),
        }
    )


# The two events a session's log takes its conditions from.
ORIGIN_ACTIONS = ("session.created", "package.unlocked")


def with_log(archive, change, signing_key, *, conditions=None):
    """The dossier a Node would have exported had its log been
    `change(events)`: numbered and hash-chained again, the manifest
    naming its end, its count and its file hash, and signed with
    `signing_key`. So nothing but what the log SAYS can be found wrong.
    `conditions` replaces the ones the manifest states."""
    files = members(archive)
    manifest = as_json(files["manifest.json"])
    events = change(as_json(files["events.json"]))
    previous_hash = GENESIS_HASH
    for sequence, event in enumerate(events, start=1):
        event.pop("event_hash", None)
        event.update(sequence=sequence, previous_hash=previous_hash)
        previous_hash = event["event_hash"] = _hash_fields(event)
    files["events.json"] = to_json(events)
    manifest["last_event"] = {"sequence": len(events), "event_hash": previous_hash}
    manifest["counts"]["events"] = len(events)
    if conditions is not None:
        manifest["conditions"] = conditions
    for entry in manifest["files"]:
        entry["sha256"] = hashlib.sha256(files[entry["name"]]).hexdigest()
        entry["bytes"] = len(files[entry["name"]])
    files["manifest.json"] = to_json(manifest)
    files["signature.json"] = signature_file(files["manifest.json"], signing_key)
    return pack(files)


def origin_says(**conditions):
    """A change for with_log(): the event the session began with records
    exactly these conditions -- none of them when called with nothing."""

    def change(events):
        (origin,) = [event for event in events if event["action"] in ORIGIN_ACTIONS]
        for name in ("purpose", "protection_level"):
            origin["details"].pop(name, None)
        origin["details"].update(conditions)
        return events

    return change


def origin_recorded_as(monkeypatch, change):
    """From here on the event a session begins with is written with the
    details `change(details)` returns, by the ordinary writer: a real
    log, hash-chained as ever, saying what a test needs it to say."""

    def write(session, *, action, details=None, **fields):
        if action in ORIGIN_ACTIONS:
            details = change(dict(details))
        return record_event(session, action=action, details=details, **fields)

    monkeypatch.setattr("linuxlab.exam.sessions.record_event", write)
    monkeypatch.setattr("linuxlab.exam.packages.record_event", write)


def without_conditions(details):
    """The details as they were before conditions were recorded."""
    return {
        name: value
        for name, value in details.items()
        if name not in ("purpose", "protection_level")
    }


# What README.txt says when the log records neither condition.
UNRECORDED_NOTICE = (
    "Lưu ý: Nhật ký gốc không ghi nhận mục đích và mức bảo vệ của ca thi. "
    "Các giá trị dưới đây là dữ liệu Node lưu tại thời điểm xuất hồ sơ. "
    "Hồ sơ không chứng minh được điều kiện đã được xác lập khi lập ca."
)


def readme_conditions(archive):
    """The part of README.txt about the conditions, on one line."""
    readme = members(archive)["README.txt"].decode("utf-8")
    return " ".join(readme.split("ĐIỀU KIỆN TỔ CHỨC")[1].split("GIỚI HẠN CẦN BIẾT")[0].split())
