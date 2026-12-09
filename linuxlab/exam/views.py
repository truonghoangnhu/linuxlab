"""Pages of an exam session on a Node (Phase 2 backlog E5): the check-in
page where a candidate signs in, and the candidate's own page of the
session. The paper itself arrives with later tasks.

Both exist only where LINUXLAB_CAN_CONDUCT_EXAMS is set (ADR-017 point 8).
"""

import uuid

from django.conf import settings
from django.http import Http404, HttpResponseForbidden, HttpResponseRedirect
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
from linuxlab.exam.models import ExamSession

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


class CandidateSessionView(View):
    """GET /exam/<session>/ -- the signed-in candidate's page of the
    session. Anyone else is sent to check-in."""

    def get(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session)
        if candidate is None:
            return HttpResponseRedirect(
                reverse("exam-check-in", kwargs={"session_public_id": session.public_id})
            )
        return render(request, "exam/session.html", {"session": session, "candidate": candidate})
