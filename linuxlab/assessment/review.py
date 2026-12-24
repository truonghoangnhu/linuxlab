"""Writing and reviewing questions (Phase 2 backlog E15; requirement R05).

Public service functions of linuxlab.assessment. A question version
written here is published by the approval of someone else, and by nothing
else: linuxlab.assessment.services.publish_question_version() refuses it.
A version created directly by linuxlab.assessment.services -- a learning
quiz, an operator's script -- stays outside the workflow, and is never
reported as approved.

"assessment.author" and "assessment.approve" are asked about the whole
bank: only a global assignment grants them.
"""

import hashlib
import json

from django.core.exceptions import PermissionDenied
from django.db import transaction

from linuxlab.assessment.models import QuestionReviewEvent, QuestionVersion
from linuxlab.assessment.services import create_question_version, publish_locked_version
from linuxlab.core.review import (
    APPROVED,
    Action,
    record_review,
    review_history,
    review_state,
    subjects_in_state,
)
from linuxlab.identity.policies import granting_roles

# Everything a version says: what the reviewer approves.
_REVIEWED_FIELDS = (
    "type_key",
    "content",
    "answer_key",
    "scoring",
    "subject",
    "grade",
    "topic",
    "outcome",
    "level",
)


def _role(actor, action):
    roles = granting_roles(actor, action)
    if not roles:
        raise PermissionDenied(f"{action} is not allowed for this account")
    return ",".join(roles)


def _content_hash(version):
    said = {name: getattr(version, name) for name in _REVIEWED_FIELDS}
    canonical = json.dumps(said, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _locked(version):
    return QuestionVersion.objects.select_for_update().get(pk=version.pk)


def author_question_version(
    question, *, type_key, content, answer_key, scoring, actor, registry, classification=None
):
    """Write the next version of `question` as a draft of `actor`. It is
    checked by its type's provider at once: a draft is not edited later, a
    correction is a new version."""
    role = _role(actor, "assessment.author")
    if not isinstance(type_key, str):
        raise ValueError("type_key must be text")  # noqa: TRY004
    registry.get(type_key).validate(content, answer_key, scoring)
    with transaction.atomic():
        version = create_question_version(
            question, type_key, content, answer_key, scoring, classification=classification
        )
        record_review(
            version, Action.AUTHORED, actor=actor, role=role, content_hash=_content_hash(version)
        )
        return version


def submit_question_version(version, *, actor):
    """Hand a draft over for review, by its author or another author."""
    role = _role(actor, "assessment.author")
    with transaction.atomic():
        locked = _locked(version)
        record_review(
            locked, Action.SUBMITTED, actor=actor, role=role, content_hash=_content_hash(locked)
        )


def return_question_version(version, *, actor, reason):
    """Send a version back, with the reason. It is never published; the
    correction is a new version of the question."""
    role = _role(actor, "assessment.approve")
    with transaction.atomic():
        locked = _locked(version)
        record_review(
            locked,
            Action.RETURNED,
            actor=actor,
            role=role,
            content_hash=_content_hash(locked),
            reason=reason,
        )


def approve_question_version(version, *, actor, registry):
    """Approve a submitted version and publish it, in one transaction.
    Refused for the one who wrote or submitted it, and when the version no
    longer says what was submitted. Returns the published version."""
    role = _role(actor, "assessment.approve")
    with transaction.atomic():
        locked = _locked(version)
        record_review(
            locked, Action.APPROVED, actor=actor, role=role, content_hash=_content_hash(locked)
        )
        return publish_locked_version(locked, registry)


def question_review_state(version):
    """See linuxlab.core.review.review_state()."""
    return review_state(version)


def question_review_history(version):
    """See linuxlab.core.review.review_history()."""
    return review_history(version)


def question_versions_in_state(state):
    """The question versions in this state of the review, oldest first."""
    return list(
        QuestionVersion.objects.filter(
            pk__in=subjects_in_state(QuestionReviewEvent.objects.all(), state)
        )
        .select_related("question")
        .order_by("pk")
    )


def unapproved_questions(references):
    """Those of the given (question public_id, version) pairs, in their
    order, that no reviewer approved -- also when they are published."""
    references = list(references)
    approved = {
        (str(public_id), version)
        for public_id, version in QuestionVersion.objects.filter(
            pk__in=subjects_in_state(QuestionReviewEvent.objects.all(), APPROVED),
            question__public_id__in={public_id for public_id, _ in references},
        ).values_list("question__public_id", "version")
    }
    return [
        (public_id, version)
        for public_id, version in references
        if (str(public_id), version) not in approved
    ]
