"""Candidate credentials and sign-in (Phase 2 backlog E5; ADR-018 point 2;
requirement R11).

A candidate's credential is the exam number plus an access code that
belongs to one session. Only the code's hash is stored. It works while
that session is open and at no other time; in another session it is just
a wrong code.

A candidate is signed in on one client at a time (backlog E10; ADR-018
point 3; requirement R23). A sign-in draws the client's identifier; while
it stands, a second sign-in is refused, right code or not. Going on at
another machine takes the invigilator's word
(linuxlab.exam.invigilation.allow_move), after which the candidate signs
in once more and the client that was left is refused.

In a session at the kiosk level the machine comes first (backlog E19;
ADR-020 points 4 and 6): without a valid kiosk credential of its own it
signs nobody in and gets no answer about a code, and a client whose
machine stops meeting the level is refused from then on. What was saved
before stays saved.
"""

import datetime
import secrets
import uuid

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.attempts import ensure_attempt
from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.kiosk import KioskRefused, credential_evidence, session_problem
from linuxlab.exam.models import ExamCandidate, ExamSession
from linuxlab.exam.sessions import SessionStateError, acting_role
from linuxlab.exam.signals import contact_made

# 8 characters from an alphabet without look-alikes (no I, L, O, 0, 1).
ACCESS_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ACCESS_CODE_LENGTH = 8

REFUSED_NOT_OPEN = "not_open"
REFUSED_INVALID = "invalid"
REFUSED_LOCKED = "locked"
REFUSED_ALREADY_SIGNED_IN = "already_signed_in"

_REASON_LIMIT = 1000


class SignInRefused(Exception):
    """A sign-in was refused. `reason` is "not_open" (the session is not
    open), "invalid" (the number and the code do not match -- which of the
    two is never said), "locked" (too many wrong codes; try later or ask
    the invigilator) or "already_signed_in" (the number and the code are
    right, but the candidate is signed in on another client; the
    invigilator has to allow the move)."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


class ClientRevoked(Exception):
    """A request came from a client the candidate is no longer signed in
    on: the invigilator allowed a move to another machine after it."""


def new_access_code():
    """A fresh access code -- for a candidate here, for a staff member in
    linuxlab.exam.staff."""
    return "".join(secrets.choice(ACCESS_CODE_ALPHABET) for _ in range(ACCESS_CODE_LENGTH))


def issue_access_codes(session, *, actor):
    """Generate an access code for every candidate on the roster and
    return [(candidate, plain code), ...] in exam-number order, for
    printing the slips. This is the only time the plain codes exist: only
    their hashes are stored, and the event records only how many.

    Done once per session, by its teacher, while it is planned. From this
    moment the roster is frozen.
    """
    role = acting_role(actor, "exam.session.plan", session)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state != ExamSession.State.PLANNED:
            raise SessionStateError(f"the session is {locked_session.state}, not planned")
        if locked_session.codes_issued_at is not None:
            raise SessionStateError("access codes have already been issued for this session")
        candidates = list(
            ExamCandidate.objects.filter(session=locked_session).order_by("candidate_number")
        )
        if not candidates:
            raise SessionStateError("the roster is empty")
        issued = []
        for candidate in candidates:
            code = new_access_code()
            candidate.access_code_hash = make_password(code)
            issued.append((candidate, code))
        ExamCandidate.objects.bulk_update(candidates, ["access_code_hash"])
        locked_session.codes_issued_at = timezone.now()
        locked_session.save(update_fields=["codes_issued_at"])
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="access_codes.issued",
            target=("session", locked_session.public_id),
            details={"candidates": len(candidates)},
        )
        return issued


def reissue_access_code(session, candidate, *, actor, reason):
    """A new access code for one candidate -- a lost slip -- returned once.
    The old code stops working and a sign-in lock is lifted. Done by the
    session's invigilator, with a reason, before the session is closed."""
    role = acting_role(actor, "exam.candidate.reissue_code", session)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a reason is required to reissue an access code")
    reason = reason.strip()
    if len(reason) > _REASON_LIMIT:
        raise ValueError(f"the reason is longer than {_REASON_LIMIT} characters")
    if candidate.session_id != session.pk:
        raise ValueError("the candidate belongs to another session")
    # Checked before any row is locked: issuing the codes locks the session
    # and then its candidates, the other way round from below.
    if ExamSession.objects.get(pk=session.pk).codes_issued_at is None:
        raise SessionStateError("the session has no access codes yet")
    with transaction.atomic():
        # Candidate first, then session: the same order as a sign-in, so a
        # candidate trying the old code at this moment cannot deadlock it.
        locked_candidate = ExamCandidate.objects.select_for_update().get(pk=candidate.pk)
        locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
        if locked_session.state == ExamSession.State.CLOSED:
            raise SessionStateError("the session is closed")
        code = new_access_code()
        locked_candidate.access_code_hash = make_password(code)
        locked_candidate.failed_sign_ins = 0
        locked_candidate.locked_until = None
        locked_candidate.save(update_fields=["access_code_hash", "failed_sign_ins", "locked_until"])
        record_event(
            locked_session,
            actor=actor,
            role=role,
            action="access_code.reissued",
            target=("candidate", locked_candidate.public_id),
            reason=reason,
        )
        return code


def _text(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _is_open(session):
    state = ExamSession.objects.filter(pk=session.pk).values_list("state", flat=True).first()
    return state == ExamSession.State.OPEN


def _require_kiosk(session, workstation, kiosk, *, asked_for, target, noted):
    """KioskRefused unless the machine meets the session's level. Each
    refusal is written to the event log, with what kind of problem it is,
    unless the caller has `noted` this very reason already."""
    reason = session_problem(session, workstation, kiosk)
    if not reason:
        return
    refused = KioskRefused(reason)
    if reason != noted:
        record_event(
            session,
            actor=SYSTEM_ACTOR,
            action="kiosk.refused",
            target=target,
            workstation=workstation,
            details={"request": asked_for, "reason": reason, "category": refused.category},
        )
    raise refused


def sign_in_candidate(
    session, candidate_number, access_code, *, workstation="", kiosk=None, noted=""
):
    """Check a candidate's credential for this session and return the
    candidate, or raise SignInRefused. A success is written to the event
    log, and so is the moment a candidate gets locked. The first success
    also creates the candidate's attempt (linuxlab.exam.attempts).

    A success makes the caller the candidate's one client: the returned
    candidate carries a fresh `active_client`. The caller -- the check-in
    page -- keeps it with the candidate in its own server-side session and
    shows both to signed_in_candidate() on every later request; nothing
    here knows about browsers. While a client stands, the right code is
    refused as "already_signed_in" and the refusal is recorded.

    `kiosk` is what the request proved about the machine's kiosk
    credential (linuxlab.exam.kiosk.Presented). A session at the kiosk
    level refuses a machine without a valid one -- KioskRefused, recorded
    unless `noted` is that reason -- before it looks at the number or the
    code. A supervised session does not look at it.
    """
    number = _text(candidate_number)
    code = _text(access_code)
    if not _is_open(session):
        raise SignInRefused(REFUSED_NOT_OPEN)
    _require_kiosk(
        session,
        workstation,
        kiosk,
        asked_for="sign_in",
        target=("session", session.public_id),
        noted=noted,
    )

    refusal = None
    with transaction.atomic():
        candidate = (
            ExamCandidate.objects.select_for_update()
            .filter(session=session, candidate_number=number)
            .first()
        )
        now = timezone.now()
        if candidate is None:
            # Spend the same hashing work as for a real candidate, so the
            # answer does not come back faster for an unknown number.
            make_password(code)
            refusal = REFUSED_INVALID
        elif candidate.locked_until is not None and now < candidate.locked_until:
            refusal = REFUSED_LOCKED
        elif not candidate.access_code_hash or not check_password(code, candidate.access_code_hash):
            max_failures = settings.LINUXLAB_EXAM_SIGN_IN_MAX_FAILURES
            lock_seconds = settings.LINUXLAB_EXAM_SIGN_IN_LOCK_SECONDS
            candidate.failed_sign_ins += 1
            refusal = REFUSED_INVALID
            if candidate.failed_sign_ins >= max_failures:
                candidate.failed_sign_ins = 0
                candidate.locked_until = now + datetime.timedelta(seconds=lock_seconds)
                refusal = REFUSED_LOCKED
                record_event(
                    session,
                    actor=SYSTEM_ACTOR,
                    action="candidate.sign_in_locked",
                    target=("candidate", candidate.public_id),
                    workstation=workstation,
                    details={"failures": max_failures, "lock_seconds": lock_seconds},
                )
            candidate.save(update_fields=["failed_sign_ins", "locked_until"])
        else:
            # The session may have been closed while the code was being
            # checked: look again, this time holding the session row.
            locked_session = ExamSession.objects.select_for_update().get(pk=session.pk)
            if locked_session.state != ExamSession.State.OPEN:
                refusal = REFUSED_NOT_OPEN
            elif candidate.active_client is not None:
                # Said only to someone who knows the code. Who is at the
                # second machine the Node cannot tell: it notes the fact.
                refusal = REFUSED_ALREADY_SIGNED_IN
                record_event(
                    locked_session,
                    actor=SYSTEM_ACTOR,
                    action="candidate.second_sign_in_refused",
                    target=("candidate", candidate.public_id),
                    workstation=workstation,
                )
            else:
                candidate.failed_sign_ins = 0
                candidate.locked_until = None
                candidate.active_client = uuid.uuid4()
                candidate.workstation = workstation
                record_event(
                    locked_session,
                    actor=candidate,
                    action="candidate.signed_in",
                    target=("candidate", candidate.public_id),
                    workstation=workstation,
                    details=credential_evidence(session, kiosk),
                )
                changed = contact_made(locked_session, candidate, now)
                candidate.save(
                    update_fields=[
                        "failed_sign_ins",
                        "locked_until",
                        "active_client",
                        "workstation",
                        *changed,
                    ]
                )
                # The candidate's one attempt, with its own variant, exists
                # from the first sign-in; a later one resumes it (E6).
                ensure_attempt(locked_session, candidate)
    # Raised outside the transaction, so that a counted failure and a lock
    # stay written.
    if refusal is not None:
        raise SignInRefused(refusal)
    return candidate


def revoke_client(locked_candidate):
    """Take the candidate's client away, so that the candidate can sign in
    once more -- elsewhere -- and the client that was left is refused.
    Called by the invigilator's move, with the candidate row locked."""
    locked_candidate.active_client = None
    locked_candidate.save(update_fields=["active_client"])


def _same_client(candidate, client_id):
    if candidate.active_client is None or client_id is None:
        return False
    try:
        return uuid.UUID(str(client_id)) == candidate.active_client
    except ValueError:
        return False


def signed_in_candidate(
    session,
    candidate_public_id,
    client_id,
    *,
    workstation="",
    asked_for="page",
    kiosk=None,
    noted="",
):
    """The candidate a server-side session says is signed in, if that is
    still true: the candidate is on this session's roster, the session is
    open, and `client_id` is the client the candidate is signed in on.

    None when nobody is signed in -- a sign-in dies with its session. A
    request from a client that is not the candidate's any more is refused
    and recorded (ADR-018 point 3), with the label of the workstation it
    came from and what it asked for -- a "page", or to do something to the
    attempt: ClientRevoked. Every call records; not asking again for a
    page that only repeats itself is up to the caller.

    In a session at the kiosk level the machine has to meet the level on
    every request, as at the sign-in: KioskRefused otherwise, recorded
    unless `noted` is that reason. The attempt itself is not touched.
    """
    if candidate_public_id is None or not _is_open(session):
        return None
    candidate = ExamCandidate.objects.filter(session=session, public_id=candidate_public_id).first()
    if candidate is None:
        return None
    if not _same_client(candidate, client_id):
        record_event(
            session,
            actor=SYSTEM_ACTOR,
            action="client.revoked_request_refused",
            target=("candidate", candidate.public_id),
            workstation=workstation,
            details={"request": asked_for},
        )
        raise ClientRevoked
    _require_kiosk(
        session,
        workstation,
        kiosk,
        asked_for=asked_for,
        target=("candidate", candidate.public_id),
        noted=noted,
    )
    return candidate
