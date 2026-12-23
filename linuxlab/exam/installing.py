"""Installing a session on a Node from the payload of an exam package
(Phase 2 backlog E11; ADR-017 point 8; ADR-018 points 1, 2 and 4;
ADR-019 point 4; ADR-020 points 4 and 5).

The payload is what linuxlab.exam.packaging exported on Central, after
the package it travelled in was verified and unlocked. From it the Node
gets the frozen paper and its questions, the session with the purpose
and the protection level it was planned under, the roster with the
hashes of the access codes, and the staff -- accounts with NO usable
password, their roles in this session, the hashes of their staff codes.

Other modules' tables are written through their own public functions:
question versions by linuxlab.assessment, contexts, accounts and role
assignments by linuxlab.identity.

All or nothing: install_session() runs in one transaction, and anything
wrong with the payload raises InstallError with nothing left behind. A
verified payload is still checked -- against the manifest it came under,
against this Node, and for holding together -- because what is installed
here is what a session will be run and graded with.
"""

import re
import uuid

from django.db import IntegrityError, transaction

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import install_question_version
from linuxlab.exam.conditions import conditions_problem
from linuxlab.exam.models import ExamCandidate, ExamSession, ExamStaffAccess
from linuxlab.exam.packaging import PAYLOAD_FORMAT_VERSION
from linuxlab.exam.services import install_exam_version
from linuxlab.exam.sessions import EXAM_SESSION_CONTEXT_KIND, SESSION_STAFF_ROLES
from linuxlab.identity.services import assign_role, create_learning_context, ensure_staff_account

_CANDIDATE_NUMBER = re.compile(r"[A-Z0-9-]{1,20}")
_CANDIDATE_FIELDS = frozenset(
    {
        "public_id",
        "candidate_number",
        "display_name",
        "group_label",
        "external_ref",
        "access_code_hash",
    }
)
_TEXT_LIMITS = {"display_name": 200, "group_label": 100, "external_ref": 100}
_HASH_LIMIT = 255
_STAFF_ROLES = frozenset(role.value for role in SESSION_STAFF_ROLES)


class InstallError(ValueError):
    """The payload cannot be installed; nothing of it was."""


def _text(value, what, limit, *, required):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise InstallError(f"{what} is not text that fits")
    return value


def _questions(payload, registry):
    installed = set()
    for question in payload["questions"]:
        classification = question["classification"]
        install_question_version(
            question_public_id=question["question_public_id"],
            version=question["version"],
            type_key=question["type_key"],
            content=question["content"],
            answer_key=question["answer_key"],
            scoring=question["scoring"],
            classification=classification,
            registry=registry,
        )
        installed.add((str(uuid.UUID(question["question_public_id"])), question["version"]))
    return installed


def _paper_questions(exam_version):
    return {
        (str(uuid.UUID(item["question_public_id"])), item["question_version"])
        for section in exam_version.payload["sections"]
        for item in section["items"]
    }


def _candidates(session, entries):
    candidates = []
    numbers = set()
    for entry in entries:
        if set(entry) != _CANDIDATE_FIELDS:
            raise InstallError("a roster entry does not have exactly the roster fields")
        number = entry["candidate_number"]
        if not isinstance(number, str) or not _CANDIDATE_NUMBER.fullmatch(number):
            raise InstallError("a candidate number is malformed")
        if number in numbers:
            raise InstallError("a candidate number appears twice in the roster")
        numbers.add(number)
        candidates.append(
            ExamCandidate(
                session=session,
                public_id=uuid.UUID(entry["public_id"]),
                candidate_number=number,
                display_name=_text(
                    entry["display_name"], "a candidate's name", 200, required=True
                ),
                group_label=_text(entry["group_label"], "a group label", 100, required=False),
                external_ref=_text(
                    entry["external_ref"], "an external reference", 100, required=False
                ),
                # Without the hash of a code the candidate could never
                # sign in: the roster was not ready when it was exported.
                access_code_hash=_text(
                    entry["access_code_hash"], "an access code hash", _HASH_LIMIT, required=True
                ),
            )
        )
    if not candidates:
        raise InstallError("the roster is empty")
    return ExamCandidate.objects.bulk_create(candidates)


def _staff(session, entries, now):
    for entry in entries:
        roles = entry["roles"]
        if not isinstance(roles, list) or not roles or not set(roles) <= _STAFF_ROLES:
            raise InstallError("a staff member holds a role that is not a role of a session")
        code_hash = _text(entry["access_code_hash"], "a staff code hash", _HASH_LIMIT, required=False)
        account = ensure_staff_account(
            public_id=entry["account_public_id"], display_name=entry["display_name"]
        )
        for role in roles:
            assign_role(account=account, role=role, context=session.context)
        if code_hash:
            ExamStaffAccess.objects.create(
                session=session,
                account_public_id=account.public_id,
                access_code_hash=code_hash,
                issued_at=now,
            )
    return len(entries)


def install_session(payload, *, session_public_id, node_id, now):
    """Install the session of `payload` and return (session, counts),
    `counts` being {"candidates", "staff", "questions"}.

    `session_public_id` is the session the package's signed manifest
    names and `node_id` this Node: the payload must say the same. The
    session arrives as it left Central: planned, its roster frozen, its
    codes issued. InstallError when the payload does not hold together
    or the session is already here.
    """
    try:
        with transaction.atomic():
            return _install(payload, session_public_id, node_id, now)
    except InstallError:
        raise
    except (KeyError, TypeError, ValueError, LookupError, AttributeError, IntegrityError) as exc:
        # The payload's own shape or content: named by kind, never quoted.
        raise InstallError(f"the payload does not hold together ({type(exc).__name__})") from exc


def _install(payload, session_public_id, node_id, now):
    if not isinstance(payload, dict) or payload.get("format_version") != PAYLOAD_FORMAT_VERSION:
        raise InstallError("unsupported payload format")
    if payload["target_node_id"] != str(node_id):
        raise InstallError("the payload was exported for another Node")
    described = payload["session"]
    if described["public_id"] != str(session_public_id):
        raise InstallError("the payload is of another session than its manifest names")
    if ExamSession.objects.filter(public_id=session_public_id).exists():
        raise InstallError("the session is already installed on this Node")
    # ADR-020 point 5: a session this Node would refuse to open is not
    # installed in the first place.
    purpose, protection_level = described["purpose"], described["protection_level"]
    refused = conditions_problem(purpose, protection_level)
    if refused is not None:
        raise InstallError(f"the conditions of the session are refused: {refused}")

    installed_questions = _questions(payload, build_default_question_registry())
    exam_version = install_exam_version(
        payload["exam_version"]["payload"], payload["exam_version"]["content_hash"]
    )
    if _paper_questions(exam_version) != installed_questions:
        raise InstallError("the questions do not match the questions the paper names")

    context = create_learning_context(
        kind=EXAM_SESSION_CONTEXT_KIND,
        name=described["name"],
        public_id=described["context_public_id"],
    )
    session = ExamSession.objects.create(
        public_id=session_public_id,
        exam_version=exam_version,
        name=_text(described["name"], "the session name", 255, required=True),
        context=context,
        state=ExamSession.State.PLANNED,
        purpose=purpose,
        protection_level=protection_level,
        # The codes were issued on Central; the roster is frozen.
        codes_issued_at=now,
    )
    candidates = _candidates(session, payload["candidates"])
    staff = _staff(session, payload["staff"], now)
    return session, {
        "candidates": len(candidates),
        "staff": staff,
        "questions": len(installed_questions),
    }
