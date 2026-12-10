"""Sealed submissions (Phase 2 backlog E9; ADR-017 point 5; requirement
R40; invariant 15).

When an attempt ends -- the candidate hands in, or the time runs out --
it is sealed: exactly one ExamSubmission holds the variant, the final
answers, the count and last running hash of the saves, the timestamps
and how it was sealed, under a content hash that anyone can recompute
from an export. The submission is graded in the same transaction.

Nothing here or anywhere else edits a sealed submission.
"""

import hashlib
import json

from django.db import models
from django.utils import timezone

from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.grading import grade_submission
from linuxlab.exam.models import ExamResponse, ExamSubmission
from linuxlab.exam.responses import GENESIS_HASH, current_answers

# Layout of ExamSubmission.payload. A change of layout is a new number.
SUBMISSION_FORMAT_VERSION = 1


def submission_content_hash(payload):
    """SHA-256 (hexadecimal) of a submission payload in its canonical
    serialization: JSON with sorted keys, no spaces, UTF-8."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _saves(attempt):
    """How many saves the attempt has and the running hash of the last."""
    last = (
        ExamResponse.objects.filter(attempt=attempt)
        .order_by("-sequence")
        .values_list("sequence", "chain_hash")
        .first()
    )
    count, last_hash = last or (0, GENESIS_HASH)
    return {"count": count, "last_hash": last_hash}


def seal_attempt(locked_session, attempt):
    """Seal an attempt that has just ended, grade it, and return its
    ExamSubmission. Called by linuxlab.exam.attempts in the transaction
    that ends the attempt, with the session row and the attempt row
    locked, so no save can slip in between the end and the seal."""
    sealed_at = timezone.now()
    payload = {
        "format_version": SUBMISSION_FORMAT_VERSION,
        "session_public_id": str(locked_session.public_id),
        "candidate_public_id": str(attempt.candidate.public_id),
        "attempt_public_id": str(attempt.public_id),
        "variant": attempt.variant,
        "answers": current_answers(attempt),
        "saves": _saves(attempt),
        "started_at": attempt.started_at.isoformat(),
        "deadline": attempt.deadline.isoformat(),
        "ended_at": attempt.ended_at.isoformat(),
        "sealed_at": sealed_at.isoformat(),
        "sealed_how": attempt.end_reason,
    }
    submission = ExamSubmission(
        attempt=attempt,
        payload=payload,
        content_hash=submission_content_hash(payload),
        sealed_at=sealed_at,
        sealed_how=attempt.end_reason,
    )
    # ExamSubmission.save() rejects every ordinary write; this is the one
    # controlled insertion (the ImmutableArtifact pattern).
    models.Model.save_base(submission, force_insert=True)
    record_event(
        locked_session,
        actor=SYSTEM_ACTOR,
        action="submission.sealed",
        target=("submission", submission.public_id),
        details={
            "attempt_public_id": str(attempt.public_id),
            "content_hash": submission.content_hash,
            "sealed_how": submission.sealed_how,
        },
    )
    grade_submission(locked_session, submission, actor=SYSTEM_ACTOR)
    return submission


def get_submission(attempt):
    """The sealed submission of an attempt; ExamSubmission.DoesNotExist
    while the attempt has not ended."""
    return ExamSubmission.objects.get(attempt=attempt)


def verify_submission(submission):
    """Check a sealed submission against itself and against the saves it
    was sealed from. Returns the problems found, as text; an empty list
    means it is intact.

    The saves of an ended attempt can no longer change, so their count
    and last running hash must still be the ones that were sealed -- this
    is what catches saves cut off the end of the chain."""
    problems = []
    if submission.content_hash != submission_content_hash(submission.payload):
        problems.append("the content does not match the content hash")
    if submission.payload.get("saves") != _saves(submission.attempt):
        problems.append("the saves no longer match the sealed submission")
    return problems
