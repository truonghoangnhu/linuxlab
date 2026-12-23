"""The exam event log (Phase 2 backlog E4; ADR-017 point 7; requirement
R39).

record_event() is the only writer of ExamEvent. A service that changes
anything about a session calls it inside the same transaction as the
change, so there is no change without its event and no event without its
change.
"""

import hashlib
import json
import re
import uuid
from datetime import UTC

from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.utils import timezone

from linuxlab.exam.models import ExamCandidate, ExamEvent, ExamSession
from linuxlab.ops import trace

# previous_hash of a session's first event.
GENESIS_HASH = "0" * 64

# The actor of something the Node does by itself, such as collecting an
# attempt when its time is up.
SYSTEM_ACTOR = object()

ACTOR_ACCOUNT = "account"
ACTOR_CANDIDATE = "candidate"
ACTOR_SYSTEM = "system"

_ACTION = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
_KIND = re.compile(r"[a-z][a-z0-9_]*")
_ACTION_LIMIT = 100
_KIND_LIMIT = 50
_ROLE_LIMIT = 100
_WORKSTATION_LIMIT = 100
_REASON_LIMIT = 1000


def _actor_fields(session, actor):
    if actor is SYSTEM_ACTOR:
        return ACTOR_SYSTEM, None
    if isinstance(actor, ExamCandidate):
        if actor.session_id != session.pk:
            raise ValueError("the actor is a candidate of another session")
        return ACTOR_CANDIDATE, actor.public_id
    if isinstance(actor, get_user_model()):
        return ACTOR_ACCOUNT, actor.public_id
    raise ValueError("actor must be an account, a candidate of the session or SYSTEM_ACTOR")


def _target_fields(target):
    if target is None:
        return "", None
    if not isinstance(target, tuple) or len(target) != 2:
        raise ValueError("target must be a (kind, public_id) pair")
    kind, public_id = target
    if not isinstance(kind, str) or not _KIND.fullmatch(kind) or len(kind) > _KIND_LIMIT:
        raise ValueError("target kind must be a short lower-case word")
    if not isinstance(public_id, uuid.UUID):
        raise ValueError("target public_id must be a UUID")  # noqa: TRY004
    return kind, public_id


def _text(value, label, limit):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")  # noqa: TRY004
    if len(value) > limit:
        raise ValueError(f"{label} is longer than {limit} characters")
    return value


def _clean_details(details):
    if details is None:
        return {}
    if not isinstance(details, dict):
        raise ValueError("details must be an object")  # noqa: TRY004
    try:
        return json.loads(json.dumps(details))
    except (TypeError, ValueError):
        raise ValueError("details must be plain JSON data") from None


def _hashed_fields(session_public_id, event):
    """Everything an event says, as plain data: what its hash covers."""
    return {
        "session_public_id": str(session_public_id),
        "sequence": event.sequence,
        "occurred_at": event.occurred_at.astimezone(UTC).isoformat(timespec="microseconds"),
        "actor_kind": event.actor_kind,
        "actor_public_id": str(event.actor_public_id) if event.actor_public_id else None,
        "role": event.role,
        "action": event.action,
        "target_kind": event.target_kind,
        "target_public_id": str(event.target_public_id) if event.target_public_id else None,
        "workstation": event.workstation,
        "reason": event.reason,
        "operation_id": str(event.operation_id) if event.operation_id else None,
        "details": event.details,
        "previous_hash": event.previous_hash,
    }


def _hash_fields(fields):
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _hash(session_public_id, event):
    """SHA-256 over the canonical JSON of everything the event says,
    including the hash of the event before it."""
    return _hash_fields(_hashed_fields(session_public_id, event))


def event_record(session_public_id, event):
    """One event as plain data for an export (the session dossier): the
    fields its hash covers, and the hash. verify_event_records() checks a
    list of these with no database."""
    return {**_hashed_fields(session_public_id, event), "event_hash": event.event_hash}


def record_event(
    session, *, actor, action, role="", target=None, workstation="", reason="", details=None
):
    """Append one event to the session's log and return it.

    `actor` is an account, a candidate of this session, or SYSTEM_ACTOR;
    `role` the role the actor acted in; `action` a dotted lower-case name
    such as "roster.imported"; `target` a (kind, public_id) pair; `details`
    a small JSON object -- identifiers and counts, never names or answers.

    Call it inside the transaction that makes the change it describes.
    The time is the Node's clock at the moment of the call.
    """
    actor_kind, actor_public_id = _actor_fields(session, actor)
    if not isinstance(action, str) or not _ACTION.fullmatch(action) or len(action) > _ACTION_LIMIT:
        raise ValueError('action must be a dotted lower-case name such as "roster.imported"')
    target_kind, target_public_id = _target_fields(target)
    role = _text(role, "role", _ROLE_LIMIT)
    workstation = _text(workstation, "workstation", _WORKSTATION_LIMIT)
    reason = _text(reason, "reason", _REASON_LIMIT)
    details = _clean_details(details)
    operation = trace.current_operation()

    with transaction.atomic():
        # The session row is the mutex for its log: one writer at a time
        # reads the last event and appends the next.
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        last = (
            ExamEvent.objects.filter(session=locked_session)
            .order_by("-sequence")
            .values_list("sequence", "event_hash")
            .first()
        )
        last_sequence, last_hash = last or (0, GENESIS_HASH)
        event = ExamEvent(
            session=locked_session,
            sequence=last_sequence + 1,
            occurred_at=timezone.now(),
            actor_kind=actor_kind,
            actor_public_id=actor_public_id,
            role=role,
            action=action,
            target_kind=target_kind,
            target_public_id=target_public_id,
            workstation=workstation,
            reason=reason,
            operation_id=operation.operation_id if operation is not None else None,
            details=details,
            previous_hash=last_hash,
        )
        event.event_hash = _hash(locked_session.public_id, event)
        # ExamEvent.save() rejects every ordinary write; this is the one
        # controlled insertion (the ImmutableArtifact pattern).
        models.Model.save_base(event, force_insert=True)
        return event


def verify_event_records(session_public_id, records):
    """Check a session's log given as event_record() data, from its first
    event: every event of this session, numbering without gaps, each
    event holding the hash of the one before it, each hash matching the
    event's content. Returns the problems found, in order, as
    {"sequence", "problem"}; an empty list means the log is intact. Reads
    no database: it is the check a reader of a dossier makes.

    Events cut off the END of the log leave a shorter, intact chain: that
    case is caught by comparing with a copy taken earlier (an export, or
    the last hash recorded elsewhere), not here.
    """
    problems = []
    expected_sequence = 1
    previous_hash = GENESIS_HASH
    for record in records:
        fields = {name: value for name, value in record.items() if name != "event_hash"}
        if record["sequence"] != expected_sequence:
            problem = f"events {expected_sequence} to {record['sequence'] - 1} are missing"
        elif record["previous_hash"] != previous_hash:
            problem = "the hash of the previous event does not match"
        elif (
            fields.get("session_public_id") != str(session_public_id)
            or record["event_hash"] != _hash_fields(fields)
        ):
            problem = "the event's hash does not match its content"
        else:
            problem = None
        if problem is not None:
            problems.append({"sequence": record["sequence"], "problem": problem})
        expected_sequence = record["sequence"] + 1
        previous_hash = record["event_hash"]
    return problems


def verify_event_chain(session):
    """Check the session's log from its first event: numbering without
    gaps, each event holding the hash of the one before it, each hash
    matching the event's content. Returns the problems found, in order, as
    {"sequence", "problem"}; an empty list means the log is intact.

    Events cut off the END of the log leave a shorter, intact chain: that
    case is caught by comparing with a copy taken earlier (an export, or
    the last hash recorded elsewhere), not here.
    """
    return verify_event_records(
        session.public_id,
        [
            event_record(session.public_id, event)
            for event in ExamEvent.objects.filter(session=session).order_by("sequence")
        ],
    )
