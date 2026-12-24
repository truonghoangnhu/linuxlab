"""The steps of a review: written, submitted, then returned or approved by
someone else (Phase 2 backlog E15; spec section 15.1; requirement R05).

One set of rules for everything that is reviewed -- question versions in
linuxlab.assessment, frozen papers in linuxlab.exam. Each of those apps
owns its record (a concrete ReviewEvent), decides who may take a step, and
calls this module to take it.

    (written)  -> draft
    draft      -> in_review          submitted
    in_review  -> returned           final; a correction is a new version
    in_review  -> approved           final

A version that was not written inside the workflow has no state (None)
and no step can be taken for it.
"""

from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils import timezone

from linuxlab.core.models import ReviewEvent
from linuxlab.ops import trace

Action = ReviewEvent.Action

DRAFT = "draft"
IN_REVIEW = "in_review"
RETURNED = "returned"
APPROVED = "approved"
STATES = (DRAFT, IN_REVIEW, RETURNED, APPROVED)

_STATE_AFTER = {
    Action.AUTHORED: DRAFT,
    Action.SUBMITTED: IN_REVIEW,
    Action.RETURNED: RETURNED,
    Action.APPROVED: APPROVED,
}
_STATE_BEFORE = {
    Action.AUTHORED: None,
    Action.SUBMITTED: DRAFT,
    Action.RETURNED: IN_REVIEW,
    Action.APPROVED: IN_REVIEW,
}
_REASON_LIMIT = 1000


class ReviewError(ValueError):
    """The version is not in a state that allows this step."""


def review_state(subject):
    """"draft", "in_review", "returned" or "approved"; None for a version
    outside the workflow."""
    latest = subject.review_events.order_by("-sequence").first()
    return None if latest is None else _STATE_AFTER[latest.action]


def subjects_in_state(events, state):
    """The primary keys of the versions that are in `state`, given the
    review events of all of them (a queryset of a concrete ReviewEvent)."""
    latest = (
        events.filter(subject=models.OuterRef("subject")).order_by("-sequence").values("sequence")
    )
    actions = [action for action, after in _STATE_AFTER.items() if after == state]
    return events.filter(sequence=models.Subquery(latest[:1]), action__in=actions).values("subject")


def review_history(subject):
    """Every step so far, oldest first, as plain data."""
    return [
        {
            "sequence": event.sequence,
            "action": event.action,
            "actor_public_id": str(event.actor_public_id),
            "role": event.role,
            "reason": event.reason,
            "content_hash": event.content_hash,
            "occurred_at": event.occurred_at,
        }
        for event in subject.review_events.order_by("sequence")
    ]


def _clean_reason(reason):
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a reason is required to return a version")
    reason = reason.strip()
    if len(reason) > _REASON_LIMIT:
        raise ValueError(f"the reason is longer than {_REASON_LIMIT} characters")
    return reason


def record_review(subject, action, *, actor, role, content_hash, reason=None):
    """Take one step, if the state of `subject` allows it, and record it.

    The caller has checked that `actor` may take this kind of step, runs in
    a transaction and holds the row lock of `subject`: the lock is what
    makes the check of the state and the entry one thing.

    PermissionDenied when the one who returns or approves wrote or
    submitted this version. ReviewError when the state does not allow the
    step, or when a version to approve no longer says what was submitted.
    """
    state = review_state(subject)
    if state != _STATE_BEFORE[action]:
        where = "is outside the review workflow" if state is None else f"is {state}"
        raise ReviewError(f"this version {where}: it cannot be {action.value}")
    events = subject.review_events
    if action in (Action.RETURNED, Action.APPROVED) and (
        events.filter(
            action__in=(Action.AUTHORED, Action.SUBMITTED), actor_public_id=actor.public_id
        ).exists()
    ):
        raise PermissionDenied("reviewing one's own work is not allowed")
    if action == Action.APPROVED:
        submitted = events.get(action=Action.SUBMITTED)
        if submitted.content_hash != content_hash:
            raise ReviewError("this version was changed after it was submitted: return it")
    operation = trace.current_operation()
    event = events.model(
        subject=subject,
        sequence=events.count() + 1,
        action=action,
        actor_public_id=actor.public_id,
        role=role,
        reason=_clean_reason(reason) if action == Action.RETURNED else "",
        content_hash=content_hash,
        operation_id=operation.operation_id if operation is not None else None,
        occurred_at=timezone.now(),
    )
    # ReviewEvent.save() rejects every ordinary write; this is the one
    # controlled insertion (the PublicationSnapshot pattern).
    models.Model.save_base(event, force_insert=True)
    return event
