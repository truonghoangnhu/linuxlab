"""Exporting the dossier of a session (Phase 2 backlog E13; ADR-017 point
9; ADR-019 point 3; requirement R43).

A Node exports, for one closed session, a self-contained archive: the
frozen paper, the questions it names, the roster and the staff, every
candidate's variant, the sealed submissions, every grading and the whole
event log -- with the SHA-256 of every file in a manifest and the Node's
signature over the manifest. linuxlab.exam.dossier_reader describes the
format and reads it with no database.

The export only READS the session: no submission, grading or event is
changed, and the one thing it writes is the ExamEvent that says a
dossier was exported, by whom, with which manifest hash. That event is
therefore not in the dossier it describes; it is in the next one.

What the dossier holds, and what that means:

- It holds the questions WITH THEIR ANSWER KEYS -- through
  linuxlab.assessment.archive, never read here -- because without them
  no score could be computed again. It is an archive for the school's
  safe, never for a browser.
- It holds the roster fields of ADR-018 point 1 and staff display names.
  It holds no access code, no hash of one, no password and no key but
  the PUBLIC half of the Node's signing key.
- Signing is linuxlab.sync.dossier_keys': this module hands it the
  manifest bytes and gets a signature back. It never sees the key.
"""

import base64
import datetime
import hashlib
import io
import uuid
import zipfile
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from linuxlab.assessment.archive import archive_question_version
from linuxlab.exam.conditions import ProtectionLevel, Purpose, conditions_problem
from linuxlab.exam.dossier_reader import (
    DATA_FILES,
    DOSSIER_FORMAT_VERSION,
    DOSSIER_TYPE,
    MANIFEST,
    SIGNATURE,
    canonical_json,
    conditions_never_recorded,
    counts,
    results_table,
)
from linuxlab.exam.events import event_record, record_event, verify_event_chain
from linuxlab.exam.models import (
    ExamAttempt,
    ExamCandidate,
    ExamEvent,
    ExamGrading,
    ExamSession,
    ExamSubmission,
)
from linuxlab.exam.sessions import SessionStateError, acting_role
from linuxlab.exam.staff import display_name
from linuxlab.exam.submissions import verify_submission
from linuxlab.identity.services import role_holders
from linuxlab.sync.dossier_keys import node_signing_key_fingerprint, sign_dossier_manifest

__all__ = [
    "DOSSIER_FORMAT_VERSION",
    "DossierExportError",
    "ExportedDossier",
    "export_session_dossier",
]

# Every member carries this timestamp: the archive says when it was made
# in its manifest, not in ZIP metadata.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


class DossierExportError(Exception):
    """This instance cannot export a dossier, or was asked wrongly."""


@dataclass(frozen=True)
class ExportedDossier:
    archive: bytes = field(repr=False)
    file_name: str
    # SHA-256 of manifest.json: what the session log records.
    manifest_sha256: str
    key_fingerprint: str


def _time(moment):
    return moment.isoformat() if moment is not None else None


def _decimal(amount):
    """A decimal as plain text without trailing zeros: 1.2500 -> "1.25"."""
    return format(amount.normalize(), "f")


def _roster(session):
    return [
        {
            "public_id": str(candidate.public_id),
            "candidate_number": candidate.candidate_number,
            "display_name": candidate.display_name,
            "group_label": candidate.group_label,
            "external_ref": candidate.external_ref,
        }
        for candidate in ExamCandidate.objects.filter(session=session).order_by("candidate_number")
    ]


def _staff(session):
    staff = [
        {
            "account_public_id": str(account.public_id),
            "display_name": display_name(account),
            "roles": list(roles),
        }
        for account, roles in role_holders(session.context)
    ]
    return sorted(staff, key=lambda member: member["account_public_id"])


def _attempts(session):
    return [
        {
            "public_id": str(attempt.public_id),
            "candidate_public_id": str(attempt.candidate.public_id),
            "variant": attempt.variant,
            "variant_signature": attempt.variant_signature,
            "state": attempt.state,
            "started_at": _time(attempt.started_at),
            "deadline": _time(attempt.deadline),
            "ended_at": _time(attempt.ended_at),
            "end_reason": attempt.end_reason,
        }
        for attempt in ExamAttempt.objects.filter(session=session)
        .select_related("candidate")
        .order_by("candidate__candidate_number")
    ]


def _submissions(session):
    stored = list(
        ExamSubmission.objects.filter(attempt__session=session)
        .select_related("attempt")
        .order_by("attempt__candidate__candidate_number")
    )
    records = [
        {
            "public_id": str(submission.public_id),
            "attempt_public_id": str(submission.attempt.public_id),
            "content_hash": submission.content_hash,
            "sealed_at": _time(submission.sealed_at),
            "sealed_how": submission.sealed_how,
            "payload": submission.payload,
        }
        for submission in stored
    ]
    problems = [
        {"submission_public_id": str(submission.public_id), "problems": found}
        for submission in stored
        if (found := verify_submission(submission))
    ]
    return records, problems


def _gradings(session):
    return [
        {
            "submission_public_id": str(grading.submission.public_id),
            "number": grading.number,
            "graded_at": _time(grading.graded_at),
            "reason": grading.reason,
            "outcome": grading.outcome,
            "score": _decimal(grading.score),
            "max_score": _decimal(grading.max_score),
        }
        for grading in ExamGrading.objects.filter(submission__attempt__session=session)
        .select_related("submission")
        .order_by("submission__attempt__candidate__candidate_number", "number")
    ]


def _questions(exam_version, gradings):
    """The record of every question version the paper names, and of every
    version a grading graded by (a regrade's corrected versions)."""
    wanted = {
        (item["question_public_id"], item["question_version"])
        for section in exam_version.payload["sections"]
        for item in section["items"]
    }
    for grading in gradings:
        for item in grading["outcome"]["items"]:
            wanted.add((item["question_public_id"], item["graded_version"]))
    return [archive_question_version(question, version) for question, version in sorted(wanted)]


class _View:
    """The gathered records, shaped as the reader's helpers expect."""

    def __init__(self, **members):
        self.__dict__.update(members)
        self.attempt_by_candidate = {a["candidate_public_id"]: a for a in self.attempts}
        self.submission_by_attempt = {s["attempt_public_id"]: s for s in self.submissions}
        self._gradings = {}
        for grading in self.gradings:
            self._gradings.setdefault(grading["submission_public_id"], []).append(grading)

    def in_force(self, submission):
        gradings = self._gradings.get(submission["public_id"])
        return gradings[-1] if gradings else None


# ADR-020 point 4, in plain words, for someone reading a result. The
# README claims no more protection than the level that was recorded.
_PURPOSE_TEXT = {
    Purpose.MOCK.value: "thi thử, không lấy điểm (mock)",
    Purpose.GRADED.value: "lấy điểm (graded)",
}
_PROTECTION_TEXT = {
    ProtectionLevel.SUPERVISED.value: "có giám thị (supervised)",
    ProtectionLevel.KIOSK.value: "chế độ thi ở máy trạm (kiosk)",
}
_SUPERVISED_MEANS = """\
Máy trạm đã đăng ký trước, giám thị có mặt trong phòng, tín hiệu rời cửa sổ
được báo về màn hình giám thị. Không có chế độ thi ở máy trạm (kiosk): phần
mềm không ngăn thí sinh mở ứng dụng khác, dùng thiết bị ngoài hay màn hình
thứ hai. Phần mềm từ chối ca lấy điểm ở mức này."""
_KIOSK_MEANS = """\
Như mức supervised, và mỗi máy trạm phải xuất trình chứng thư riêng do Node
này cấp thì thí sinh mới đăng nhập và làm bài được. Chứng thư cho biết hồ sơ
chế độ thi đã được cài trên máy đó. Hồ sơ này không chứng minh máy đã thực sự
bị khoá trong suốt ca, và không bảo vệ trước người có quyền quản trị máy trạm
hoặc máy chủ. Kết quả là của ca thi thử, không lấy điểm."""
# For a session whose log recorded neither value (as before migration
# 0013): the README then says what is stored, not how the session was run.
_CONDITIONS_UNRECORDED = """\
Lưu ý: Nhật ký gốc không ghi nhận mục đích và mức bảo vệ của ca thi. Các giá
trị dưới đây là dữ liệu Node lưu tại thời điểm xuất hồ sơ. Hồ sơ không chứng
minh được điều kiện đã được xác lập khi lập ca."""
_SUPERVISED_UNRECORDED_MEANS = """\
Mức supervised theo định nghĩa: máy trạm đã đăng ký trước, giám thị có mặt
trong phòng, tín hiệu rời cửa sổ được báo về màn hình giám thị. Hồ sơ không
chứng minh ca này đã diễn ra như vậy. Không có chế độ thi ở máy trạm (kiosk):
phần mềm không ngăn thí sinh mở ứng dụng khác, dùng thiết bị ngoài hay màn
hình thứ hai."""
_CONDITIONS_REFUSED = """\
CẢNH BÁO: phần mềm không tổ chức ca nào với mục đích và mức bảo vệ này. Hai
giá trị trên là điều Node đang lưu; lệnh kiểm tra hồ sơ sẽ báo đây là lỗi."""


_KIOSK_UNRECORDED_MEANS = """\
Mức kiosk theo định nghĩa: mỗi máy trạm xuất trình chứng thư riêng của hồ sơ
chế độ thi. Hồ sơ không chứng minh ca này đã diễn ra như vậy."""


def _conditions_text(session, events):
    purpose, level = session.purpose, session.protection_level
    if conditions_never_recorded(events):
        lines = [
            _CONDITIONS_UNRECORDED,
            f"Mục đích:      {_PURPOSE_TEXT.get(purpose, purpose)} -- giá trị Node đang lưu",
            f"Mức bảo vệ:    {level} -- giá trị Node đang lưu",
        ]
        supervised_means, kiosk_means = _SUPERVISED_UNRECORDED_MEANS, _KIOSK_UNRECORDED_MEANS
    else:
        lines = [
            f"Mục đích:      {_PURPOSE_TEXT.get(purpose, purpose)}",
            f"Mức bảo vệ:    {_PROTECTION_TEXT.get(level, level)}",
        ]
        supervised_means, kiosk_means = _SUPERVISED_MEANS, _KIOSK_MEANS
    if level == ProtectionLevel.SUPERVISED:
        lines.append(supervised_means)
    if conditions_problem(purpose, level) is not None:
        lines.append(_CONDITIONS_REFUSED)
    elif level == ProtectionLevel.KIOSK:
        lines.append(kiosk_means)
    return "\n".join(lines)


def _readme(session, node_id, exported_at, exporter, role, fingerprint, events):
    return f"""HỒ SƠ CA KIỂM TRA TRÊN MÁY TÍNH (LinuxLab) -- định dạng {DOSSIER_FORMAT_VERSION}

Ca:            {session.name}
Mã ca:         {session.public_id}
Node:          {node_id}
Xuất lúc:      {exported_at.isoformat()} (đồng hồ của Node)
Người xuất:    {exporter} ({role})
Khoá ký của Node, vân tay SHA-256:
               {fingerprint}

CÁC TỆP
  manifest.json      mô tả hồ sơ; mã băm SHA-256 và kích thước của từng tệp dưới đây
  signature.json     chữ ký Ed25519 của Node trên manifest.json
  exam-version.json  đề gốc đã đóng băng
  questions.json     nội dung câu hỏi, ĐÁP ÁN và cách tính điểm
  roster.json        danh sách thí sinh
  staff.json         người giữ vai trò trong ca
  attempts.json      biến thể đề và các mốc thời gian của từng thí sinh
  submissions.json   bài nộp đã niêm phong, kèm mã băm
  gradings.json      mọi lần chấm: lần đầu và từng lần chấm lại
  events.json        toàn bộ nhật ký ca thi, móc xích bằng mã băm
  results.csv        bảng kết quả, mở được bằng phần mềm bảng tính

CÁCH KIỂM TRA (không cần cơ sở dữ liệu của Node)
  python manage.py manage_exam_dossier verify <tệp hồ sơ> --public-key-file <khoá công khai của Node>
  python manage.py manage_exam_dossier show <tệp hồ sơ> --candidate <số báo danh>
Lệnh kiểm tra đối chiếu từng tệp với manifest, chữ ký với manifest, và
CHẤM LẠI từng bài từ câu trả lời đã niêm phong.

ĐIỀU KIỆN TỔ CHỨC
{_conditions_text(session, events)}

GIỚI HẠN CẦN BIẾT
- Hồ sơ chứa đề, đáp án và họ tên thí sinh. Lưu như tài liệu mật và mã
  hoá trước khi mang ra khỏi Node.
- Chữ ký chứng minh hồ sơ do máy giữ khoá nói trên xuất ra và chưa bị sửa
  từ lúc xuất. Nó không chứng minh dữ liệu trên Node đúng trước lúc xuất:
  người có quyền quản trị máy chủ Node (root) nằm ngoài phạm vi bảo đảm
  của phần mềm.
- Vân tay khoá ở trên phải được so với vân tay đã đăng ký trên Central
  hoặc do nhà trường lưu riêng. Chữ ký hợp lệ của một khoá lạ không có
  giá trị.
- Các sự kiện như mất tiêu điểm hoặc rời chế độ toàn màn hình là tín hiệu
  để giám thị xem xét, không phải bằng chứng gian lận.
- Lịch sử từng lần lưu câu trả lời nằm trong cơ sở dữ liệu của Node, không
  nằm trong hồ sơ; bài nộp niêm phong ghi số lần lưu và mã băm cuối.
""".encode()


def _archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            bundle.writestr(info, files[name])
    return buffer.getvalue()


def export_session_dossier(session, *, actor, node_id):
    """The dossier of a closed session, as an ExportedDossier.

    Needs "exam.dossier.export" in the session: its invigilator or the
    school leader. `node_id` is this Node's identity, as its operator
    configured it. The session must be closed, so that nothing in it can
    still change except by a regrade -- after which a new dossier is
    exported, and both exports are in the log.

    Raises PermissionDenied, SessionStateError, DossierExportError, and
    the configuration error of the signing key; in every such case
    nothing is recorded.
    """
    if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
        raise DossierExportError(
            "this instance does not conduct exams (LINUXLAB_CAN_CONDUCT_EXAMS is off)"
        )
    if not isinstance(node_id, uuid.UUID):
        raise DossierExportError("node_id must be the UUID of this Node")
    role = acting_role(actor, "exam.dossier.export", session)

    with transaction.atomic():
        # The session row is held from here to the event: no regrade and
        # no other export runs under this one.
        locked = (
            ExamSession.objects.select_for_update()
            .select_related("exam_version__exam", "context")
            .get(pk=session.pk)
        )
        if locked.state != ExamSession.State.CLOSED:
            raise SessionStateError(f"the session is {locked.state}, not closed")
        exported_at = timezone.now()
        exam_version = locked.exam_version
        submissions, submission_problems = _submissions(locked)
        gradings = _gradings(locked)
        events = [
            event_record(locked.public_id, event)
            for event in ExamEvent.objects.filter(session=locked).order_by("sequence")
        ]
        view = _View(
            roster=_roster(locked),
            staff=_staff(locked),
            attempts=_attempts(locked),
            submissions=submissions,
            gradings=gradings,
            events=events,
            questions=_questions(exam_version, gradings),
        )
        key_fingerprint = node_signing_key_fingerprint()
        files = {
            "exam-version.json": canonical_json(
                {
                    "exam_public_id": str(exam_version.exam.public_id),
                    "version": exam_version.version,
                    "content_hash": exam_version.content_hash,
                    "frozen_at": _time(exam_version.frozen_at),
                    "payload": exam_version.payload,
                }
            ),
            "questions.json": canonical_json(view.questions),
            "roster.json": canonical_json(view.roster),
            "staff.json": canonical_json(view.staff),
            "attempts.json": canonical_json(view.attempts),
            "submissions.json": canonical_json(view.submissions),
            "gradings.json": canonical_json(view.gradings),
            "events.json": canonical_json(view.events),
            "results.csv": results_table(view),
            "README.txt": _readme(
                locked,
                node_id,
                exported_at,
                display_name(actor),
                role,
                key_fingerprint,
                events,
            ),
        }
        if sorted(files) != list(DATA_FILES):
            raise AssertionError("the exporter and the format disagree about the files")
        manifest = {
            "format_version": DOSSIER_FORMAT_VERSION,
            "type": DOSSIER_TYPE,
            "exported_at": exported_at.astimezone(datetime.UTC).isoformat(),
            "node_id": str(node_id),
            "session": {
                "public_id": str(locked.public_id),
                "name": locked.name,
                "state": locked.state,
                "codes_issued_at": _time(locked.codes_issued_at),
                "opened_at": _time(locked.opened_at),
                "paper_released_at": _time(locked.paper_released_at),
                "closed_at": _time(locked.closed_at),
            },
            "exam": {
                "exam_public_id": str(exam_version.exam.public_id),
                "version": exam_version.version,
                "content_hash": exam_version.content_hash,
            },
            # ADR-020 point 4: under which conditions the test ran, as
            # stored with the session since it was planned.
            "conditions": {
                "protection_level": locked.protection_level,
                "purpose": locked.purpose,
            },
            "counts": counts(view),
            "last_event": {
                "sequence": events[-1]["sequence"],
                "event_hash": events[-1]["event_hash"],
            },
            "checks_at_export": {
                "event_chain": verify_event_chain(locked),
                "submissions": submission_problems,
            },
            "files": [
                {
                    "name": name,
                    "sha256": hashlib.sha256(files[name]).hexdigest(),
                    "bytes": len(files[name]),
                }
                for name in sorted(files)
            ],
        }
        manifest_bytes = canonical_json(manifest)
        signed = sign_dossier_manifest(manifest_bytes)
        files[MANIFEST] = manifest_bytes
        files[SIGNATURE] = canonical_json(
            {
                "algorithm": signed.algorithm,
                "key_fingerprint": signed.key_fingerprint,
                "public_key": base64.b64encode(signed.public_key).decode("ascii"),
                "signature": base64.b64encode(signed.signature).decode("ascii"),
            }
        )
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        record_event(
            locked,
            actor=actor,
            role=role,
            action="dossier.exported",
            target=("session", locked.public_id),
            details={
                "manifest_sha256": manifest_sha256,
                "key_fingerprint": signed.key_fingerprint,
                "format_version": DOSSIER_FORMAT_VERSION,
                "submissions": len(submissions),
                "events": len(events),
            },
        )
    return ExportedDossier(
        archive=_archive(files),
        file_name=(
            f"dossier-{locked.public_id}-{exported_at.astimezone(datetime.UTC):%Y%m%dT%H%M%SZ}.zip"
        ),
        manifest_sha256=manifest_sha256,
        key_fingerprint=signed.key_fingerprint,
    )
