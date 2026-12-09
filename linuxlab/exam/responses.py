"""Saving answers (Phase 2 backlog E8; ADR-017 point 5; requirements R18,
R19).

Every answer a candidate gives is stored on the Node at once, as a new
ExamResponse row: nothing is overwritten, the current answer to a
question is its latest save. The rows of an attempt are numbered from 1
and chained by a running hash.

The browser names each save with an identifier of its own and sends its
saves in the order they were made, repeating one until the Node confirms
it. A save that arrives twice -- its confirmation was lost, or the
request was stuck on a flaky LAN -- is recognised by that identifier and
stored once, so a repeated old save can never take the place of a newer
answer.

Saves are not written to the session's ExamEvent log: they are their own
record, with their own chain.
"""

import hashlib
import json
import uuid

from django.db import models, transaction
from django.utils import timezone

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import validate_question_response
from linuxlab.exam.models import ExamAttempt, ExamResponse

# previous_hash of the first save of an attempt.
GENESIS_HASH = "0" * 64

REFUSED_NOT_IN_PROGRESS = "not_in_progress"
REFUSED_TIME_UP = "time_up"
REFUSED_UNKNOWN_QUESTION = "unknown_question"
REFUSED_INVALID = "invalid"
REFUSED_CONFLICT = "conflict"


class SaveRefused(Exception):
    """A save was not stored. `reason` is one of:

    - "not_in_progress": the paper is not released yet, or the attempt has
      ended;
    - "time_up": the attempt's deadline has passed;
    - "unknown_question": the question is not on this candidate's paper;
    - "invalid": the answer or the save identifier is malformed;
    - "conflict": the save identifier was already used for another answer.
    """

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _hash(attempt_public_id, response):
    payload = {
        "attempt_public_id": str(attempt_public_id),
        "sequence": response.sequence,
        "question_public_id": str(response.question_public_id),
        "value": response.value,
        "save_id": str(response.save_id),
        "received_at": response.received_at.isoformat(),
        "previous_hash": response.previous_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_uuid(value):
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None


def _variant_item(attempt, question_public_id):
    for section in attempt.variant["sections"]:
        for item in section["items"]:
            if item["question_public_id"] == question_public_id:
                return item
    return None


def save_response(attempt, question_public_id, value, *, save_id, now=None):
    """Store one answer of the attempt and return its ExamResponse. When
    this returns, the row is committed (unless the caller wrapped it in a
    transaction of its own): only then may the candidate be told "saved".

    `question_public_id` names a question of the attempt's variant, as
    text; `value` is the response in the shape of the question's type;
    `save_id` is the browser's identifier of this save (a UUID). The same
    save arriving again returns the row stored the first time, whatever
    has happened since. Raises SaveRefused otherwise when the save cannot
    be stored -- in particular before the paper is released and from the
    attempt's deadline on (requirement R27).
    """
    save_uuid = _as_uuid(save_id)
    if save_uuid is None:
        raise SaveRefused(REFUSED_INVALID)
    question_uuid = _as_uuid(question_public_id)
    item = _variant_item(attempt, str(question_uuid)) if question_uuid is not None else None

    with transaction.atomic():
        # The attempt row is the mutex of its saves: one writer at a time
        # reads the last save and appends the next.
        locked_attempt = ExamAttempt.objects.select_for_update().get(pk=attempt.pk)
        stored = ExamResponse.objects.filter(attempt=locked_attempt, save_id=save_uuid).first()
        if stored is not None:
            if stored.question_public_id != question_uuid or stored.value != value:
                raise SaveRefused(REFUSED_CONFLICT)
            return stored

        if locked_attempt.state != ExamAttempt.State.IN_PROGRESS:
            raise SaveRefused(REFUSED_NOT_IN_PROGRESS)
        now = now if now is not None else timezone.now()
        if now >= locked_attempt.deadline:
            raise SaveRefused(REFUSED_TIME_UP)
        if item is None:
            raise SaveRefused(REFUSED_UNKNOWN_QUESTION)
        try:
            validate_question_response(
                item["question_public_id"],
                item["question_version"],
                value,
                build_default_question_registry(),
            )
        except ValueError:
            raise SaveRefused(REFUSED_INVALID) from None

        last = (
            ExamResponse.objects.filter(attempt=locked_attempt)
            .order_by("-sequence")
            .values_list("sequence", "chain_hash")
            .first()
        )
        last_sequence, last_hash = last or (0, GENESIS_HASH)
        response = ExamResponse(
            attempt=locked_attempt,
            sequence=last_sequence + 1,
            question_public_id=question_uuid,
            value=value,
            save_id=save_uuid,
            received_at=now,
            previous_hash=last_hash,
        )
        response.chain_hash = _hash(locked_attempt.public_id, response)
        # ExamResponse.save() rejects every ordinary write; this is the
        # one controlled insertion (the ImmutableArtifact pattern).
        models.Model.save_base(response, force_insert=True)
        return response


def current_answers(attempt):
    """The attempt's answers as they stand: question public_id (text) ->
    value of the latest save of that question. Questions never answered
    are left out."""
    answers = {}
    for question_public_id, value in (
        ExamResponse.objects.filter(attempt=attempt)
        .order_by("sequence")
        .values_list("question_public_id", "value")
    ):
        answers[str(question_public_id)] = value
    return answers


def verify_response_chain(attempt):
    """Check the attempt's saves from the first: numbering without gaps,
    each save holding the hash of the one before it, each hash matching
    the save's content. Returns the problems found, in order, as
    {"sequence", "problem"}; an empty list means the saves are intact.

    Saves cut off the END leave a shorter, intact chain: that case is
    caught by comparing with the last hash recorded elsewhere (the sealed
    submission), not here.
    """
    problems = []
    expected_sequence = 1
    previous_hash = GENESIS_HASH
    for response in ExamResponse.objects.filter(attempt=attempt).order_by("sequence"):
        if response.sequence != expected_sequence:
            problem = f"saves {expected_sequence} to {response.sequence - 1} are missing"
        elif response.previous_hash != previous_hash:
            problem = "the hash of the previous save does not match"
        elif response.chain_hash != _hash(attempt.public_id, response):
            problem = "the save's hash does not match its content"
        else:
            problem = None
        if problem is not None:
            problems.append({"sequence": response.sequence, "problem": problem})
        expected_sequence = response.sequence + 1
        previous_hash = response.chain_hash
    return problems
