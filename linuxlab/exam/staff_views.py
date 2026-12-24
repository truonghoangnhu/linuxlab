"""Staff pages of an exam session on a Node (Phase 2 backlog E10; ADR-018
point 4; ADR-020 points 2 and 3): the staff sign-in, the registration of
a workstation, and the invigilator's screen with its commands and the
history of one candidate.

A browser is a staff member's only while its server-side session says so
for this one exam session. What that person may see or do is asked of
the services, and through them of linuxlab.identity.policies, on every
request. All of it exists only where LINUXLAB_CAN_CONDUCT_EXAMS is set.
"""

import datetime

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import (
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from linuxlab.exam.access import REFUSED_LOCKED, REFUSED_NOT_OPEN, SignInRefused
from linuxlab.exam.attempts import get_attempt
from linuxlab.exam.board import candidate_history, session_board
from linuxlab.exam.clock import release_paper
from linuxlab.exam.conditions import (
    PROTECTION_LABELS,
    PURPOSE_LABELS,
    SessionConditionsError,
)
from linuxlab.exam.help_requests import resolve_help
from linuxlab.exam.invigilation import (
    MAX_EXTRA_MINUTES,
    allow_move,
    extend_time,
    pause_attempt,
    resume_attempt,
)
from linuxlab.exam.models import ExamAttempt, ExamCandidate, ExamSession
from linuxlab.exam.sessions import (
    SessionStateError,
    close_session,
    open_session,
    session_allows,
)
from linuxlab.exam.staff import display_name, session_staff, sign_in_staff, signed_in_staff
from linuxlab.exam.views import _get_session, _not_conducting
from linuxlab.exam.workstations import WORKSTATION_COOKIE, register_workstation

# The server-side session holds only which account signed in as staff of
# which exam session -- never the code.
STAFF_SESSION_KEY = "linuxlab_exam_staff_sign_in"

_STATUS_LABELS = {
    "not_signed_in": "Chưa đăng nhập",
    "waiting": "Chờ phát đề",
    "in_progress": "Đang làm",
    "paused": "Tạm dừng",
    "submitted": "Đã nộp bài",
    "time_up": "Hết giờ, đã thu bài",
}

_STATE_LABELS = {"planned": "Chưa mở", "open": "Đang mở", "closed": "Đã đóng"}

_ACTION_LABELS = {
    "candidate.signed_in": "Đăng nhập",
    "candidate.sign_in_locked": "Tạm khoá vì nhập sai mã nhiều lần",
    "candidate.second_sign_in_refused": "Từ chối đăng nhập ở máy thứ hai",
    "candidate.move_allowed": "Cho đổi máy",
    "candidate.contact_lost": "Mất liên lạc",
    "candidate.contact_restored": "Có liên lạc lại",
    "access_code.reissued": "Cấp lại mã truy cập",
    "attempt.created": "Tạo bài làm",
    "attempt.started": "Nhận đề",
    "attempt.time_extended": "Bù giờ",
    "attempt.paused": "Tạm dừng",
    "attempt.resumed": "Làm tiếp",
    "attempt.ended": "Kết thúc bài làm",
    "submission.sealed": "Niêm phong bài nộp",
    "submission.graded": "Chấm bài",
    "client.device_checked": "Kiểm tra máy",
    "client.device_trial_completed": "Hoàn thành bài thử thiết bị",
    "candidate.help_requested": "Yêu cầu trợ giúp",
    "candidate.help_resolved": "Đã trợ giúp",
    "client.signal": "Tín hiệu từ trang làm bài",
    "client.revoked_request_refused": "Từ chối yêu cầu từ máy đã rời",
}

_SIGNAL_LABELS = {
    "focus_lost": "rời cửa sổ làm bài",
    "focus_regained": "trở lại cửa sổ làm bài",
    "fullscreen_left": "thoát toàn màn hình",
}

_REFUSED_REQUEST_LABELS = {
    "page": "mở trang làm bài",
    "save": "lưu câu trả lời",
    "hand_in": "nộp bài",
    "signal": "báo tín hiệu",
    "device_check": "kiểm tra máy",
    "device_trial": "báo đã thử thiết bị",
    "help": "yêu cầu trợ giúp",
}

# The conditions of the check of a machine (linuxlab.exam.device_checks).
_DEVICE_PROBLEM_LABELS = {
    "browser": "trình duyệt",
    "screen": "màn hình",
    "connection": "kết nối",
    "clock": "đồng hồ",
}

_ACTOR_LABELS = {"candidate": "Thí sinh", "system": "Hệ thống"}

_NEEDS_REASON = "Lệnh này cần có lý do."
_BAD_MINUTES = f"Bù giờ cần số phút là số nguyên từ 1 đến {MAX_EXTRA_MINUTES}."
_NO_OPEN_REQUEST = "Thí sinh này không có yêu cầu trợ giúp nào đang chờ."
_NOT_NOW = "Không thực hiện được lệnh này với trạng thái hiện tại của ca hoặc của thí sinh."
_CANNOT_CLOSE = "Chưa đóng được ca: còn thí sinh đang làm bài hoặc đang tạm dừng."
# ADR-020 point 5.
_CONDITIONS_REFUSED = (
    "Ca này chưa mở được: cho tới khi có chế độ thi ở máy trạm (kiosk), phần mềm chỉ mở "
    "ca thi thử ở mức có giám thị và không mở ca lấy điểm."
)


def _conducting():
    return getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False)


def _url(name, session, **kwargs):
    return reverse(name, kwargs={"session_public_id": session.public_id, **kwargs})


def _see_other(name, session):
    return HttpResponseRedirect(_url(name, session), status=303)


def _current_staff(request, session):
    """The account this browser is signed in as, as staff of this exam
    session, or None."""
    sign_in = request.session.get(STAFF_SESSION_KEY)
    if not isinstance(sign_in, dict) or sign_in.get("session") != str(session.public_id):
        return None
    return signed_in_staff(session, sign_in.get("account"))


def _no_store(response):
    response["Cache-Control"] = "no-store"
    return response


class StaffSignInView(View):
    """GET/POST /exam/<session>/staff/ -- a staff member of the session
    picks their name and gives the session's staff code."""

    def _page(self, request, session, error=""):
        staff = [entry for entry in session_staff(session) if entry["has_code"]]
        return render(
            request, "exam/staff_sign_in.html", {"session": session, "staff": staff, "error": error}
        )

    def get(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        if _current_staff(request, session) is not None:
            return _see_other("exam-invigilate", session)
        return self._page(request, session)

    def post(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        try:
            account = sign_in_staff(
                session, request.POST.get("account", ""), request.POST.get("access_code", "")
            )
        except SignInRefused as refused:
            if refused.reason == REFUSED_LOCKED:
                error = "Đã nhập sai mã nhiều lần. Hãy chờ ít phút rồi thử lại."
            elif refused.reason == REFUSED_NOT_OPEN:
                error = "Mã cán bộ của ca này đã hết hạn."
            else:
                error = "Tên hoặc mã cán bộ không đúng."
            return self._page(request, session, error)
        # A new session key for the signed-in staff member; and a browser
        # is never a candidate's and a staff member's at once.
        request.session.cycle_key()
        request.session.pop("linuxlab_exam_sign_in", None)
        request.session[STAFF_SESSION_KEY] = {
            "session": str(session.public_id),
            "account": str(account.public_id),
        }
        return _see_other("exam-invigilate", session)


class StaffSignOutView(View):
    """POST /exam/<session>/staff/sign-out/."""

    def post(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        request.session.pop(STAFF_SESSION_KEY, None)
        return _see_other("exam-staff-sign-in", session)


class WorkstationRegisterView(View):
    """GET/POST /exam/<session>/workstation/ -- a signed-in teacher or
    invigilator, sitting at a machine of the room, gives it its label
    (ADR-020 point 3). The machine receives its token in a long-lived
    cookie, and the staff member is signed out of it: from here on the
    machine is a candidate's."""

    def _page(self, request, session, **context):
        return render(request, "exam/workstation.html", {"session": session, **context})

    def get(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        if _current_staff(request, session) is None:
            return HttpResponseRedirect(_url("exam-staff-sign-in", session))
        return self._page(request, session)

    def post(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        staff = _current_staff(request, session)
        if staff is None:
            return HttpResponseForbidden("Not signed in as staff of this exam session")
        try:
            workstation, token = register_workstation(
                session, request.POST.get("label", ""), actor=staff
            )
        except PermissionDenied:
            return HttpResponseForbidden("Registering a workstation is not allowed for this account")
        except ValueError:
            return self._page(
                request,
                session,
                error="Tên máy gồm 1 đến 20 chữ cái không dấu, chữ số hoặc dấu gạch nối, ví dụ M12.",
            )
        request.session.pop(STAFF_SESSION_KEY, None)
        response = self._page(request, session, registered=workstation.label)
        response.set_cookie(
            WORKSTATION_COOKIE,
            token,
            max_age=int(
                datetime.timedelta(
                    days=settings.LINUXLAB_EXAM_WORKSTATION_COOKIE_DAYS
                ).total_seconds()
            ),
            httponly=True,
            samesite="Lax",
            secure=request.is_secure(),
        )
        return _no_store(response)


def _clock(seconds):
    if seconds is None:
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


def _device_problems(problems):
    return ", ".join(_DEVICE_PROBLEM_LABELS.get(problem, problem) for problem in problems)


def _board_context(session, staff):
    board = session_board(session, actor=staff)
    for row in board["rows"]:
        row["status_label"] = _STATUS_LABELS.get(row["status"], row["status"])
        row["clock"] = _clock(row["remaining_seconds"])
        row["device_problems_label"] = _device_problems(row["device_problems"])
        row["history_url"] = _url(
            "exam-invigilate-history", session, candidate_public_id=row["candidate_public_id"]
        )
    board["session"]["state_label"] = _STATE_LABELS[board["session"]["state"]]
    return board


class InvigilatorScreenView(View):
    """GET /exam/<session>/invigilate/ -- the screen of the session's
    staff: the board, and for who may give them, the commands. The board
    part refreshes by itself; the command form is outside it, so typing a
    reason is not interrupted."""

    def get(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        staff = _current_staff(request, session)
        if staff is None:
            return HttpResponseRedirect(_url("exam-staff-sign-in", session))
        try:
            board = _board_context(session, staff)
        except PermissionDenied:
            return HttpResponseForbidden("Viewing this exam session is not allowed for this account")
        context = {
            "session": session,
            "staff_name": display_name(staff),
            "board": board,
            "board_url": _url("exam-invigilate-board", session),
            "command_url": _url("exam-invigilate-command", session),
            "sign_out_url": _url("exam-staff-sign-out", session),
            "workstation_url": _url("exam-workstation", session),
            # ADR-020 point 4: the conditions, in front of the staff.
            "purpose_label": PURPOSE_LABELS.get(session.purpose, session.purpose),
            "protection_label": PROTECTION_LABELS.get(
                session.protection_level, session.protection_level
            ),
            # The services decide on every command; this only spares a
            # reader of the screen buttons that would be refused.
            "can_command": session_allows(staff, "exam.session.open", session),
        }
        return _no_store(render(request, "exam/invigilate.html", context))


class InvigilatorBoardView(View):
    """GET /exam/<session>/invigilate/board/ -- the board alone, as an
    HTML fragment the screen fetches every few seconds (R32: a signal is
    on the screen within seconds)."""

    def get(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        staff = _current_staff(request, session)
        if staff is None:
            return HttpResponseForbidden("Not signed in as staff of this exam session")
        try:
            board = _board_context(session, staff)
        except PermissionDenied:
            return HttpResponseForbidden("Viewing this exam session is not allowed for this account")
        return _no_store(render(request, "exam/_board.html", {"board": board}))


_SESSION_COMMANDS = {"open", "release", "close"}
_CANDIDATE_COMMANDS = {"extend_time", "pause", "resume", "allow_move", "resolve_help"}


class InvigilatorCommandView(View):
    """POST /exam/<session>/invigilate/command/ -- one command of the
    signed-in staff member: `command`, and for a command about one
    candidate, `candidate` (the exam number), `reason`, `minutes`.

    The service behind each command checks the right to give it and
    records it with the person. A command that cannot be carried out now
    changes nothing; the screen says why, once.
    """

    def post(self, request, session_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        staff = _current_staff(request, session)
        if staff is None:
            return HttpResponseForbidden("Not signed in as staff of this exam session")
        command = request.POST.get("command", "")
        reason = request.POST.get("reason", "")
        candidate = None
        if command in _CANDIDATE_COMMANDS:
            candidate = ExamCandidate.objects.filter(
                session=session, candidate_number=request.POST.get("candidate", "").strip().upper()
            ).first()
            if candidate is None:
                return HttpResponseBadRequest("Unknown candidate of this exam session")
        elif command not in _SESSION_COMMANDS:
            return HttpResponseBadRequest("Unknown command")

        try:
            problem = self._carry_out(session, staff, command, candidate, reason, request.POST)
        except PermissionDenied:
            return HttpResponseForbidden("This command is not allowed for this account")
        if problem:
            messages.error(request, problem)
        return _see_other("exam-invigilate", session)

    @staticmethod
    def _carry_out(session, staff, command, candidate, reason, fields):
        """Carry the command out; the text of what stood in the way, or
        None when it was done."""
        if command in {"extend_time", "pause", "allow_move"} and not reason.strip():
            return _NEEDS_REASON
        try:
            if command == "open":
                open_session(session, actor=staff)
            elif command == "release":
                release_paper(session, actor=staff)
            elif command == "close":
                try:
                    close_session(session, actor=staff)
                except SessionStateError:
                    if ExamSession.objects.get(pk=session.pk).state == ExamSession.State.OPEN:
                        return _CANNOT_CLOSE
                    raise
            elif command == "allow_move":
                allow_move(candidate, actor=staff, reason=reason)
            elif command == "resolve_help":
                try:
                    resolve_help(candidate, actor=staff)
                except SessionStateError:
                    return _NO_OPEN_REQUEST
            else:
                try:
                    attempt = get_attempt(candidate)
                except ExamAttempt.DoesNotExist:
                    return _NOT_NOW
                if command == "extend_time":
                    try:
                        minutes = int(fields.get("minutes", ""))
                    except ValueError:
                        return _BAD_MINUTES
                    if not 1 <= minutes <= MAX_EXTRA_MINUTES:
                        return _BAD_MINUTES
                    extend_time(attempt, minutes, actor=staff, reason=reason)
                elif command == "pause":
                    pause_attempt(attempt, actor=staff, reason=reason)
                else:
                    resume_attempt(attempt, actor=staff)
        except SessionConditionsError:
            return _CONDITIONS_REFUSED
        except ValueError:
            # A state that does not allow the command (SessionStateError,
            # AttemptStateError) or a value the service refused.
            return _NOT_NOW
        return None


class CandidateHistoryView(View):
    """GET /exam/<session>/invigilate/candidates/<candidate>/ -- what the
    session's event log holds about one candidate, in order, with who did
    it and at which workstation (acceptance run, step 12)."""

    def get(self, request, session_public_id, candidate_public_id):
        if not _conducting():
            return _not_conducting()
        session = _get_session(session_public_id)
        staff = _current_staff(request, session)
        if staff is None:
            return HttpResponseForbidden("Not signed in as staff of this exam session")
        candidate = ExamCandidate.objects.filter(
            session=session, public_id=candidate_public_id
        ).first()
        if candidate is None:
            return HttpResponseBadRequest("Unknown candidate of this exam session")
        try:
            history = candidate_history(session, candidate, actor=staff)
        except PermissionDenied:
            return HttpResponseForbidden("Viewing this exam session is not allowed for this account")
        for entry in history:
            entry["action_label"] = _ACTION_LABELS.get(entry["action"], entry["action"])
            entry["actor_label"] = _ACTOR_LABELS.get(entry["actor"], entry["actor"])
            entry["note"] = _note(entry)
        context = {
            "session": session,
            "candidate": candidate,
            "history": history,
            "screen_url": _url("exam-invigilate", session),
        }
        return _no_store(render(request, "exam/candidate_history.html", context))


def _note(entry):
    """The few details of an event worth a line on the history page."""
    details = entry["details"]
    if entry["action"] == "attempt.time_extended":
        return f"{details.get('minutes')} phút"
    if entry["action"] == "client.device_checked":
        if details.get("passed"):
            return "đạt"
        return f"không đạt: {_device_problems(details.get('problems', []))}"
    if entry["action"] == "client.signal":
        return _SIGNAL_LABELS.get(details.get("kind"), "")
    if entry["action"] == "client.revoked_request_refused":
        return _REFUSED_REQUEST_LABELS.get(details.get("request"), "")
    if entry["action"] == "attempt.ended":
        return _STATUS_LABELS.get(details.get("reason"), "")
    return ""
