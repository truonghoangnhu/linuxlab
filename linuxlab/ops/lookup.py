"""The one operations lookup (ADR-016 section 2).

Everything an operator can search by -- incident code, operation code,
sync event id, affected object, Node, time window, status -- resolves
here into the same picture: the traced steps, the incidents, the bug that
owns them, and (through sync's and learning's public read services) where
the affected result is now.

Used by `manage.py ops_lookup` and by the Django admin. The `authorized_*`
functions are the access-controlled entry points: they check the caller's
permission, and they trace the lookup itself -- reading the trace is an
operation like any other, and a refused attempt is recorded too.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from linuxlab.learning.services import describe_attempt
from linuxlab.sync.status import describe_inbox_event, describe_outbox_event, events_for_aggregate

from . import trace
from .models import BugRecord, Incident, OperationRecord

VIEW_PERMISSION = "ops.view_operationrecord"
EXPORT_PERMISSION = "ops.export_operationrecord"
DEFAULT_LIMIT = 200


class LookupProblem(ValueError):
    """The reference or filter could not be understood; safe to show."""


# --- references -------------------------------------------------------------


def _prefix_range(hex_prefix):
    low = uuid.UUID(hex_prefix.ljust(32, "0"))
    high = uuid.UUID(hex_prefix.ljust(32, "f"))
    return low, high


def parse_reference(text):
    """('operation'|'incident'|'bug'|'uuid'|'object', value) for anything
    an operator may have been given: OP-…, INC-…, BUG-…, a full UUID, or
    `type:id` such as `attempt:<uuid>`."""
    text = (text or "").strip()
    upper = text.upper()
    for prefix, kind in (("OP-", "operation"), ("INC-", "incident"), ("BUG-", "bug")):
        if upper.startswith(prefix):
            digits = upper[len(prefix) :].replace("-", "")
            if not digits or any(ch not in "0123456789ABCDEF" for ch in digits) or len(digits) > 32:
                raise LookupProblem(f"malformed {kind} code: {text}")
            return kind, digits.lower()
    if ":" in text:
        object_type, _, object_id = text.partition(":")
        if object_type and object_id:
            return "object", (object_type.strip(), object_id.strip())
    try:
        return "uuid", uuid.UUID(text)
    except ValueError:
        raise LookupProblem(f"not a LinuxLab reference: {text}") from None


def parse_when(text):
    """An ISO date or date-time. Without an offset it is read in the
    operations display time zone, because that is the clock the person
    reporting the problem was looking at."""
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise LookupProblem(f"not a date/time (use YYYY-MM-DD or YYYY-MM-DDTHH:MM): {text}") from None
    if value.tzinfo is None:
        value = value.replace(tzinfo=display_zone())
    return value


def display_zone():
    return ZoneInfo(getattr(settings, "LINUXLAB_OPS_DISPLAY_TIME_ZONE", "UTC"))


# --- queries ----------------------------------------------------------------


@dataclass
class Filters:
    operation: str | None = None  # full UUID text or hex prefix from an OP- code
    incident: str | None = None
    event_id: uuid.UUID | None = None
    object_type: str | None = None
    object_id: str | None = None
    node_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    outcome: str | None = None
    status: str | None = None
    error_code: str | None = None
    limit: int = DEFAULT_LIMIT

    def described(self) -> dict:
        """The scope of a lookup, for the trace of the lookup itself."""
        return {
            name: str(value)
            for name, value in vars(self).items()
            if value is not None and name != "limit"
        }


def _uuid_filter(queryset, column, text):
    try:
        return queryset.filter(**{column: uuid.UUID(text)})
    except ValueError:
        low, high = _prefix_range(text.replace("-", "").lower())
        return queryset.filter(**{f"{column}__gte": low, f"{column}__lte": high})


def find_incidents(filters: Filters):
    queryset = Incident.objects.select_related("bug")
    if filters.incident:
        queryset = _uuid_filter(queryset, "incident_id", filters.incident)
    if filters.operation:
        queryset = _uuid_filter(queryset, "operation_id", filters.operation)
    if filters.event_id:
        queryset = queryset.filter(related_event_id=filters.event_id)
    if filters.object_id:
        queryset = queryset.filter(object_id=filters.object_id)
    if filters.object_type:
        queryset = queryset.filter(object_type=filters.object_type)
    if filters.node_id:
        queryset = queryset.filter(origin_node_id=filters.node_id)
    if filters.since:
        queryset = queryset.filter(occurred_at__gte=filters.since)
    if filters.until:
        queryset = queryset.filter(occurred_at__lte=filters.until)
    if filters.status:
        queryset = queryset.filter(status=filters.status)
    if filters.error_code:
        queryset = queryset.filter(error_code=filters.error_code)
    return queryset.order_by("occurred_at", "id")[: filters.limit]


def find_operations(filters: Filters):
    queryset = OperationRecord.objects.all()
    if filters.operation:
        queryset = _uuid_filter(queryset, "operation_id", filters.operation)
    if filters.incident:
        incident_ids = [item.incident_id for item in find_incidents(Filters(incident=filters.incident))]
        operation_ids = [
            item.operation_id for item in Incident.objects.filter(incident_id__in=incident_ids)
        ]
        queryset = queryset.filter(Q(incident_id__in=incident_ids) | Q(operation_id__in=operation_ids))
    if filters.event_id:
        queryset = queryset.filter(related_event_id=filters.event_id)
    if filters.object_id:
        queryset = queryset.filter(object_id=filters.object_id)
    if filters.object_type:
        queryset = queryset.filter(object_type=filters.object_type)
    if filters.node_id:
        # "At this Node" on the Node itself; "about this Node" on Central,
        # where a Node is the actor of what it sends.
        queryset = queryset.filter(
            Q(origin_node_id=filters.node_id)
            | Q(actor_kind=OperationRecord.ActorKind.NODE, actor_id=str(filters.node_id))
        )
    if filters.since:
        queryset = queryset.filter(occurred_at__gte=filters.since)
    if filters.until:
        queryset = queryset.filter(occurred_at__lte=filters.until)
    if filters.outcome:
        queryset = queryset.filter(outcome=filters.outcome)
    if filters.error_code:
        queryset = queryset.filter(error_code=filters.error_code)
    return queryset.order_by("occurred_at", "id")[: filters.limit]


def filters_for_reference(text) -> Filters:
    kind, value = parse_reference(text)
    if kind == "operation":
        return Filters(operation=value)
    if kind == "incident":
        return Filters(incident=value)
    if kind == "object":
        return Filters(object_type=value[0], object_id=value[1])
    if kind == "bug":
        raise LookupProblem("use `ops_bug show` for a BUG- code")
    # A bare UUID: whatever it is the id of.
    text = str(value)
    if OperationRecord.objects.filter(operation_id=value).exists():
        return Filters(operation=text)
    if Incident.objects.filter(incident_id=value).exists():
        return Filters(incident=text)
    if OperationRecord.objects.filter(related_event_id=value).exists():
        return Filters(event_id=value)
    if describe_outbox_event(value) or describe_inbox_event(value):
        return Filters(event_id=value)
    return Filters(object_id=text)


# --- the picture ------------------------------------------------------------


@dataclass
class EventStatus:
    event_id: uuid.UUID
    outbox: dict | None
    inbox: dict | None
    receipts: dict

    @property
    def central_received_times(self) -> int:
        return sum(self.receipts.values())

    @property
    def node_saved_for_delivery(self) -> bool:
        return self.outbox is not None

    @property
    def central_confirmed(self) -> bool:
        """Central holds it (seen from Central) or acknowledged it (seen
        from the Node that sent it)."""
        return self.inbox is not None or bool(self.outbox and self.outbox["state"] == "delivered")


@dataclass
class Picture:
    filters: Filters
    operations: list = field(default_factory=list)
    incidents: list = field(default_factory=list)
    bugs: list = field(default_factory=list)
    events: list = field(default_factory=list)
    attempts: list = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.operations or self.incidents or self.events or self.attempts)


def _event_status(event_id):
    receipts = {"accepted": 0, "duplicate": 0, "rejected": 0}
    for step in OperationRecord.objects.filter(
        related_event_id=event_id, step__startswith="central."
    ).values_list("step", flat=True):
        key = step.split(".", 1)[1]
        if key in receipts:
            receipts[key] += 1
    return EventStatus(event_id, describe_outbox_event(event_id), describe_inbox_event(event_id), receipts)


def build_picture(filters: Filters) -> Picture:
    """Everything this instance knows that matches `filters`, expanded
    along the links between records: an operation's incidents, an
    incident's operation, the sync events they mention, the attempts those
    events are about, and the bugs that own the incidents."""
    from .sync_bridge import materialize_received_incidents

    materialize_received_incidents()

    operations = list(find_operations(filters))
    incidents = list(find_incidents(filters))
    known = {record.operation_id for record in operations}
    extra_operations = {incident.operation_id for incident in incidents} - known
    if extra_operations:
        operations += list(OperationRecord.objects.filter(operation_id__in=extra_operations)[: filters.limit])
    incident_ids = {record.incident_id for record in operations if record.incident_id}
    incident_ids -= {incident.incident_id for incident in incidents}
    if incident_ids:
        incidents += list(Incident.objects.select_related("bug").filter(incident_id__in=incident_ids))
    operations.sort(key=lambda record: (record.occurred_at, record.id))

    event_ids = []
    attempt_ids = []
    if filters.event_id:
        event_ids.append(filters.event_id)
    for item in [*operations, *incidents]:
        if item.related_event_id and item.related_event_id not in event_ids:
            event_ids.append(item.related_event_id)
        if item.object_type == "attempt" and item.object_id and item.object_id not in attempt_ids:
            attempt_ids.append(item.object_id)
    if filters.object_type in (None, "attempt") and filters.object_id and filters.object_id not in attempt_ids:
        attempt_ids.append(filters.object_id)

    attempts = []
    for attempt_id in attempt_ids:
        try:
            attempt_uuid = uuid.UUID(attempt_id)
        except ValueError:
            continue
        # The attempt itself exists only where it was made (a Node). Its sync
        # events are looked up either way: on Central they are all there is.
        state = describe_attempt(attempt_uuid)
        if state is not None:
            attempts.append(state)
        for event_id in events_for_aggregate(attempt_uuid):
            if event_id not in event_ids:
                event_ids.append(event_id)
    events = [_event_status(event_id) for event_id in event_ids]
    # Whoever touched those events here belongs in the picture too (on
    # Central: each hand-over by the Node).
    seen = {record.pk for record in operations}
    operations += [
        record
        for record in OperationRecord.objects.filter(related_event_id__in=event_ids)[: filters.limit]
        if record.pk not in seen
    ]
    operations.sort(key=lambda record: (record.occurred_at, record.id))
    for status in events:
        about = status.outbox or status.inbox
        if about is None or about["aggregate_type"] != "attempt":
            continue
        attempt_id = str(about["aggregate_public_id"])
        if attempt_id in attempt_ids:
            continue
        attempt_ids.append(attempt_id)
        state = describe_attempt(about["aggregate_public_id"])
        if state is not None:
            attempts.append(state)

    bugs = []
    for incident in incidents:
        if incident.bug_id and incident.bug not in bugs:
            bugs.append(incident.bug)
    return Picture(filters, operations, incidents, bugs, events, attempts)


def find_bug(code_or_issue):
    """A bug by BUG- code (or its prefix), or by `#123` / `123` issue number."""
    text = str(code_or_issue).strip()
    if text.lstrip("#").isdigit():
        return BugRecord.objects.filter(github_issue=int(text.lstrip("#"))).first()
    kind, value = parse_reference(text)
    if kind != "bug":
        raise LookupProblem(f"not a bug reference: {text}")
    low, high = _prefix_range(value)
    return BugRecord.objects.filter(bug_id__gte=low, bug_id__lte=high).first()


# --- access-controlled entry points -----------------------------------------


def _traced_access(user, permission, *, step, action, filters):
    actor = {
        "actor_kind": OperationRecord.ActorKind.USER,
        "actor_id": str(getattr(user, "public_id", "") or getattr(user, "pk", "") or ""),
    }
    if not (getattr(user, "is_authenticated", False) and user.has_perm(permission)):
        with trace.ensure_operation(component="ops", entry_point="service:ops.lookup"):
            trace.record_step(
                step,
                outcome=OperationRecord.Outcome.DENIED,
                component="ops",
                action=action,
                object_type="trace",
                error_code="TRACE_ACCESS_DENIED",
                scope=filters.described(),
                **actor,
            )
        raise PermissionDenied("not allowed to read the operations trace")
    return actor


def authorized_picture(user, filters: Filters) -> Picture:
    """build_picture() for a signed-in user who holds the view permission."""
    actor = _traced_access(user, VIEW_PERMISSION, step="trace.searched", action="search", filters=filters)
    picture = build_picture(filters)
    with trace.ensure_operation(component="ops", entry_point="service:ops.lookup"):
        trace.record_step(
            "trace.searched",
            component="ops",
            action=OperationRecord.Action.SEARCH,
            object_type="trace",
            scope=filters.described(),
            object_count=len(picture.operations) + len(picture.incidents),
            **actor,
        )
    return picture


def export_rows(picture: Picture) -> list[dict]:
    """Flat, JSON-ready rows of a picture's operation records."""
    zone = display_zone()
    return [
        {
            "operation_id": str(record.operation_id),
            "operation_code": trace.operation_code(record.operation_id),
            "occurred_at_utc": record.occurred_at.isoformat(),
            "occurred_at_local": record.occurred_at.astimezone(zone).isoformat(),
            "recorded_at_utc": record.recorded_at.isoformat(),
            "duration_ms": record.duration_ms,
            "actor_kind": record.actor_kind,
            "actor_id": record.actor_id,
            "actor_role": record.actor_role,
            "on_behalf_of": record.on_behalf_of,
            "origin_profile": record.origin_profile,
            "origin_node_id": str(record.origin_node_id or ""),
            "component": record.component,
            "entry_point": record.entry_point,
            "software_version": record.software_version,
            "action": record.action,
            "object_type": record.object_type,
            "object_id": record.object_id,
            "scope": record.scope,
            "object_count": record.object_count,
            "trigger": record.trigger,
            "reason": record.reason,
            "step": record.step,
            "outcome": record.outcome,
            "error_code": record.error_code,
            "retry_count": record.retry_count,
            "incident_id": str(record.incident_id or ""),
            "related_event_id": str(record.related_event_id or ""),
        }
        for record in picture.operations
    ]


def authorized_export(user, filters: Filters) -> list[dict]:
    """Export needs its own permission, separate from viewing."""
    actor = _traced_access(user, EXPORT_PERMISSION, step="trace.exported", action="export", filters=filters)
    rows = export_rows(build_picture(filters))
    with trace.ensure_operation(component="ops", entry_point="service:ops.lookup"):
        trace.record_step(
            "trace.exported",
            component="ops",
            action=OperationRecord.Action.EXPORT,
            object_type="trace",
            scope=filters.described(),
            object_count=len(rows),
            **actor,
        )
    return rows


def now_in_display_zone():
    return timezone.now().astimezone(display_zone())
