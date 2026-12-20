"""Exam routes answer only over TLS (Phase 2 backlog E11; ADR-019 point 6;
requirement R17).

On a deployment that conducts exam sessions (LINUXLAB_CAN_CONDUCT_EXAMS),
a request for any view of linuxlab.exam that did not arrive over TLS is
refused before the view, the session or the form token is looked at; and
every cookie an exam page sets -- the sign-in session, the form token,
the workstation -- leaves marked Secure, HttpOnly and SameSite, so a
browser never sends it over plain HTTP.

The rule is tied to the views of this module, not to a URL prefix: a new
exam view is covered the day it is written, wherever it is routed.

"Arrived over TLS" is request.is_secure(). In the reference deployment
Caddy terminates TLS and Gunicorn, bound to loopback, takes the scheme
from the X-Forwarded-Proto header that Caddy sets itself; a header of
that name sent by a browser never reaches Gunicorn (see
docs/operator/deployment-systemd-caddy.md).

Routes of other modules are left exactly as they were: a Node may still
serve lessons over plain HTTP on its classroom LAN.
"""

from django.conf import settings
from django.http import HttpResponseForbidden

_EXAM_PACKAGE = __name__.rsplit(".", 1)[0] + "."

_REFUSAL = (
    "Trang thi chỉ mở được qua HTTPS. "
    "Hãy dùng địa chỉ bắt đầu bằng https:// do giám thị cung cấp."
)

_MARK = "_linuxlab_exam_transport"


def _is_exam_view(view_func):
    return (getattr(view_func, "__module__", "") or "").startswith(_EXAM_PACKAGE)


class ExamTransportMiddleware:
    """Placed outside SessionMiddleware and CsrfViewMiddleware: it sees
    the cookies those add on the way out, and its refusal comes before
    either reads anything on the way in."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(request, _MARK, False):
            for cookie in response.cookies.values():
                cookie["secure"] = True
                cookie["httponly"] = True
                if cookie["samesite"] not in {"Lax", "Strict"}:
                    cookie["samesite"] = "Lax"
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not _is_exam_view(view_func):
            return None
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            # The views say so themselves; there is no exam page to protect.
            return None
        if not request.is_secure():
            return HttpResponseForbidden(_REFUSAL, content_type="text/plain; charset=utf-8")
        setattr(request, _MARK, True)
        return None
