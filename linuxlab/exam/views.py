"""Pages of an exam session on a Node: the check-in page where a
candidate signs in (Phase 2 backlog E5), and the candidate's own page of
the session with its status (E7) -- waiting for the paper, the paper with
the time left, or the notice that the attempt has ended -- the endpoint
that saves each answer as it is given (E8), the one that hands the paper
in (E9), and the one the page reports its own signals to (E10).

A browser is the candidate's client only while its server-side session
holds the client identifier the last sign-in drew (ADR-018 point 3), and
in a session at the kiosk level only from a machine that presents its own
kiosk credential on every request (E19; ADR-020 points 4 and 6).

All exist only where LINUXLAB_CAN_CONDUCT_EXAMS is set (ADR-017 point 8).
"""

import json
import uuid

from django.conf import settings
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from linuxlab.exam.access import (
    REFUSED_ALREADY_SIGNED_IN,
    REFUSED_LOCKED,
    REFUSED_NOT_OPEN,
    ClientRevoked,
    SignInRefused,
    sign_in_candidate,
    signed_in_candidate,
)
from linuxlab.exam.attempts import AttemptStateError, get_attempt, hand_in_attempt
from linuxlab.exam.clock import advance_clock, candidate_paper, remaining_seconds
from linuxlab.exam.kiosk import (
    NOT_REGISTERED,
    KioskRefused,
    needs_credential,
    presented_credential,
    session_problem,
)
from linuxlab.exam.models import ExamAttempt, ExamSession
from linuxlab.exam.responses import (
    REFUSED_INVALID,
    REFUSED_NOT_IN_PROGRESS,
    REFUSED_TIME_UP,
    SaveRefused,
    current_answers,
    save_response,
)
from linuxlab.exam.signals import note_contact, record_signal
from linuxlab.exam.workstations import WORKSTATION_COOKIE, workstation_label

# The server-side session holds only which candidate of which exam session
# signed in, and as which client -- never the access code.
_SESSION_KEY = "linuxlab_exam_sign_in"

_REFUSALS = {
    REFUSED_LOCKED: (
        "Số báo danh này đang tạm khoá vì nhập sai mã truy cập nhiều lần. "
        "Hãy chờ ít phút hoặc báo giám thị."
    ),
    REFUSED_ALREADY_SIGNED_IN: (
        "Số báo danh này đang đăng nhập ở một máy khác. "
        "Nếu em cần đổi máy, hãy giơ tay báo giám thị."
    ),
}
_REFUSAL_DEFAULT = "Số báo danh hoặc mã truy cập không đúng."

# Which reason the browser was last refused for at the check-in of which
# session, so that repeating it is not written down again.
_KIOSK_NOTED_KEY = "linuxlab_exam_kiosk_refused"

# What the machine is refused for at the kiosk level, for the person who
# stands in front of it. Also on the history page of the invigilator.
KIOSK_REASON_LABELS = {
    "verification_not_configured": "máy chủ phòng thi chưa cấu hình xác minh máy thi",
    "proxy_not_trusted": "yêu cầu không đi qua đúng cổng HTTPS của máy chủ phòng thi",
    "not_registered": "máy chưa được đăng ký cho ca thi",
    "credential_missing": "máy không xuất trình chứng thư máy thi",
    "credential_unknown": "chứng thư máy thi không do máy chủ này cấp",
    "credential_revoked": "chứng thư máy thi đã bị thu hồi",
    "credential_expired": "chứng thư máy thi đã hết hạn hoặc chưa có hiệu lực",
    "credential_other_workstation": "chứng thư máy thi là của một máy khác",
}


def _not_conducting():
    return HttpResponseForbidden("Exam sessions are not conducted on this deployment profile")


def _get_session(session_public_id):
    session = ExamSession.objects.filter(public_id=session_public_id).first()
    if session is None:
        raise Http404("exam session not found")
    return session


def _workstation(request):
    """The label of the registered workstation this request comes from;
    "" when the machine is not registered (ADR-020 point 3)."""
    return workstation_label(request.COOKIES.get(WORKSTATION_COOKIE))


# What a request asks for, as the event of a refused one names it.
_PAGE = "page"
_SAVE = "save"
_HAND_IN = "hand_in"
_SIGNAL = "signal"


class _CandidateView(View):
    """A view for a candidate's browser. While the Node itself cannot
    verify the machines of a kiosk session it answers 503, not 403: the
    exam page then keeps the answers it has not saved yet and tries
    again, and goes on when the Node is put right."""

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except KioskRefused as refused:
            response = HttpResponse(
                "Tạm thời chưa xác minh được máy thi. Em hãy ngồi tại chỗ và báo giám thị "
                f"(lý do: {KIOSK_REASON_LABELS[refused.reason]}).",
                content_type="text/plain; charset=utf-8",
                status=503,
            )
            response["Cache-Control"] = "no-store"
            return response


def _current_candidate(request, session, asked_for=_PAGE):
    """The candidate this browser is the client of, or None. Finding one
    counts as contact with their machine (ADR-020 point 2).

    A browser that was the client before the invigilator allowed a move is
    refused. Each time it tries to do something to the attempt -- save,
    hand in, signal -- that is recorded; a page it asks for is recorded
    only as the first thing it does, because a page left open asks again
    every few seconds.

    At the kiosk level a machine without a valid credential is nobody's
    client, and that is recorded once per reason; the sign-in is kept, so
    the page works again when the cause is gone. When the cause is the
    Node's own setup, KioskRefused goes on to _CandidateView."""
    sign_in = request.session.get(_SESSION_KEY)
    if not isinstance(sign_in, dict) or sign_in.get("session") != str(session.public_id):
        return None
    if sign_in.get("left") and asked_for == _PAGE:
        return None
    try:
        candidate_public_id = uuid.UUID(str(sign_in.get("candidate")))
    except ValueError:
        return None
    try:
        candidate = signed_in_candidate(
            session,
            candidate_public_id,
            sign_in.get("client"),
            workstation=_workstation(request),
            asked_for=asked_for,
            kiosk=presented_credential(request),
            noted=sign_in.get("kiosk_refused", ""),
        )
    except ClientRevoked:
        request.session[_SESSION_KEY] = {**sign_in, "left": True}
        return None
    except KioskRefused as refused:
        if sign_in.get("kiosk_refused") != refused.reason:
            request.session[_SESSION_KEY] = {**sign_in, "kiosk_refused": refused.reason}
            # Django keeps no session change of a 5xx answer by itself.
            request.session.save()
        if refused.is_configuration:
            raise
        return None
    if candidate is not None and "kiosk_refused" in sign_in:
        del sign_in["kiosk_refused"]
        request.session[_SESSION_KEY] = sign_in
    if candidate is not None:
        note_contact(candidate)
    return candidate


def _to_session_page(session):
    return HttpResponseRedirect(
        reverse("exam-session", kwargs={"session_public_id": session.public_id}), status=303
    )


class CheckInView(_CandidateView):
    """GET/POST /exam/<session>/check-in/ -- exam number and access code.
    A browser that is a candidate's client already is sent on to the
    candidate's page: it has nothing to sign in for, and signing in again
    would be refused as a second machine. A machine that was not
    registered for exam sessions signs nobody in (ADR-020 point 3), and in
    a session at the kiosk level neither does one that does not meet the
    level: the page says so before anyone types a code."""

    def _page(self, request, session, error=""):
        workstation = _workstation(request)
        reason = session_problem(session, workstation, presented_credential(request))
        status = 200
        if reason and reason != NOT_REGISTERED:
            status = 503 if KioskRefused(reason).is_configuration else 403
        return render(
            request,
            "exam/check_in.html",
            {
                "session": session,
                "state": session.state,
                "error": error,
                "workstation": workstation,
                "kiosk_level": needs_credential(session),
                "kiosk_problem": (
                    "" if reason == NOT_REGISTERED else KIOSK_REASON_LABELS.get(reason, "")
                ),
            },
            status=status,
        )

    def get(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        if _current_candidate(request, session) is not None:
            return _to_session_page(session)
        return self._page(request, session)

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        if _current_candidate(request, session) is not None:
            return _to_session_page(session)
        workstation = _workstation(request)
        if not workstation:
            return self._page(request, session)
        noted_for, _, noted = request.session.get(_KIOSK_NOTED_KEY, "").partition(" ")
        try:
            candidate = sign_in_candidate(
                session,
                request.POST.get("candidate_number", ""),
                request.POST.get("access_code", ""),
                workstation=workstation,
                kiosk=presented_credential(request),
                noted=noted if noted_for == str(session.public_id) else "",
            )
        except KioskRefused as refused:
            request.session[_KIOSK_NOTED_KEY] = f"{session.public_id} {refused.reason}"
            return self._page(request, session)
        except SignInRefused as refused:
            if refused.reason == REFUSED_NOT_OPEN:
                session.refresh_from_db()
                return self._page(request, session)
            return self._page(request, session, _REFUSALS.get(refused.reason, _REFUSAL_DEFAULT))

        # A new session key for the signed-in candidate: whatever key the
        # browser had before signing in is worth nothing afterwards.
        # And a browser is never a staff member's and a candidate's at once.
        request.session.cycle_key()
        request.session.pop("linuxlab_exam_staff_sign_in", None)
        request.session.pop(_KIOSK_NOTED_KEY, None)
        request.session[_SESSION_KEY] = {
            "session": str(session.public_id),
            "candidate": str(candidate.public_id),
            "client": str(candidate.active_client),
        }
        return _to_session_page(session)


def _current_attempt(session, candidate):
    """The candidate's attempt as it stands now: whatever the clock says
    is due for the session -- a release whose time has come, attempts
    whose time is up -- is done first (ADR-017 point 6)."""
    advance_clock(session)
    return get_attempt(candidate)


def _with_answers(paper, answers):
    """The paper with the candidate's saved answers marked on it, so the
    page comes back as it was left -- after a reload, a power cut or a
    move to another machine (R18)."""
    for section in paper["sections"]:
        for question in section["questions"]:
            answer = answers.get(question["question_public_id"])
            selected = answer.get("selected_option_id") if isinstance(answer, dict) else None
            question["answered"] = answer is not None
            for choice in question["choices"]:
                choice["selected"] = choice["id"] == selected
    return paper


class CandidateSessionView(_CandidateView):
    """GET /exam/<session>/ -- the signed-in candidate's page of the
    session. Anyone else is sent to check-in. The questions are on the
    page only while the candidate's attempt is in progress (R13) -- not
    before the paper, not while the attempt is paused (R25), not after
    the end."""

    def get(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session)
        if candidate is None:
            return HttpResponseRedirect(
                reverse("exam-check-in", kwargs={"session_public_id": session.public_id})
            )
        attempt = _current_attempt(session, candidate)
        context = {
            "session": session,
            "candidate": candidate,
            "state": attempt.state,
            "end_reason": attempt.end_reason,
            "status_url": reverse(
                "exam-session-status", kwargs={"session_public_id": session.public_id}
            ),
        }
        if attempt.state == ExamAttempt.State.IN_PROGRESS:
            context["paper"] = _with_answers(candidate_paper(attempt), current_answers(attempt))
            context["remaining_seconds"] = remaining_seconds(attempt)
            context["responses_url"] = reverse(
                "exam-session-responses", kwargs={"session_public_id": session.public_id}
            )
            context["hand_in_url"] = reverse(
                "exam-session-hand-in", kwargs={"session_public_id": session.public_id}
            )
            context["signals_url"] = reverse(
                "exam-session-signals", kwargs={"session_public_id": session.public_id}
            )
        elif attempt.state == ExamAttempt.State.PAUSED:
            context["remaining_seconds"] = remaining_seconds(attempt)
        response = render(request, "exam/session.html", context)
        response["Cache-Control"] = "no-store"
        return response


class CandidateStatusView(_CandidateView):
    """GET /exam/<session>/status/ -- the state of the signed-in
    candidate's attempt and the time left as the Node computes it (R21).
    The page asks for it to learn that the paper is out, to correct its
    countdown, and to learn that the time is up. No question content."""

    def get(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        attempt = _current_attempt(session, candidate)
        response = JsonResponse(
            {"state": attempt.state, "remaining_seconds": remaining_seconds(attempt)}
        )
        response["Cache-Control"] = "no-store"
        return response


# Refusals that mean "this attempt takes no answers now"; the rest mean
# the request itself was wrong.
_NOT_NOW = {REFUSED_NOT_IN_PROGRESS, REFUSED_TIME_UP}


class CandidateResponsesView(_CandidateView):
    """POST /exam/<session>/responses/ -- save one answer of the signed-in
    candidate: {"question_public_id", "value", "save_id"} as JSON.

    Answers {"saved": true, "sequence", "question_public_id"} only after
    the row is committed (R18). A save the attempt does not take now --
    before the paper, after the time -- is answered 409 with its reason; a
    request that cannot be a save, 400. Sending the same save again is
    safe: it gets the same answer (R19).
    """

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _SAVE)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return self._answer({"saved": False, "reason": REFUSED_INVALID}, status=400)

        attempt = _current_attempt(session, candidate)
        try:
            saved = save_response(
                attempt,
                body.get("question_public_id"),
                body.get("value"),
                save_id=body.get("save_id"),
            )
        except SaveRefused as refused:
            status = 409 if refused.reason in _NOT_NOW else 400
            return self._answer({"saved": False, "reason": refused.reason}, status=status)
        return self._answer(
            {
                "saved": True,
                "sequence": saved.sequence,
                "question_public_id": str(saved.question_public_id),
            }
        )

    @staticmethod
    def _answer(payload, status=200):
        response = JsonResponse(payload, status=status)
        response["Cache-Control"] = "no-store"
        return response


class CandidateHandInView(_CandidateView):
    """POST /exam/<session>/hand-in/ -- the signed-in candidate hands in:
    the attempt is sealed (R40) and the browser is sent back to the
    candidate's page, which now says so. Handing in twice, or after the
    time is up, changes nothing: the page shows how the attempt ended.
    The score is not shown (ADR-017 point 5)."""

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _HAND_IN)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        try:
            hand_in_attempt(
                _current_attempt(session, candidate), workstation=_workstation(request)
            )
        except AttemptStateError:
            # The paper is not out yet, or the attempt is paused: nothing
            # is handed in, and the page says where the candidate stands.
            pass
        return _to_session_page(session)


class CandidateSignalsView(_CandidateView):
    """POST /exam/<session>/signals/ -- the signed-in candidate's page
    reports something about itself: {"kind": "focus_lost"} as JSON (R32;
    ADR-020 point 2). Answers {"recorded": true} when it was written to
    the event log, false when the attempt is not in progress; a kind the
    Node does not know, 400. A signal changes nothing about the attempt.
    """

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _SIGNAL)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        try:
            recorded = record_signal(
                candidate,
                body.get("kind") if isinstance(body, dict) else None,
                workstation=_workstation(request),
            )
        except ValueError:
            return JsonResponse({"recorded": False}, status=400)
        response = JsonResponse({"recorded": recorded})
        response["Cache-Control"] = "no-store"
        return response
