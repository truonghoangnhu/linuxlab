"""Sealed submissions -> Central, over the existing Outbox and Inbox
(Phase 2 backlog E12; ADR-017 point 8; requirements R28, R29).

One sync contract, `exam.submission.sealed` v1, registered through sync's
public contract registry.

On the Node, the attempt that has just been sealed and graded is queued
in the transaction of the seal: the DomainEvent and its Outbox row exist
if and only if the submission does. Handing in never depends on sync --
where sync is off or misconfigured the attempt is sealed all the same,
nothing is queued, and queue_unsent_results() queues it later.

On Central, each accepted event becomes one ExamReceivedSubmission, a
read-only copy keyed by the submission's public_id. Nothing received ever
changes a copy that exists, and Central never edits a Node's submission.

The payload is a fixed allow-list: the submission's public id and content
hash, the sealed record itself (public ids, the variant, the final
answers, the sealing data) and the grading in force. It names nobody and
holds no answer key.
"""

import logging
import re
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from linuxlab.core.events import publish_event
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.grading import current_grading
from linuxlab.exam.models import ExamEvent, ExamReceivedSubmission, ExamSession, ExamSubmission
from linuxlab.exam.submissions import SUBMISSION_FORMAT_VERSION, submission_content_hash
from linuxlab.sync.contracts import SyncEventContract
from linuxlab.sync.enqueue import enqueue_sync_event
from linuxlab.sync.processing import process_received_events
from linuxlab.sync.registry import (
    get_sync_event_contract,
    register_received_events_handler,
    register_sync_event_contract,
)

logger = logging.getLogger(__name__)

EVENT_TYPE = "exam.submission.sealed"
SCHEMA_VERSION = 1
AGGREGATE_TYPE = "exam_submission"

# The ExamEvent that says a submission's result was put in the Outbox.
QUEUED_ACTION = "result.queued"

_FIELDS = frozenset({"submission_public_id", "content_hash", "sealed", "grading"})
_SEALED_FIELDS = frozenset(
    {
        "format_version",
        "session_public_id",
        "candidate_public_id",
        "attempt_public_id",
        "variant",
        "answers",
        "saves",
        "started_at",
        "deadline",
        "ended_at",
        "sealed_at",
        "sealed_how",
    }
)
_GRADING_FIELDS = frozenset({"number", "graded_at", "outcome"})
_SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
_SEALED_HOW_LIMIT = 20
# ExamReceivedSubmission.score is a DecimalField(max_digits=10, decimal_places=4).
_SCORE_LIMIT = Decimal(1000000)
_SCORE_DECIMALS = -4


class ResultsNotQueued(Exception):
    """Sealed submissions could not be put in the Outbox: sync is off or
    not configured on this Node."""


# --- the contract --------------------------------------------------------------------------


def result_payload(submission, grading) -> dict:
    """What travels for one sealed submission and the grading in force."""
    return {
        "submission_public_id": str(submission.public_id),
        "content_hash": submission.content_hash,
        "sealed": submission.payload,
        "grading": {
            "number": grading.number,
            "graded_at": grading.graded_at.isoformat(),
            "outcome": grading.outcome,
        },
    }


def _serialize(domain_event):
    payload = {name: domain_event.payload[name] for name in sorted(_FIELDS)}
    return AGGREGATE_TYPE, uuid.UUID(payload["submission_public_id"]), payload


def _refuse(problem):
    raise ValueError(f"{EVENT_TYPE} {problem}")


def _uuid(value, label):
    if not isinstance(value, str):
        _refuse(f"{label} must be a UUID in text")
    try:
        return uuid.UUID(value)
    except ValueError:
        _refuse(f"{label} must be a UUID in text")


def _moment(value, label):
    if not isinstance(value, str):
        _refuse(f"{label} must be a time in text")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        _refuse(f"{label} must be an ISO 8601 time")
    if moment.tzinfo is None:
        _refuse(f"{label} must carry a UTC offset")
    return moment


def _points(value, label):
    if not isinstance(value, str):
        _refuse(f"{label} must be a decimal in text")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        _refuse(f"{label} must be a decimal in text")
    if not amount.is_finite() or amount < 0 or amount >= _SCORE_LIMIT:
        _refuse(f"{label} is out of range")
    if amount.as_tuple().exponent < _SCORE_DECIMALS:
        _refuse(f"{label} has more than four decimals")
    return amount


def _validate(payload):
    """Is this the shape of an `exam.submission.sealed` v1 payload? The
    structure only: whether the content matches its hash is checked when
    Central stores it, so that a payload which does not is kept in the
    Inbox as evidence instead of being turned away at the door."""
    if not isinstance(payload, dict):
        _refuse("payload must be an object")
    if set(payload) != _FIELDS:
        _refuse("payload fields mismatch")
    _uuid(payload["submission_public_id"], "submission_public_id")
    if not isinstance(payload["content_hash"], str) or not _SHA256.match(payload["content_hash"]):
        _refuse("content_hash must be a SHA-256 in lower-case hexadecimal")

    sealed = payload["sealed"]
    if not isinstance(sealed, dict) or set(sealed) != _SEALED_FIELDS:
        _refuse("sealed fields mismatch")
    if type(sealed["format_version"]) is not int or (
        sealed["format_version"] != SUBMISSION_FORMAT_VERSION
    ):
        _refuse("sealed format_version is unknown")
    for name in ("session_public_id", "candidate_public_id", "attempt_public_id"):
        _uuid(sealed[name], f"sealed {name}")
    for name in ("variant", "answers", "saves"):
        if not isinstance(sealed[name], dict):
            _refuse(f"sealed {name} must be an object")
    for name in ("started_at", "deadline", "ended_at", "sealed_at"):
        _moment(sealed[name], f"sealed {name}")
    if not isinstance(sealed["sealed_how"], str) or not (
        0 < len(sealed["sealed_how"]) <= _SEALED_HOW_LIMIT
    ):
        _refuse("sealed sealed_how must be a short text")

    grading = payload["grading"]
    if not isinstance(grading, dict) or set(grading) != _GRADING_FIELDS:
        _refuse("grading fields mismatch")
    if type(grading["number"]) is not int or grading["number"] < 1:
        _refuse("grading number must be an integer >= 1")
    _moment(grading["graded_at"], "grading graded_at")
    outcome = grading["outcome"]
    if not isinstance(outcome, dict) or not {"score", "max_score"} <= set(outcome):
        _refuse("grading outcome must hold score and max_score")
    score = _points(outcome["score"], "grading score")
    if score > _points(outcome["max_score"], "grading max_score"):
        _refuse("grading score cannot exceed max_score")


SUBMISSION_SEALED_V1 = SyncEventContract(
    event_type=EVENT_TYPE,
    schema_version=SCHEMA_VERSION,
    serialize_domain_event=_serialize,
    validate_payload=_validate,
    expected_aggregate_type=AGGREGATE_TYPE,
    payload_aggregate_public_id=lambda payload: uuid.UUID(payload["submission_public_id"]),
)


def register():
    """Register the contract with sync and the storing of received
    results with sync's ingestion. Called from ExamConfig.ready(); calling
    it again changes nothing."""
    if get_sync_event_contract(EVENT_TYPE, SCHEMA_VERSION) is None:
        register_sync_event_contract(SUBMISSION_SEALED_V1)
    register_received_events_handler(receive_results)


# --- the Node ------------------------------------------------------------------------------


class _NotQueued(Exception):
    """Rolls the savepoint back when sync took no Outbox row."""


def queue_result(locked_session, submission) -> bool:
    """Queue a sealed and graded submission for Central, inside the
    caller's transaction and with the session row locked. Returns whether
    an Outbox row was written.

    Never raises: an attempt is sealed whatever the state of sync. When no
    row is written -- sync off, not configured, or failing -- nothing at
    all is left behind, so queue_unsent_results() can queue it later."""
    if not getattr(settings, "LINUXLAB_CAN_RUN_SYNC_WORKER", False):
        return False
    grading = current_grading(submission)
    try:
        with transaction.atomic():
            domain_event = publish_event(
                EVENT_TYPE, result_payload(submission, grading), aggregate_id=submission.public_id
            )
            outbox = enqueue_sync_event(
                domain_event,
                node_id=settings.LINUXLAB_NODE_ID,
                sync_enabled=settings.LINUXLAB_SYNC_ENABLED,
            )
            if outbox is None:
                raise _NotQueued  # undoes the DomainEvent with the savepoint
            record_event(
                locked_session,
                actor=SYSTEM_ACTOR,
                action=QUEUED_ACTION,
                target=("submission", submission.public_id),
                details={"event_id": str(domain_event.event_id), "grading_number": grading.number},
            )
    except _NotQueued:
        return False
    except Exception as exc:  # noqa: BLE001 -- the seal outlives a sync fault
        logger.error("EXAM_RESULT_NOT_QUEUED error=%s", type(exc).__name__)
        return False
    return True


def queue_unsent_results(session) -> int:
    """Queue every sealed submission of the session that was never queued
    -- sealed while sync was off or misconfigured -- and return how many.
    Raises ResultsNotQueued, and queues none, if sync still does not take
    them."""
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        queued = ExamEvent.objects.filter(
            session=locked_session, action=QUEUED_ACTION, target_kind="submission"
        ).values_list("target_public_id", flat=True)
        unsent = (
            ExamSubmission.objects.filter(attempt__session=locked_session)
            .exclude(public_id__in=queued)
            .order_by("pk")
        )
        count = 0
        for submission in unsent:
            if not queue_result(locked_session, submission):
                raise ResultsNotQueued(
                    "sync is off or not configured on this Node; nothing was queued"
                )
            count += 1
        return count


# --- Central -------------------------------------------------------------------------------


class _ResultProcessor:
    """sync's SyncEventProcessor for accepted `exam.submission.sealed`
    Inbox messages: one ExamReceivedSubmission per submission public_id.
    Raising leaves the message FAILED in the Inbox, with the reason."""

    def process(self, inbox_message):
        payload = inbox_message.payload
        _validate(payload)
        sealed = payload["sealed"]
        if submission_content_hash(sealed) != payload["content_hash"]:
            raise ValueError("the sealed content does not match its content hash")
        submission_public_id = uuid.UUID(payload["submission_public_id"])
        attempt_public_id = uuid.UUID(sealed["attempt_public_id"])
        source_node_id = inbox_message.source_node.node_id

        held = ExamReceivedSubmission.objects.filter(
            models.Q(submission_public_id=submission_public_id)
            | models.Q(attempt_public_id=attempt_public_id)
        ).first()
        if held is not None:
            if held.submission_public_id != submission_public_id:
                raise ValueError("another submission is already held for this attempt")
            if held.content_hash != payload["content_hash"] or held.source_node_id != source_node_id:
                raise ValueError("the submission differs from the copy already held")
            return

        outcome = payload["grading"]["outcome"]
        copy = ExamReceivedSubmission(
            submission_public_id=submission_public_id,
            attempt_public_id=attempt_public_id,
            session_public_id=uuid.UUID(sealed["session_public_id"]),
            candidate_public_id=uuid.UUID(sealed["candidate_public_id"]),
            source_node_id=source_node_id,
            event_id=inbox_message.event_id,
            content_hash=payload["content_hash"],
            sealed=sealed,
            sealed_at=datetime.fromisoformat(sealed["sealed_at"]),
            sealed_how=sealed["sealed_how"],
            grading_number=payload["grading"]["number"],
            graded_at=datetime.fromisoformat(payload["grading"]["graded_at"]),
            grading=outcome,
            score=Decimal(outcome["score"]),
            max_score=Decimal(outcome["max_score"]),
            received_at=timezone.now(),
        )
        # ExamReceivedSubmission.save() rejects every ordinary write; this
        # is the one controlled insertion (the ImmutableArtifact pattern).
        models.Model.save_base(copy, force_insert=True)


def can_receive_results() -> bool:
    return bool(
        getattr(settings, "LINUXLAB_CAN_PLAN_EXAMS", False)
        and getattr(settings, "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS", False)
    )


def receive_results() -> int:
    """Central: store every received exam result that is not stored yet,
    and try again the ones that failed. Returns how many were tried. Safe
    to call any number of times; does nothing on an instance that does
    not plan exams."""
    if not can_receive_results():
        return 0
    return process_received_events(EVENT_TYPE, _ResultProcessor(), retry_failed=True)
