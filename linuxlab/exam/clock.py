"""Releasing the paper and keeping time (Phase 2 backlog E7; ADR-017
point 6; requirements R13, R21 clock, R27).

Opening a session lets candidates sign in; it does not give them the
paper. The paper is released once per session -- by the invigilator's
command, or by the Node itself at the time the teacher set -- and from
that moment each attempt runs until the session's common deadline. No
candidate receives a question before the release or after their attempt
has ended.

The Node's clock is the only clock. Nothing runs in the background of the
web process: a release whose time has come and attempts whose time is up
are dealt with by advance_clock(), which the candidate pages call on
every request and `manage.py run_exam_clock` calls periodically.
"""

import math

from django.db import transaction
from django.utils import timezone

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import get_question_version, serialize_question_for_learner
from linuxlab.exam.attempts import end_due_attempts, paper_deadline, start_attempt
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.models import ExamAttempt, ExamSession
from linuxlab.exam.sessions import SessionStateError, acting_role
from linuxlab.exam.signals import contact_is_overdue, mark_lost_contacts

RELEASED_BY_COMMAND = "command"
RELEASED_BY_SCHEDULE = "schedule"


class PaperNotAvailable(Exception):
    """The candidate's paper is not given out now: it is not released yet,
    or the attempt has ended. `state` is the attempt's state."""

    def __init__(self, state):
        super().__init__(f"the paper is not available while the attempt is {state}")
        self.state = state


def schedule_paper_release(session, at, *, actor):
    """Set the time at which the Node releases the paper by itself, or
    remove it with `at=None`. Part of planning the session; possible until
    the paper is released or the session closed. A time already past means
    "as soon as the session is open"."""
    role = acting_role(actor, "exam.session.plan", session)
    if at is not None and timezone.is_naive(at):
        raise ValueError("the release time must carry its time zone")
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state == ExamSession.State.CLOSED:
            raise SessionStateError("the session is closed")
        if locked_session.paper_released_at is not None:
            raise SessionStateError("the paper of the session is already released")
        locked_session.paper_release_scheduled_at = at
        locked_session.save(update_fields=["paper_release_scheduled_at"])
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="paper.release_scheduled",
            target=("session", locked_session.public_id),
            details={"at": at.isoformat() if at is not None else None},
        )
        return locked_session


def _release(locked_session, released_at, *, actor, role, trigger):
    locked_session.paper_released_at = released_at
    locked_session.save(update_fields=["paper_released_at"])
    record_event(
        locked_session,
        actor=actor,
        role=role,
        action="paper.released",
        target=("session", locked_session.public_id),
        details={
            "trigger": trigger,
            "released_at": released_at.isoformat(),
            "deadline": paper_deadline(locked_session).isoformat(),
        },
    )
    waiting = ExamAttempt.objects.select_for_update().filter(
        session=locked_session, state=ExamAttempt.State.WAITING
    )
    for attempt in waiting.order_by("pk"):
        start_attempt(locked_session, attempt, released_at)


def release_paper(session, *, actor):
    """Release the paper now, on the invigilator's command: every
    candidate who has signed in starts at this moment, and one who signs
    in later starts then, with the same deadline. Once per session, while
    it is open."""
    role = acting_role(actor, "exam.paper.release", session)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state != ExamSession.State.OPEN:
            raise SessionStateError(f"the session is {locked_session.state}, not open")
        if locked_session.paper_released_at is not None:
            raise SessionStateError("the paper of the session is already released")
        _release(
            locked_session, timezone.now(), actor=actor, role=role, trigger=RELEASED_BY_COMMAND
        )
        return locked_session


def _scheduled_release_is_due(session, now):
    return (
        session.state == ExamSession.State.OPEN
        and session.paper_released_at is None
        and session.paper_release_scheduled_at is not None
        and session.paper_release_scheduled_at <= now
    )


def advance_clock(session, *, now=None):
    """Do what the clock says is due for one session: release the paper
    if its set time has come, and end the attempts whose time is up.
    Returns (released, ended) -- whether the paper was released by this
    call, and how many attempts it ended. Safe to call at any moment and
    from many requests at once; when nothing is due it takes no lock.

    The same look at the clock notes the candidates whose client has
    fallen silent (linuxlab.exam.signals); that changes no attempt.

    A scheduled release counts from the set time (or from the opening of
    the session, if that came later), not from the moment of this call,
    so no deadline depends on which request arrived first.
    """
    now = now if now is not None else timezone.now()
    current = ExamSession.objects.get(pk=session.pk)
    if current.state != ExamSession.State.OPEN:
        return False, 0
    time_is_up = ExamAttempt.objects.filter(
        session=current, state=ExamAttempt.State.IN_PROGRESS, deadline__lte=now
    ).exists()
    if not (
        time_is_up
        or _scheduled_release_is_due(current, now)
        or contact_is_overdue(current, now)
    ):
        return False, 0

    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        released = _scheduled_release_is_due(locked_session, now)
        if released:
            _release(
                locked_session,
                max(locked_session.paper_release_scheduled_at, locked_session.opened_at),
                actor=SYSTEM_ACTOR,
                role="",
                trigger=RELEASED_BY_SCHEDULE,
            )
        ended = 0
        if locked_session.state == ExamSession.State.OPEN:
            ended = end_due_attempts(locked_session, now)
            mark_lost_contacts(locked_session, now)
        return released, ended


def advance_open_sessions(*, now=None):
    """advance_clock() for every open session of this Node; the totals
    (papers released, attempts ended). What the periodic command runs."""
    released_total = ended_total = 0
    for session in ExamSession.objects.filter(state=ExamSession.State.OPEN).order_by("pk"):
        released, ended = advance_clock(session, now=now)
        released_total += int(released)
        ended_total += ended
    return released_total, ended_total


def remaining_seconds(attempt, *, now=None):
    """The time left to an attempt, in whole seconds, as the Node computes
    it -- the number a candidate's page counts down from. None while the
    attempt waits for the paper; 0 once its time is up or it has ended.
    While the attempt is paused it is what was left at the pause, and
    stands still. A started second counts as a whole one."""
    if attempt.state == ExamAttempt.State.WAITING:
        return None
    if attempt.state == ExamAttempt.State.ENDED:
        return 0
    if attempt.state == ExamAttempt.State.PAUSED:
        now = attempt.paused_at
    now = now if now is not None else timezone.now()
    return max(0, math.ceil((attempt.deadline - now).total_seconds()))


def choices_in_order(payload, choice_order):
    """The parts of a question that its type lets a paper reorder -- the
    options of a choice, the statements of a true/false question -- in the
    order of a variant; none for a type without them. `payload` is the
    question type's learner payload. A variant that does not name exactly
    the question's parts is not shown at all: ValueError."""
    parts = {part["id"]: part for part in payload.get("options", payload.get("statements", []))}
    if set(parts) != set(choice_order):
        raise ValueError("the variant does not match the choices of the question")
    return [parts[choice_id] for choice_id in choice_order]


def candidate_paper(attempt):
    """What the browser of this attempt's candidate may receive: the
    questions of their own variant, in its order, each with its choices in
    its order -- the learner payload only, never a key or a score
    (invariant 12). Raises PaperNotAvailable unless the attempt is in
    progress.

    Returns {"sections": [{"questions": [{"number", "question_public_id",
    "question_version", "points", "type", "prompt", "choices": [{"id",
    "text"}]}]}]}, with questions numbered through the whole paper from 1.
    """
    if attempt.state != ExamAttempt.State.IN_PROGRESS:
        raise PaperNotAvailable(attempt.state)
    registry = build_default_question_registry()
    number = 0
    sections = []
    for section in attempt.variant["sections"]:
        questions = []
        for item in section["items"]:
            number += 1
            payload = serialize_question_for_learner(
                get_question_version(item["question_public_id"], item["question_version"]),
                registry,
            )
            questions.append(
                {
                    "number": number,
                    "question_public_id": item["question_public_id"],
                    "question_version": item["question_version"],
                    "points": item["points"],
                    "type": payload["type"],
                    "prompt": payload["prompt"],
                    "choices": choices_in_order(payload, item["choice_order"]),
                }
            )
        sections.append({"questions": questions})
    return {"sections": sections}
