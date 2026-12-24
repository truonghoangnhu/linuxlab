"""A candidate asks for help (Phase 2 backlog E17; requirement R26).

The request is one press of a button: it says who, at which machine and
when, and nothing else -- the page writes no text into the event log.
It stays open, on the invigilator's board, until an invigilator of the
session closes it. Neither changes anything about the attempt: the time
runs on, and making up for lost time is the invigilator's own command.
"""

from django.db import transaction

from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamAttempt, ExamEvent, ExamSession
from linuxlab.exam.sessions import SessionStateError, acting_role

REQUESTED_ACTION = "candidate.help_requested"
RESOLVED_ACTION = "candidate.help_resolved"


def help_is_open(candidate):
    """Whether the candidate has a request for help that is not closed."""
    last = (
        ExamEvent.objects.filter(
            session_id=candidate.session_id,
            target_public_id=candidate.public_id,
            action__in=(REQUESTED_ACTION, RESOLVED_ACTION),
        )
        .order_by("-sequence")
        .values_list("action", flat=True)
        .first()
    )
    return last == REQUESTED_ACTION


def request_help(candidate, *, workstation=""):
    """The candidate asks for help. True when the request was written to
    the event log; False when a request of this candidate is already
    open, which is left as it is; None when the candidate's attempt has
    ended -- or was never begun -- and there is nothing to help with."""
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=candidate.session_id)
        state = (
            ExamAttempt.objects.filter(candidate=candidate).values_list("state", flat=True).first()
        )
        if state in (None, ExamAttempt.State.ENDED):
            return None
        if help_is_open(candidate):
            return False
        record_event(
            locked_session,
            actor=candidate,
            action=REQUESTED_ACTION,
            target=("candidate", candidate.public_id),
            workstation=workstation,
        )
        return True


def resolve_help(candidate, *, actor):
    """An invigilator of the session ("exam.candidate.assist") has seen
    to the candidate: the open request is closed, with who closed it.
    SessionStateError when the candidate has no open request."""
    session = candidate.session
    role = acting_role(actor, "exam.candidate.assist", session)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if not help_is_open(candidate):
            raise SessionStateError("the candidate has no open request for help")
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action=RESOLVED_ACTION,
            target=("candidate", candidate.public_id),
        )


def open_help_requests(session):
    """candidate public_id -> when they asked, for every request of the
    session that is still open."""
    requests = {}
    events = ExamEvent.objects.filter(
        session=session, action__in=(REQUESTED_ACTION, RESOLVED_ACTION)
    ).order_by("sequence")
    for candidate, action, occurred_at in events.values_list(
        "target_public_id", "action", "occurred_at"
    ):
        if action == REQUESTED_ACTION:
            requests[candidate] = occurred_at
        else:
            requests.pop(candidate, None)
    return requests
