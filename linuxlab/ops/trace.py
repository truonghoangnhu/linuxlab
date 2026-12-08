"""Public tracing API of linuxlab.ops (ADR-016).

Other modules call only what is exported here:

    annotate(...)            add who/what/why detail to the operation in progress
    ensure_operation(...)    join the operation in progress, or open one
    record_step(...)         store one OperationRecord for a step of it
    report_incident(...)     file one Incident for it
    operation(...)           open an operation at a boundary this module owns
                             (HTTP requests and management commands are opened
                             by OperationTraceMiddleware / traced_command)

Two write modes, chosen per call:

* required=True  -- for changes whose history must match reality (grading,
  submission, credentials, anything privileged). The record is an ordinary
  INSERT in the caller's own transaction: if the transaction rolls back the
  record goes with it, and if the record cannot be written the change fails.
* required=False -- for everything else (reads, boundary summaries). A
  failure to write is swallowed, the surrounding transaction is protected by
  a savepoint, and one line goes to the `linuxlab.ops.fallback` logger so the
  loss itself is visible. The operation is never broken by its own trace.

Nothing here stores free text taken from an exception, a request body, a
header or a credential: records carry identifiers, catalog codes and the
catalog's own fixed wording.
"""

import contextlib
import contextvars
import hashlib
import logging
import re
import time
import traceback
import uuid
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from . import catalog
from .models import Incident, OperationRecord

logger = logging.getLogger("linuxlab.ops")
fallback_logger = logging.getLogger("linuxlab.ops.fallback")

UNDER_INVESTIGATION = "under_investigation"

_FORBIDDEN_KEY = re.compile(
    r"pass(word|wd)?|secret|token|credential|authorization|cookie|csrf|session"
    r"|private|signing|answer|submission|response|body|payload",
    re.IGNORECASE,
)
_MAX_SCOPE_KEYS = 20
_MAX_TEXT = 200
_MAX_REASON = 500
_INCIDENT_MARK = "_linuxlab_incident"


# --- codes ----------------------------------------------------------------
#
# A code shown to a person names where it was issued, so that an operator who
# starts at Central with nothing but the code knows which Node to ask about:
#
#     OP-94B5B5B9-AA68-A581-4186     issued by the Node whose id starts 94b5b5b9
#     OP-C-AA68-A581-4186            issued by Central
#     OP-L-AA68-A581-4186            issued by a Node that has no Node id yet
#     OP-AA68-A581-4186              legacy form (before origins): no Node in it
#
# The origin is the first eight hex digits of the Node id -- the same digits
# its registration shows -- never a name. The rest is the start of the UUID.

CENTRAL_ORIGIN = "C"
UNIDENTIFIED_NODE_ORIGIN = "L"


def origin_tag(profile=None, node_id=None) -> str:
    """The origin part of a code for an instance of `profile` with
    `node_id`; for this instance when called without arguments."""
    if profile is None:
        profile = getattr(settings, "LINUXLAB_PROFILE", "")
        node_id = _node_id()
    if profile != "node":
        return CENTRAL_ORIGIN
    if node_id is None:
        return UNIDENTIFIED_NODE_ORIGIN
    return uuid.UUID(str(node_id)).hex[:8].upper()


def _grouped(prefix: str, value: uuid.UUID, groups: int, origin: str | None) -> str:
    digits = value.hex.upper()
    parts = [prefix] + ([origin] if origin else [])
    parts += [digits[i * 4 : i * 4 + 4] for i in range(groups)]
    return "-".join(parts)


def operation_code(operation_id: uuid.UUID, *, origin: str | None = None) -> str:
    """Short form of an operation id, safe to read aloud or photograph.
    `origin` defaults to this instance; pass a record's own origin (see
    code_origin_of) when showing a code issued elsewhere."""
    return _grouped("OP", operation_id, 3, origin or origin_tag())


def incident_code(incident_id: uuid.UUID, *, origin: str | None = None) -> str:
    return _grouped("INC", incident_id, 3, origin or origin_tag())


def bug_code(bug_id: uuid.UUID) -> str:
    return _grouped("BUG", bug_id, 2, None)  # bugs exist on Central only


def code_origin_of(record) -> str:
    """The origin tag a stored OperationRecord (or anything with
    origin_profile / origin_node_id) was issued under."""
    return origin_tag(record.origin_profile, record.origin_node_id)


# --- context ----------------------------------------------------------------


@dataclass
class OperationContext:
    operation_id: uuid.UUID
    component: str
    entry_point: str
    trigger: str
    actor_kind: str = OperationRecord.ActorKind.SERVICE
    actor_id: str = ""
    actor_role: str = ""
    on_behalf_of: str = ""
    action: str = OperationRecord.Action.READ
    object_type: str = ""
    object_id: str = ""
    scope: dict = field(default_factory=dict)
    object_count: int | None = None
    reason: str = ""
    error_code: str = ""
    related_event_id: uuid.UUID | None = None
    started_at: object = field(default_factory=timezone.now)
    started_monotonic: float = field(default_factory=time.monotonic)
    incidents: dict = field(default_factory=dict)

    @property
    def code(self) -> str:
        return operation_code(self.operation_id)

    @property
    def first_incident(self):
        return next(iter(self.incidents.values()), None)

    def elapsed_ms(self) -> int:
        return max(0, int((time.monotonic() - self.started_monotonic) * 1000))


_current: contextvars.ContextVar = contextvars.ContextVar("linuxlab_operation", default=None)


def current_operation() -> OperationContext | None:
    return _current.get()


@contextlib.contextmanager
def operation(*, component, entry_point, trigger, **fields):
    """Open one operation for the duration of the block. The caller owns the
    boundary record: call record_step() before leaving (see
    OperationTraceMiddleware and traced_command for the two shipped ones)."""
    context = OperationContext(
        operation_id=uuid.uuid4(), component=component, entry_point=entry_point, trigger=trigger
    )
    for name, value in fields.items():
        _set(context, name, value)
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


@contextlib.contextmanager
def ensure_operation(*, component, entry_point, trigger="direct_call"):
    """Join the operation in progress, or open one for the block when a
    service is called with no boundary around it (a shell, a job, a test),
    so that every step of one piece of work shares one operation id."""
    context = _current.get()
    if context is not None:
        yield context
        return
    with operation(component=component, entry_point=entry_point, trigger=trigger) as opened:
        yield opened


_ANNOTATABLE = frozenset(
    {
        "actor_kind", "actor_id", "actor_role", "on_behalf_of", "action", "object_type",
        "object_id", "scope", "object_count", "reason", "error_code", "related_event_id",
        "component",
    }
)  # fmt: skip


def _set(context, name, value):
    if name not in _ANNOTATABLE:
        raise TypeError(f"{name!r} is not a traceable field")
    if name == "scope":
        value = safe_scope(value)
    elif name == "reason":
        value = str(value)[:_MAX_REASON]
    elif name in ("actor_id", "object_id"):
        value = str(value)[:100]
    setattr(context, name, value)


def annotate(**fields) -> None:
    """Add detail to the operation in progress. A no-op outside one, so a
    service can annotate without caring who called it."""
    context = _current.get()
    if context is None:
        return
    for name, value in fields.items():
        _set(context, name, value)


def safe_scope(scope) -> dict:
    """Keep only short scalar facts under harmless keys. Anything whose key
    looks like a credential, an answer or a body is dropped, not masked."""
    if not isinstance(scope, dict):
        return {}
    cleaned = {}
    for key, value in list(scope.items())[:_MAX_SCOPE_KEYS]:
        key = str(key)[:64]
        if _FORBIDDEN_KEY.search(key):
            continue
        if isinstance(value, bool) or value is None or isinstance(value, int):
            cleaned[key] = value
        elif isinstance(value, (str, uuid.UUID)):
            cleaned[key] = str(value)[:_MAX_TEXT]
        elif isinstance(value, (list, tuple)):
            cleaned[key] = [str(item)[:_MAX_TEXT] for item in list(value)[:10]]
    return cleaned


# --- where ------------------------------------------------------------------


def _node_id():
    raw = getattr(settings, "LINUXLAB_NODE_ID", None)
    if not raw:
        return None
    try:
        return raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
    except ValueError:
        return None


def _where():
    return {
        "origin_profile": str(getattr(settings, "LINUXLAB_PROFILE", "unknown"))[:16],
        "origin_node_id": _node_id(),
        "software_version": str(getattr(settings, "LINUXLAB_SOFTWARE_VERSION", "unknown"))[:64],
    }


INTAKE_NOT_CONFIGURED = "chưa cấu hình đầu mối tiếp nhận (đặt LINUXLAB_INCIDENT_INTAKE)"


def configured_intake() -> str:
    """This deployment's incident intake contact (LINUXLAB_INCIDENT_INTAKE),
    or "" when none is configured. Nothing is invented in its place: an
    empty value is stored as empty and shown as "not configured", so the
    Owner can see which deployment still needs one."""
    return str(getattr(settings, "LINUXLAB_INCIDENT_INTAKE", "") or "").strip()[:100]


def intake_display(value) -> str:
    return value or INTAKE_NOT_CONFIGURED


# --- writing ----------------------------------------------------------------


def _context_or_detached(component):
    context = _current.get()
    if context is not None:
        return context
    # A service called with no boundary around it (a shell, a test, a future
    # job): still traceable, under its own operation id.
    return OperationContext(
        operation_id=uuid.uuid4(),
        component=component or "unknown",
        entry_point="direct-call",
        trigger="direct_call",
    )


def _build_record(context, *, step, outcome, overrides):
    values = {
        "operation_id": context.operation_id,
        "actor_kind": context.actor_kind,
        "actor_id": context.actor_id,
        "actor_role": context.actor_role,
        "on_behalf_of": context.on_behalf_of,
        "occurred_at": timezone.now(),
        "component": context.component,
        "entry_point": context.entry_point[:160],
        "action": context.action,
        "object_type": context.object_type,
        "object_id": context.object_id,
        "scope": context.scope,
        "object_count": context.object_count,
        "trigger": context.trigger,
        "reason": context.reason,
        "step": step,
        "outcome": outcome,
        "error_code": context.error_code,
        "related_event_id": context.related_event_id,
        **_where(),
    }
    incident = context.first_incident
    if incident is not None:
        values["incident_id"] = incident.incident_id
    for name, value in overrides.items():
        if value is None and name not in ("duration_ms", "object_count"):
            continue
        if name == "scope":
            value = safe_scope(value)
        elif name == "reason":
            value = str(value)[:_MAX_REASON]
        elif name in ("actor_id", "object_id"):
            value = str(value)[:100]
        values[name] = value
    return OperationRecord(**values)


def _fallback(what, context, exc):
    # The trace itself failed. Say so somewhere that does not need the
    # database, with identifiers only -- never the exception's own text.
    fallback_logger.error(
        "TRACE_WRITE_FAILED what=%s operation_id=%s component=%s entry_point=%s error=%s",
        what,
        context.operation_id,
        context.component,
        context.entry_point,
        type(exc).__name__,
    )


def record_step(step, *, outcome=OperationRecord.Outcome.SUCCESS, required=False, component=None, **overrides):
    """Store one OperationRecord for `step` of the operation in progress.

    Returns the record, or None if a best-effort write failed. See the
    module docstring for `required`. Keyword overrides replace the
    operation-level value for this record only (object_type, object_id,
    action, error_code, related_event_id, retry_count, scope, object_count,
    reason, actor_kind, actor_id, actor_role, occurred_at, duration_ms).
    """
    context = _context_or_detached(component)
    if component is not None:
        overrides["component"] = component
    record = _build_record(context, step=step, outcome=outcome, overrides=overrides)
    if required:
        record.save()
        from . import reports

        reports.note_required_step(context, record)  # same transaction as the change
        return record
    try:
        if connection.in_atomic_block:
            with transaction.atomic():  # savepoint: never poison the caller's transaction
                record.save()
        else:
            record.save()
    except Exception as exc:  # noqa: BLE001 -- best-effort by contract; reported on the fallback channel
        _fallback(f"step:{step}", context, exc)
        return None
    return record


def record_steps(records_fields, *, component=None):
    """Best-effort bulk variant of record_step() for one batch of similar
    steps (for example one receipt per event of a sync batch)."""
    context = _context_or_detached(component)
    records = []
    for fields in records_fields:
        fields = dict(fields)
        step = fields.pop("step")
        outcome = fields.pop("outcome", OperationRecord.Outcome.SUCCESS)
        if component is not None:
            fields.setdefault("component", component)
        records.append(_build_record(context, step=step, outcome=outcome, overrides=fields))
    if not records:
        return 0
    try:
        with transaction.atomic():
            OperationRecord.objects.bulk_create(records)
    except Exception as exc:  # noqa: BLE001 -- best-effort by contract
        _fallback("steps:bulk", context, exc)
        return 0
    return len(records)


# --- incidents --------------------------------------------------------------


def _origin_frame(exc) -> str:
    """`module:function` of the innermost LinuxLab frame -- stable across
    releases (no line number), so the same defect groups together."""
    if exc is None or exc.__traceback__ is None:
        return ""
    for frame in reversed(traceback.extract_tb(exc.__traceback__)):
        path = frame.filename.replace("\\", "/")
        marker = "/linuxlab/"
        if marker in path and "/site-packages/" not in path:
            module = path.split(marker, 1)[1].removesuffix(".py").replace("/", ".")
            return f"{module}:{frame.name}"
    return ""


def fingerprint_for(error_code, component, entry_point, exc=None) -> str:
    exception_type = _exception_type(exc)
    basis = "|".join([error_code, component, entry_point, exception_type, _origin_frame(exc)])
    return hashlib.sha256(basis.encode()).hexdigest()[:32]


def _exception_type(exc) -> str:
    if exc is None:
        return ""
    cls = type(exc)
    return f"{cls.__module__}.{cls.__qualname__}"[:160]


def incident_already_filed(exc):
    """The Incident a lower layer already filed for this exact exception."""
    return getattr(exc, _INCIDENT_MARK, None)


def report_incident(
    error_code,
    *,
    exc=None,
    component=None,
    object_type=None,
    object_id=None,
    related_event_id=None,
    occurred_at=None,
    sync_to_central=True,
    about_node_id=None,
):
    """File ONE Incident for the operation in progress and return it.

    Idempotent within an operation: the same error code about the same
    object or sync event returns the incident already filed, and an
    exception that a lower layer already reported is never filed twice as
    it travels up. On a Node the incident is queued for Central through the
    ordinary Outbox, in the same transaction -- unless it is an ordinary
    operational event or the caller passes sync_to_central=False (the sync
    channel reporting on itself must not write to its own queue).
    `about_node_id` names the Node an incident filed on Central concerns
    (for example the sender of a rejected event), so that it counts and
    searches under that Node. Returns None only if the incident could not
    be stored at all (reported on the fallback channel).
    """
    if exc is not None:
        existing = incident_already_filed(exc)
        if existing is not None:
            return existing

    context = _context_or_detached(component)
    object_type = context.object_type if object_type is None else object_type
    object_id = context.object_id if object_id is None else str(object_id)[:100]
    related_event_id = context.related_event_id if related_event_id is None else related_event_id
    dedupe_key = (error_code, str(related_event_id or ""), object_type, object_id)
    if dedupe_key in context.incidents:
        return context.incidents[dedupe_key]

    entry = catalog.describe(error_code)
    component = component or context.component
    incident_id = uuid.uuid4()
    incident = Incident(
        incident_id=incident_id,
        code=incident_code(incident_id),
        operation_id=context.operation_id,
        error_code=error_code,
        fingerprint=fingerprint_for(error_code, component, context.entry_point, exc),
        severity=entry.severity,
        component=component,
        entry_point=context.entry_point[:160],
        exception_type=_exception_type(exc),
        summary=entry.meaning[:300],
        object_type=object_type,
        object_id=object_id,
        related_event_id=related_event_id,
        occurred_at=occurred_at or timezone.now(),
        status=Incident.Status.OPERATIONAL if entry.operational else Incident.Status.NEW,
        intake_owner=configured_intake(),
        cause=UNDER_INVESTIGATION,
        **{**_where(), **({"origin_node_id": about_node_id} if about_node_id else {})},
    )
    try:
        with transaction.atomic():
            incident.save()
            from . import bugs, reports, sync_bridge

            bugs.attach_to_known_bug(incident)
            if sync_to_central:
                sync_bridge.enqueue_incident(incident)
                # The person at the screen was shown this operation's code
                # too: Central must be able to answer for it.
                reports.note_incident(context, incident)
    except Exception as write_error:  # noqa: BLE001 -- the caller's own failure must still surface
        _fallback(f"incident:{error_code}", context, write_error)
        return None

    context.incidents[dedupe_key] = incident
    if exc is not None:
        with contextlib.suppress(Exception):
            setattr(exc, _INCIDENT_MARK, incident)
    logger.error(
        "incident %s error_code=%s operation_id=%s component=%s entry_point=%s exception=%s",
        incident.code,
        error_code,
        context.operation_id,
        component,
        context.entry_point,
        incident.exception_type or "-",
        exc_info=exc if exc is not None else None,
    )
    return incident
