"""What a candidate's page tells the Node about its machine and its
candidate, beside the paper (Phase 2 backlog E17): the report of the
check of the machine (R15), that the trial of mouse and keyboard was
completed (R16), and a request for help (R26).

Each is heard only from the browser that is the signed-in candidate's
client, like every other request of the candidate's page
(linuxlab.exam.views), and only where LINUXLAB_CAN_CONDUCT_EXAMS is set.
"""

import json

from django.conf import settings
from django.http import HttpResponseForbidden, JsonResponse
from django.views import View

from linuxlab.exam import readiness
from linuxlab.exam.device_checks import (
    PROBLEM_BROWSER,
    PROBLEM_CLOCK,
    PROBLEM_CONNECTION,
    PROBLEM_SCREEN,
    check_device,
    record_device_trial,
)
from linuxlab.exam.help_requests import request_help
from linuxlab.exam.views import (
    _SESSION_KEY,
    _current_candidate,
    _get_session,
    _not_conducting,
    _workstation,
)

# What the Node notes of a request it refuses from a machine the candidate
# has left (linuxlab.exam.access.signed_in_candidate).
_DEVICE_CHECK = "device_check"
_DEVICE_TRIAL = "device_trial"
_HELP = "help"


def _sign_in(request):
    return request.session.get(_SESSION_KEY)


def _remember(request, name):
    request.session[_SESSION_KEY] = {**request.session[_SESSION_KEY], name: True}


def _json_body(request):
    try:
        return json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _no_store(payload, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _problem_text(problem, check):
    """Why the machine is not fit, for the candidate and whoever comes
    to help: what was measured and what is asked for."""
    if problem == PROBLEM_BROWSER:
        return (
            "Trình duyệt này quá cũ hoặc bị tắt bớt tính năng nên không lưu được bài làm "
            f"(thiếu: {', '.join(check.missing_features)})."
        )
    if problem == PROBLEM_SCREEN:
        return (
            f"Màn hình {check.screen_width}×{check.screen_height} nhỏ hơn mức tối thiểu "
            f"{settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH}×"
            f"{settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT}."
        )
    if problem == PROBLEM_CONNECTION:
        return (
            f"Kết nối tới máy chủ của phòng thi chậm: {check.round_trip_ms} ms mỗi lượt, "
            f"mức cho phép là {settings.LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS} ms."
        )
    if problem == PROBLEM_CLOCK:
        return (
            f"Đồng hồ của máy lệch {check.clock_skew_seconds} giây so với máy chủ, "
            f"mức cho phép là {settings.LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS} giây."
        )
    raise ValueError(f"unknown problem {problem!r}")


class CandidateDeviceCheckView(View):
    """POST /exam/<session>/device-check/ -- the signed-in candidate's
    page reports what it measured of its machine, as JSON (R15; see
    linuxlab.exam.device_checks.check_device). Answers {"passed",
    "problems": [{"code", "text"}]}: the conditions the machine misses,
    each with its reason in words. Every check is written to the event
    log; a machine that has passed is not checked again. A body that is
    not a report, 400; after the attempt has ended, 409."""

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _DEVICE_CHECK)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        if readiness.machine_checked(_sign_in(request)):
            return _no_store({"passed": True, "problems": []})
        try:
            check = check_device(candidate, _json_body(request), workstation=_workstation(request))
        except ValueError:
            return _no_store({"passed": False, "problems": []}, status=400)
        if check is None:
            return _no_store({"passed": False, "problems": []}, status=409)
        if check.passed:
            _remember(request, readiness.CHECK_PASSED)
        return _no_store(
            {
                "passed": check.passed,
                "problems": [
                    {"code": problem, "text": _problem_text(problem, check)}
                    for problem in check.problems
                ],
            }
        )


class CandidateDeviceTrialView(View):
    """POST /exam/<session>/device-trial/ -- the signed-in candidate has
    completed the trial of mouse and keyboard (R16). Answers {"recorded":
    true} when that was written to the event log; false when it was not:
    the machine has not passed its check, the trial was already noted for
    this machine, or the candidate is not waiting for the paper."""

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _DEVICE_TRIAL)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        recorded = (
            readiness.machine_checked(_sign_in(request))
            and not readiness.trial_done(_sign_in(request))
            and record_device_trial(candidate, workstation=_workstation(request))
        )
        if recorded:
            _remember(request, readiness.TRIAL_DONE)
        return _no_store({"recorded": recorded})


class CandidateHelpView(View):
    """POST /exam/<session>/help/ -- the signed-in candidate asks for
    help (R26). Answers {"requested": true} once a request of theirs is
    open -- this one, or one made before and not closed yet; the
    invigilator's board shows it at its next look. After the attempt has
    ended, 409. Asking changes nothing about the attempt."""

    def post(self, request, session_public_id):
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            return _not_conducting()
        session = _get_session(session_public_id)
        candidate = _current_candidate(request, session, _HELP)
        if candidate is None:
            return HttpResponseForbidden("Not signed in to this exam session")
        if request_help(candidate, workstation=_workstation(request)) is None:
            return _no_store({"requested": False}, status=409)
        return _no_store({"requested": True})
