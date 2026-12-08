"""Node incidents -> Central, over the existing Outbox/Inbox (ADR-016 s.6).

One sync contract, `ops.incident.recorded` v1, registered through sync's
public contract registry. A Node files an Incident and, in the same
transaction, publishes the DomainEvent and enqueues it exactly like
`activity.completed`. Central stores the event in its Inbox (idempotent
per event id) and this module turns each stored event into one Incident
row keyed by the ORIGINAL incident id, code and occurrence time -- so a
resend, a requeue or a replay never produces a second incident.

Not synced, on purpose:

* incidents that are ordinary operational events (the catalog's
  `operational` flag: dead letters caused by an outage or a rejected
  credential, ...). They are about the channel to Central being down, and
  sending them over that same channel would only double the operator's
  requeue work. They stay searchable on the Node;
* OperationRecords. Each instance keeps its own; the cross-instance link
  is the sync event id both sides already share.

The payload is a fixed allow-list of identifiers and catalog codes.
"""

import re
import uuid
from datetime import datetime

from django.conf import settings
from django.db import transaction

from linuxlab.core.events import publish_event
from linuxlab.sync.contracts import SyncEventContract
from linuxlab.sync.enqueue import enqueue_sync_event
from linuxlab.sync.processing import process_received_events
from linuxlab.sync.registry import get_sync_event_contract, register_sync_event_contract

from . import catalog
from .models import Incident

EVENT_TYPE = "ops.incident.recorded"
SCHEMA_VERSION = 1

_FIELDS = (
    "incident_id",
    "code",
    "operation_id",
    "error_code",
    "fingerprint",
    "severity",
    "component",
    "entry_point",
    "exception_type",
    "software_version",
    "object_type",
    "object_id",
    "related_event_id",
    "occurred_at",
)
_FIELD_SET = frozenset(_FIELDS)
# `intake_owner` was added after the first version of this contract; a Node
# still running that version sends the payload without it, and is accepted.
_OPTIONAL_FIELDS = frozenset({"intake_owner"})
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}\Z")
# With the issuing Node in it (current) or without (first version).
_INCIDENT_CODE = re.compile(r"^INC-(?:(?:[0-9A-F]{8}|C|L)-)?[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}\Z")
_HEX32 = re.compile(r"^[0-9a-f]{32}\Z")
_LIMITS = {
    "component": 64,
    "entry_point": 160,
    "exception_type": 160,
    "software_version": 64,
    "object_type": 64,
    "object_id": 100,
}
_SEVERITIES = frozenset(value for value, _label in Incident.Severity.choices)


def incident_payload(incident) -> dict:
    return {
        "incident_id": str(incident.incident_id),
        "code": incident.code,
        "operation_id": str(incident.operation_id),
        "error_code": incident.error_code,
        "fingerprint": incident.fingerprint,
        "severity": incident.severity,
        "component": incident.component,
        "entry_point": incident.entry_point,
        "exception_type": incident.exception_type,
        "software_version": incident.software_version,
        "object_type": incident.object_type,
        "object_id": incident.object_id,
        "related_event_id": str(incident.related_event_id or ""),
        "occurred_at": incident.occurred_at.isoformat(),
        "intake_owner": incident.intake_owner,
    }


def _serialize(domain_event):
    payload = {name: domain_event.payload[name] for name in (*_FIELDS, "intake_owner")}
    return "incident", uuid.UUID(payload["incident_id"]), payload


def _validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("ops.incident.recorded payload must be an object")  # noqa: TRY004
    if not (_FIELD_SET <= set(payload) <= _FIELD_SET | _OPTIONAL_FIELDS):
        raise ValueError("ops.incident.recorded payload fields mismatch")
    for name in payload:
        if not isinstance(payload[name], str):
            raise ValueError(f"ops.incident.recorded {name} must be a string")  # noqa: TRY004
    for name in ("incident_id", "operation_id"):
        uuid.UUID(payload[name])
    if payload["related_event_id"]:
        uuid.UUID(payload["related_event_id"])
    if not _INCIDENT_CODE.match(payload["code"]):
        raise ValueError("ops.incident.recorded code is malformed")
    if not _CODE.match(payload["error_code"]):
        raise ValueError("ops.incident.recorded error_code is malformed")
    if not _HEX32.match(payload["fingerprint"]):
        raise ValueError("ops.incident.recorded fingerprint is malformed")
    if payload["severity"] not in _SEVERITIES:
        raise ValueError("ops.incident.recorded severity is unknown")
    for name, limit in {**_LIMITS, "intake_owner": 100}.items():
        if len(payload.get(name, "")) > limit:
            raise ValueError(f"ops.incident.recorded {name} is too long")
    occurred_at = datetime.fromisoformat(payload["occurred_at"])
    if occurred_at.tzinfo is None:
        raise ValueError("ops.incident.recorded occurred_at must carry a UTC offset")


INCIDENT_RECORDED_V1 = SyncEventContract(
    event_type=EVENT_TYPE,
    schema_version=SCHEMA_VERSION,
    serialize_domain_event=_serialize,
    validate_payload=_validate,
    expected_aggregate_type="incident",
    payload_aggregate_public_id=lambda payload: uuid.UUID(payload["incident_id"]),
)

if get_sync_event_contract(EVENT_TYPE, SCHEMA_VERSION) is None:
    register_sync_event_contract(INCIDENT_RECORDED_V1)


def enqueue_incident(incident) -> bool:
    """Queue a Node incident for Central inside the caller's transaction.
    Returns whether an Outbox row was created. Never raises: an incident
    must be stored locally even where sync is off or misconfigured."""
    if incident.received_from_node or not getattr(settings, "LINUXLAB_CAN_RUN_SYNC_WORKER", False):
        return False
    if catalog.describe(incident.error_code).operational:
        return False
    try:
        with transaction.atomic():
            domain_event = publish_event(
                EVENT_TYPE, incident_payload(incident), aggregate_id=incident.incident_id
            )
            outbox = enqueue_sync_event(
                domain_event,
                node_id=settings.LINUXLAB_NODE_ID,
                sync_enabled=settings.LINUXLAB_SYNC_ENABLED,
            )
    except Exception:  # noqa: BLE001 -- the local incident outlives a sync misconfiguration
        return False
    return outbox is not None


class _IncidentProcessor:
    """sync's SyncEventProcessor for accepted `ops.incident.recorded`
    Inbox messages: one Incident per original incident id."""

    def process(self, inbox_message):
        payload = inbox_message.payload
        _validate(payload)
        entry = catalog.describe(payload["error_code"])
        from . import bugs, trace

        incident, created = Incident.objects.get_or_create(
            incident_id=uuid.UUID(payload["incident_id"]),
            defaults={
                "code": payload["code"],
                "operation_id": uuid.UUID(payload["operation_id"]),
                "error_code": payload["error_code"],
                "fingerprint": payload["fingerprint"],
                "severity": payload["severity"],
                "component": payload["component"],
                "entry_point": payload["entry_point"],
                "exception_type": payload["exception_type"],
                "summary": entry.meaning[:300],
                "origin_profile": "node",
                "origin_node_id": inbox_message.source_node.node_id,
                "software_version": payload["software_version"],
                "object_type": payload["object_type"],
                "object_id": payload["object_id"],
                "related_event_id": (
                    uuid.UUID(payload["related_event_id"]) if payload["related_event_id"] else None
                ),
                "occurred_at": datetime.fromisoformat(payload["occurred_at"]),
                "received_from_node": True,
                "status": Incident.Status.OPERATIONAL if entry.operational else Incident.Status.NEW,
                # The contact configured on the Node where it happened; empty
                # if that Node has none (or runs the first contract version).
                "intake_owner": payload.get("intake_owner", ""),
                "cause": trace.UNDER_INVESTIGATION,
            },
        )
        if created:
            bugs.attach_to_known_bug(incident)


def materialize_received() -> int:
    """Central: turn every not-yet-processed (or failed) ops Inbox message into its
    row -- an Incident per `ops.incident.recorded`, the latest
    NodeOperationReport per `ops.operation.reported`. Safe to call any
    number of times."""
    if not getattr(settings, "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS", False):
        return 0
    from . import reports

    # Both processors are idempotent per event (one Incident per incident
    # id; the highest report revision wins), so a message whose processing
    # failed -- the Node already has its ACK and will not resend -- is
    # simply tried again on the next call (GitHub Issue #6).
    return process_received_events(
        EVENT_TYPE, _IncidentProcessor(), retry_failed=True
    ) + process_received_events(reports.EVENT_TYPE, reports.ReportProcessor(), retry_failed=True)


materialize_received_incidents = materialize_received
