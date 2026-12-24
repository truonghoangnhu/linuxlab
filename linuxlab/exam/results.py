"""Sealed submissions -> Central, over the existing Outbox and Inbox
(Phase 2 backlog E12; ADR-017 point 8; requirements R28, R29).

One sync event, `exam.submission.sealed`, registered through sync's
public contract registry in two versions. They differ only in the answers
a paper may hold: version 1 knows single-choice answers, version 2 those
of every question type (backlog E16). A paper is sent by the lowest
version that can carry it, so a Node goes on talking to a Central that
knows version 1 only for as long as its papers need nothing newer.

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
holds no answer key; the text a candidate typed as an answer travels as
they typed it.
"""

import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from linuxlab.core.events import publish_event
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.grading import GRADING_FORMAT_VERSION, current_grading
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
# Single-choice answers only.
SCHEMA_VERSION_1 = 1
# Answers of every question type (backlog E16).
SCHEMA_VERSION_2 = 2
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
_VARIANT_FIELDS = frozenset(
    {
        "format_version",
        "algorithm",
        "seed",
        "exam_public_id",
        "exam_version",
        "scoring_policy",
        "sections",
    }
)
_SECTION_FIELDS = frozenset({"items"})
_VARIANT_ITEM_FIELDS = frozenset(
    {"question_public_id", "question_version", "points", "choice_order"}
)
_SAVES_FIELDS = frozenset({"count", "last_hash"})
_OUTCOME_FIELDS = frozenset(
    {"format_version", "scoring_policy", "corrections", "items", "score", "max_score"}
)
_GRADED_ITEM_FIELDS = frozenset(
    {
        "question_public_id",
        "question_version",
        "graded_version",
        "points",
        "answered",
        "correct",
        "earned",
    }
)
_LABEL_LIMIT = 100
# What an answer typed by the candidate may be: the rules of assessment's
# short-answer and numeric types when version 2 was fixed. They are
# written out here because a contract does not change with the code around
# it: a type that accepts more needs another version.
_ANSWER_TEXT_LIMIT = 500
_ANSWER_NUMBER = re.compile(r"(?:[+-]?[0-9]{1,15}(?:[.,][0-9]{1,10})?)?")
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


def _exactly(value, fields, label):
    if not isinstance(value, dict) or set(value) != fields:
        _refuse(f"{label} fields mismatch")
    return value


def _label(value, label):
    if not isinstance(value, str) or not (0 < len(value) <= _LABEL_LIMIT):
        _refuse(f"{label} must be a short text")
    return value


def _count(value, label, *, least):
    if type(value) is not int or value < least:
        _refuse(f"{label} must be an integer >= {least}")
    return value


def _validate_variant(variant):
    """The variant, field by field. Returns its questions in order:
    question public_id (text) -> (question_version, points, choice ids)."""
    # linuxlab.exam.attempts imports this module (it queues what it seals).
    from linuxlab.exam.attempts import VARIANT_FORMAT_VERSION

    _exactly(variant, _VARIANT_FIELDS, "variant")
    if type(variant["format_version"]) is not int or (
        variant["format_version"] != VARIANT_FORMAT_VERSION
    ):
        _refuse("variant format_version is unknown")
    for name in ("algorithm", "seed", "scoring_policy"):
        _label(variant[name], f"variant {name}")
    _uuid(variant["exam_public_id"], "variant exam_public_id")
    _count(variant["exam_version"], "variant exam_version", least=1)
    if not isinstance(variant["sections"], list):
        _refuse("variant sections must be a list")
    questions = {}
    for section in variant["sections"]:
        _exactly(section, _SECTION_FIELDS, "variant section")
        if not isinstance(section["items"], list):
            _refuse("variant section items must be a list")
        for item in section["items"]:
            _exactly(item, _VARIANT_ITEM_FIELDS, "variant item")
            question = item["question_public_id"]
            _uuid(question, "variant item question_public_id")
            _count(item["question_version"], "variant item question_version", least=1)
            points = _points(item["points"], "variant item points")
            choices = item["choice_order"]
            if not isinstance(choices, list):
                _refuse("variant item choice_order must be a list")
            for choice in choices:
                # The rule of the question types themselves (assessment's
                # single-choice provider): any non-blank text, of any
                # length. A published question is never refused here.
                if not isinstance(choice, str) or not choice.strip():
                    _refuse("variant item choice id must be a non-blank text")
            if len(set(choices)) != len(choices):
                _refuse("variant item choice_order names a choice twice")
            if question in questions:
                _refuse("variant names a question twice")
            questions[question] = (item["question_version"], points, frozenset(choices))
    return questions


def _is_one_choice(value, choices):
    return isinstance(value, str) and value in choices


def _is_choices(value, choices):
    return (
        isinstance(value, list)
        and all(_is_one_choice(entry, choices) for entry in value)
        and len(set(value)) == len(value)
    )


def _is_truth_value(value, choices):
    return not choices and type(value) is bool


def _is_truth_values(value, choices):
    return (
        isinstance(value, dict)
        and bool(value)
        and set(value) <= choices
        and all(type(entry) is bool for entry in value.values())
    )


def _is_typed_text(value, choices):
    return (
        not choices
        and isinstance(value, str)
        and len(value) <= _ANSWER_TEXT_LIMIT
        and not any(unicodedata.category(char) in ("Cc", "Cs") for char in value)
    )


def _is_typed_number(value, choices):
    return not choices and isinstance(value, str) and bool(_ANSWER_NUMBER.fullmatch(value))


# The answers each version carries: an answer is an object with exactly one
# of these fields, and the check says whether its value is one for a
# question with these choice ids (none for a type without choices).
_ANSWERS_V1 = {"selected_option_id": _is_one_choice}
_ANSWERS_V2 = {
    **_ANSWERS_V1,
    "selected_option_ids": _is_choices,
    "selected_value": _is_truth_value,
    "selected_values": _is_truth_values,
    "answer_text": _is_typed_text,
    "answer_number": _is_typed_number,
}


def _validate_answers(answers, questions, kinds):
    if not isinstance(answers, dict):
        _refuse("sealed answers must be an object")
    for question, answer in answers.items():
        if question not in questions:
            _refuse("sealed answers name a question that is not in the variant")
        if not isinstance(answer, dict) or len(answer) != 1 or not set(answer) <= set(kinds):
            _refuse("answer fields mismatch")
        ((name, value),) = answer.items()
        if not kinds[name](value, questions[question][2]):
            _refuse(f"answer {name} is not an answer to its question")


def _validate_saves(saves):
    _exactly(saves, _SAVES_FIELDS, "sealed saves")
    _count(saves["count"], "sealed saves count", least=0)
    if not isinstance(saves["last_hash"], str) or not _SHA256.match(saves["last_hash"]):
        _refuse("sealed saves last_hash must be a SHA-256 in lower-case hexadecimal")


def _validate_outcome(outcome, questions, answers):
    """The grading outcome, field by field, against the variant and the
    answers it grades: the same questions in the same order, and totals
    that are the sums of their items."""
    _exactly(outcome, _OUTCOME_FIELDS, "grading outcome")
    if type(outcome["format_version"]) is not int or (
        outcome["format_version"] != GRADING_FORMAT_VERSION
    ):
        _refuse("grading outcome format_version is unknown")
    _label(outcome["scoring_policy"], "grading outcome scoring_policy")
    corrections = outcome["corrections"]
    if not isinstance(corrections, dict):
        _refuse("grading outcome corrections must be an object")
    for question, version in corrections.items():
        if question not in questions:
            _refuse("grading outcome corrects a question that is not in the variant")
        _count(version, "grading outcome corrected version", least=1)
    items = outcome["items"]
    if not isinstance(items, list) or len(items) != len(questions):
        _refuse("grading outcome items must be one per question of the variant")
    total = maximum = Decimal(0)
    for item, (question, (version, points, _choices)) in zip(items, questions.items(), strict=True):
        _exactly(item, _GRADED_ITEM_FIELDS, "graded item")
        if item["question_public_id"] != question:
            _refuse("graded items are not the questions of the variant in its order")
        if type(item["question_version"]) is not int or item["question_version"] != version:
            _refuse("graded item question_version is not the one of the variant")
        _count(item["graded_version"], "graded item graded_version", least=1)
        if _points(item["points"], "graded item points") != points:
            _refuse("graded item points are not the ones of the variant")
        for name in ("answered", "correct"):
            if type(item[name]) is not bool:
                _refuse(f"graded item {name} must be true or false")
        if item["answered"] != (question in answers):
            _refuse("graded item answered does not match the sealed answers")
        earned = _points(item["earned"], "graded item earned")
        if earned > points or (earned and not item["answered"]):
            _refuse("graded item earned is out of range")
        total += earned
        maximum += points
    score = _points(outcome["score"], "grading score")
    if score != total or _points(outcome["max_score"], "grading max_score") != maximum:
        _refuse("grading score and max_score must be the sums of the graded items")


def _validate(payload, kinds):
    """Is this an `exam.submission.sealed` payload whose answers are of
    these kinds (_ANSWERS_V1, _ANSWERS_V2)? A fixed allow-list
    at every depth -- the envelope, the sealed record, its variant, answers
    and saves, the grading and its outcome: a field that is not named here
    is refused, wherever it sits. Whether the content matches its hash is
    another matter, checked when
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
    questions = _validate_variant(sealed["variant"])
    _validate_answers(sealed["answers"], questions, kinds)
    _validate_saves(sealed["saves"])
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
    _validate_outcome(grading["outcome"], questions, sealed["answers"])


def _contract(schema_version, kinds):
    return SyncEventContract(
        event_type=EVENT_TYPE,
        schema_version=schema_version,
        serialize_domain_event=_serialize,
        validate_payload=lambda payload: _validate(payload, kinds),
        expected_aggregate_type=AGGREGATE_TYPE,
        payload_aggregate_public_id=lambda payload: uuid.UUID(payload["submission_public_id"]),
    )


SUBMISSION_SEALED_V1 = _contract(SCHEMA_VERSION_1, _ANSWERS_V1)
SUBMISSION_SEALED_V2 = _contract(SCHEMA_VERSION_2, _ANSWERS_V2)


def register():
    """Register the contracts with sync and the storing of received
    results with sync's ingestion. Called from ExamConfig.ready(); calling
    it again changes nothing."""
    for contract in (SUBMISSION_SEALED_V1, SUBMISSION_SEALED_V2):
        if get_sync_event_contract(EVENT_TYPE, contract.schema_version) is None:
            register_sync_event_contract(contract)
    register_received_events_handler(receive_results)


# --- the Node ------------------------------------------------------------------------------


def _schema_version_for(submission):
    """The lowest contract version that carries the submission's answers."""
    if all(set(answer) <= set(_ANSWERS_V1) for answer in submission.payload["answers"].values()):
        return SCHEMA_VERSION_1
    return SCHEMA_VERSION_2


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
                schema_version=_schema_version_for(submission),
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


# How many Inbox messages one pass of receive_results() takes.
BATCH_LIMIT = 500


@dataclass(frozen=True)
class ReceiveSummary:
    """What one receive_results() did. `tried` Inbox messages were looked
    at: `stored` became a new copy, `already_held` matched a copy Central
    holds, and the rest -- `not_stored` -- were left FAILED in the Inbox
    with the reason."""

    tried: int = 0
    stored: int = 0
    already_held: int = 0

    @property
    def not_stored(self):
        return self.tried - self.stored - self.already_held


class _ResultProcessor:
    """sync's SyncEventProcessor for accepted `exam.submission.sealed`
    Inbox messages: one ExamReceivedSubmission per submission public_id.
    Raising leaves the message FAILED in the Inbox, with the reason."""

    def __init__(self):
        self.stored = 0
        self.already_held = 0

    def process(self, inbox_message):
        payload = inbox_message.payload
        get_sync_event_contract(EVENT_TYPE, inbox_message.schema_version).validate_payload(payload)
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
            grading = payload["grading"]
            if grading["number"] == held.grading_number and (
                grading["outcome"] != held.grading
                or datetime.fromisoformat(grading["graded_at"]) != held.graded_at
            ):
                raise ValueError("the grading differs from the copy already held")
            # The same result again -- or a later grading of it: regrades
            # are not synced, and the copy keeps the grading it came with.
            self.already_held += 1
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
        self.stored += 1


def can_receive_results() -> bool:
    return bool(
        getattr(settings, "LINUXLAB_CAN_PLAN_EXAMS", False)
        and getattr(settings, "LINUXLAB_CAN_RECEIVE_SYNC_EVENTS", False)
    )


def receive_results() -> ReceiveSummary:
    """Central: store the exam results it has received, and say what
    became of them. Safe to call any number of times; does nothing on an
    instance that does not plan exams.

    Two steps. First one batch of at most BATCH_LIMIT messages, the
    longest waiting first, in which results that failed before are tried
    again -- a batch, so that failures that will never succeed cost a
    bounded amount of work each time. Then every result that has not been
    tried yet, batch after batch until none is left: what newly arrives is
    never held back by the limit."""
    if not can_receive_results():
        return ReceiveSummary()
    processor = _ResultProcessor()
    tried = process_received_events(EVENT_TYPE, processor, limit=BATCH_LIMIT, retry_failed=True)
    while True:
        batch = process_received_events(EVENT_TYPE, processor, limit=BATCH_LIMIT)
        tried += batch
        if batch < BATCH_LIMIT:
            break
    return ReceiveSummary(
        tried=tried, stored=processor.stored, already_held=processor.already_held
    )
