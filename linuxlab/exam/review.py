"""Drawing and approving papers (Phase 2 backlog E15; requirement R05).

Public service functions of linuxlab.exam. A frozen paper never changes,
so its review is a record beside it. A paper drawn here is given to
nobody until someone else approved it; one frozen directly by
linuxlab.exam.services stays outside the workflow, and only a mock session
may sit it (docs/plans/Phase2-Exam-Requirements.md, section 6).

"exam.plan" and "exam.approve" are asked about papers, before any session
exists: only a global assignment grants them.
"""

from django.core.exceptions import PermissionDenied
from django.db import transaction

from linuxlab.assessment.review import unapproved_questions
from linuxlab.core.review import (
    APPROVED,
    Action,
    ReviewError,
    record_review,
    review_history,
    review_state,
    subjects_in_state,
)
from linuxlab.exam.models import ExamSession, ExamVersion, ExamVersionReviewEvent
from linuxlab.exam.services import freeze_exam_version
from linuxlab.identity.policies import granting_roles


def _role(actor, action):
    roles = granting_roles(actor, action)
    if not roles:
        raise PermissionDenied(f"{action} is not allowed for this account")
    return ",".join(roles)


def _locked(exam_version):
    """The stored paper, held by the caller's transaction from here on.
    Every step is decided about this record and nothing else: the object
    in a caller's hands may be stale or changed, and it is the stored
    paper that sessions sit."""
    return ExamVersion.objects.select_for_update().get(pk=exam_version.pk)


def _record(locked, action, *, actor, role, reason=None):
    record_review(
        locked, action, actor=actor, role=role, content_hash=locked.content_hash, reason=reason
    )


def author_exam_version(exam, *, blueprint_public_id, duration_minutes, actor, seed=None):
    """Draw and freeze the exam's next version, as freeze_exam_version()
    does, and record `actor` as the one who made it."""
    role = _role(actor, "exam.plan")
    with transaction.atomic():
        exam_version = freeze_exam_version(
            exam,
            blueprint_public_id=blueprint_public_id,
            duration_minutes=duration_minutes,
            seed=seed,
        )
        _record(_locked(exam_version), Action.AUTHORED, actor=actor, role=role)
        return exam_version


def submit_exam_version(exam_version, *, actor):
    """Hand a paper over for approval."""
    role = _role(actor, "exam.plan")
    with transaction.atomic():
        _record(_locked(exam_version), Action.SUBMITTED, actor=actor, role=role)


def return_exam_version(exam_version, *, actor, reason):
    """Refuse a paper, with the reason. No session sits it; the next draw
    is a new version of the exam."""
    role = _role(actor, "exam.approve")
    with transaction.atomic():
        _record(_locked(exam_version), Action.RETURNED, actor=actor, role=role, reason=reason)


def approve_exam_version(exam_version, *, actor):
    """Approve a submitted paper. Refused for the one who drew or
    submitted it, and while any of its questions was not itself approved:
    an approved paper holds approved questions only. The questions are
    those of the stored paper, read under its lock -- never those of the
    object the caller passes."""
    role = _role(actor, "exam.approve")
    with transaction.atomic():
        locked = _locked(exam_version)
        # Nothing is written for a paper that does not deserve it.
        missing = unapproved_paper_questions(locked)
        if missing:
            named = ", ".join(f"{public_id} v{version}" for public_id, version in missing)
            raise ReviewError(
                f"{len(missing)} questions of this paper were not approved themselves: {named}"
            )
        _record(locked, Action.APPROVED, actor=actor, role=role)


def paper_questions(exam_version):
    """The (question public_id, version) pairs of a paper, in its order."""
    return [
        (item["question_public_id"], item["question_version"])
        for section in exam_version.payload["sections"]
        for item in section["items"]
    ]


def unapproved_paper_questions(exam_version):
    return unapproved_questions(paper_questions(exam_version))


def exam_version_review_state(exam_version):
    """See linuxlab.core.review.review_state()."""
    return review_state(exam_version)


def exam_version_review_history(exam_version):
    """See linuxlab.core.review.review_history()."""
    return review_history(exam_version)


def exam_versions_in_state(state):
    """The papers in this state of the review, oldest first."""
    return list(
        ExamVersion.objects.filter(
            pk__in=subjects_in_state(ExamVersionReviewEvent.objects.all(), state)
        )
        .select_related("exam")
        .order_by("pk")
    )


def paper_problem(exam_version, purpose):
    """Why no session of this purpose sits this paper, as text; None when
    one may."""
    state = review_state(exam_version)
    if state == APPROVED:
        return None
    if state is not None:
        return f"the paper is {state}, not approved"
    if purpose != ExamSession.Purpose.MOCK:
        return f"a {purpose} session needs an approved paper, and this one was never reviewed"
    return None
