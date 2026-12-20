"""The X25519 key an exam package is encrypted for (ADR-019 point 3;
requirements R17, R41).

Two sides, never on the same machine:

Central keeps the PUBLIC half against the Node's registration
(NodeEncryptionKey). An operator puts it there with
`manage.py manage_sync_node set-exam-key` and compares the fingerprint
with the one the Node shows, out of band. The package builder asks for it
with get_node_encryption_key().

The Node keeps the PRIVATE half in a file at a fixed path, supplied by
the operator exactly like Central's signing key (LinuxLab ships no
key-generation command; docs/operator/configuration.md shows OpenSSL).
It is read only at the moment it is used, with the same symlink-refusing
reader as the other key files, and never leaves this module: callers get
the public key, its fingerprint, or an opened package -- never the key.
"""

import base64
import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from django.db import transaction
from django.utils import timezone

from linuxlab.publication.exam_package import (
    ExamPackageManifest,
    open_exam_package,
    verify_exam_package,
)

from .authentication import (
    NodeRegistrationError,
    get_active_node_registration,
    lock_registration_scope,
)
from .capabilities import can_receive_sync_events
from .models import (
    NODE_KEY_ACTIVE,
    NODE_KEY_RETIRED,
    NodeEncryptionKey,
    _insert_immutable_row,
    _write_immutable_row_fields,
)
from .trust import load_package_trusted_public_key

_PRIVATE_KEY_PATH = Path("/etc/linuxlab/keys/exam-encryption.key")


class NodeKeyError(ValueError):
    """Central: a Node's exam encryption key could not be registered or
    is not available."""


class NodeKeyConfigurationError(Exception):
    """Node: the private key file is missing or is not what it must be."""


def _raw(public_key):
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def _fingerprint(public_key):
    return hashlib.sha256(_raw(public_key)).hexdigest()


# --- Central ------------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredNodeKey:
    node_id: UUID
    fingerprint: str
    # The fingerprint of the key this one took the place of, if any.
    replaced_fingerprint: str | None
    # True when this very key was the Node's active key already.
    unchanged: bool


def _require_node(node_id):
    if not isinstance(node_id, UUID):
        raise NodeKeyError("node_id must be a UUID")
    try:
        get_active_node_registration(node_id)
    except NodeRegistrationError as exc:
        raise NodeKeyError(f"no active registration for node {node_id}") from exc


def _parse_public_key(public_key_pem):
    problem = "the file does not hold an X25519 public key in PEM form"
    if not isinstance(public_key_pem, bytes):
        raise NodeKeyError(problem)
    try:
        public_key = load_pem_public_key(public_key_pem)
    except ValueError as exc:
        raise NodeKeyError(problem) from exc
    if not isinstance(public_key, X25519PublicKey):
        raise NodeKeyError(problem)
    return public_key


def register_node_encryption_key(node_id, public_key_pem):
    """Make `public_key_pem` the key exam packages for this Node are
    encrypted to. The Node must hold an active registration. A different
    key retires the one before it; the same key again changes nothing.

    Packages already built for a retired key stay readable only while
    the Node still holds the old private key (ADR-019 point 3).
    """
    if not can_receive_sync_events():
        raise NodeKeyError("Node keys are not registered on this deployment profile")
    public_key = _parse_public_key(public_key_pem)
    fingerprint = _fingerprint(public_key)

    if not isinstance(node_id, UUID):
        raise NodeKeyError("node_id must be a UUID")

    with transaction.atomic():
        lock_registration_scope(node_id)
        _require_node(node_id)
        current = NodeEncryptionKey.objects.filter(node_id=node_id, state=NODE_KEY_ACTIVE).first()
        if current is not None and current.fingerprint == fingerprint:
            return RegisteredNodeKey(node_id, fingerprint, None, unchanged=True)
        if current is not None:
            _write_immutable_row_fields(current, state=NODE_KEY_RETIRED, retired_at=timezone.now())
        _insert_immutable_row(
            NodeEncryptionKey,
            node_id=node_id,
            public_key=base64.b64encode(_raw(public_key)).decode("ascii"),
            fingerprint=fingerprint,
            state=NODE_KEY_ACTIVE,
        )
    return RegisteredNodeKey(
        node_id,
        fingerprint,
        current.fingerprint if current is not None else None,
        unchanged=False,
    )


def get_node_encryption_key(node_id):
    """The X25519 public key exam packages for this Node are encrypted
    to. NodeKeyError when the Node has no active registration or no key."""
    _require_node(node_id)
    row = NodeEncryptionKey.objects.filter(node_id=node_id, state=NODE_KEY_ACTIVE).first()
    if row is None:
        raise NodeKeyError(f"node {node_id} has no exam encryption key registered")
    return X25519PublicKey.from_public_bytes(base64.b64decode(row.public_key))


# --- Node ---------------------------------------------------------------------------------


def _read_private_key_bytes():
    """O_NOFOLLOW (a symlink at the path is refused, never followed) and
    O_NONBLOCK (a FIFO cannot block), then fstat() and read from that
    same descriptor: the reader of linuxlab.publication.signing and
    linuxlab.sync.trust."""
    try:
        fd = os.open(str(_PRIVATE_KEY_PATH), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise NodeKeyConfigurationError(
            f"cannot read the Node's exam encryption key at {_PRIVATE_KEY_PATH}: {exc.strerror}"
        ) from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NodeKeyConfigurationError(
                f"the Node's exam encryption key at {_PRIVATE_KEY_PATH} is not a regular file"
            )
        handle = os.fdopen(fd, "rb")
        fd = None  # owned by `handle` from here
        with handle:
            return handle.read()
    except OSError as exc:
        raise NodeKeyConfigurationError(
            f"cannot read the Node's exam encryption key at {_PRIVATE_KEY_PATH}: {exc.strerror}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def load_node_encryption_private_key():
    """This Node's X25519 private key, read from its fixed path now. For
    this module and for no caller outside it: use the functions below."""
    pem_bytes = _read_private_key_bytes()
    problem = (
        f"the Node's exam encryption key at {_PRIVATE_KEY_PATH} is not an unencrypted "
        "X25519 private key in PEM PKCS#8 form"
    )
    if not pem_bytes:
        raise NodeKeyConfigurationError(
            f"the Node's exam encryption key at {_PRIVATE_KEY_PATH} is empty"
        )
    try:
        private_key = load_pem_private_key(pem_bytes, password=None)
    except (ValueError, TypeError):
        # `from None`: the library's own message is not repeated.
        raise NodeKeyConfigurationError(problem) from None
    if not isinstance(private_key, X25519PrivateKey):
        raise NodeKeyConfigurationError(problem)
    return private_key


def node_encryption_public_key_pem():
    """The public half of this Node's key, in the PEM form Central's
    `manage_sync_node set-exam-key` takes."""
    return load_node_encryption_private_key().public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )


def node_encryption_key_fingerprint():
    return _fingerprint(load_node_encryption_private_key().public_key())


@dataclass(frozen=True)
class OpenedExamPackage:
    manifest: ExamPackageManifest
    payload_bytes: bytes


def open_exam_package_on_this_node(package_bytes, unlock_code):
    """Verify `package_bytes` against this Node's trust anchor, then open
    it with this Node's private key and the code a person typed.

    Raises PackageVerificationError when the package is not Central's,
    ExamPackageUnlockError (with its `reason`) when it does not open, and
    the configuration errors of the two key files. The time lock is the
    caller's to apply, before calling this.
    """
    verified = verify_exam_package(package_bytes, load_package_trusted_public_key())
    payload_bytes = open_exam_package(
        verified,
        node_private_key=load_node_encryption_private_key(),
        unlock_code=unlock_code,
    )
    return OpenedExamPackage(manifest=verified.manifest, payload_bytes=payload_bytes)
