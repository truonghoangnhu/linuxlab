"""The page where the session unlock code is typed (Phase 2 backlog E11;
ADR-019 point 4).

GET/POST /exam/unlock/ on a Node. Before a package is unlocked the Node
knows nobody of its session -- no staff account exists yet -- so the page
asks for no sign-in: the code is the authority. It is 100 random bits,
handed to the invigilator by the person responsible for the session, and
it opens nothing before the time the package states.

The page shows only what the public manifest of a package states: a
session id and a time. A typed code is never shown again and never
stored.
"""

import uuid

from django.conf import settings
from django.http import Http404, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from linuxlab.exam.models import ExamPackageImport
from linuxlab.exam.packages import (
    REFUSED_NOT_LOCKED,
    REFUSED_TOO_EARLY,
    UnlockRefused,
    locked_packages,
    unlock_exam_package,
)
from linuxlab.exam.workstations import WORKSTATION_COOKIE, workstation_label

_MESSAGES = {
    "wrong_code": "Mã mở đề không đúng.",
    "malformed_code": "Mã mở đề gồm 20 ký tự, chỉ có chữ cái A–Z và chữ số 2–7.",
    REFUSED_NOT_LOCKED: "Gói đề này đã được mở hoặc đã được thay bằng gói mới.",
}
_OTHER = "Không mở được gói đề. Hãy báo người quản trị máy chủ phòng thi (lý do: {reason})."


def _conducting():
    return getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False)


def _not_conducting():
    return HttpResponseForbidden("Exam sessions are not conducted on this deployment profile")


def _page(request, *, error="", not_before=None):
    response = render(
        request,
        "exam/unlock.html",
        {"packages": locked_packages(), "error": error, "not_before": not_before},
    )
    response["Cache-Control"] = "no-store"
    return response


class PackageUnlockView(View):
    def get(self, request):
        if not _conducting():
            return _not_conducting()
        return _page(request)

    def post(self, request):
        if not _conducting():
            return _not_conducting()
        try:
            package_uuid = uuid.UUID(request.POST.get("package", ""))
        except ValueError:
            raise Http404("exam package not found") from None
        package = ExamPackageImport.objects.filter(package_uuid=package_uuid).first()
        if package is None:
            raise Http404("exam package not found")
        try:
            session = unlock_exam_package(
                package,
                request.POST.get("unlock_code", ""),
                workstation=workstation_label(request.COOKIES.get(WORKSTATION_COOKIE)),
            )
        except UnlockRefused as refused:
            if refused.reason == REFUSED_TOO_EARLY:
                return _page(
                    request,
                    error="Chưa đến giờ được mở đề.",
                    not_before=refused.unlock_not_before,
                )
            return _page(
                request, error=_MESSAGES.get(refused.reason, _OTHER.format(reason=refused.reason))
            )
        response = HttpResponseRedirect(
            reverse("exam-staff-sign-in", kwargs={"session_public_id": session.public_id})
        )
        response.status_code = 303
        return response
