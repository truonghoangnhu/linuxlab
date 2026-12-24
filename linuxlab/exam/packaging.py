"""What a Node needs to run one session, as plain data (Phase 2 backlog
E11; ADR-017 point 8; ADR-018 points 1, 2 and 4; ADR-019 points 1, 4 and
8; requirements R07, R17, R41).

A public service function of linuxlab.exam. It decides WHAT leaves
Central for a session -- every field by allow-list -- and hands it over
as a JSON-ready object. Encrypting, signing and every key belong to the
package builder; nothing of that is imported or done here.

The payload, format 2 (format 1 did not carry the purpose and the
protection level of the session, and is no longer written or installed):

    format_version   2
    target_node_id   the Node the export was made for
    session          public_id, name, context_public_id,
                     planned_opening_at, unlock_not_before,
                     purpose, protection_level (ADR-020 point 4)
    exam_version     the frozen paper: content_hash and payload, exactly
    questions        every question version the paper names: content,
                     ANSWER KEY, scoring, classification
    candidates       the roster fields of ADR-018 point 1 and the HASH of
                     each access code
    staff            for each person holding a role in the session:
                     account public_id, display name, roles, and the HASH
                     of their staff code ("" when none was issued)

It holds answer keys and credential hashes: it is for the encrypting
builder and for nothing else -- never a browser, a log or a file. It
never holds a plain code, a password or its hash, a sign-in name or an
e-mail address (invariant 14).
"""

import datetime
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from linuxlab.assessment.services import get_question_version
from linuxlab.exam.conditions import check_conditions
from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamCandidate, ExamSession, ExamStaffAccess
from linuxlab.exam.sessions import SessionStateError, acting_role, check_paper
from linuxlab.exam.staff import display_name
from linuxlab.identity.models import RoleAssignment
from linuxlab.identity.services import role_holders

PAYLOAD_FORMAT_VERSION = 2

_INVIGILATOR = RoleAssignment.Role.EXAM_INVIGILATOR.value


@dataclass(frozen=True)
class ExamPackageContent:
    """One export: the payload and the three facts the package's public
    manifest states about it."""

    exam_session_public_id: uuid.UUID
    target_node_id: uuid.UUID
    unlock_not_before: datetime.datetime
    payload: dict


def _utc_text(moment):
    return moment.astimezone(datetime.UTC).isoformat()


def _node_id(value):
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            pass
    raise ValueError("target_node_id must be the UUID of a Node")


def _questions(exam_version):
    wanted = sorted(
        {
            (item["question_public_id"], item["question_version"])
            for section in exam_version.payload["sections"]
            for item in section["items"]
        }
    )
    questions = []
    for question_public_id, version in wanted:
        stored = get_question_version(question_public_id, version)
        questions.append(
            {
                "question_public_id": question_public_id,
                "version": version,
                "type_key": stored.type_key,
                "content": stored.content,
                "answer_key": stored.answer_key,
                "scoring": stored.scoring,
                "classification": {
                    "subject": stored.subject,
                    "grade": stored.grade,
                    "topic": stored.topic,
                    "outcome": stored.outcome,
                    "level": stored.level,
                },
            }
        )
    return questions


def _candidates(session):
    return [
        {
            "public_id": str(candidate.public_id),
            "candidate_number": candidate.candidate_number,
            "display_name": candidate.display_name,
            "group_label": candidate.group_label,
            "external_ref": candidate.external_ref,
            "access_code_hash": candidate.access_code_hash,
        }
        for candidate in ExamCandidate.objects.filter(session=session).order_by("candidate_number")
    ]


def _staff(session):
    code_hashes = dict(
        ExamStaffAccess.objects.filter(session=session).values_list(
            "account_public_id", "access_code_hash"
        )
    )
    staff = [
        {
            "account_public_id": str(account.public_id),
            "display_name": display_name(account),
            "roles": list(roles),
            "access_code_hash": code_hashes.get(account.public_id, ""),
        }
        for account, roles in role_holders(session.context)
    ]
    return sorted(staff, key=lambda member: member["account_public_id"])


def export_session_for_node(session, *, actor, target_node_id, planned_opening_at):
    """Everything the Node `target_node_id` needs to run this session, as
    an ExamPackageContent for the package builder.

    `planned_opening_at` is when the session is meant to open, with its
    zone; the package stays locked until
    LINUXLAB_EXAM_UNLOCK_MARGIN_MINUTES before it (ADR-019 point 4).

    Done by the one who plans the session, while it is planned, after the
    candidate codes were issued (the roster is frozen then) and once an
    invigilator holds a staff code -- otherwise nobody could open the
    session on the Node. Every export writes an ExamEvent; the same
    session may be exported again, for the same Node or another.

    SessionConditionsError when the session's purpose and protection
    level are not a pair the Node would open it under (ADR-020 point 5):
    such a session does not leave Central. PaperNotApproved, likewise,
    when its paper is not one it may sit (requirement R05).
    """
    role = acting_role(actor, "exam.session.plan", session)
    target_node_id = _node_id(target_node_id)
    if (
        not isinstance(planned_opening_at, datetime.datetime)
        or planned_opening_at.utcoffset() is None
    ):
        raise ValueError("planned_opening_at must be a date and time with its zone")
    unlock_not_before = (
        planned_opening_at
        - datetime.timedelta(minutes=settings.LINUXLAB_EXAM_UNLOCK_MARGIN_MINUTES)
    ).astimezone(datetime.UTC)

    with transaction.atomic():
        # The session row is held from here to the event: nothing of the
        # session changes under the export.
        locked_session = (
            ExamSession.objects.select_for_update()
            .select_related("exam_version", "context")
            .get(pk=session.pk)
        )
        if locked_session.state != ExamSession.State.PLANNED:
            raise SessionStateError(f"the session is {locked_session.state}, not planned")
        if locked_session.codes_issued_at is None:
            raise SessionStateError("access codes have not been issued for this session")
        check_conditions(locked_session.purpose, locked_session.protection_level)
        check_paper(locked_session.exam_version, locked_session.purpose)
        staff = _staff(locked_session)
        if not any(
            member["access_code_hash"] and _INVIGILATOR in member["roles"] for member in staff
        ):
            raise SessionStateError(
                "no invigilator of the session holds a staff code: "
                "nobody could open it on the Node"
            )
        exam_version = locked_session.exam_version
        payload = {
            "format_version": PAYLOAD_FORMAT_VERSION,
            "target_node_id": str(target_node_id),
            "session": {
                "public_id": str(locked_session.public_id),
                "name": locked_session.name,
                "context_public_id": str(locked_session.context.public_id),
                "planned_opening_at": _utc_text(planned_opening_at),
                "unlock_not_before": _utc_text(unlock_not_before),
                "purpose": locked_session.purpose,
                "protection_level": locked_session.protection_level,
            },
            "exam_version": {
                "content_hash": exam_version.content_hash,
                "payload": exam_version.payload,
            },
            "questions": _questions(exam_version),
            "candidates": _candidates(locked_session),
            "staff": staff,
        }
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="package.exported",
            target=("session", locked_session.public_id),
            details={
                "target_node_id": str(target_node_id),
                "unlock_not_before": _utc_text(unlock_not_before),
                "candidates": len(payload["candidates"]),
                "staff": len(staff),
                "questions": len(payload["questions"]),
            },
        )
    return ExamPackageContent(
        exam_session_public_id=locked_session.public_id,
        target_node_id=target_node_id,
        unlock_not_before=unlock_not_before,
        payload=payload,
    )
