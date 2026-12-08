"""Node operation reports: what lets Central answer for a code it did not
issue (ADR-016 section 6).

A Node keeps one OperationDigest for every operation whose code a person
may have been shown -- an operation that saved something (its first
`required` record) or that ended in an incident. The sync worker turns
digests into `ops.operation.reported` events on the ordinary Outbox;
Central keeps the latest report per operation in NodeOperationReport.

A report is a fixed allow-list: the code, when, the pseudonymous actor,
what was acted on, the last known step and outcome, the sync event id of
the business event, that event's delivery state as the Node sees it
(pending / dead_letter / delivered / not_enqueued), the incident code if
any, and the Node's configured intake contact. No answers, no scores, no
free text.

Why this cannot loop or get stuck when the channel is bad:

* a report is only ever produced by the worker cycle (prepare_cycle), never
  from inside the delivery state machine, and no ops event ever files an
  incident;
* a new report is produced only when the delivery state actually changed
  (and never merely because the event was delivered -- Central sees that
  itself);
* when an ops event of this module is itself dead-lettered by an outage or
  a credential problem, the next cycle RE-ARMS that same row through
  sync's public requeue function instead of creating another. This
  automatic re-arming applies to ops' own two event types only -- they are
  status reports with no business effect. Business events keep the
  explicit, operator-run requeue;
* a report Central rejects as invalid is not re-armed.

Lost acknowledgements and resends are harmless: Central upserts by
operation id and keeps the highest revision.
"""

import re
import uuid
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from linuxlab.core.events import publish_event
from linuxlab.sync.contracts import SyncEventContract
from linuxlab.sync.enqueue import enqueue_sync_event
from linuxlab.sync.registry import get_sync_event_contract, register_sync_event_contract
from linuxlab.sync.status import dead_letter_event_ids, describe_outbox_event

from .models import NodeOperationReport, OperationDigest

EVENT_TYPE = "ops.operation.reported"
SCHEMA_VERSION = 1
OPS_EVENT_TYPES = (EVENT_TYPE, "ops.incident.recorded")
OPS_EVENT_PREFIX = "ops."
_REARM_CATEGORIES = ("TRANSIENT_FAILURE", "RATE_LIMITED", "AUTH_OR_REGISTRATION_FAILURE")
_MAX_DIGESTS_PER_CYCLE = 500

Delivery = NodeOperationReport.Delivery
_FINAL = {Delivery.DELIVERED, Delivery.NOT_ENQUEUED, Delivery.NONE}

_FIELDS = (
    "operation_id", "code", "occurred_at", "actor_kind", "actor_id", "component", "entry_point",
    "action", "object_type", "object_id", "last_step", "outcome", "error_code", "related_event_id",
    "incident_code", "software_version", "intake_owner", "delivery_state", "delivery_attempts",
    "revision", "reported_at",
)  # fmt: skip
_FIELD_SET = frozenset(_FIELDS)
_INT_FIELDS = ("delivery_attempts", "revision")
_LIMITS = {
    "code": 40, "actor_kind": 16, "actor_id": 100, "component": 64, "entry_point": 160, "action": 16,
    "object_type": 64, "object_id": 100, "last_step": 64, "outcome": 16, "error_code": 64,
    "incident_code": 40, "software_version": 64, "intake_owner": 100, "delivery_state": 24,
}  # fmt: skip
_CODE = re.compile(r"^OP-(?:[0-9A-F]{8}|C|L)-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}\Z")


def _is_reporting_node() -> bool:
    return getattr(settings, "LINUXLAB_PROFILE", "") == "node"


# --- Node: keeping the digest ------------------------------------------------


def _digest_for(context, *, step, outcome, error_code):
    from . import trace

    digest, _created = OperationDigest.objects.get_or_create(
        operation_id=context.operation_id,
        defaults={
            "code": trace.operation_code(context.operation_id),
            "occurred_at": context.started_at,
            "actor_kind": context.actor_kind,
            "actor_id": context.actor_id,
            "component": context.component,
            "entry_point": context.entry_point[:160],
            "action": context.action,
            "object_type": context.object_type,
            "object_id": context.object_id,
            "last_step": step,
            "outcome": outcome,
            "error_code": error_code,
            "software_version": str(getattr(settings, "LINUXLAB_SOFTWARE_VERSION", "unknown"))[:64],
        },
    )
    return digest


def note_required_step(context, record) -> None:
    """Called for every `required` record, in its transaction: this
    operation changed something, so a person may hold its code."""
    if not _is_reporting_node():
        return
    digest = _digest_for(context, step=record.step, outcome=record.outcome, error_code=record.error_code)
    digest.last_step = record.step
    digest.outcome = record.outcome
    digest.error_code = record.error_code
    digest.actor_kind = record.actor_kind
    digest.actor_id = record.actor_id
    if record.object_type:
        digest.object_type, digest.object_id = record.object_type, record.object_id
    if record.related_event_id:
        digest.related_event_id = record.related_event_id
    digest.closed = False
    digest.save(update_fields=[
        "last_step", "outcome", "error_code", "actor_kind", "actor_id",
        "object_type", "object_id", "related_event_id", "closed",
    ])  # fmt: skip


def note_incident(context, incident) -> None:
    """Called when an incident is filed for an operation a person was
    told about (never for the sync worker's own dead-letter incidents)."""
    if not _is_reporting_node():
        return
    digest = _digest_for(context, step="incident.filed", outcome="failure", error_code=incident.error_code)
    digest.last_step = "incident.filed"
    digest.outcome = "failure"
    digest.error_code = incident.error_code
    digest.incident_code = incident.code
    if context.actor_id:
        digest.actor_kind, digest.actor_id = context.actor_kind, context.actor_id
    if incident.object_type:
        digest.object_type, digest.object_id = incident.object_type, incident.object_id
    digest.closed = False
    digest.save(update_fields=[
        "last_step", "outcome", "error_code", "incident_code", "actor_kind",
        "actor_id", "object_type", "object_id", "closed",
    ])  # fmt: skip


def delivery_of(related_event_id):
    """(state, failed attempts) of a business event as this Node sees it."""
    if related_event_id is None:
        return Delivery.NONE, 0
    outbox = describe_outbox_event(related_event_id)
    if outbox is None:
        return Delivery.NOT_ENQUEUED, 0
    if outbox["state"] == "delivered":
        return Delivery.DELIVERED, outbox["attempts"]
    if outbox["state"] == "dead_letter":
        return Delivery.DEAD_LETTER, outbox["attempts"]
    return Delivery.PENDING, outbox["attempts"]


# --- Node: reporting, once per worker cycle -------------------------------------


def _payload(digest, state, attempts, revision):
    from . import trace

    return {
        "operation_id": str(digest.operation_id),
        "code": digest.code,
        "occurred_at": digest.occurred_at.isoformat(),
        "actor_kind": digest.actor_kind,
        "actor_id": digest.actor_id,
        "component": digest.component,
        "entry_point": digest.entry_point,
        "action": digest.action,
        "object_type": digest.object_type,
        "object_id": digest.object_id,
        "last_step": digest.last_step,
        "outcome": digest.outcome,
        "error_code": digest.error_code,
        "related_event_id": str(digest.related_event_id or ""),
        "incident_code": digest.incident_code,
        "software_version": digest.software_version,
        "intake_owner": trace.configured_intake(),
        "delivery_state": str(state),
        "delivery_attempts": int(attempts),
        "revision": revision,
        "reported_at": timezone.now().isoformat(),
    }


def rearm_own_dead_letters() -> int:
    """Give ops' own dead-lettered status events another retry cycle (see
    the module docstring). Returns how many rows were re-armed."""
    from linuxlab.sync.outbox import OutboxRequeueError, requeue_outbox_message

    rearmed = 0
    for event_id in dead_letter_event_ids(OPS_EVENT_TYPES, failure_categories=_REARM_CATEGORIES):
        try:
            requeue_outbox_message(event_id)
        except OutboxRequeueError:
            continue
        rearmed += 1
    return rearmed


def prepare_cycle() -> dict:
    """Run by the sync worker before each flush. Idempotent: calling it
    again without any state change enqueues nothing."""
    summary = {"rearmed": 0, "reported": 0, "closed": 0}
    if not (_is_reporting_node() and getattr(settings, "LINUXLAB_CAN_RUN_SYNC_WORKER", False)):
        return summary
    summary["rearmed"] = rearm_own_dead_letters()
    # Keep unresolved results observable while letting the next batch check newer digests.
    open_digests = OperationDigest.objects.filter(closed=False)
    digest_ids = open_digests.order_by("last_checked_at", "id").values_list("id", flat=True)
    for digest_id in digest_ids[:_MAX_DIGESTS_PER_CYCLE]:
        with transaction.atomic():
            digest = open_digests.select_for_update().filter(pk=digest_id).first()
            if digest is None:
                continue
            if digest.report_event_id is not None and digest.acknowledged_revision < digest.revision:
                report = describe_outbox_event(digest.report_event_id)
                if report is not None and report["state"] == "delivered":
                    digest.acknowledged_revision = digest.revision
            state, attempts = delivery_of(digest.related_event_id)
            # "Delivered" needs no report of its own once Central has heard of
            # the operation at all: Central holds the event and sees that for
            # itself. Not re-reporting it also keeps a lookup identical across
            # a lost acknowledgement and any number of resends.
            changed = state != digest.reported_state and not (state == Delivery.DELIVERED and digest.revision)
            if digest.revision == 0 or changed:
                revision = digest.revision + 1
                domain_event = publish_event(
                    EVENT_TYPE, _payload(digest, state, attempts, revision), aggregate_id=digest.operation_id
                )
                outbox = enqueue_sync_event(
                    domain_event,
                    node_id=settings.LINUXLAB_NODE_ID,
                    sync_enabled=settings.LINUXLAB_SYNC_ENABLED,
                )
                if outbox is not None:
                    digest.revision = revision
                    digest.reported_state = str(state)
                    digest.report_event_id = domain_event.event_id
                    summary["reported"] += 1
            elif digest.acknowledged_revision == digest.revision and state in _FINAL:
                digest.closed = True
                summary["closed"] += 1
            digest.last_checked_at = timezone.now()
            digest.save(update_fields=[
                "acknowledged_revision", "revision", "reported_state", "report_event_id",
                "closed", "last_checked_at",
            ])  # fmt: skip
    return summary


def flush_reports(transport, *, max_events, max_bytes, lease_seconds, now=None):
    """The ops pass of a worker cycle: send this module's own events
    (`ops.*`) -- and nothing else -- through sync's public flush, with the
    same transport and limits as the business pass that preceded it.
    Returns sync's FlushSummary for these events."""
    from linuxlab.sync.outbox import flush_outbox

    return flush_outbox(
        transport,
        max_events=max_events,
        max_bytes=max_bytes,
        lease_seconds=lease_seconds,
        now=now,
        event_type_prefix=OPS_EVENT_PREFIX,
    )


# --- the sync contract ------------------------------------------------------------


def _serialize(domain_event):
    payload = {name: domain_event.payload[name] for name in _FIELDS}
    return "operation", uuid.UUID(payload["operation_id"]), payload


def _validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("ops.operation.reported payload must be an object")  # noqa: TRY004
    if set(payload) != _FIELD_SET:
        raise ValueError("ops.operation.reported payload fields mismatch")
    for name in _FIELDS:
        expected = int if name in _INT_FIELDS else str
        if type(payload[name]) is not expected:
            raise ValueError(f"ops.operation.reported {name} has the wrong type")
    uuid.UUID(payload["operation_id"])
    if payload["related_event_id"]:
        uuid.UUID(payload["related_event_id"])
    if not _CODE.match(payload["code"]):
        raise ValueError("ops.operation.reported code is malformed")
    if payload["delivery_state"] not in Delivery.values:
        raise ValueError("ops.operation.reported delivery_state is unknown")
    if payload["revision"] < 1 or payload["delivery_attempts"] < 0:
        raise ValueError("ops.operation.reported counters are out of range")
    for name, limit in _LIMITS.items():
        if len(payload[name]) > limit:
            raise ValueError(f"ops.operation.reported {name} is too long")
    for name in ("occurred_at", "reported_at"):
        if datetime.fromisoformat(payload[name]).tzinfo is None:
            raise ValueError(f"ops.operation.reported {name} must carry a UTC offset")


OPERATION_REPORTED_V1 = SyncEventContract(
    event_type=EVENT_TYPE,
    schema_version=SCHEMA_VERSION,
    serialize_domain_event=_serialize,
    validate_payload=_validate,
    expected_aggregate_type="operation",
    payload_aggregate_public_id=lambda payload: uuid.UUID(payload["operation_id"]),
)

if get_sync_event_contract(EVENT_TYPE, SCHEMA_VERSION) is None:
    register_sync_event_contract(OPERATION_REPORTED_V1)


# --- Central: keeping the latest report ---------------------------------------------


class ReportProcessor:
    """sync's SyncEventProcessor for accepted `ops.operation.reported`
    Inbox messages. The Node id comes from the AUTHENTICATED sender of the
    event, never from the payload."""

    def process(self, inbox_message):
        payload = inbox_message.payload
        _validate(payload)
        values = {name: payload[name] for name in _LIMITS}
        values.update(
            node_id=inbox_message.source_node.node_id,
            occurred_at=datetime.fromisoformat(payload["occurred_at"]),
            reported_at=datetime.fromisoformat(payload["reported_at"]),
            related_event_id=uuid.UUID(payload["related_event_id"]) if payload["related_event_id"] else None,
            delivery_attempts=payload["delivery_attempts"],
            revision=payload["revision"],
        )
        operation_id = uuid.UUID(payload["operation_id"])
        with transaction.atomic():
            existing = NodeOperationReport.objects.select_for_update().filter(operation_id=operation_id).first()
            if existing is None:
                NodeOperationReport.objects.create(operation_id=operation_id, **values)
            elif payload["revision"] > existing.revision and existing.node_id == values["node_id"]:
                for name, value in values.items():
                    setattr(existing, name, value)
                existing.save()
            # an older or equal revision (a late resend) changes nothing
