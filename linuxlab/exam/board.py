"""What the staff of a session see of it while it runs and afterwards
(Phase 2 backlog E10; requirements R10, R23, R32; acceptance run section
4, steps 4 and 12): the board -- where every candidate stands -- and the
history of one candidate.

Read-only, for whoever may view the session. Neither carries a question,
an answer, a key or a score: the board says how many questions a
candidate has answered, not what.

A lost focus, a refused second sign-in and the like are signals. They
are shown as what the Node noted, never as a finding against anyone
(ADR-020 point 2).

The board also says whether each candidate's machine passed its check,
whether the candidate completed the trial of mouse and keyboard, and who
is asking for help (backlog E17; requirements R15, R16, R26).
"""

from django.db.models import Count

from linuxlab.exam.clock import advance_clock, remaining_seconds
from linuxlab.exam.device_checks import device_readiness
from linuxlab.exam.events import ACTOR_ACCOUNT, ACTOR_CANDIDATE
from linuxlab.exam.help_requests import open_help_requests
from linuxlab.exam.models import (
    ExamAttempt,
    ExamCandidate,
    ExamEvent,
    ExamResponse,
    ExamSession,
    ExamSubmission,
)
from linuxlab.exam.sessions import acting_role
from linuxlab.exam.staff import display_name
from linuxlab.identity.services import get_account

STATUS_NOT_SIGNED_IN = "not_signed_in"

# The signals that mean "the candidate's page was left".
_LEFT_PAGE = ("focus_lost", "fullscreen_left")


def _status(attempt):
    if attempt is None:
        return STATUS_NOT_SIGNED_IN
    if attempt.state == ExamAttempt.State.ENDED:
        return attempt.end_reason
    return attempt.state


def _signals_by_candidate(session):
    # candidate public_id -> [times the page was left, when last, away now]
    signals = {}
    events = ExamEvent.objects.filter(session=session, action="client.signal").order_by("sequence")
    for target, kind, occurred_at in events.values_list(
        "target_public_id", "details__kind", "occurred_at"
    ):
        entry = signals.setdefault(target, [0, None, False])
        if kind in _LEFT_PAGE:
            entry[0] += 1
            entry[1] = occurred_at
        if kind == "focus_lost":
            entry[2] = True
        elif kind == "focus_regained":
            entry[2] = False
    return signals


def session_board(session, *, actor, now=None):
    """The session as it stands now, for its staff ("exam.session.view").
    Looking at the board is a look at the clock: what is due -- a release,
    attempts whose time is up, candidates gone silent -- is done first.

    Returns {"session": {...}, "rows": [...]}, one row per candidate of
    the roster in exam-number order: who, at which workstation, the
    status ("not_signed_in", "waiting", "in_progress", "paused",
    "submitted", "time_up"), the time left, how many questions are
    answered, whether contact is lost and since when, how often the page
    was left, whether the candidate was allowed to move and has not
    signed in again yet; whether the machine they sit at passed its check
    ("device_check": "passed", "failed" with "device_problems", or ""),
    when they completed the trial of mouse and keyboard, and since when
    they have been asking for help.
    """
    acting_role(actor, "exam.session.view", session)
    advance_clock(session, now=now)
    current = ExamSession.objects.select_related("exam_version").get(pk=session.pk)
    attempts = {
        attempt.candidate_id: attempt for attempt in ExamAttempt.objects.filter(session=current)
    }
    answered = dict(
        ExamResponse.objects.filter(attempt__session=current)
        .values_list("attempt_id")
        .annotate(questions=Count("question_public_id", distinct=True))
    )
    signals = _signals_by_candidate(current)
    readiness = device_readiness(current)
    asking = open_help_requests(current)
    questions = sum(len(section["items"]) for section in current.exam_version.payload["sections"])

    rows = []
    for candidate in ExamCandidate.objects.filter(session=current).order_by("candidate_number"):
        attempt = attempts.get(candidate.pk)
        left_page, last_left_page_at, away_now = signals.get(candidate.public_id, (0, None, False))
        in_progress = attempt is not None and attempt.state == ExamAttempt.State.IN_PROGRESS
        machine = readiness.get(candidate.public_id, {})
        rows.append(
            {
                "candidate_public_id": candidate.public_id,
                "candidate_number": candidate.candidate_number,
                "display_name": candidate.display_name,
                "group_label": candidate.group_label,
                "workstation": candidate.workstation,
                "status": _status(attempt),
                "remaining_seconds": (
                    remaining_seconds(attempt, now=now) if attempt is not None else None
                ),
                "answered": answered.get(attempt.pk, 0) if attempt is not None else 0,
                "questions": questions,
                "contact_lost": candidate.contact_lost_at is not None and in_progress,
                "last_seen_at": candidate.last_seen_at,
                "left_page": left_page,
                "last_left_page_at": last_left_page_at,
                "away_now": away_now and in_progress,
                "moving": (
                    attempt is not None
                    and attempt.state != ExamAttempt.State.ENDED
                    and candidate.active_client is None
                ),
                "device_check": machine.get("check", ""),
                "device_problems": machine.get("problems", []),
                "device_trial_at": machine.get("trial_at"),
                "help_requested_at": asking.get(candidate.public_id),
            }
        )
    return {
        "session": {
            "name": current.name,
            "state": current.state,
            "opened_at": current.opened_at,
            "paper_released": current.paper_released_at is not None,
            "paper_released_at": current.paper_released_at,
            "paper_release_scheduled_at": current.paper_release_scheduled_at,
            "closed_at": current.closed_at,
        },
        "rows": rows,
    }


def candidate_history(session, candidate, *, actor):
    """Everything the session's event log holds about one candidate, in
    order: [{"sequence", "occurred_at", "action", "actor", "role",
    "workstation", "reason", "details"}]. `actor` there is the name of
    the staff member, "candidate" or "system". For whoever may view the
    session."""
    acting_role(actor, "exam.session.view", session)
    if candidate.session_id != session.pk:
        raise ValueError("the candidate belongs to another session")
    targets = [candidate.public_id]
    attempt = ExamAttempt.objects.filter(candidate=candidate).first()
    if attempt is not None:
        targets.append(attempt.public_id)
        targets.extend(
            ExamSubmission.objects.filter(attempt=attempt).values_list("public_id", flat=True)
        )
    names = {}

    def actor_name(event):
        if event.actor_kind != ACTOR_ACCOUNT:
            return "candidate" if event.actor_kind == ACTOR_CANDIDATE else "system"
        if event.actor_public_id not in names:
            account = get_account(event.actor_public_id)
            names[event.actor_public_id] = display_name(account) if account is not None else ""
        return names[event.actor_public_id]

    events = ExamEvent.objects.filter(session=session, target_public_id__in=targets)
    return [
        {
            "sequence": event.sequence,
            "occurred_at": event.occurred_at,
            "action": event.action,
            "actor": actor_name(event),
            "role": event.role,
            "workstation": event.workstation,
            "reason": event.reason,
            "details": event.details,
        }
        for event in events.order_by("sequence")
    ]
