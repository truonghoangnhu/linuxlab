"""Exam attempts and their variants (Phase 2 backlog E6; ADR-017 point 4;
spec section 14.1; requirement R12).

Each candidate has one ExamAttempt. Its variant -- this candidate's own
order of questions and of choices -- is drawn once from a recorded seed
and never again.

Its state does change (backlog E7; ADR-017 point 6): the attempt waits
until the paper is released, is in progress until its deadline or until
the candidate hands in, and then is ended. The functions here are the
only writers of those fields; when the paper is released and when the
clock is looked at is decided in linuxlab.exam.clock. An attempt that
ends is sealed in the same transaction (backlog E9;
linuxlab.exam.submissions).

An invigilator can move one attempt's deadline and pause it (backlog
E10). The state writers for that are here too; who may give the command,
and its event, are in linuxlab.exam.invigilation.
"""

import datetime
import hashlib
import json
import secrets

from django.db import models, transaction
from django.utils import timezone

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import question_choice_ids
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.models import ExamAttempt, ExamSession
from linuxlab.exam.results import queue_result
from linuxlab.exam.submissions import get_submission, seal_attempt

# Why an attempt ended: the candidate handed in, or the time ran out.
# Collection by the invigilator arrives with its own task.
END_SUBMITTED = "submitted"
END_TIME_UP = "time_up"


class AttemptStateError(ValueError):
    """The attempt is not in a state that allows the step: for example
    handing in before the paper is released."""

# The only fields that change after an attempt is created.
_STATE_FIELDS = frozenset(
    {"state", "started_at", "deadline", "paused_at", "ended_at", "end_reason"}
)

# Layout of ExamAttempt.variant. A change of layout is a new number.
VARIANT_FORMAT_VERSION = 1

# How a variant is ordered; recorded in every variant.
#
# Within each section of the frozen paper, questions are sorted by
#   SHA-256(seed + "\n" + "question" + "\n" + question public_id)
# and the choices of each question by
#   SHA-256(seed + "\n" + "choice" + "\n" + question public_id + "\n" + choice id)
# (UTF-8, hexadecimal). Sections keep their order. The result depends only
# on the seed and on identifiers, so anyone can recompute it by hand.
VARIANT_ALGORITHM = "sha256-rank-v1"

# How many seeds are tried before a candidate is given a variant that
# repeats another candidate's of the same session. A paper of ordinary
# size never needs a second try; a paper too small to give everyone a
# different order still gives everyone an attempt.
_DISTINCT_TRIES = 20


def _new_seed():
    return secrets.token_hex(16)


def _rank(*parts):
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def build_variant(exam_version_payload, seed, choice_ids_by_question):
    """The variant of a frozen paper for one seed -- a pure function, so
    the stored seed rebuilds the stored variant. `choice_ids_by_question`
    maps each question public_id to its choice ids."""
    sections = []
    for section in exam_version_payload["sections"]:
        ordered = sorted(
            section["items"], key=lambda item: _rank(seed, "question", item["question_public_id"])
        )
        sections.append(
            {
                "items": [
                    {
                        "question_public_id": item["question_public_id"],
                        "question_version": item["question_version"],
                        "points": item["points"],
                        "choice_order": sorted(
                            choice_ids_by_question[item["question_public_id"]],
                            key=lambda choice_id, item=item: _rank(
                                seed, "choice", item["question_public_id"], choice_id
                            ),
                        ),
                    }
                    for item in ordered
                ]
            }
        )
    return {
        "format_version": VARIANT_FORMAT_VERSION,
        "algorithm": VARIANT_ALGORITHM,
        "seed": seed,
        "exam_public_id": exam_version_payload["exam_public_id"],
        "exam_version": exam_version_payload["version"],
        "scoring_policy": exam_version_payload["scoring_policy"],
        "sections": sections,
    }


def variant_signature(variant):
    """SHA-256 of the variant's order alone -- which question versions, in
    which order, with which order of choices. Two variants with the same
    signature are the same paper, whatever seeds produced them."""
    order = [
        [
            [item["question_public_id"], item["question_version"], item["choice_order"]]
            for item in section["items"]
        ]
        for section in variant["sections"]
    ]
    canonical = json.dumps(order, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_attempt(candidate):
    """The candidate's attempt; ExamAttempt.DoesNotExist before the
    candidate has signed in for the first time."""
    return ExamAttempt.objects.get(candidate=candidate)


def ensure_attempt(locked_session, candidate):
    """The candidate's one attempt, created with a freshly drawn variant
    if there is none yet. Called from a successful sign-in, inside its
    transaction, with the session row already locked: so no two attempts
    of a session are created at the same moment, and none is created for
    a session that is not open.
    """
    existing = ExamAttempt.objects.filter(candidate=candidate).first()
    if existing is not None:
        return existing

    payload = locked_session.exam_version.payload
    registry = build_default_question_registry()
    choice_ids = {
        item["question_public_id"]: question_choice_ids(
            item["question_public_id"], item["question_version"], registry
        )
        for section in payload["sections"]
        for item in section["items"]
    }
    taken = set(
        ExamAttempt.objects.filter(session=locked_session).values_list(
            "variant_signature", flat=True
        )
    )
    for _ in range(_DISTINCT_TRIES):
        variant = build_variant(payload, _new_seed(), choice_ids)
        signature = variant_signature(variant)
        if signature not in taken:
            break

    attempt = ExamAttempt(
        session=locked_session,
        candidate=candidate,
        variant=variant,
        variant_signature=signature,
    )
    # ExamAttempt.save() rejects every ordinary write; this is the one
    # controlled insertion (the ImmutableArtifact pattern).
    models.Model.save_base(attempt, force_insert=True)
    record_event(
        locked_session,
        actor=candidate,
        action="attempt.created",
        target=("attempt", attempt.public_id),
        details={"variant_signature": signature},
    )
    if locked_session.paper_released_at is not None:
        # The paper is already out: this candidate starts now and stops
        # with everybody else.
        start_attempt(locked_session, attempt, timezone.now())
    return attempt


def paper_deadline(session):
    """When the time of a session's paper is up: its duration after the
    release. One moment for the whole session -- a candidate who starts
    late does not finish late. None before the release."""
    if session.paper_released_at is None:
        return None
    minutes = session.exam_version.payload["duration_minutes"]
    return session.paper_released_at + datetime.timedelta(minutes=minutes)


def _write_state(attempt, **changes):
    # The one controlled update of an attempt: its state fields and
    # nothing else. The variant is never among them.
    if not changes or not set(changes) <= _STATE_FIELDS:
        raise ValueError("only the state fields of an ExamAttempt can change")
    for name, value in changes.items():
        setattr(attempt, name, value)
    models.Model.save_base(attempt, update_fields=sorted(changes))


def start_attempt(locked_session, attempt, started_at):
    """Put a waiting attempt in progress: the paper is available to its
    candidate from `started_at`, until the session's common deadline.
    Called with the session row locked, after the release is stored."""
    if attempt.state != ExamAttempt.State.WAITING:
        raise ValueError(f"the attempt is {attempt.state}, not waiting")
    deadline = paper_deadline(locked_session)
    if deadline is None:
        raise ValueError("the paper of the session is not released")
    _write_state(
        attempt, state=ExamAttempt.State.IN_PROGRESS, started_at=started_at, deadline=deadline
    )
    record_event(
        locked_session,
        actor=SYSTEM_ACTOR,
        action="attempt.started",
        target=("attempt", attempt.public_id),
        details={"deadline": deadline.isoformat()},
    )


def move_deadline(locked_attempt, extra):
    """Give an attempt that is in progress or paused `extra` more time
    (a timedelta). Called with the session row and the attempt row
    locked."""
    if locked_attempt.state not in (ExamAttempt.State.IN_PROGRESS, ExamAttempt.State.PAUSED):
        raise AttemptStateError(f"the attempt is {locked_attempt.state}, not in progress or paused")
    _write_state(locked_attempt, deadline=locked_attempt.deadline + extra)


def pause(locked_attempt, paused_at):
    """Stop the time of an attempt in progress at `paused_at`. Until it
    is resumed it takes no answer, gives out no question and is not
    collected by the clock; the time left is deadline - paused_at. Called
    with the session row and the attempt row locked."""
    if locked_attempt.state != ExamAttempt.State.IN_PROGRESS:
        raise AttemptStateError(f"the attempt is {locked_attempt.state}, not in progress")
    _write_state(locked_attempt, state=ExamAttempt.State.PAUSED, paused_at=paused_at)


def resume(locked_attempt, resumed_at):
    """Put a paused attempt back in progress at `resumed_at`, with its
    deadline moved by as long as the pause lasted, and return that
    length. Called with the session row and the attempt row locked."""
    if locked_attempt.state != ExamAttempt.State.PAUSED:
        raise AttemptStateError(f"the attempt is {locked_attempt.state}, not paused")
    paused_for = max(resumed_at - locked_attempt.paused_at, datetime.timedelta(0))
    _write_state(
        locked_attempt,
        state=ExamAttempt.State.IN_PROGRESS,
        deadline=locked_attempt.deadline + paused_for,
        paused_at=None,
    )
    return paused_for


def _end_attempt(locked_session, attempt, *, reason, ended_at, actor, details, workstation=""):
    # The one way an attempt ends: its state, its event, and -- in the
    # same transaction -- its sealed and graded submission (ADR-017
    # point 5).
    _write_state(attempt, state=ExamAttempt.State.ENDED, ended_at=ended_at, end_reason=reason)
    record_event(
        locked_session,
        actor=actor,
        action="attempt.ended",
        target=("attempt", attempt.public_id),
        workstation=workstation,
        details=details,
    )
    submission = seal_attempt(locked_session, attempt)
    # Its result is queued for Central in this same transaction (ADR-017
    # point 8); the seal does not depend on it.
    queue_result(locked_session, submission)
    return submission


def end_due_attempts(locked_session, now):
    """End and seal every attempt of the session whose deadline has
    passed at `now`, and return how many. The end is the deadline itself,
    whenever the Node gets to it. Called with the session row locked."""
    due = (
        ExamAttempt.objects.select_for_update()
        .filter(session=locked_session, state=ExamAttempt.State.IN_PROGRESS, deadline__lte=now)
        .order_by("pk")
    )
    ended = 0
    for attempt in due:
        _end_attempt(
            locked_session,
            attempt,
            reason=END_TIME_UP,
            ended_at=attempt.deadline,
            actor=SYSTEM_ACTOR,
            details={"reason": END_TIME_UP, "deadline": attempt.deadline.isoformat()},
        )
        ended += 1
    return ended


def hand_in_attempt(attempt, *, now=None, workstation=""):
    """The candidate hands in: the attempt ends now and is sealed, and its
    ExamSubmission is returned. From this moment no answer of the attempt
    can change. `workstation` is the label of the machine it was handed
    in from, for the event log.

    An attempt is sealed once. Handing in again returns the submission
    that exists; a hand-in that arrives at or after the deadline gets the
    submission sealed by the clock. Before the paper is released there is
    nothing to hand in, and a paused attempt is not handed in:
    AttemptStateError.
    """
    now = now if now is not None else timezone.now()
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=attempt.session_id)
        locked_attempt = ExamAttempt.objects.select_for_update().get(pk=attempt.pk)
        if locked_attempt.state == ExamAttempt.State.ENDED:
            return get_submission(locked_attempt)
        if locked_attempt.state != ExamAttempt.State.IN_PROGRESS:
            raise AttemptStateError(f"the attempt is {locked_attempt.state}, not in progress")
        if now >= locked_attempt.deadline:
            end_due_attempts(locked_session, now)
            return get_submission(locked_attempt)
        return _end_attempt(
            locked_session,
            locked_attempt,
            reason=END_SUBMITTED,
            ended_at=now,
            actor=locked_attempt.candidate,
            details={"reason": END_SUBMITTED},
            workstation=workstation,
        )
