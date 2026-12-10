"""Phase 2 backlog E11, part 1 (ADR-019 points 1, 2, 4 and 5; requirements
R07, R17, R41): the exam package -- a `.llpkg` whose payload is encrypted
for one Node and one unlock code, and signed by Central.

No database here: the payload is whatever linuxlab.exam hands over, and
the keys are made for each test.
"""

import base64
import dataclasses
import datetime
import json
import uuid
import zipfile
from hashlib import sha256
from io import BytesIO

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from linuxlab.publication.exam_package import (
    EXAM_PACKAGE_SCHEMA_VERSION,
    EXAM_PACKAGE_TYPE,
    EXAM_PAYLOAD_MEMBER,
    BuiltExamPackage,
    ExamPackageBuildError,
    ExamPackageManifest,
    ExamPackageUnlockError,
    VerifiedExamPackage,
    build_exam_package,
    open_exam_package,
    verify_exam_package,
)
from linuxlab.publication.package import (
    MANIFEST_MEMBER,
    PAYLOAD_MEMBER,
    SIGNATURE_MEMBER,
    PackageVerificationError,
    verify_package,
)
from linuxlab.publication.signing import SIGNATURE_ALGORITHM, sign_bytes
from linuxlab.publication.snapshots import canonical_json_bytes

SESSION_ID = uuid.UUID("0c7f5a4e-3f0f-4c58-9a35-6f3f1f6f0a11")
NODE_ID = uuid.UUID("6a1d2c9b-8e47-4f27-b3a1-2d5c7e9f0b22")
UNLOCK_NOT_BEFORE = datetime.datetime(2027, 3, 12, 0, 30, tzinfo=datetime.UTC)
ACCESS_CODE_HASH = "pbkdf2_sha256$1000000$salt$aGFzaC1vZi1hbi1hY2Nlc3MtY29kZQ=="
PAYLOAD = {
    "format_version": 1,
    "session": {"public_id": str(SESSION_ID), "name": "Ca sáng 10A1"},
    "questions": [
        {
            "content": {"prompt": "Lệnh nào liệt kê tệp?"},
            "answer_key": {"correct_option_id": "a"},
        }
    ],
    "candidates": [
        {
            "candidate_number": "HS-017",
            "display_name": "Nguyễn Văn An",
            "access_code_hash": ACCESS_CODE_HASH,
        }
    ],
}
# What must never be readable in the file (ADR-019 point 1: "no question
# text, no roster").
SECRETS = [
    "Lệnh nào liệt kê tệp?",
    "correct_option_id",
    "answer_key",
    "Nguyễn Văn An",
    "HS-017",
    "Ca sáng 10A1",
    ACCESS_CODE_HASH,
    "pbkdf2_sha256",
]


@pytest.fixture(scope="module")
def signing_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture(scope="module")
def node_key():
    return X25519PrivateKey.generate()


@pytest.fixture
def built(signing_key, node_key):
    return _build(signing_key, node_key)


def _build(signing_key, node_key, payload=PAYLOAD, **changes):
    arguments = {
        "exam_session_public_id": SESSION_ID,
        "target_node_id": NODE_ID,
        "unlock_not_before": UNLOCK_NOT_BEFORE,
        "node_public_key": node_key.public_key(),
        "signing_private_key": signing_key,
        **changes,
    }
    return build_exam_package(payload, **arguments)


def _members(package_bytes):
    with zipfile.ZipFile(BytesIO(package_bytes)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _archive(members):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


def _signed_message(manifest_bytes, ciphertext):
    return (
        b"linuxlab-exam-package-signature-v1\x00"
        + len(manifest_bytes).to_bytes(8, "big")
        + manifest_bytes
        + ciphertext
    )


def _resigned(signing_key, manifest_bytes, ciphertext):
    """An archive with these two members and a GENUINE signature over
    them: what reaches the checks that come after the signature."""
    signature = sign_bytes(_signed_message(manifest_bytes, ciphertext), signing_key)
    return _archive(
        [
            (MANIFEST_MEMBER, manifest_bytes),
            (EXAM_PAYLOAD_MEMBER, ciphertext),
            (SIGNATURE_MEMBER, signature),
        ]
    )


def _with_manifest(signing_key, built, change):
    members = _members(built.package_bytes)
    manifest = json.loads(members[MANIFEST_MEMBER])
    change(manifest)
    return _resigned(signing_key, canonical_json_bytes(manifest), members[EXAM_PAYLOAD_MEMBER])


def _raw_public(public_key):
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


# --- what a package is (ADR-019 point 1) --------------------------------------------------


def test_a_built_package_has_a_manifest_an_encrypted_payload_and_a_signature(built):
    members = _members(built.package_bytes)

    assert isinstance(built, BuiltExamPackage)
    assert EXAM_PAYLOAD_MEMBER == "payload.enc"
    assert set(members) == {"manifest.json", "payload.enc", "signature.bin"}
    assert len(members["signature.bin"]) == 64
    assert len(members["payload.enc"]) == len(canonical_json_bytes(PAYLOAD)) + 16


def test_the_manifest_is_public_and_minimal(built, node_key):
    manifest = json.loads(_members(built.package_bytes)[MANIFEST_MEMBER])

    assert set(manifest) == {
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
    assert manifest["schema_version"] == EXAM_PACKAGE_SCHEMA_VERSION == 1
    assert manifest["package_type"] == EXAM_PACKAGE_TYPE == "exam"
    assert manifest["signature_algorithm"] == SIGNATURE_ALGORITHM
    assert manifest["exam_session_public_id"] == str(SESSION_ID)
    assert manifest["target_node_id"] == str(NODE_ID)
    assert manifest["unlock_not_before"] == "2027-03-12T00:30:00+00:00"
    assert uuid.UUID(manifest["package_uuid"]) == built.manifest.package_uuid
    assert set(manifest["encryption"]) == {
        "algorithm",
        "recipient_key_sha256",
        "ephemeral_public_key",
        "wrap_nonce",
        "wrapped_content_key",
        "payload_nonce",
    }
    assert manifest["encryption"]["algorithm"] == "x25519-hkdf-sha256-chacha20poly1305-code-v1"
    assert (
        manifest["encryption"]["recipient_key_sha256"]
        == sha256(_raw_public(node_key.public_key())).hexdigest()
    )
    assert len(base64.b64decode(manifest["encryption"]["ephemeral_public_key"])) == 32
    assert len(base64.b64decode(manifest["encryption"]["wrap_nonce"])) == 12
    assert len(base64.b64decode(manifest["encryption"]["wrapped_content_key"])) == 48
    assert len(base64.b64decode(manifest["encryption"]["payload_nonce"])) == 12


def test_the_time_lock_is_written_in_utc_whatever_zone_it_was_given_in(signing_key, node_key):
    hanoi = datetime.timezone(datetime.timedelta(hours=7))
    built = _build(
        signing_key, node_key, unlock_not_before=datetime.datetime(2027, 3, 12, 7, 30, tzinfo=hanoi)
    )

    manifest = json.loads(_members(built.package_bytes)[MANIFEST_MEMBER])

    assert manifest["unlock_not_before"] == "2027-03-12T00:30:00+00:00"
    assert built.manifest.unlock_not_before == UNLOCK_NOT_BEFORE


def test_nothing_of_the_paper_or_the_roster_can_be_read_in_the_file(built):
    members = _members(built.package_bytes)
    readable = built.package_bytes + b"".join(members.values())

    for secret in SECRETS:
        assert secret.encode() not in readable
    assert canonical_json_bytes(PAYLOAD)[:40] not in readable


def test_the_unlock_code_is_given_once_and_is_not_in_the_file(built):
    members = _members(built.package_bytes)
    readable = built.package_bytes + b"".join(members.values())

    assert len(built.unlock_code) == 20
    assert built.unlock_code.encode() not in readable
    assert built.unlock_code not in repr(built)
    assert built.unlock_code not in str(built)


def test_two_packages_of_the_same_session_share_no_key_material(signing_key, node_key):
    first = _build(signing_key, node_key)
    second = _build(signing_key, node_key)
    first_members = _members(first.package_bytes)
    second_members = _members(second.package_bytes)

    assert first.unlock_code != second.unlock_code
    assert first.manifest.package_uuid != second.manifest.package_uuid
    assert first_members[EXAM_PAYLOAD_MEMBER] != second_members[EXAM_PAYLOAD_MEMBER]
    for field in ("ephemeral_public_key", "wrap_nonce", "wrapped_content_key", "payload_nonce"):
        assert (
            json.loads(first_members[MANIFEST_MEMBER])["encryption"][field]
            != json.loads(second_members[MANIFEST_MEMBER])["encryption"][field]
        )


# --- verifying, then opening (ADR-019 points 1, 2 and 4) --------------------------------------


def test_a_verified_package_reports_its_manifest_and_the_exact_bytes(built, signing_key):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())

    assert isinstance(verified, VerifiedExamPackage)
    assert isinstance(verified.manifest, ExamPackageManifest)
    assert verified.manifest == built.manifest
    assert verified.manifest.exam_session_public_id == SESSION_ID
    assert verified.manifest.target_node_id == NODE_ID
    assert verified.manifest.unlock_not_before == UNLOCK_NOT_BEFORE
    assert verified.manifest.created_at.utcoffset() == datetime.timedelta(0)
    assert verified.package_bytes == built.package_bytes
    with pytest.raises(dataclasses.FrozenInstanceError):
        verified.manifest = None
    with pytest.raises(dataclasses.FrozenInstanceError):
        verified.manifest.unlock_not_before = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)


def test_verifying_copies_the_bytes_it_was_given(built, signing_key):
    buffer = bytearray(built.package_bytes)

    verified = verify_exam_package(buffer, signing_key.public_key())
    buffer[:] = bytes(len(buffer))

    assert verified.package_bytes == built.package_bytes


def test_the_node_with_the_code_opens_exactly_the_payload_that_was_built(
    built, signing_key, node_key
):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())

    payload_bytes = open_exam_package(
        verified, node_private_key=node_key, unlock_code=built.unlock_code
    )

    assert payload_bytes == canonical_json_bytes(PAYLOAD)
    assert json.loads(payload_bytes) == PAYLOAD


def test_the_code_may_be_typed_the_way_it_is_shown(built, signing_key, node_key):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())
    code = built.unlock_code
    typed = "-".join(code[index : index + 5] for index in range(0, 20, 5)).lower()

    assert open_exam_package(verified, node_private_key=node_key, unlock_code=typed) == (
        canonical_json_bytes(PAYLOAD)
    )


def test_a_wrong_code_does_not_open_the_package(built, signing_key, node_key):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())
    wrong = ("B" if built.unlock_code[0] == "A" else "A") + built.unlock_code[1:]

    with pytest.raises(ExamPackageUnlockError) as refused:
        open_exam_package(verified, node_private_key=node_key, unlock_code=wrong)

    assert refused.value.reason == "wrong_code"
    assert wrong not in str(refused.value)


@pytest.mark.parametrize("typed", ["", "1234", "ABCDE-FGHIJ-KLMNO-PQRS", None])
def test_a_malformed_code_does_not_open_the_package(built, signing_key, node_key, typed):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())

    with pytest.raises(ExamPackageUnlockError) as refused:
        open_exam_package(verified, node_private_key=node_key, unlock_code=typed)

    assert refused.value.reason == "malformed_code"


def test_another_node_does_not_open_the_package_even_with_the_code(built, signing_key):
    verified = verify_exam_package(built.package_bytes, signing_key.public_key())

    with pytest.raises(ExamPackageUnlockError, match="another Node") as refused:
        open_exam_package(
            verified, node_private_key=X25519PrivateKey.generate(), unlock_code=built.unlock_code
        )

    assert refused.value.reason == "wrong_node_key"


def test_only_a_verified_package_is_opened(built, node_key):
    with pytest.raises(TypeError, match="verify_exam_package"):
        open_exam_package(
            built.package_bytes, node_private_key=node_key, unlock_code=built.unlock_code
        )


def test_a_manifest_cannot_be_put_onto_another_payload(built, signing_key, node_key):
    """Even with a genuine signature over the changed pair -- what only
    Central could make -- the payload opens under no manifest but its own:
    the manifest bytes are the cipher's associated data."""

    def earlier(manifest):
        manifest["unlock_not_before"] = "2020-01-01T00:00:00+00:00"

    forged = _with_manifest(signing_key, built, earlier)
    verified = verify_exam_package(forged, signing_key.public_key())

    with pytest.raises(ExamPackageUnlockError):
        open_exam_package(verified, node_private_key=node_key, unlock_code=built.unlock_code)


# --- the signature (ADR-019 point 1) ------------------------------------------------------


def test_a_package_signed_by_another_key_is_refused(built):
    with pytest.raises(PackageVerificationError, match="signature"):
        verify_exam_package(built.package_bytes, Ed25519PrivateKey.generate().public_key())


def test_a_changed_manifest_is_refused(built, signing_key):
    members = _members(built.package_bytes)
    manifest = json.loads(members[MANIFEST_MEMBER])
    manifest["unlock_not_before"] = "2020-01-01T00:00:00+00:00"
    changed = _archive(
        [
            (MANIFEST_MEMBER, canonical_json_bytes(manifest)),
            (EXAM_PAYLOAD_MEMBER, members[EXAM_PAYLOAD_MEMBER]),
            (SIGNATURE_MEMBER, members[SIGNATURE_MEMBER]),
        ]
    )

    with pytest.raises(PackageVerificationError, match="signature"):
        verify_exam_package(changed, signing_key.public_key())


def test_a_changed_ciphertext_is_refused(built, signing_key):
    members = _members(built.package_bytes)
    ciphertext = bytearray(members[EXAM_PAYLOAD_MEMBER])
    ciphertext[5] ^= 0x01
    changed = _archive(
        [
            (MANIFEST_MEMBER, members[MANIFEST_MEMBER]),
            (EXAM_PAYLOAD_MEMBER, bytes(ciphertext)),
            (SIGNATURE_MEMBER, members[SIGNATURE_MEMBER]),
        ]
    )

    with pytest.raises(PackageVerificationError, match="signature"):
        verify_exam_package(changed, signing_key.public_key())


def test_a_signature_made_the_way_of_a_learning_package_is_refused(built, signing_key):
    """The same Central key signs both kinds; the signed message of an
    exam package starts with its own label, so one can never pass for the
    other."""
    members = _members(built.package_bytes)
    learning_style = sign_bytes(
        members[MANIFEST_MEMBER] + members[EXAM_PAYLOAD_MEMBER], signing_key
    )
    changed = _archive(
        [
            (MANIFEST_MEMBER, members[MANIFEST_MEMBER]),
            (EXAM_PAYLOAD_MEMBER, members[EXAM_PAYLOAD_MEMBER]),
            (SIGNATURE_MEMBER, learning_style),
        ]
    )

    with pytest.raises(PackageVerificationError, match="signature"):
        verify_exam_package(changed, signing_key.public_key())


def test_bytes_cannot_be_moved_between_the_manifest_and_the_ciphertext(signing_key, node_key):
    """The signed message states how long the manifest is. Without that,
    white space at the start of the ciphertext could be read as the end of
    the manifest under the same signature."""
    built = _build(signing_key, node_key)
    members = _members(built.package_bytes)
    manifest_bytes = members[MANIFEST_MEMBER]
    ciphertext = b" " + members[EXAM_PAYLOAD_MEMBER]
    signature = sign_bytes(_signed_message(manifest_bytes, ciphertext), signing_key)
    moved = _archive(
        [
            (MANIFEST_MEMBER, manifest_bytes + b" "),
            (EXAM_PAYLOAD_MEMBER, ciphertext[1:]),
            (SIGNATURE_MEMBER, signature),
        ]
    )

    with pytest.raises(PackageVerificationError, match="signature"):
        verify_exam_package(moved, signing_key.public_key())


# --- the archive (as for a learning package) ------------------------------------------------


def test_what_is_not_an_archive_is_refused(signing_key):
    with pytest.raises(PackageVerificationError, match="not a valid"):
        verify_exam_package(b"not a zip", signing_key.public_key())


@pytest.mark.parametrize("missing", [MANIFEST_MEMBER, EXAM_PAYLOAD_MEMBER, SIGNATURE_MEMBER])
def test_a_package_with_a_member_missing_is_refused(built, signing_key, missing):
    members = _members(built.package_bytes)
    changed = _archive([(name, data) for name, data in members.items() if name != missing])

    with pytest.raises(PackageVerificationError, match="exactly the required"):
        verify_exam_package(changed, signing_key.public_key())


def test_a_package_with_an_extra_member_is_refused(built, signing_key):
    members = _members(built.package_bytes)
    changed = _archive([*members.items(), ("payload.json", b"{}")])

    with pytest.raises(PackageVerificationError, match="exactly the required"):
        verify_exam_package(changed, signing_key.public_key())


def test_a_package_with_a_member_twice_is_refused(built, signing_key):
    members = _members(built.package_bytes)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr(MANIFEST_MEMBER, members[MANIFEST_MEMBER])

    with pytest.raises(PackageVerificationError, match="duplicate"):
        verify_exam_package(buffer.getvalue(), signing_key.public_key())


def test_the_two_kinds_of_package_are_never_taken_for_each_other(built, signing_key):
    members = _members(built.package_bytes)
    learning_shaped = _archive(
        [
            (MANIFEST_MEMBER, members[MANIFEST_MEMBER]),
            (PAYLOAD_MEMBER, members[EXAM_PAYLOAD_MEMBER]),
            (SIGNATURE_MEMBER, members[SIGNATURE_MEMBER]),
        ]
    )

    with pytest.raises(PackageVerificationError, match="exactly the required"):
        verify_exam_package(learning_shaped, signing_key.public_key())
    with pytest.raises(PackageVerificationError, match="exactly the required"):
        verify_package(built.package_bytes, None, signing_key.public_key())


def test_a_ciphertext_too_short_to_hold_its_tag_is_refused(built, signing_key):
    manifest_bytes = _members(built.package_bytes)[MANIFEST_MEMBER]

    with pytest.raises(PackageVerificationError, match="payload.enc"):
        verify_exam_package(
            _resigned(signing_key, manifest_bytes, b"short"), signing_key.public_key()
        )


# --- the manifest, read strictly ------------------------------------------------------------


def _set(field, value):
    def change(manifest):
        manifest[field] = value

    return change


def _set_encryption(field, value):
    def change(manifest):
        manifest["encryption"][field] = value

    return change


def _drop(field):
    def change(manifest):
        del manifest[field]

    return change


def _drop_encryption(field):
    def change(manifest):
        del manifest["encryption"][field]

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set("extra", 1), "exactly the required"),
        (_drop("target_node_id"), "exactly the required"),
        (_drop("unlock_not_before"), "exactly the required"),
        (_set("schema_version", 2), "schema version"),
        (_set("schema_version", True), "schema version"),
        (_set("schema_version", "1"), "schema version"),
        (_set("package_type", "learning_path"), "package_type"),
        (_set("signature_algorithm", "rsa"), "signature algorithm"),
        (_set("package_uuid", "not-a-uuid"), "package_uuid"),
        (_set("exam_session_public_id", "not-a-uuid"), "exam_session_public_id"),
        (_set("exam_session_public_id", 7), "exam_session_public_id"),
        (_set("target_node_id", ""), "target_node_id"),
        (_set("created_at", "yesterday"), "created_at"),
        (_set("created_at", "2027-03-11T08:00:00"), "created_at"),
        (_set("unlock_not_before", "soon"), "unlock_not_before"),
        (_set("unlock_not_before", 1805000000), "unlock_not_before"),
        # No zone: a time lock that depends on where the Node thinks it is.
        (_set("unlock_not_before", "2027-03-12T07:30:00"), "unlock_not_before"),
        (_set("encryption", "none"), "encryption"),
        (_set_encryption("extra", 1), "exactly the required"),
        (_drop_encryption("payload_nonce"), "exactly the required"),
        (_set_encryption("algorithm", "aes"), "encryption algorithm"),
        (_set_encryption("recipient_key_sha256", "zz" * 32), "recipient_key_sha256"),
        (_set_encryption("recipient_key_sha256", "ab" * 31), "recipient_key_sha256"),
        (_set_encryption("ephemeral_public_key", "AAAA"), "ephemeral_public_key"),
        (_set_encryption("ephemeral_public_key", "not base64!"), "ephemeral_public_key"),
        (_set_encryption("ephemeral_public_key", 5), "ephemeral_public_key"),
        (_set_encryption("wrap_nonce", "AAAA"), "wrap_nonce"),
        (_set_encryption("wrapped_content_key", "AAAA"), "wrapped_content_key"),
        (_set_encryption("payload_nonce", "AAAA"), "payload_nonce"),
    ],
)
def test_a_manifest_that_is_not_exactly_as_built_is_refused(built, signing_key, change, message):
    changed = _with_manifest(signing_key, built, change)

    with pytest.raises(PackageVerificationError, match=message):
        verify_exam_package(changed, signing_key.public_key())


@pytest.mark.parametrize("manifest_bytes", [b"not json", b"[]", b'"exam"', b"\xff\xfe"])
def test_a_manifest_that_is_not_a_json_object_is_refused(built, signing_key, manifest_bytes):
    ciphertext = _members(built.package_bytes)[EXAM_PAYLOAD_MEMBER]

    with pytest.raises(PackageVerificationError, match="manifest.json"):
        verify_exam_package(
            _resigned(signing_key, manifest_bytes, ciphertext), signing_key.public_key()
        )


# --- building -----------------------------------------------------------------------------


@pytest.mark.parametrize("payload", [None, [], "paper", b"paper"])
def test_the_payload_must_be_a_json_object(signing_key, node_key, payload):
    with pytest.raises(ExamPackageBuildError, match="payload"):
        _build(signing_key, node_key, payload=payload)


def test_a_payload_that_is_not_json_is_refused(signing_key, node_key):
    with pytest.raises(ExamPackageBuildError, match="payload"):
        _build(signing_key, node_key, payload={"when": datetime.datetime(2027, 3, 12)})


def test_the_time_lock_must_carry_its_zone(signing_key, node_key):
    with pytest.raises(ExamPackageBuildError, match="unlock_not_before"):
        _build(signing_key, node_key, unlock_not_before=datetime.datetime(2027, 3, 12, 7, 30))
    with pytest.raises(ExamPackageBuildError, match="unlock_not_before"):
        _build(signing_key, node_key, unlock_not_before="2027-03-12T07:30:00+07:00")


@pytest.mark.parametrize("field", ["exam_session_public_id", "target_node_id"])
def test_the_session_and_the_node_are_named_by_uuid(signing_key, node_key, field):
    with pytest.raises(ExamPackageBuildError, match=field):
        _build(signing_key, node_key, **{field: "node-1"})


def test_the_keys_must_be_of_the_right_kind(signing_key, node_key):
    with pytest.raises(ExamPackageBuildError, match="node_public_key"):
        _build(signing_key, node_key, node_public_key=node_key)
    with pytest.raises(ExamPackageBuildError, match="node_public_key"):
        _build(signing_key, node_key, node_public_key=signing_key.public_key())
    with pytest.raises(ExamPackageBuildError, match="signing_private_key"):
        _build(signing_key, node_key, signing_private_key=node_key)
