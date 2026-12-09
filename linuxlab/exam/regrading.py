"""Regrading a session after a corrected answer key (Phase 2 backlog E9;
ADR-017 point 5; requirement R34).

A published question version is immutable: a wrong key is corrected by
publishing a new version of the question. A regrade grades the sealed
answers of every submission of the session again, by the corrected
versions, and stores each result as a new ExamGrading with the reason.
The sealed submissions and the earlier gradings are not touched.
"""

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from linuxlab.assessment.services import get_question_version
from linuxlab.exam.grading import grade_submission
from linuxlab.exam.models import ExamSession, ExamSubmission
from linuxlab.exam.sessions import acting_role


def _clean_corrections(session, corrections):
    if not isinstance(corrections, dict) or not corrections:
        raise ValueError("a regrade needs at least one corrected question")
    frozen = {
        item["question_public_id"]: item["question_version"]
        for section in session.exam_version.payload["sections"]
        for item in section["items"]
    }
    cleaned = {}
    for question, version in corrections.items():
        if question not in frozen:
            raise ValueError(f"question {question} is not on the paper of the session")
        if type(version) is not int:
            raise ValueError("a correction names the corrected version by its number")
        if version == frozen[question]:
            raise ValueError(f"version {version} of question {question} is the one already used")
        try:
            get_question_version(question, version)
        except ObjectDoesNotExist:
            raise ValueError(
                f"question {question} has no published version {version}"
            ) from None
        cleaned[question] = version
    return cleaned


def regrade_session(session, *, actor, reason, corrections):
    """Grade every sealed submission of the session again and return the
    new gradings. `corrections` maps a question public_id (text) of the
    session's paper to the published version carrying the corrected key;
    it is the whole set to grade by -- corrections of an earlier regrade
    are not carried over. `reason` is required and stored on every new
    grading and its event.

    Needs "exam.grading.regrade" in the session: its teacher.
    """
    role = acting_role(actor, "exam.grading.regrade", session)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a regrade needs a reason")
    reason = reason.strip()
    cleaned = _clean_corrections(session, corrections)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        return [
            grade_submission(
                locked_session,
                submission,
                actor=actor,
                role=role,
                reason=reason,
                corrections=cleaned,
            )
            for submission in ExamSubmission.objects.filter(
                attempt__session=locked_session
            ).order_by("pk")
        ]
