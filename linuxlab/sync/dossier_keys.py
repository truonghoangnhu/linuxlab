"""The Ed25519 key a Node signs its session dossiers with (Phase 2
backlog E13; ADR-019 point 3; ADR-017 point 9; requirement R43).

Two sides, never on the same machine:

The Node keeps the PRIVATE half in a file at a fixed path, supplied by
the operator exactly like its exam encryption key (LinuxLab ships no
key-generation command; docs/operator/exam-dossier.md shows OpenSSL). It
is read only at the moment a manifest is signed, with the same
symlink-refusing reader as the other key files, and never leaves this
module: callers get a signature, the public key or its fingerprint --
never the key.

Central keeps the PUBLIC half against the Node's registration
(NodeSigningKey). An operator puts it there with
`manage.py manage_sync_node set-dossier-key` and compares the fingerprint
with the one the Node shows, out of band. A replaced key is retired, not
forgotten: known_node_signing_key() answers for retired keys too, so a
dossier signed before the change still verifies.

verify_dossier_signature() needs no key file and no database: it is the
check anyone holding a dossier and the Node's public key can make.
"""

import base64
import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from django.db import transaction
from django.utils import timezone

from .authentication import (
    NodeRegistrationError,
    get_active_node_registration,
    lock_registration_scope,
)
from .capabilities import can_receive_sync_events
from .models import (
    NODE_KEY_ACTIVE,
    NODE_KEY_RETIRED,
    NodeSigningKey,
    _insert_immutable_row,
    _write_immutable_row_fields,
)

SIGNATURE_ALGORITHM = "ed25519"

_PRIVATE_KEY_PATH = Path("/etc/linuxlab/keys/dossier-signing.key")
_PUBLIC_KEY_BYTES = 32
_SIGNATURE_BYTES = 64


class NodeSigningKeyError(ValueError):
    """Central: a Node's dossier signing key could not be registered."""


class NodeSigningKeyConfigurationError(Exception):
    """Node: the private key file is missing or is not what it must be."""


class DossierSignatureError(ValueError):
    """The signature does not verify against the bytes and the key."""


def _raw(public_key):
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def signing_key_fingerprint(public_key):
    """SHA-256 (hexadecimal) of the 32 raw bytes of an Ed25519 public
    key: what the Node shows, what Central stores and what a dossier
    names its signing key by."""
    return hashlib.sha256(public_key).hexdigest()


# --- Anyone: verifying ----------------------------------------------------------------------


def verify_dossier_signature(manifest_bytes, signature, public_key):
    """Raise DossierSignatureError unless `signature` is the Ed25519
    signature of exactly `manifest_bytes` under the raw 32-byte
    `public_key`. Says nothing about WHOSE key that is: the caller
    compares its fingerprint with one it trusts."""
    if (
        not isinstance(manifest_bytes, bytes)
        or not isinstance(signature, bytes)
        or not isinstance(public_key, bytes)
        or len(signature) != _SIGNATURE_BYTES
        or len(public_key) != _PUBLIC_KEY_BYTES
    ):
        raise DossierSignatureError("the signature or the key is malformed")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, manifest_bytes)
    except (InvalidSignature, ValueError):
        raise DossierSignatureError("the signature does not match the manifest") from None


# --- Central ------------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredNodeSigningKey:
    node_id: UUID
    fingerprint: str
    # The fingerprint of the key this one took the place of, if any.
    replaced_fingerprint: str | None
    # True when this very key was the Node's active key already.
    unchanged: bool


@dataclass(frozen=True)
class KnownNodeSigningKey:
    node_id: UUID
    fingerprint: str
    public_key: bytes
    # "active" or "retired".
    state: str


def _parse_public_key(public_key_pem):
    problem = "the file does not hold an Ed25519 public key in PEM form"
    if not isinstance(public_key_pem, bytes):
        raise NodeSigningKeyError(problem)
    try:
        public_key = load_pem_public_key(public_key_pem)
    except ValueError as exc:
        raise NodeSigningKeyError(problem) from exc
    if not isinstance(public_key, Ed25519PublicKey):
        raise NodeSigningKeyError(problem)
    return public_key


def signing_public_key_from_pem(public_key_pem):
    """The 32 raw bytes of an Ed25519 public key given in PEM, for
    verify_dossier_signature(). NodeSigningKeyError for anything else."""
    return _raw(_parse_public_key(public_key_pem))


def register_node_signing_key(node_id, public_key_pem):
    """Make `public_key_pem` the key this Node's dossiers are expected to
    be signed with from now on. The Node must hold an active
    registration. A different key retires the one before it, which stays
    known for the dossiers it signed; the same key again changes nothing.
    A key that was retired is not taken back: the Node gets a new one."""
    if not can_receive_sync_events():
        raise NodeSigningKeyError("Node keys are not registered on this deployment profile")
    public_key = _raw(_parse_public_key(public_key_pem))
    fingerprint = signing_key_fingerprint(public_key)
    if not isinstance(node_id, UUID):
        raise NodeSigningKeyError("node_id must be a UUID")

    with transaction.atomic():
        lock_registration_scope(node_id)
        try:
            get_active_node_registration(node_id)
        except NodeRegistrationError as exc:
            raise NodeSigningKeyError(f"no active registration for node {node_id}") from exc
        current = NodeSigningKey.objects.filter(node_id=node_id, state=NODE_KEY_ACTIVE).first()
        if current is not None and current.fingerprint == fingerprint:
            return RegisteredNodeSigningKey(node_id, fingerprint, None, unchanged=True)
        if NodeSigningKey.objects.filter(node_id=node_id, fingerprint=fingerprint).exists():
            raise NodeSigningKeyError(
                "this key was the Node's dossier signing key before and is retired; "
                "generate a new key on the Node"
            )
        if current is not None:
            _write_immutable_row_fields(current, state=NODE_KEY_RETIRED, retired_at=timezone.now())
        _insert_immutable_row(
            NodeSigningKey,
            node_id=node_id,
            public_key=base64.b64encode(public_key).decode("ascii"),
            fingerprint=fingerprint,
            state=NODE_KEY_ACTIVE,
        )
    return RegisteredNodeSigningKey(
        node_id,
        fingerprint,
        current.fingerprint if current is not None else None,
        unchanged=False,
    )


def known_node_signing_key(node_id, fingerprint):
    """The dossier signing key Central holds for this Node under this
    fingerprint -- active or retired -- or None. Whether the Node is
    still registered plays no part: its old dossiers stay verifiable."""
    if not isinstance(node_id, UUID) or not isinstance(fingerprint, str):
        return None
    row = NodeSigningKey.objects.filter(node_id=node_id, fingerprint=fingerprint).first()
    if row is None:
        return None
    return KnownNodeSigningKey(
        node_id=row.node_id,
        fingerprint=row.fingerprint,
        public_key=base64.b64decode(row.public_key),
        state=row.state,
    )


# --- Node ---------------------------------------------------------------------------------


def _read_private_key_bytes():
    """O_NOFOLLOW (a symlink at the path is refused, never followed) and
    O_NONBLOCK (a FIFO cannot block), then fstat() and read from that
    same descriptor: the reader of linuxlab.sync.exam_keys,
    linuxlab.publication.signing and linuxlab.sync.trust."""
    try:
        fd = os.open(str(_PRIVATE_KEY_PATH), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise NodeSigningKeyConfigurationError(
            f"cannot read the Node's dossier signing key at {_PRIVATE_KEY_PATH}: {exc.strerror}"
        ) from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NodeSigningKeyConfigurationError(
                f"the Node's dossier signing key at {_PRIVATE_KEY_PATH} is not a regular file"
            )
        handle = os.fdopen(fd, "rb")
        fd = None  # owned by `handle` from here
        with handle:
            return handle.read()
    except OSError as exc:
        raise NodeSigningKeyConfigurationError(
            f"cannot read the Node's dossier signing key at {_PRIVATE_KEY_PATH}: {exc.strerror}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def _load_private_key():
    pem_bytes = _read_private_key_bytes()
    problem = (
        f"the Node's dossier signing key at {_PRIVATE_KEY_PATH} is not an unencrypted "
        "Ed25519 private key in PEM PKCS#8 form"
    )
    if not pem_bytes:
        raise NodeSigningKeyConfigurationError(
            f"the Node's dossier signing key at {_PRIVATE_KEY_PATH} is empty"
        )
    try:
        private_key = load_pem_private_key(pem_bytes, password=None)
    except (ValueError, TypeError):
        # `from None`: the library's own message is not repeated.
        raise NodeSigningKeyConfigurationError(problem) from None
    if not isinstance(private_key, Ed25519PrivateKey):
        raise NodeSigningKeyConfigurationError(problem)
    return private_key


def node_signing_public_key_pem():
    """The public half of this Node's key, in the PEM form Central's
    `manage_sync_node set-dossier-key` takes."""
    return _load_private_key().public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )


def node_signing_key_fingerprint():
    return signing_key_fingerprint(_raw(_load_private_key().public_key()))


@dataclass(frozen=True)
class DossierSignature:
    algorithm: str
    # SHA-256 of `public_key`, in hex.
    key_fingerprint: str
    # The 32 raw bytes of the PUBLIC key that verifies `signature`.
    public_key: bytes = field(repr=False)
    signature: bytes = field(repr=False)


def sign_dossier_manifest(manifest_bytes):
    """Sign exactly these bytes with this Node's dossier signing key, read
    from its fixed path now."""
    if not isinstance(manifest_bytes, bytes):
        raise TypeError("only bytes are signed")
    private_key = _load_private_key()
    public_key = _raw(private_key.public_key())
    return DossierSignature(
        algorithm=SIGNATURE_ALGORITHM,
        key_fingerprint=signing_key_fingerprint(public_key),
        public_key=public_key,
        signature=private_key.sign(manifest_bytes),
    )
