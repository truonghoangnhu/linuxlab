"""What an invigilator does to one candidate during a session (Phase 2
backlog E10; ADR-018 point 3; ADR-020 point 7; requirements R23, R24,
R25): extra time, a pause and its end, and the move to another machine.

Each command is given by a person who holds the right for this session,
takes effect at once and is written to the session's event log with that
person, the role and -- except for a resume -- the reason. Nothing here
decides by itself: the Node's signals (linuxlab.exam.signals) inform the
invigilator, and the invigilator acts.
"""

import datetime
import math

from django.db import transaction
from django.utils import timezone

from linuxlab.exam import attempts
from linuxlab.exam.access import revoke_client
from linuxlab.exam.attempts import AttemptStateError
from linuxlab.exam.clock import advance_clock
from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamAttempt, ExamCandidate, ExamSession
from linuxlab.exam.sessions import SessionStateError, acting_role

# The most extra time one command gives. More takes a second command, and
# so a second record.
MAX_EXTRA_MINUTES = 180

_REASON_LIMIT = 1000


def _clean_reason(reason):
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a reason is required")
    reason = reason.strip()
    if len(reason) > _REASON_LIMIT:
        raise ValueError(f"the reason is longer than {_REASON_LIMIT} characters")
    return reason


def _locked(attempt):
    # Session first, then attempt: the order of every writer of attempts.
    locked_session = ExamSession.objects.select_for_update().get(pk=attempt.session_id)
    locked_attempt = ExamAttempt.objects.select_for_update().get(pk=attempt.pk)
    return locked_session, locked_attempt


def _refuse_if_time_is_up(locked_attempt, now):
    # The clock may not have got to this attempt yet; its time is up all
    # the same, and a command does not bring it back.
    if locked_attempt.state == ExamAttempt.State.IN_PROGRESS and now >= locked_attempt.deadline:
        raise AttemptStateError("the time of the attempt is up")


def extend_time(attempt, minutes, *, actor, reason, now=None):
    """Give one candidate `minutes` more (requirement R24): the deadline
    of this attempt moves by exactly that much and no other attempt
    changes. For an attempt in progress or paused; once the time is up it
    is too late, because the attempt is sealed. Returns the attempt."""
    session = attempt.session
    role = acting_role(actor, "exam.attempt.extend_time", session)
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ValueError("minutes must be a whole number")  # noqa: TRY004
    if not 1 <= minutes <= MAX_EXTRA_MINUTES:
        raise ValueError(f"minutes must be from 1 to {MAX_EXTRA_MINUTES}")
    reason = _clean_reason(reason)
    now = now if now is not None else timezone.now()
    # What is due is done first and stays done, whatever happens below.
    advance_clock(session, now=now)
    with transaction.atomic():
        locked_session, locked_attempt = _locked(attempt)
        _refuse_if_time_is_up(locked_attempt, now)
        before = locked_attempt.deadline
        attempts.move_deadline(locked_attempt, datetime.timedelta(minutes=minutes))
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="attempt.time_extended",
            target=("attempt", locked_attempt.public_id),
            reason=reason,
            details={
                "minutes": minutes,
                "deadline_before": before.isoformat(),
                "deadline_after": locked_attempt.deadline.isoformat(),
            },
        )
        return locked_attempt


def pause_attempt(attempt, *, actor, reason, now=None):
    """Pause one candidate's attempt (requirement R25; ADR-020 point 7):
    from this moment the Node takes no answer of it and gives out no
    question, and its time does not run. Returns the attempt."""
    session = attempt.session
    role = acting_role(actor, "exam.session.pause", session)
    reason = _clean_reason(reason)
    now = now if now is not None else timezone.now()
    advance_clock(session, now=now)
    with transaction.atomic():
        locked_session, locked_attempt = _locked(attempt)
        _refuse_if_time_is_up(locked_attempt, now)
        attempts.pause(locked_attempt, now)
        left = (locked_attempt.deadline - now).total_seconds()
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="attempt.paused",
            target=("attempt", locked_attempt.public_id),
            reason=reason,
            details={"remaining_seconds": math.ceil(left)},
        )
        return locked_attempt


def resume_attempt(attempt, *, actor, now=None):
    """End the pause of one candidate's attempt: it is in progress again
    with exactly the time it had left, its deadline moved by as long as
    the pause lasted. Returns the attempt."""
    session = attempt.session
    role = acting_role(actor, "exam.session.pause", session)
    now = now if now is not None else timezone.now()
    with transaction.atomic():
        locked_session, locked_attempt = _locked(attempt)
        paused_for = attempts.resume(locked_attempt, now)
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="attempt.resumed",
            target=("attempt", locked_attempt.public_id),
            details={
                "paused_seconds": int(paused_for.total_seconds()),
                "deadline_after": locked_attempt.deadline.isoformat(),
            },
        )
        return locked_attempt


def allow_move(candidate, *, actor, reason):
    """Let a candidate go on at another machine (requirement R23; ADR-018
    point 3). The client the candidate was signed in on is revoked at
    once: its later requests are refused and recorded. The candidate then
    signs in once more, with their own number and access code, and finds
    the same attempt -- the same paper, the saved answers, the same
    deadline. The permission is used up by that sign-in.

    Only for a candidate who is signed in somewhere; one who is not needs
    no permission to sign in. Returns the candidate."""
    session = candidate.session
    role = acting_role(actor, "exam.candidate.move", session)
    reason = _clean_reason(reason)
    with transaction.atomic():
        # Candidate first, then session: the order of a sign-in.
        locked_candidate = ExamCandidate.objects.select_for_update().get(pk=candidate.pk)
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state != ExamSession.State.OPEN:
            raise SessionStateError(f"the session is {locked_session.state}, not open")
        if locked_candidate.active_client is None:
            raise SessionStateError("the candidate is not signed in on any machine")
        revoke_client(locked_candidate)
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="candidate.move_allowed",
            target=("candidate", locked_candidate.public_id),
            reason=reason,
        )
        return locked_candidate
