"""HTTP boundary of the operations trace (ADR-016 section 3).

One operation per request: an id, one boundary OperationRecord written
after the view has answered, and -- when something nobody handled goes
wrong -- one Incident whose code is shown to the person at the screen.

Never traced here, by decision rather than omission:

* /healthz, /readyz, /health/, /ready/ -- liveness/readiness probes that
  must not write (and would only add noise);
* /api/v1/sync/probe/ -- Corrective B spec section 7 defines the probe as
  writing nothing at all, "no audit record" included;
* static files.
"""

from django.conf import settings
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, JsonResponse
from django.http.multipartparser import MultiPartParserError
from django.template.loader import render_to_string

from . import catalog, trace
from .models import OperationRecord
from .routes import describe_route

OPERATION_HEADER = "X-LinuxLab-Operation-Id"
OPERATION_CODE_HEADER = "X-LinuxLab-Operation-Code"  # what the page shows: names the issuing Node
INCIDENT_HEADER = "X-LinuxLab-Incident"

_UNTRACED_PATHS = frozenset({"/healthz", "/readyz", "/health/", "/ready/", "/api/v1/sync/probe/", "/favicon.ico"})
_DJANGO_HANDLED = (Http404, PermissionDenied, SuspiciousOperation, BadRequest, MultiPartParserError)
_METHOD_ACTIONS = {
    "GET": OperationRecord.Action.READ,
    "HEAD": OperationRecord.Action.READ,
    "OPTIONS": OperationRecord.Action.READ,
    "DELETE": OperationRecord.Action.DELETE,
}
_PREFIX_COMPONENTS = (
    ("/admin/", "wagtail-admin"),
    ("/django-admin/", "django-admin"),
    ("/documents/", "documents"),
    ("/api/", "api"),
    ("/learn/", "learner"),
)


def _untraced(path):
    static_url = getattr(settings, "STATIC_URL", "") or ""
    if static_url and path.startswith("/" + static_url.lstrip("/")):
        return True
    return path in _UNTRACED_PATHS


def _wants_json(request):
    if request.path.startswith("/api/"):
        return True
    content_type = request.META.get("CONTENT_TYPE", "")
    accept = request.META.get("HTTP_ACCEPT", "")
    return "application/json" in content_type or "application/json" in accept


def _component_for(path):
    for prefix, component in _PREFIX_COMPONENTS:
        if path.startswith(prefix):
            return component
    return "http"


def error_response(request, context, incident):
    """The answer a person sees when LinuxLab fails: plain words plus the
    codes to read out or photograph. Never the exception."""
    payload = {
        "operation": context.code,
        "incident": incident.code if incident is not None else "",
        # Who to tell. If the deployment has not configured a contact, the
        # page says exactly that instead of naming someone who does not exist.
        "intake": trace.intake_display(trace.configured_intake()),
    }
    if _wants_json(request):
        return JsonResponse(
            {
                "error": "LinuxLab could not complete this request.",
                "message": "LinuxLab gặp lỗi khi xử lý yêu cầu. Hãy báo đầu mối tiếp nhận mã sự cố.",
                **payload,
            },
            status=500,
        )
    from django.http import HttpResponse

    return HttpResponse(render_to_string("ops/error.html", payload), status=500)


class OperationTraceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if _untraced(request.path):
            return self.get_response(request)
        with trace.operation(
            component=_component_for(request.path),
            entry_point=f"{request.method} (unresolved)",
            trigger="http_request",
            actor_kind=OperationRecord.ActorKind.GUEST,
            action=_METHOD_ACTIONS.get(request.method, OperationRecord.Action.UPDATE),
        ) as context:
            request.linuxlab_operation = context
            response = self.get_response(request)
            self._finish(request, response, context)
            return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        context = getattr(request, "linuxlab_operation", None)
        match = request.resolver_match
        if context is None or match is None:
            return
        name = match.view_name or match.route
        context.entry_point = f"{request.method} {name}"[:160]
        descriptor = describe_route(match.url_name or "")
        if descriptor is not None:
            context.component = descriptor.component
            context.action = descriptor.action
            context.object_type = descriptor.object_type
            if descriptor.object_kwarg:
                context.object_id = str(view_kwargs.get(descriptor.object_kwarg, ""))[:100]

    def process_exception(self, request, exception):
        context = getattr(request, "linuxlab_operation", None)
        if context is None or isinstance(exception, _DJANGO_HANDLED):
            return None
        incident = trace.report_incident("UNEXPECTED_ERROR", exc=exception)
        context.error_code = "UNEXPECTED_ERROR"
        return error_response(request, context, incident)

    def _finish(self, request, response, context):
        self._identify(request, context)
        status = response.status_code
        if status < 400:
            outcome = OperationRecord.Outcome.SUCCESS
        elif status in (401, 403):
            outcome = OperationRecord.Outcome.DENIED
        else:
            outcome = OperationRecord.Outcome.FAILURE
        if status >= 400 and not context.error_code:
            context.error_code = catalog.HTTP_STATUS_CODES.get(
                status, "HTTP_SERVER_ERROR" if status >= 500 else "REQUEST_INVALID"
            )
        if status >= 500 and catalog.describe(context.error_code).opens_incident:
            trace.report_incident(context.error_code)
        trace.record_step(
            "request.completed",
            outcome=outcome,
            duration_ms=context.elapsed_ms(),
            scope={**context.scope, "http_status": status},
        )
        response[OPERATION_HEADER] = str(context.operation_id)
        response[OPERATION_CODE_HEADER] = context.code
        incident = context.first_incident
        if incident is not None:
            response[INCIDENT_HEADER] = incident.code

    @staticmethod
    def _identify(request, context):
        """Who, for requests whose view did not say. A view that knows better
        (a Node principal, a guest learner's pseudonym) has already
        annotated the operation and is left alone."""
        if context.actor_id:
            return
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            context.actor_kind = OperationRecord.ActorKind.USER
            context.actor_id = str(getattr(user, "public_id", "") or user.pk)
            context.actor_role = "superuser" if user.is_superuser else "staff" if user.is_staff else "account"
