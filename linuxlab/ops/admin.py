"""Operations lookup in the existing Django admin (/django-admin/).

"Tra cứu theo mã" (/django-admin/ops/operationrecord/lookup/) takes the
code a teacher read off the screen and shows exactly what
`manage.py ops_lookup <code>` prints -- including, on Central, which Node
a code came from when nothing has arrived yet. The model lists below
search and filter by code, object, Node, time and status. Everything here
is read-only except incident triage: bug-register changes go through
`manage.py ops_bug`, the one path that writes their history. Access is by
Django permission -- `ops.view_*` to look, `ops.export_operationrecord` to
export, `ops.triage_incident` to triage -- and each admin request is
itself traced by the middleware (who looked at which list, with which
filters).
"""

import csv

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.urls import path

from . import bugs, lookup, report_text, trace
from .models import BugHistoryEntry, BugRecord, Incident, NodeOperationReport, OperationRecord


class _ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        # "Who looked at which list, in which scope, and how much came back."
        trace.annotate(
            action=OperationRecord.Action.SEARCH,
            object_type=self.model._meta.model_name,
            scope={name: request.GET[name] for name in sorted(request.GET)},
        )
        response = super().changelist_view(request, extra_context)
        changelist = getattr(response, "context_data", {}).get("cl") if hasattr(response, "context_data") else None
        if changelist is not None:
            trace.annotate(object_count=changelist.result_count)
        return response


@admin.register(OperationRecord)
class OperationRecordAdmin(_ReadOnlyAdmin):
    date_hierarchy = "occurred_at"
    list_display = (
        "occurred_at", "operation_code", "component", "step", "action", "outcome",
        "actor_kind", "actor_id", "object_type", "object_id", "error_code", "origin_node_id",
    )  # fmt: skip
    list_filter = ("outcome", "action", "component", "origin_profile", "actor_kind", "error_code")
    search_fields = (
        "=operation_id", "=object_id", "=actor_id", "=origin_node_id", "=related_event_id",
        "=incident_id", "=error_code", "entry_point",
    )  # fmt: skip
    actions = ("export_selected",)

    change_list_template = "admin/ops/operationrecord/change_list.html"

    @admin.display(description="Operation")
    def operation_code(self, obj):
        return trace.operation_code(obj.operation_id, origin=trace.code_origin_of(obj))

    def get_urls(self):
        lookup_url = path(
            "lookup/", self.admin_site.admin_view(self.lookup_view), name="ops_operationrecord_lookup"
        )
        return [lookup_url, *super().get_urls()]

    def lookup_view(self, request):
        """One box, one code. lookup.authorized_picture() checks the view
        permission and traces the lookup -- a refused one included."""
        query = (request.GET.get("q") or "").strip()
        context = {**self.admin_site.each_context(request), "title": "Tra cứu theo mã", "query": query}
        if query:
            trace.annotate(action=OperationRecord.Action.SEARCH, object_type="trace", scope={"q": query})
            try:
                filters = lookup.filters_for_reference(query)
            except lookup.LookupProblem as problem:
                context["problem"] = str(problem)
            else:
                picture = lookup.authorized_picture(request.user, filters)  # PermissionDenied -> 403
                context["lines"] = report_text.render(picture)
        elif not request.user.has_perm(lookup.VIEW_PERMISSION):
            raise PermissionDenied
        return TemplateResponse(request, "admin/ops/lookup.html", context)

    @admin.action(description="Export selected operation records (CSV)", permissions=["export"])
    def export_selected(self, request, queryset):
        rows = lookup.export_rows(lookup.Picture(lookup.Filters(), operations=list(queryset)))
        trace.annotate(action=OperationRecord.Action.EXPORT, object_type="trace", object_count=len(rows))
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="linuxlab-operations.csv"'
        if rows:
            writer = csv.DictWriter(response, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return response

    def has_export_permission(self, request):
        return request.user.has_perm(lookup.EXPORT_PERMISSION)


@admin.register(Incident)
class IncidentAdmin(_ReadOnlyAdmin):
    date_hierarchy = "occurred_at"
    list_display = (
        "occurred_at", "code", "error_code", "severity", "status", "assigned_to", "intake_owner",
        "bug", "component", "origin_node_id", "software_version",
    )  # fmt: skip
    list_filter = ("status", "severity", "component", "origin_profile", "error_code", "received_from_node")
    search_fields = (
        "=code", "=incident_id", "=operation_id", "=object_id", "=origin_node_id",
        "=related_event_id", "=fingerprint", "intake_owner",
    )  # fmt: skip
    actions = ("mark_investigating", "mark_operational", "mark_resolved")

    def _triage(self, request, queryset, status):
        if not request.user.has_perm("ops.triage_incident"):
            raise PermissionDenied
        actor = request.user.get_username()
        for incident in queryset:
            if incident.bug_id is None:
                bugs.triage_incident(incident, actor=actor, status=status)

    @admin.action(description="Triage: cause being verified", permissions=["triage"])
    def mark_investigating(self, request, queryset):
        self._triage(request, queryset, Incident.Status.INVESTIGATING)

    @admin.action(description="Triage: normal operational event", permissions=["triage"])
    def mark_operational(self, request, queryset):
        self._triage(request, queryset, Incident.Status.OPERATIONAL)

    @admin.action(description="Triage: resolved, not a software bug", permissions=["triage"])
    def mark_resolved(self, request, queryset):
        self._triage(request, queryset, Incident.Status.RESOLVED)

    def has_triage_permission(self, request):
        return request.user.has_perm("ops.triage_incident")


class _HistoryInline(admin.TabularInline):
    model = BugHistoryEntry
    extra = 0
    can_delete = False
    readonly_fields = ("at", "actor", "event", "detail")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(BugRecord)
class BugRecordAdmin(_ReadOnlyAdmin):
    list_display = (
        "code", "title", "status", "owner", "github_issue", "occurrence_count",
        "affected_node_count", "first_seen_at", "last_seen_at", "reopened_count",
    )  # fmt: skip
    list_filter = ("status", "owner")
    search_fields = ("=code", "=bug_id", "title", "owner", "=github_issue")
    inlines = (_HistoryInline,)


@admin.register(NodeOperationReport)
class NodeOperationReportAdmin(_ReadOnlyAdmin):
    """Central: the latest report each Node sent about its own operations."""

    date_hierarchy = "occurred_at"
    list_display = (
        "occurred_at", "code", "node_id", "last_step", "outcome", "delivery_state",
        "delivery_attempts", "incident_code", "intake_owner", "reported_at",
    )  # fmt: skip
    list_filter = ("delivery_state", "outcome", "component")
    search_fields = ("=code", "=operation_id", "=node_id", "=object_id", "=related_event_id", "=incident_code")
