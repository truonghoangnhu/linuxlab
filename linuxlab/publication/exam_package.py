"""Exam packages: signed like a learning package, and encrypted for one
Node and one session unlock code (ADR-019 points 1, 2, 4 and 5;
requirements R07, R17, R41).

An exam package is a `.llpkg` archive with exactly three members:

    manifest.json   -- public and minimal: which session, which Node, not
                       before when, and what is needed to unwrap the
                       content key. No question, no name, no hash of a
                       credential.
    payload.enc     -- the payload linuxlab.exam handed over, as canonical
                       JSON, encrypted (linuxlab.publication.exam_crypto)
    signature.bin   -- Central's Ed25519 package-signing key over the
                       manifest bytes and the ciphertext

Three steps, kept apart on purpose:

    build_exam_package()   Central. Returns the archive and the unlock
                           code, which exists in plain only in that
                           return value: it is not in the file and is
                           stored nowhere by this module.
    verify_exam_package()  Node, on import. Structure, then signature,
                           then the manifest. Needs no secret and decrypts
                           nothing.
    open_exam_package()    Node, at the session. Takes only what
                           verify_exam_package() returned, the Node's
                           private key and the code a person typed.

The manifest bytes are the associated data of the payload cipher, so the
manifest holds no hash of the ciphertext -- that would be circular. The
signature covers both members, and the cipher binds the payload to its
manifest a second time.

The time lock (`unlock_not_before`) is carried and signed here and
ENFORCED by the Node's unlock action, which also writes the ExamEvent
(ADR-019 points 4 and 8): a rule of the software, by the Node's clock,
not cryptography.

This module does not know what is in a payload. linuxlab.exam decides
that (linuxlab.exam.packaging) and never touches a key; this module
never reads an exam table.
"""

import base64
import binascii
import json
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from django.utils import timezone

from linuxlab.publication import exam_crypto
from linuxlab.publication.package import (
    MANIFEST_MEMBER,
    SIGNATURE_MEMBER,
    PackageVerificationError,
    _read_exact_members,
)
from linuxlab.publication.signing import SIGNATURE_ALGORITHM, sign_bytes, verify_signature
from linuxlab.publication.snapshots import canonical_json_bytes

EXAM_PACKAGE_SCHEMA_VERSION = 1
EXAM_PACKAGE_TYPE = "exam"
EXAM_PAYLOAD_MEMBER = "payload.enc"
ENCRYPTION_ALGORITHM = "x25519-hkdf-sha256-chacha20poly1305-code-v1"

_REQUIRED_MEMBERS = frozenset({MANIFEST_MEMBER, EXAM_PAYLOAD_MEMBER, SIGNATURE_MEMBER})

# What is signed: this label, the length of the manifest, the manifest,
# the ciphertext. The label keeps a signature of an exam package from ever
# being one of a learning package (the same key signs both); the length
# fixes where the manifest ends.
_SIGNATURE_LABEL = b"linuxlab-exam-package-signature-v1\x00"

_MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "package_uuid",
        "package_type",
        "created_at",
        "signature_algorithm",
        "exam_session_public_id",
        "target_node_id",
        "unlock_not_before",
        "encryption",
    }
)
_ENCRYPTION_FIELDS = frozenset(
    {
        "algorithm",
        "recipient_key_sha256",
        "ephemeral_public_key",
        "wrap_nonce",
        "wrapped_content_key",
        "payload_nonce",
    }
)

REFUSED_MALFORMED_CODE = "malformed_code"
REFUSED_WRONG_NODE_KEY = "wrong_node_key"
REFUSED_WRONG_CODE = "wrong_code"
REFUSED_NOT_THIS_PAYLOAD = "payload_mismatch"


class ExamPackageBuildError(Exception):
    pass


class ExamPackageUnlockError(Exception):
    """The package was not opened. `reason` is one of the REFUSED_*
    values of this module, for the record of the attempt; the message
    never repeats the code that was typed."""

    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class ExamPackageEncryption:
    algorithm: str
    recipient_key_sha256: str
    ephemeral_public_key: bytes
    wrap_nonce: bytes
    wrapped_content_key: bytes
    payload_nonce: bytes


@dataclass(frozen=True)
class ExamPackageManifest:
    schema_version: int
    package_uuid: uuid.UUID
    package_type: str
    created_at: datetime
    signature_algorithm: str
    exam_session_public_id: uuid.UUID
    target_node_id: uuid.UUID
    unlock_not_before: datetime
    encryption: ExamPackageEncryption


@dataclass(frozen=True)
class BuiltExamPackage:
    """What build_exam_package() returns. `unlock_code` is for the person
    responsible for the session and for nobody else: it is left out of
    the text form of this object so that it does not reach a log by
    accident."""

    package_bytes: bytes
    manifest: ExamPackageManifest
    unlock_code: str = field(repr=False)


@dataclass(frozen=True)
class VerifiedExamPackage:
    """A package whose structure, signature and manifest were checked:
    the exact bytes that were verified, never a re-serialized copy (the
    VerifiedPackage rule of linuxlab.publication.package). Still locked:
    `ciphertext` is all there is of the payload."""

    manifest: ExamPackageManifest
    package_bytes: bytes
    manifest_bytes: bytes
    ciphertext: bytes


def _signed_message(manifest_bytes, ciphertext):
    return _SIGNATURE_LABEL + len(manifest_bytes).to_bytes(8, "big") + manifest_bytes + ciphertext


def _encode(data):
    return base64.b64encode(data).decode("ascii")


def _utc_text(moment):
    return moment.astimezone(UTC).isoformat()


# --- build --------------------------------------------------------------------------------


def _build_uuid(value, what):
    if not isinstance(value, uuid.UUID):
        raise ExamPackageBuildError(f"{what} must be a UUID")
    return value


def build_exam_package(
    payload,
    *,
    exam_session_public_id,
    target_node_id,
    unlock_not_before,
    node_public_key,
    signing_private_key,
):
    """Encrypt `payload` for the Node whose public encryption key is
    `node_public_key`, sign the result with Central's package-signing key
    and return a BuiltExamPackage: the archive, its manifest and the
    session unlock code.

    Every call makes a new content key, a new unlock code and a new
    package id: two packages of one session share no key material, and
    the code of one does not open the other.

    Both keys are supplied by the caller; this function reads none from a
    file, a setting or the database, and keeps none.
    """
    if not isinstance(payload, dict):
        raise ExamPackageBuildError("the payload must be a JSON object")
    try:
        payload_bytes = canonical_json_bytes(payload)
    except (TypeError, ValueError) as exc:
        raise ExamPackageBuildError(f"the payload is not JSON: {exc}") from exc
    exam_session_public_id = _build_uuid(exam_session_public_id, "exam_session_public_id")
    target_node_id = _build_uuid(target_node_id, "target_node_id")
    if not isinstance(unlock_not_before, datetime) or unlock_not_before.utcoffset() is None:
        raise ExamPackageBuildError("unlock_not_before must be a date and time with its zone")
    if not isinstance(node_public_key, X25519PublicKey):
        raise ExamPackageBuildError("node_public_key must be an X25519 public key")
    if not isinstance(signing_private_key, Ed25519PrivateKey):
        raise ExamPackageBuildError("signing_private_key must be an Ed25519 private key")

    unlock_code = exam_crypto.new_unlock_code()
    content_key = exam_crypto.new_content_key()
    wrapped = exam_crypto.wrap_content_key(
        content_key, recipient_public_key=node_public_key, unlock_code=unlock_code
    )
    payload_nonce = exam_crypto.new_nonce()

    manifest_bytes = canonical_json_bytes(
        {
            "schema_version": EXAM_PACKAGE_SCHEMA_VERSION,
            "package_uuid": str(uuid.uuid4()),
            "package_type": EXAM_PACKAGE_TYPE,
            "created_at": _utc_text(timezone.now()),
            "signature_algorithm": SIGNATURE_ALGORITHM,
            "exam_session_public_id": str(exam_session_public_id),
            "target_node_id": str(target_node_id),
            "unlock_not_before": _utc_text(unlock_not_before),
            "encryption": {
                "algorithm": ENCRYPTION_ALGORITHM,
                "recipient_key_sha256": exam_crypto.public_key_fingerprint(node_public_key),
                "ephemeral_public_key": _encode(wrapped.ephemeral_public_key),
                "wrap_nonce": _encode(wrapped.nonce),
                "wrapped_content_key": _encode(wrapped.ciphertext),
                "payload_nonce": _encode(payload_nonce),
            },
        }
    )
    ciphertext = exam_crypto.encrypt_payload(
        payload_bytes, content_key=content_key, nonce=payload_nonce, associated_data=manifest_bytes
    )
    signature = sign_bytes(_signed_message(manifest_bytes, ciphertext), signing_private_key)

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST_MEMBER, manifest_bytes)
        archive.writestr(EXAM_PAYLOAD_MEMBER, ciphertext)
        archive.writestr(SIGNATURE_MEMBER, signature)

    return BuiltExamPackage(
        package_bytes=buffer.getvalue(),
        manifest=_parse_manifest(manifest_bytes),
        unlock_code=unlock_code,
    )


# --- verify -------------------------------------------------------------------------------


def _exact_fields(entry, required, what):
    if not isinstance(entry, dict):
        raise PackageVerificationError(f"{what} must be a JSON object")
    actual = set(entry)
    if actual != required:
        raise PackageVerificationError(
            f"{what} does not have exactly the required v1 fields "
            f"(missing={sorted(required - actual)}, extra={sorted(actual - required)})"
        )


def _manifest_uuid(manifest, name):
    value = manifest[name]
    if not isinstance(value, str):
        raise PackageVerificationError(f"manifest.json {name} is not a valid UUID")
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise PackageVerificationError(f"manifest.json {name} is not a valid UUID") from exc


def _manifest_time(manifest, name):
    """A time written with its zone; returned in UTC. A time without a
    zone would make the time lock depend on where the Node thinks it is."""
    value = manifest[name]
    problem = f"manifest.json {name} is not an ISO-8601 time with its zone"
    if not isinstance(value, str):
        raise PackageVerificationError(problem)
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PackageVerificationError(problem) from exc
    if moment.utcoffset() is None:
        raise PackageVerificationError(problem)
    return moment.astimezone(UTC)


def _manifest_bytes_field(encryption, name, length):
    value = encryption[name]
    problem = f"manifest.json encryption.{name} must be {length} bytes in base64"
    if not isinstance(value, str):
        raise PackageVerificationError(problem)
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PackageVerificationError(problem) from exc
    if len(data) != length:
        raise PackageVerificationError(problem)
    return data


def _parse_encryption(encryption):
    _exact_fields(encryption, _ENCRYPTION_FIELDS, "manifest.json encryption")
    if encryption["algorithm"] != ENCRYPTION_ALGORITHM:
        raise PackageVerificationError(
            f"unsupported encryption algorithm {encryption['algorithm']!r}"
        )
    fingerprint = encryption["recipient_key_sha256"]
    if (
        not isinstance(fingerprint, str)
        or len(fingerprint) != 64
        or not set(fingerprint) <= set("0123456789abcdef")
    ):
        raise PackageVerificationError(
            "manifest.json encryption.recipient_key_sha256 must be a 64-character hex digest"
        )
    return ExamPackageEncryption(
        algorithm=encryption["algorithm"],
        recipient_key_sha256=fingerprint,
        ephemeral_public_key=_manifest_bytes_field(
            encryption, "ephemeral_public_key", exam_crypto.PUBLIC_KEY_BYTES
        ),
        wrap_nonce=_manifest_bytes_field(encryption, "wrap_nonce", exam_crypto.NONCE_BYTES),
        wrapped_content_key=_manifest_bytes_field(
            encryption, "wrapped_content_key", exam_crypto.WRAPPED_KEY_BYTES
        ),
        payload_nonce=_manifest_bytes_field(encryption, "payload_nonce", exam_crypto.NONCE_BYTES),
    )


def _parse_manifest(manifest_bytes):
    try:
        manifest = json.loads(manifest_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PackageVerificationError("manifest.json is not valid JSON") from exc
    _exact_fields(manifest, _MANIFEST_FIELDS, "manifest.json")

    # type(x) is int: True == 1 in Python (the same guard as for a
    # learning package).
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != EXAM_PACKAGE_SCHEMA_VERSION
    ):
        raise PackageVerificationError(
            f"unsupported exam package schema version {manifest['schema_version']!r}"
        )
    if manifest["package_type"] != EXAM_PACKAGE_TYPE:
        raise PackageVerificationError(
            f"manifest.json package_type is {manifest['package_type']!r}, not {EXAM_PACKAGE_TYPE!r}"
        )
    if manifest["signature_algorithm"] != SIGNATURE_ALGORITHM:
        raise PackageVerificationError(
            f"unsupported signature algorithm {manifest['signature_algorithm']!r}"
        )
    return ExamPackageManifest(
        schema_version=manifest["schema_version"],
        package_uuid=_manifest_uuid(manifest, "package_uuid"),
        package_type=manifest["package_type"],
        created_at=_manifest_time(manifest, "created_at"),
        signature_algorithm=manifest["signature_algorithm"],
        exam_session_public_id=_manifest_uuid(manifest, "exam_session_public_id"),
        target_node_id=_manifest_uuid(manifest, "target_node_id"),
        unlock_not_before=_manifest_time(manifest, "unlock_not_before"),
        encryption=_parse_encryption(manifest["encryption"]),
    )


def verify_exam_package(package_bytes, trusted_public_key):
    """Check an exam package's structure, its Ed25519 signature and its
    manifest, and return a VerifiedExamPackage -- or raise
    PackageVerificationError.

    `trusted_public_key` is Central's package-signing public key as the
    Node holds it; never a key found in the package. The signature is
    checked over the stored bytes BEFORE the manifest is read, and
    nothing is decrypted: this function needs no secret.

    Never touches the database or the disk. Whether the package is for
    THIS Node (`manifest.target_node_id`) and whether its time has come
    (`manifest.unlock_not_before`) are for the caller to ask.
    """
    package_bytes = bytes(package_bytes)
    try:
        archive = zipfile.ZipFile(BytesIO(package_bytes))
    except zipfile.BadZipFile as exc:
        raise PackageVerificationError("not a valid .llpkg archive") from exc
    with archive:
        members = _read_exact_members(archive, _REQUIRED_MEMBERS)

    manifest_bytes = members[MANIFEST_MEMBER]
    ciphertext = members[EXAM_PAYLOAD_MEMBER]
    try:
        verify_signature(
            _signed_message(manifest_bytes, ciphertext),
            members[SIGNATURE_MEMBER],
            trusted_public_key,
        )
    except InvalidSignature as exc:
        raise PackageVerificationError("exam package signature is invalid") from exc

    manifest = _parse_manifest(manifest_bytes)
    if len(ciphertext) < exam_crypto.TAG_BYTES:
        raise PackageVerificationError("payload.enc is too short to be an encrypted payload")

    return VerifiedExamPackage(
        manifest=manifest,
        package_bytes=package_bytes,
        manifest_bytes=manifest_bytes,
        ciphertext=ciphertext,
    )


# --- open ---------------------------------------------------------------------------------


def open_exam_package(verified, *, node_private_key, unlock_code):
    """The payload bytes of a verified package -- exactly the canonical
    JSON that was encrypted -- or ExamPackageUnlockError.

    `node_private_key` is this Node's X25519 private key; `unlock_code`
    is what a person typed, with or without hyphens. The caller applies
    the time lock and records the attempt and its outcome; this function
    does neither and keeps nothing.
    """
    if not isinstance(verified, VerifiedExamPackage):
        raise TypeError("open_exam_package() takes what verify_exam_package() returned")
    if not isinstance(node_private_key, X25519PrivateKey):
        raise TypeError("node_private_key must be an X25519 private key")
    encryption = verified.manifest.encryption

    try:
        unlock_code = exam_crypto.normalize_unlock_code(unlock_code)
    except ValueError as exc:
        raise ExamPackageUnlockError(REFUSED_MALFORMED_CODE, str(exc)) from exc

    held = exam_crypto.public_key_fingerprint(node_private_key.public_key())
    if held != encryption.recipient_key_sha256:
        raise ExamPackageUnlockError(
            REFUSED_WRONG_NODE_KEY,
            "the package was built for another Node key "
            f"(package: {encryption.recipient_key_sha256[:16]}, this Node: {held[:16]})",
        )

    try:
        content_key = exam_crypto.unwrap_content_key(
            exam_crypto.WrappedKey(
                ephemeral_public_key=encryption.ephemeral_public_key,
                nonce=encryption.wrap_nonce,
                ciphertext=encryption.wrapped_content_key,
            ),
            recipient_private_key=node_private_key,
            unlock_code=unlock_code,
        )
    except exam_crypto.UnlockError as exc:
        # The package is signed and was built for this key: what is left
        # is the code.
        raise ExamPackageUnlockError(
            REFUSED_WRONG_CODE, "the unlock code does not open this package"
        ) from exc

    try:
        return exam_crypto.decrypt_payload(
            verified.ciphertext,
            content_key=content_key,
            nonce=encryption.payload_nonce,
            associated_data=verified.manifest_bytes,
        )
    except exam_crypto.UnlockError as exc:
        raise ExamPackageUnlockError(
            REFUSED_NOT_THIS_PAYLOAD, "the payload does not belong to this manifest"
        ) from exc
