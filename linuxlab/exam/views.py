"""Pages of an exam session on a Node: the check-in page where a
candidate signs in (Phase 2 backlog E5), and the candidate's own page of
the session with its status (E7) -- waiting for the paper, the paper with
the time left, or the notice that the attempt has ended -- the endpoint
that saves each answer as it is given (E8), and the one that hands the
paper in (E9).

All exist only where LINUXLAB_CAN_CONDUCT_EXAMS is set (ADR-017 point 8).
"""

import json
import uuid

from django.conf import settings
from django.http import Http404, HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from linuxlab.exam.access import (
    REFUSED_LOCKED,
    REFUSED_NOT_OPEN,
    SignInRefused,
    sign_in_candidate,
    signed_in_candidate,
)
from linuxlab.exam.attempts import AttemptStateError, get_attempt, hand_in_attempt
from linuxlab.exam.clock import advance_clock, candidate_paper, remaining_seconds
from linuxlab.exam.models import ExamAttempt, ExamSession
from linuxlab.exam.responses import (
    REFUSED_INVALID,
    REFUSED_NOT_IN_PROGRESS,
    REFUSED_TIME_UP,
    SaveRefused,
    current_answers,
    save_response,
)

# The server-side session holds only which candidate of which exam session
# signed in -- never the access code.
_SESSION_KEY = "linuxlab_exam_sign_in"

_REFUSALS = {
    REFUSED_LOCKED: (
        "Số báo danh này đang tạm khoá vì nhập sai mã truy cập nhiều lần. "
        "Hãy chờ ít phút hoặc báo giám thị."
    ),
}
_REFUSAL_DEFAULT = "Số báo danh hoặc mã truy cập không đúng."


def _not_conducting():
    return HttpResponseForbidden("Exam sessions are not conducted on this deployment profile")


def _get_session(session_public_id):
    session = ExamSession.objects.filter(public_id=session_public_id).first()
    if session is None:
        raise Http404("exam session not found")
    return session


def _current_candidate(request, session):
    sign_in = request.session.get(_SESSION_KEY)
    if not isinstance(sign_in, dict) or sign_in.get("session") != str(session.public_id):
        return None
    try:
        candidate_public_id = uuid.UUID(str(sign_in.get("candidate")))
    except ValueError:
        return None
    return signed_in_candidate(session, candidate_public_id)


class CheckInView(View):
    """GET/POST /exam/<session>/check-in/ -- exam number and access code."""

    def _page(self, request, session, error=""):
        return render(
            request,
            "exam/check_in.html",
            {"session": session, "state": session.state, "error": error},
        )

    def get(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        return self._page(request, _get_session(session_public_id))

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        try:
            candidate = sign_in_candidate(
                session,
                request.POST.get("candidate_number", ""),
                request.POST.get("access_code", ""),
            )
        except SignInRefused as refused:
            if refused.reason == REFUSED_NOT_OPEN:
                session.refresh_from_db()
                return self._page(request, session)
            return self._page(request, session, _REFUSALS.get(refused.reason, _REFUSAL_DEFAULT))

        # A new session key for the signed-in candidate: whatever key the
        # browser had before signing in is worth nothing afterwards.
        request.session.cycle_key()
        request.session[_SESSION_KEY] = {
            "session": str(session.public_id),
            "candidate": str(candidate.public_id),
        }
        return HttpResponseRedirect(
            reverse("exam-session", kwargs={"session_public_id": session.public_id}), status=303
        )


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


class CandidateSessionView(View):
    """GET /exam/<session>/ -- the signed-in candidate's page of the
    session. Anyone else is sent to check-in. The questions are on the
    page only while the candidate's attempt is in progress (R13)."""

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
        response = render(request, "exam/session.html", context)
        response["Cache-Control"] = "no-store"
        return response


class CandidateStatusView(View):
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


class CandidateResponsesView(View):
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
        candidate = _current_candidate(request, session)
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


class CandidateHandInView(View):
    """POST /exam/<session>/hand-in/ -- the signed-in candidate hands in:
    the attempt is sealed (R40) and the browser is sent back to the
    candidate's page, which now says so. Handing in twice, or after the
    time is up, changes nothing: the page shows how the attempt ended.
    The score is not shown (ADR-017 point 5)."""

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        try:
            hand_in_attempt(_current_attempt(session, candidate))
        except AttemptStateError:
            # The paper is not out yet: there is nothing to hand in, and
            # the page says the candidate is waiting.
            pass
        return HttpResponseRedirect(
            reverse("exam-session", kwargs={"session_public_id": session.public_id}), status=303
        )
