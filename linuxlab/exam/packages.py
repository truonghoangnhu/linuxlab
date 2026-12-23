"""Exam packages on a Node: imported, kept locked, unlocked once (Phase 2
backlog E11; ADR-019 points 1, 4 and 8; requirements R07, R17).

    store_exam_package()    a package that was VERIFIED and is for this
                            Node is kept, still encrypted. Nothing of its
                            session exists on the Node yet.
    unlock_exam_package()   someone typed the session unlock code. Two
                            locks: not before the time the manifest
                            states (a rule, by the Node's clock), and the
                            code together with the Node's private key
                            (cryptography). Then the session is
                            installed, in the same transaction.

No key is handled here. The package is opened by linuxlab.sync.exam_keys,
which holds the Node's private key and verifies the stored bytes against
Central's key once more; this module passes on the code a person typed
and never keeps it.

The record (ADR-019 point 8). A locked package has no session on the
Node, so no session log to write to. Every attempt and its outcome is
kept in ExamPackageUnlockAttempt; when the package is unlocked, the
import and every attempt are written, in order, as the first events of
the new session's log.
"""

import hashlib
import json

from django.db import models, transaction
from django.utils import timezone

from linuxlab.exam.events import SYSTEM_ACTOR, record_event
from linuxlab.exam.installing import InstallError, install_session
from linuxlab.exam.models import ExamPackageImport, ExamPackageUnlockAttempt, ExamSession
from linuxlab.publication.exam_package import ExamPackageUnlockError
from linuxlab.publication.package import PackageVerificationError
from linuxlab.sync.exam_keys import NodeKeyConfigurationError, open_exam_package_on_this_node
from linuxlab.sync.trust import PackageTrustConfigurationError

State = ExamPackageImport.State

# Import refusals.
REFUSED_OTHER_NODE = "other_node"
REFUSED_OTHER_NODE_KEY = "other_node_key"
REFUSED_SESSION_INSTALLED = "session_installed"

# Unlock refusals; the reasons of ExamPackageUnlockError are passed on as
# they are ("malformed_code", "wrong_node_key", "wrong_code",
# "payload_mismatch").
REFUSED_NOT_LOCKED = "not_locked"
REFUSED_TOO_EARLY = "too_early"
REFUSED_INVALID_PACKAGE = "invalid_package"
REFUSED_CONFIGURATION = "configuration"
REFUSED_INSTALL_FAILED = "install_failed"

OUTCOME_UNLOCKED = "unlocked"


class PackageRefused(Exception):
    """The package was not stored. `reason` is one of the import
    refusals above."""

    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


class UnlockRefused(Exception):
    """The package was not unlocked and nothing was installed. `reason`
    says why; `unlock_not_before` is set when it was too early."""

    def __init__(self, reason, message, *, unlock_not_before=None):
        self.reason = reason
        self.unlock_not_before = unlock_not_before
        super().__init__(message)


def _now():
    return timezone.now()


def store_exam_package(verified, *, node_id, node_key_fingerprint):
    """Keep a verified exam package on this Node, locked, and return its
    ExamPackageImport.

    `verified` is what linuxlab.publication.exam_package
    .verify_exam_package() returned; `node_id` and `node_key_fingerprint`
    are this Node's identity and the fingerprint of its exam encryption
    key. A package built for another Node, or for a key this Node does
    not hold, is refused here -- it could never be unlocked.

    The same package again changes nothing. A newer package of a session
    that is still locked takes the place of the older one. Once a session
    is installed, no further package of it is accepted.
    """
    manifest = verified.manifest
    if manifest.target_node_id != node_id:
        raise PackageRefused(REFUSED_OTHER_NODE, "the package was built for another Node")
    if manifest.encryption.recipient_key_sha256 != node_key_fingerprint:
        raise PackageRefused(
            REFUSED_OTHER_NODE_KEY, "the package was built for another key than this Node holds"
        )
    package_bytes = bytes(verified.package_bytes)
    with transaction.atomic():
        existing = ExamPackageImport.objects.filter(package_uuid=manifest.package_uuid).first()
        if existing is not None:
            return existing
        if ExamSession.objects.filter(public_id=manifest.exam_session_public_id).exists():
            raise PackageRefused(
                REFUSED_SESSION_INSTALLED, "the session of this package is already installed"
            )
        ExamPackageImport.objects.select_for_update().filter(
            exam_session_public_id=manifest.exam_session_public_id, state=State.LOCKED
        ).update(state=State.SUPERSEDED)
        return ExamPackageImport.objects.create(
            package_uuid=manifest.package_uuid,
            exam_session_public_id=manifest.exam_session_public_id,
            target_node_id=manifest.target_node_id,
            unlock_not_before=manifest.unlock_not_before,
            recipient_key_sha256=manifest.encryption.recipient_key_sha256,
            package_bytes=package_bytes,
            package_sha256=hashlib.sha256(package_bytes).hexdigest(),
            state=State.LOCKED,
            imported_at=_now(),
        )


def locked_packages():
    """The packages waiting for their unlock code, earliest first."""
    return list(
        ExamPackageImport.objects.filter(state=State.LOCKED).order_by("unlock_not_before", "pk")
    )


def _record_attempt(package, at, outcome, workstation):
    attempt = ExamPackageUnlockAttempt(
        package=package, attempted_at=at, outcome=outcome, workstation=workstation
    )
    # ExamPackageUnlockAttempt.save() rejects every ordinary write; this
    # is the one controlled insertion (the ExamEvent pattern).
    models.Model.save_base(attempt, force_insert=True)


def _too_early(not_before):
    return UnlockRefused(
        REFUSED_TOO_EARLY, "the package is not to be unlocked yet", unlock_not_before=not_before
    )


def _open_and_install(locked, unlock_code, now):
    """(session, counts), or the UnlockRefused that says why not."""
    if now < locked.unlock_not_before:
        return _too_early(locked.unlock_not_before)
    try:
        opened = open_exam_package_on_this_node(bytes(locked.package_bytes), unlock_code)
    except ExamPackageUnlockError as exc:
        return UnlockRefused(exc.reason, str(exc))
    except PackageVerificationError:
        return UnlockRefused(
            REFUSED_INVALID_PACKAGE, "the stored package is no longer what Central signed"
        )
    except (NodeKeyConfigurationError, PackageTrustConfigurationError) as exc:
        return UnlockRefused(REFUSED_CONFIGURATION, str(exc))

    manifest = opened.manifest
    if (
        manifest.package_uuid != locked.package_uuid
        or manifest.exam_session_public_id != locked.exam_session_public_id
        or manifest.target_node_id != locked.target_node_id
    ):
        return UnlockRefused(REFUSED_INVALID_PACKAGE, "the stored package is not the one imported")
    # The time the SIGNED manifest states, whatever the row says.
    if now < manifest.unlock_not_before:
        return _too_early(manifest.unlock_not_before)

    try:
        payload = json.loads(opened.payload_bytes)
        return install_session(
            payload,
            session_public_id=manifest.exam_session_public_id,
            node_id=manifest.target_node_id,
            now=now,
        )
    except (InstallError, ValueError) as exc:
        return UnlockRefused(REFUSED_INSTALL_FAILED, str(exc))


def _write_the_record(session, unlocked, counts, workstation):
    """The import and every unlock attempt of the session's packages --
    the one that was opened and any it took the place of -- as the first
    events of the session's log."""
    target = ("session", session.public_id)
    packages = ExamPackageImport.objects.filter(
        exam_session_public_id=session.public_id
    ).order_by("imported_at", "pk")
    for package in packages:
        record_event(
            session,
            actor=SYSTEM_ACTOR,
            action="package.imported",
            target=target,
            details={
                "package_uuid": str(package.package_uuid),
                "package_sha256": package.package_sha256,
                "imported_at": package.imported_at.isoformat(),
            },
        )
        refusals = ExamPackageUnlockAttempt.objects.filter(package=package).exclude(
            outcome=OUTCOME_UNLOCKED
        )
        for attempt in refusals.order_by("pk"):
            record_event(
                session,
                actor=SYSTEM_ACTOR,
                action="package.unlock_refused",
                target=target,
                workstation=attempt.workstation,
                details={
                    "package_uuid": str(package.package_uuid),
                    "reason": attempt.outcome,
                    "attempted_at": attempt.attempted_at.isoformat(),
                },
            )
    record_event(
        session,
        actor=SYSTEM_ACTOR,
        action="package.unlocked",
        target=target,
        workstation=workstation,
        details={
            "package_uuid": str(unlocked.package_uuid),
            "unlock_not_before": unlocked.unlock_not_before.isoformat(),
            **counts,
            # ADR-020 point 4: on the Node the session's log begins with
            # its package, and so does the record of its conditions.
            "purpose": session.purpose,
            "protection_level": session.protection_level,
        },
    )


def unlock_exam_package(package, unlock_code, *, workstation="", now=None):
    """Unlock `package` with the code a person typed and install its
    session; return the ExamSession.

    UnlockRefused when it is too early, the code is not the code, the
    package is no longer what Central signed, a key file of the Node is
    missing, or the payload cannot be installed. Every refusal of a
    locked package is recorded with its reason and the workstation it
    came from; the code itself is recorded nowhere. Nothing is installed
    unless everything is.
    """
    now = now or _now()
    refused = None
    with transaction.atomic():
        locked = ExamPackageImport.objects.select_for_update().get(pk=package.pk)
        if locked.state != State.LOCKED:
            raise UnlockRefused(REFUSED_NOT_LOCKED, f"the package is {locked.state}, not locked")
        outcome = _open_and_install(locked, unlock_code, now)
        if isinstance(outcome, UnlockRefused):
            refused = outcome
            _record_attempt(locked, now, refused.reason, workstation)
        else:
            session, counts = outcome
            locked.state = State.UNLOCKED
            locked.unlocked_at = now
            locked.save(update_fields=["state", "unlocked_at"])
            _record_attempt(locked, now, OUTCOME_UNLOCKED, workstation)
            _write_the_record(session, locked, counts, workstation)
    if refused is not None:
        raise refused
    return session
