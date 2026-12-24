"""Exam sessions, their rosters and their staff (Phase 2 backlog E3;
ADR-017 point 1; ADR-018 points 1 and 4; requirements R08, R09, R10).

Public service functions of linuxlab.exam. Identity is reached through
its public functions only: the session's context and every role
assignment are created there, and every permission question goes through
linuxlab.identity.policies.

Every function that changes a session takes the `actor` -- the account
making the change -- refuses with PermissionDenied when the actor is not
allowed, and writes the change and its ExamEvent in one transaction
(ADR-017 point 7).
"""

import csv
import hashlib
import io
import re
import uuid

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.attempts import end_due_attempts
from linuxlab.exam.conditions import ProtectionLevel, Purpose, check_conditions
from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamAttempt, ExamCandidate, ExamSession
from linuxlab.exam.review import paper_problem
from linuxlab.identity.models import RoleAssignment
from linuxlab.identity.policies import can, granting_roles
from linuxlab.identity.services import assign_role, create_learning_context

EXAM_SESSION_CONTEXT_KIND = "exam_session"

# The roles a person can hold in a session: teacher, invigilator, school
# leader (ADR-018 point 4).
SESSION_STAFF_ROLES = (
    RoleAssignment.Role.INSTRUCTOR,
    RoleAssignment.Role.EXAM_INVIGILATOR,
    RoleAssignment.Role.EXAM_SUPERVISOR,
)

_NAME_LIMIT = 255

# Roster file: CSV in UTF-8 with a header row. These columns and no other
# (ADR-018 point 1); the first two are required, a cell of the other two
# may be empty or the column left out.
_REQUIRED_COLUMNS = ("candidate_number", "display_name")
_OPTIONAL_COLUMNS = ("group_label", "external_ref")
_LIMITS = {"display_name": 200, "group_label": 100, "external_ref": 100}
# Letters, digits and hyphens; stored in upper case so "a-01" and "A-01"
# are one number.
_CANDIDATE_NUMBER = re.compile(r"[A-Z0-9-]{1,20}")


class SessionStateError(ValueError):
    """The session is not in a state that allows the change: for example
    its roster is frozen, or it is already closed."""


class RosterError(ValueError):
    """A roster file was refused; nothing from it was stored. `errors` is
    a list of (line number in the file, message), in file order."""

    def __init__(self, errors):
        self.errors = errors
        super().__init__(
            "the roster file was refused: "
            + "; ".join(f"line {line}: {message}" for line, message in errors)
        )


class PaperNotApproved(SessionStateError):
    """The session's paper is not one it may sit: it waits for approval,
    was returned, or was never reviewed when it had to be."""


def check_paper(exam_version, purpose):
    """PaperNotApproved unless a session of this purpose may sit the paper
    (requirement R05)."""
    problem = paper_problem(exam_version, purpose)
    if problem is not None:
        raise PaperNotApproved(problem)


def acting_role(actor, action, session):
    """The role(s) under which `actor` may do `action` on the session, as
    text for the event; PermissionDenied when there is none."""
    roles = granting_roles(actor, action, resource=session, context=session.context)
    if not roles:
        raise PermissionDenied(f"{action} is not allowed for this account on this session")
    return ",".join(roles)


def create_exam_session(
    *,
    exam_version,
    name,
    actor,
    purpose=Purpose.MOCK.value,
    protection_level=ProtectionLevel.SUPERVISED.value,
):
    """A session that will sit exactly `exam_version`, with its own
    context for staff roles and an empty roster.

    `actor` must be allowed to plan exams ("exam.plan") and becomes the
    session's teacher, the one who plans its roster and staff.
    PaperNotApproved when the paper waits for approval or was returned.

    `purpose` and `protection_level` are the conditions the session will
    be sat under (ADR-020 point 4). They are set here, once, and written
    to the first event of the session's log. SessionConditionsError when
    the software runs no session under that pair -- today, anything but
    a mock at the supervised level (ADR-020 point 5).
    """
    planning_roles = granting_roles(actor, "exam.plan")
    if not planning_roles:
        raise PermissionDenied("exam.plan is not allowed for this account")
    check_conditions(purpose, protection_level)
    check_paper(exam_version, purpose)
    if not isinstance(name, str):
        raise ValueError("session name must be text")  # noqa: TRY004
    name = name.strip()
    if not name:
        raise ValueError("session name must not be empty")
    if len(name) > _NAME_LIMIT:
        raise ValueError(f"session name is longer than {_NAME_LIMIT} characters")
    teacher = RoleAssignment.Role.INSTRUCTOR
    with transaction.atomic():
        context = create_learning_context(kind=EXAM_SESSION_CONTEXT_KIND, name=name)
        session = ExamSession.objects.create(
            exam_version=exam_version,
            name=name,
            context=context,
            purpose=purpose,
            protection_level=protection_level,
        )
        record_event(
            session,
            actor=actor,
            role=",".join(planning_roles),
            action="session.created",
            target=("session", session.public_id),
            details={
                "exam_public_id": str(exam_version.exam.public_id),
                "exam_version": exam_version.version,
                "purpose": session.purpose,
                "protection_level": session.protection_level,
            },
        )
        assign_role(account=actor, role=teacher, context=context)
        record_event(
            session,
            actor=actor,
            role=",".join(planning_roles),
            action="staff.assigned",
            target=("account", actor.public_id),
            details={"role": teacher.value},
        )
        return session


def _normalize_candidate_number(value):
    return value.strip().upper()


def _read_roster_text(data):
    if isinstance(data, bytes):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise RosterError([(1, "the file is not UTF-8 text")]) from None
    if isinstance(data, str):
        return data.removeprefix("﻿")
    raise RosterError([(1, "the roster must be CSV text")])


def _read_header(reader):
    header = next(reader, None)
    if header is None or not any(cell.strip() for cell in header):
        raise RosterError([(1, "the file is empty")])
    columns = [cell.strip() for cell in header]
    problems = []
    repeated = sorted({column for column in columns if columns.count(column) > 1})
    if repeated:
        problems.append(f"columns named more than once: {repeated}")
    unexpected = sorted(set(columns) - set(_REQUIRED_COLUMNS) - set(_OPTIONAL_COLUMNS))
    if unexpected:
        problems.append(
            f"unexpected columns {unexpected}; a roster holds only "
            f"{list(_REQUIRED_COLUMNS + _OPTIONAL_COLUMNS)}"
        )
    missing = [column for column in _REQUIRED_COLUMNS if column not in columns]
    if missing:
        problems.append(f"missing columns {missing}")
    if problems:
        raise RosterError([(1, problem) for problem in problems])
    return columns


def _clean_row(columns, cells):
    """(fields, None) for a good row, (None, message) for a bad one."""
    if len(cells) > len(columns):
        return None, f"too many cells: {len(cells)} for {len(columns)} columns"
    row = dict(zip(columns, (cell.strip() for cell in cells), strict=False))
    number = _normalize_candidate_number(row.get("candidate_number", ""))
    if not _CANDIDATE_NUMBER.fullmatch(number):
        return None, "candidate_number must be 1 to 20 letters, digits or hyphens"
    fields = {"candidate_number": number}
    for column, limit in _LIMITS.items():
        value = row.get(column, "")
        if len(value) > limit:
            return None, f"{column} is longer than {limit} characters"
        fields[column] = value
    if not fields["display_name"]:
        return None, "display_name must not be empty"
    return fields, None


def import_roster(session, data, *, actor):
    """Add the candidates of a roster file to the session. `data` is the
    file's content, as UTF-8 bytes or as text: CSV with the header
    candidate_number,display_name[,group_label][,external_ref].

    All or nothing: if any line is wrong, RosterError lists every problem
    with its line number and no candidate is stored. Returns the new
    candidates in file order. The event records how many candidates were
    added and the SHA-256 of the file, never a name or a number.
    """
    role = acting_role(actor, "exam.session.plan", session)
    text = _read_roster_text(data)
    file_sha256 = hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8"))
    reader = csv.reader(io.StringIO(text, newline=""))
    columns = _read_header(reader)

    rows = []
    errors = []
    seen = set()
    for cells in reader:
        if not any(cell.strip() for cell in cells):
            continue
        fields, problem = _clean_row(columns, cells)
        if problem is None and fields["candidate_number"] in seen:
            problem = f"candidate_number {fields['candidate_number']} appears more than once in the file"
        if problem is not None:
            errors.append((reader.line_num, problem))
            continue
        seen.add(fields["candidate_number"])
        rows.append((reader.line_num, fields))
    if not rows and not errors:
        errors.append((1, "the file names no candidates"))
    if errors:
        raise RosterError(errors)

    with transaction.atomic():
        # The session row is the mutex for its roster: two imports cannot
        # both pass the "already on the roster" check.
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if (
            locked_session.state != ExamSession.State.PLANNED
            or locked_session.codes_issued_at is not None
        ):
            raise SessionStateError(
                "the roster is frozen: access codes have been issued for this session"
            )
        existing = set(
            ExamCandidate.objects.filter(
                session=locked_session, candidate_number__in=seen
            ).values_list("candidate_number", flat=True)
        )
        errors = [
            (line, f"candidate_number {fields['candidate_number']} is already on this session's roster")
            for line, fields in rows
            if fields["candidate_number"] in existing
        ]
        if errors:
            raise RosterError(errors)
        candidates = ExamCandidate.objects.bulk_create(
            [ExamCandidate(session=locked_session, **fields) for _, fields in rows]
        )
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="roster.imported",
            target=("session", locked_session.public_id),
            details={"candidates": len(candidates), "file_sha256": file_sha256.hexdigest()},
        )
        return candidates


def get_exam_session(public_id):
    """The session with this public_id, or None -- also for anything that
    is not a UUID."""
    if public_id is None:
        return None
    try:
        public_id = uuid.UUID(str(public_id))
    except ValueError:
        return None
    return ExamSession.objects.filter(public_id=public_id).first()


def get_candidate(session, candidate_number):
    """The candidate with this number on this session's roster. Raises
    ExamCandidate.DoesNotExist for anyone who is not on it -- including a
    candidate of another session."""
    return ExamCandidate.objects.get(
        session=session, candidate_number=_normalize_candidate_number(candidate_number)
    )


def assign_session_staff(session, account, role, *, actor):
    """Give `account` a staff role -- teacher, invigilator or school
    leader -- in this session and in no other."""
    actor_role = acting_role(actor, "exam.session.plan", session)
    if role not in SESSION_STAFF_ROLES:
        raise ValueError(
            f"role must be one of {[staff_role.value for staff_role in SESSION_STAFF_ROLES]}"
        )
    with transaction.atomic():
        assignment = assign_role(account=account, role=role, context=session.context)
        record_event(
            session,
            actor=actor,
            role=actor_role,
            action="staff.assigned",
            target=("account", account.public_id),
            details={"role": RoleAssignment.Role(role).value},
        )
        return assignment


def session_allows(actor, action, session):
    """Whether `actor` may do `action` on this session (the action table
    is in linuxlab.identity.policies)."""
    return can(actor, action, resource=session, context=session.context)


def open_session(session, *, actor):
    """Open the session: from now until it is closed, its candidates can
    sign in (ADR-018 point 2). Releasing the paper is a separate, later
    step. A session is opened once, after its access codes are issued.

    SessionConditionsError when the session's stored purpose and
    protection level are not a pair a session is run under: a graded
    session is not opened at the supervised level (ADR-020 point 5)."""
    role = acting_role(actor, "exam.session.open", session)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state != ExamSession.State.PLANNED:
            raise SessionStateError(f"the session is {locked_session.state}, not planned")
        if locked_session.codes_issued_at is None:
            raise SessionStateError("the session has no access codes yet")
        check_conditions(locked_session.purpose, locked_session.protection_level)
        locked_session.state = ExamSession.State.OPEN
        locked_session.opened_at = timezone.now()
        locked_session.save(update_fields=["state", "opened_at"])
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="session.opened",
            target=("session", locked_session.public_id),
        )
        return locked_session


def close_session(session, *, actor):
    """Close an open session for good. From this moment no access code of
    the session works and nobody is signed in to it any more.

    A session is not closed over a candidate who still has time: it is
    refused while an attempt is in progress or paused. Attempts whose
    time is already up are ended first, in the same transaction."""
    role = acting_role(actor, "exam.session.close", session)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state != ExamSession.State.OPEN:
            raise SessionStateError(f"the session is {locked_session.state}, not open")
        now = timezone.now()
        in_progress = ExamAttempt.objects.filter(
            session=locked_session, state=ExamAttempt.State.IN_PROGRESS, deadline__gt=now
        ).count()
        if in_progress:
            raise SessionStateError(f"{in_progress} attempts of the session are still in progress")
        paused = ExamAttempt.objects.filter(
            session=locked_session, state=ExamAttempt.State.PAUSED
        ).count()
        if paused:
            raise SessionStateError(f"{paused} attempts of the session are paused")
        end_due_attempts(locked_session, now)
        locked_session.state = ExamSession.State.CLOSED
        locked_session.closed_at = now
        locked_session.save(update_fields=["state", "closed_at"])
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="session.closed",
            target=("session", locked_session.public_id),
        )
        return locked_session
