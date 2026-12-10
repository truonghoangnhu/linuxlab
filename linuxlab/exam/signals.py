"""What the Node notes about a candidate's workstation (Phase 2 backlog
E10; ADR-020 point 2; requirement R32): whether it is still in contact,
and what the exam page reports about itself -- that it lost focus, that
it left full screen.

These are signals, not verdicts. Each one is written to the session's
event log with its time and shown to the invigilator; none changes an
attempt, a deadline or a score. What to make of a signal is a person's
decision.
"""

import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.models import ExamAttempt, ExamCandidate, ExamSession

# What the exam page may report about itself. Anything else is refused:
# the page does not get to write free text into the event log.
SIGNAL_KINDS = frozenset({"focus_lost", "focus_regained", "fullscreen_left"})


def contact_made(locked_session, locked_candidate, now):
    """Note on a candidate row that is being written anyway -- at sign-in,
    or when contact comes back -- that its client was heard from at `now`.
    Returns the names of the fields it changed, for the caller's save().
    Called with the candidate row and then the session row locked."""
    locked_candidate.last_seen_at = now
    if locked_candidate.contact_lost_at is None:
        return ["last_seen_at"]
    lost_at = locked_candidate.contact_lost_at
    locked_candidate.contact_lost_at = None
    record_event(
        locked_session,
        actor=SYSTEM_ACTOR,
        action="candidate.contact_restored",
        target=("candidate", locked_candidate.public_id),
        details={"contact_lost_at": lost_at.isoformat()},
    )
    return ["last_seen_at", "contact_lost_at"]


def note_contact(candidate, now=None):
    """A request of the candidate's client has arrived: remember when. If
    the candidate was counted as out of contact, that ends here and is
    written to the event log."""
    now = now if now is not None else timezone.now()
    # The ordinary case is one UPDATE and no lock.
    if ExamCandidate.objects.filter(pk=candidate.pk, contact_lost_at__isnull=True).update(
        last_seen_at=now
    ):
        return
    with transaction.atomic():
        # Candidate first, then session: the order of a sign-in.
        locked_candidate = ExamCandidate.objects.select_for_update().get(pk=candidate.pk)
        locked_session = ExamSession.objects.select_for_update().get(pk=candidate.session_id)
        locked_candidate.save(update_fields=contact_made(locked_session, locked_candidate, now))


def _silent_candidates(session, now):
    # Signed in on a client, attempt in progress, not heard from for the
    # set time, and not yet counted as out of contact. Before the paper
    # and after the end, silence means nothing.
    silent_since = now - datetime.timedelta(seconds=settings.LINUXLAB_EXAM_CONTACT_LOST_SECONDS)
    return ExamCandidate.objects.filter(
        session=session,
        active_client__isnull=False,
        contact_lost_at__isnull=True,
        last_seen_at__lte=silent_since,
        attempt__state=ExamAttempt.State.IN_PROGRESS,
    )


def contact_is_overdue(session, now):
    """Whether mark_lost_contacts() has something to do -- one cheap
    query, no lock."""
    return _silent_candidates(session, now).exists()


def mark_lost_contacts(locked_session, now):
    """Count as out of contact every candidate of the session whose
    client has been silent for LINUXLAB_EXAM_CONTACT_LOST_SECONDS while
    their attempt is in progress, once each, and return how many. Nothing
    else happens to them: the attempt runs on and its saved answers stay.
    Called by the clock with the session row locked."""
    # The clock holds the session row and takes candidate rows after it,
    # the other way round from a sign-in: so it never waits for one. A row
    # somebody else holds is looked at again on the next tick.
    silent = (
        _silent_candidates(locked_session, now)
        .select_for_update(skip_locked=True, of=("self",))
        .order_by("pk")
    )
    marked = 0
    for candidate in silent:
        candidate.contact_lost_at = now
        candidate.save(update_fields=["contact_lost_at"])
        record_event(
            locked_session,
            actor=SYSTEM_ACTOR,
            action="candidate.contact_lost",
            target=("candidate", candidate.public_id),
            details={"last_seen_at": candidate.last_seen_at.isoformat()},
        )
        marked += 1
    return marked


def record_signal(candidate, kind, *, workstation=""):
    """Write down what the candidate's exam page reported about itself:
    one of SIGNAL_KINDS. Returns True when it was recorded and False when
    the candidate's attempt is not in progress -- outside the paper there
    is nothing to look away from. An unknown kind is a ValueError."""
    if not isinstance(kind, str) or kind not in SIGNAL_KINDS:
        raise ValueError("unknown signal kind")
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=candidate.session_id)
        in_progress = ExamAttempt.objects.filter(
            candidate=candidate, state=ExamAttempt.State.IN_PROGRESS
        ).exists()
        if not in_progress:
            return False
        record_event(
            locked_session,
            actor=candidate,
            action="client.signal",
            target=("candidate", candidate.public_id),
            workstation=workstation,
            details={"kind": kind},
        )
        return True
