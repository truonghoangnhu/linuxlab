"""Registered workstations (Phase 2 backlog E10; ADR-020 point 3).

Every machine a candidate sits at is registered on the Node beforehand
and given a label such as "M12". The machine keeps an opaque token in a
long-lived cookie; the Node keeps the token's hash. The label is what
the event log records for what happens at that machine, what "move to
another workstation" refers to, and what lets the check-in page refuse a
machine that was not prepared.

Registration identifies a machine. It proves nothing about the state of
that machine.
"""

import hashlib
import re
import secrets

from django.db import transaction
from django.utils import timezone

from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamWorkstation
from linuxlab.exam.sessions import acting_role

# The cookie a registered machine carries. Its value is the plain token.
WORKSTATION_COOKIE = "linuxlab_exam_workstation"

# Letters, digits and hyphens, stored in upper case: "M12", "PM2-07".
_LABEL = re.compile(r"[A-Z0-9-]{1,20}")


def token_hash(token):
    """SHA-256 of a workstation token, as stored. The token is 256 random
    bits, so a plain hash is enough and lets the Node find the machine by
    it."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean_label(label):
    label = label.strip().upper() if isinstance(label, str) else ""
    if not _LABEL.fullmatch(label):
        raise ValueError("a workstation label is 1 to 20 letters, digits or hyphens")
    return label


def register_workstation(session, label, *, actor):
    """Register the machine the staff member is sitting at under `label`
    and return (workstation, plain token). The caller -- the registration
    page -- puts the token in the machine's cookie; it exists in plain
    nowhere else.

    Done by the teacher or an invigilator of a session, and written to
    that session's event log. A label that is already taken moves to this
    machine: the machine that had it is no longer registered.
    """
    role = acting_role(actor, "exam.workstation.register", session)
    label = _clean_label(label)
    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        workstation, created = ExamWorkstation.objects.update_or_create(
            label=label,
            defaults={"token_hash": token_hash(token), "registered_at": timezone.now()},
        )
        record_event(
            session,
            actor=actor,
            role=role,
            action="workstation.registered",
            workstation=label,
            details={"label": label, "replaced": not created},
        )
    return workstation, token


def workstation_label(token):
    """The label of the registered machine that carries this token; ""
    for a machine that is not registered."""
    if not isinstance(token, str) or not token:
        return ""
    label = (
        ExamWorkstation.objects.filter(token_hash=token_hash(token))
        .values_list("label", flat=True)
        .first()
    )
    return label or ""
