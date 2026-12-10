"""Staff of a session on a Node (Phase 2 backlog E10; ADR-018 point 4;
requirement R10).

A teacher, an invigilator or a school leader signs in on the Node with
an access code that belongs to one session, issued and stored exactly
like a candidate's: shown once, kept only as a hash, throttled against
guessing. No password of any account is used, copied or checked here
(invariant 14). Signing in gives no right by itself: what the person may
do is still asked of linuxlab.identity.policies for every action.

The code works from the moment it is issued until
LINUXLAB_EXAM_STAFF_ACCESS_DAYS_AFTER_CLOSE days after the session is
closed.
"""

import datetime

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.access import (
    REFUSED_INVALID,
    REFUSED_LOCKED,
    REFUSED_NOT_OPEN,
    SignInRefused,
    new_access_code,
)
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.models import ExamSession, ExamStaffAccess
from linuxlab.exam.sessions import acting_role
from linuxlab.identity.services import get_account, role_holders


def display_name(account):
    """How a staff member is named on the Node's pages: family name then
    given name, or the account's short name when neither is set."""
    return f"{account.last_name} {account.first_name}".strip() or account.get_username()


def _roles_in_session(session, account):
    for holder, roles in role_holders(session.context):
        if holder.pk == account.pk:
            return roles
    return []


def _window_is_open(session, now):
    if session.state != ExamSession.State.CLOSED:
        return True
    days = settings.LINUXLAB_EXAM_STAFF_ACCESS_DAYS_AFTER_CLOSE
    return now <= session.closed_at + datetime.timedelta(days=days)


def session_staff(session):
    """The staff of the session: [{"account", "name", "roles",
    "has_code"}], in a stable order. For the teacher's planning and for
    the sign-in page, which offers the people who have a code."""
    with_code = set(
        ExamStaffAccess.objects.filter(session=session).values_list("account_public_id", flat=True)
    )
    return [
        {
            "account": account,
            "name": display_name(account),
            "roles": roles,
            "has_code": account.public_id in with_code,
        }
        for account, roles in role_holders(session.context)
    ]


def issue_staff_code(session, account, *, actor):
    """A staff access code for `account` in this session, returned once
    in plain; only its hash is stored. A code issued before stops working
    and a sign-in lock is lifted. Done by the session's teacher, for a
    person who holds a role in the session."""
    role = acting_role(actor, "exam.session.plan", session)
    if not _roles_in_session(session, account):
        raise ValueError("the account holds no role in this session")
    code = new_access_code()
    with transaction.atomic():
        # The access row first, then the session row (taken by the event):
        # the order of a staff sign-in.
        ExamStaffAccess.objects.update_or_create(
            session=session,
            account_public_id=account.public_id,
            defaults={
                "access_code_hash": make_password(code),
                "failed_sign_ins": 0,
                "locked_until": None,
                "issued_at": timezone.now(),
            },
        )
        record_event(
            session,
            actor=actor,
            role=role,
            action="staff_code.issued",
            target=("account", account.public_id),
        )
    return code


def sign_in_staff(session, account_public_id, access_code, *, now=None):
    """Check a staff member's code for this session and return the
    account, or raise SignInRefused: "invalid" (the person and the code
    do not match -- which of the two is never said), "locked" (too many
    wrong codes) or "not_open" (the session's window is over). A success
    and a lock are written to the event log.

    The caller -- the staff sign-in page -- binds the account to its own
    server-side session, for this exam session only.
    """
    now = now if now is not None else timezone.now()
    code = access_code.strip().upper() if isinstance(access_code, str) else ""
    account = get_account(account_public_id)
    roles = _roles_in_session(session, account) if account is not None else []

    refusal = None
    with transaction.atomic():
        access = None
        if roles:
            access = (
                ExamStaffAccess.objects.select_for_update()
                .filter(session=session, account_public_id=account.public_id)
                .first()
            )
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if not _window_is_open(locked_session, now):
            refusal = REFUSED_NOT_OPEN
        elif access is None:
            # The same hashing work as for a real code.
            make_password(code)
            refusal = REFUSED_INVALID
        elif access.locked_until is not None and now < access.locked_until:
            refusal = REFUSED_LOCKED
        elif not check_password(code, access.access_code_hash):
            max_failures = settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES
            lock_seconds = settings.LINUXLAB_EXAM_SIGN_IN_LOCK_SECONDS
            access.failed_sign_ins += 1
            refusal = REFUSED_INVALID
            if access.failed_sign_ins >= max_failures:
                access.failed_sign_ins = 0
                access.locked_until = now + datetime.timedelta(seconds=lock_seconds)
                refusal = REFUSED_LOCKED
                record_event(
                    locked_session,
                    actor=SYSTEM_ACTOR,
                    action="staff.sign_in_locked",
                    target=("account", account.public_id),
                    details={"failures": max_failures, "lock_seconds": lock_seconds},
                )
            access.save(update_fields=["failed_sign_ins", "locked_until"])
        else:
            access.failed_sign_ins = 0
            access.locked_until = None
            access.save(update_fields=["failed_sign_ins", "locked_until"])
            record_event(
                locked_session,
                actor=account,
                role=",".join(roles),
                action="staff.signed_in",
                target=("account", account.public_id),
            )
    # Raised outside the transaction, so that a counted failure and a lock
    # stay written.
    if refusal is not None:
        raise SignInRefused(refusal)
    return account


def signed_in_staff(session, account_public_id, *, now=None):
    """The account a server-side session says is signed in as staff of
    this session, if that is still true: the account holds a role in the
    session and the session's window is open. None otherwise."""
    now = now if now is not None else timezone.now()
    account = get_account(account_public_id)
    if account is None or not _roles_in_session(session, account):
        return None
    if not _window_is_open(ExamSession.objects.get(pk=session.pk), now):
        return None
    return account
