"""Phase 2 backlog E11, part 2 (ADR-019 point 3; requirements R17, R41):
the X25519 key an exam package is encrypted for. The Node keeps the
private half in a file at a fixed path; Central keeps the public half
against the Node's registration, put there by an operator who compares
the fingerprint out of band.
"""

import io
import os
import uuid
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from django.core.management import call_command
from django.core.management.base import CommandError

from linuxlab.publication.exam_crypto import public_key_fingerprint
from linuxlab.publication.exam_package import ExamPackageUnlockError, build_exam_package
from linuxlab.publication.package import PackageVerificationError
from linuxlab.sync.authentication import issue_node_registration, revoke_node_registration
from linuxlab.sync.exam_keys import (
    NodeKeyConfigurationError,
    NodeKeyError,
    get_node_encryption_key,
    load_node_encryption_private_key,
    node_encryption_key_fingerprint,
    node_encryption_public_key_pem,
    open_exam_package_on_this_node,
    register_node_encryption_key,
)
from linuxlab.sync.models import NodeEncryptionKey


def _public_pem(private_key):
    return private_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)


def _private_pem(private_key):
    return private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def _raw(public_key):
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


@pytest.fixture
def central(settings):
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True


@pytest.fixture
def node_id(central, db):
    return issue_node_registration("Phòng máy A").node_id


@pytest.fixture
def node_key():
    return X25519PrivateKey.generate()


@pytest.fixture
def key_file(tmp_path, monkeypatch, node_key):
    """This Node's private key file, at the path the loader reads."""
    path = tmp_path / "exam-encryption.key"
    path.write_bytes(_private_pem(node_key))
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", path)
    return path


# --- Central: the public key of a Node ------------------------------------------------------


@pytest.mark.django_db
def test_a_registered_key_is_the_one_packages_are_built_for(node_id, node_key):
    registered = register_node_encryption_key(node_id, _public_pem(node_key))

    assert registered.node_id == node_id
    assert registered.fingerprint == public_key_fingerprint(node_key.public_key())
    assert registered.replaced_fingerprint is None
    assert registered.unchanged is False
    assert _raw(get_node_encryption_key(node_id)) == _raw(node_key.public_key())
    row = NodeEncryptionKey.objects.get(node_id=node_id)
    assert row.state == "active"
    assert row.fingerprint == registered.fingerprint
    assert row.retired_at is None


@pytest.mark.django_db
def test_a_new_key_retires_the_old_one_and_keeps_it_as_history(node_id, node_key):
    register_node_encryption_key(node_id, _public_pem(node_key))
    newer = X25519PrivateKey.generate()

    registered = register_node_encryption_key(node_id, _public_pem(newer))

    assert registered.replaced_fingerprint == public_key_fingerprint(node_key.public_key())
    assert _raw(get_node_encryption_key(node_id)) == _raw(newer.public_key())
    rows = list(NodeEncryptionKey.objects.filter(node_id=node_id).order_by("pk"))
    assert [row.state for row in rows] == ["retired", "active"]
    assert rows[0].retired_at is not None


@pytest.mark.django_db
def test_registering_the_same_key_again_changes_nothing(node_id, node_key):
    register_node_encryption_key(node_id, _public_pem(node_key))

    again = register_node_encryption_key(node_id, _public_pem(node_key))

    assert again.unchanged is True
    assert again.replaced_fingerprint is None
    assert NodeEncryptionKey.objects.filter(node_id=node_id).count() == 1


@pytest.mark.django_db
def test_each_node_has_its_own_key(node_id, node_key):
    other_node = issue_node_registration("Phòng máy B").node_id
    other_key = X25519PrivateKey.generate()
    register_node_encryption_key(node_id, _public_pem(node_key))
    register_node_encryption_key(other_node, _public_pem(other_key))

    assert _raw(get_node_encryption_key(node_id)) == _raw(node_key.public_key())
    assert _raw(get_node_encryption_key(other_node)) == _raw(other_key.public_key())


@pytest.mark.django_db
@pytest.mark.parametrize(
    "pem",
    [
        b"",
        b"not a key",
        b"-----BEGIN PUBLIC KEY-----\nnot valid\n-----END PUBLIC KEY-----\n",
        _public_pem(Ed25519PrivateKey.generate()),
        # The private half must never be handed to Central.
        _private_pem(X25519PrivateKey.generate()),
        "text, not bytes",
    ],
)
def test_only_an_x25519_public_key_in_pem_is_registered(node_id, pem):
    with pytest.raises(NodeKeyError, match="X25519 public key"):
        register_node_encryption_key(node_id, pem)

    assert not NodeEncryptionKey.objects.exists()


@pytest.mark.django_db
def test_a_key_is_registered_only_for_a_node_with_an_active_registration(central, node_key):
    with pytest.raises(NodeKeyError, match="no active registration"):
        register_node_encryption_key(uuid.uuid4(), _public_pem(node_key))
    with pytest.raises(NodeKeyError, match="UUID"):
        register_node_encryption_key("phong-may-a", _public_pem(node_key))


@pytest.mark.django_db
def test_a_revoked_node_gets_no_package(node_id, node_key):
    register_node_encryption_key(node_id, _public_pem(node_key))
    revoke_node_registration(node_id)

    with pytest.raises(NodeKeyError, match="no active registration"):
        get_node_encryption_key(node_id)


@pytest.mark.django_db
def test_a_node_without_a_key_gets_no_package(node_id):
    with pytest.raises(NodeKeyError, match="no exam encryption key"):
        get_node_encryption_key(node_id)


@pytest.mark.django_db
def test_keys_are_registered_on_central_only(node_id, node_key, settings):
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = False

    with pytest.raises(NodeKeyError, match="deployment profile"):
        register_node_encryption_key(node_id, _public_pem(node_key))


@pytest.mark.django_db
def test_key_rows_are_written_only_by_the_registration_function(node_id, node_key):
    register_node_encryption_key(node_id, _public_pem(node_key))
    row = NodeEncryptionKey.objects.get(node_id=node_id)

    with pytest.raises(ValueError, match="cannot be created"):
        NodeEncryptionKey.objects.create(node_id=node_id, public_key="x", fingerprint="y")
    with pytest.raises(ValueError, match="immutable"):
        NodeEncryptionKey.objects.filter(pk=row.pk).update(fingerprint="0" * 64)
    with pytest.raises(ValueError, match="cannot be created or modified"):
        row.save()
    with pytest.raises(ValueError, match="immutable"):
        row.delete()


# --- Central: the operator command ------------------------------------------------------------


@pytest.mark.django_db
def test_the_operator_registers_a_key_from_a_file_and_sees_its_fingerprint(
    node_id, node_key, tmp_path
):
    key_path = tmp_path / "node-a-public.pem"
    key_path.write_bytes(_public_pem(node_key))
    out = io.StringIO()

    call_command(
        "manage_sync_node", "set-exam-key", str(node_id), "--public-key-file", str(key_path), stdout=out
    )

    fingerprint = public_key_fingerprint(node_key.public_key())
    assert f"node_id: {node_id}" in out.getvalue()
    assert f"fingerprint: {fingerprint}" in out.getvalue()
    assert _raw(get_node_encryption_key(node_id)) == _raw(node_key.public_key())


@pytest.mark.django_db
def test_the_command_says_which_key_was_replaced(node_id, node_key, tmp_path):
    register_node_encryption_key(node_id, _public_pem(node_key))
    key_path = tmp_path / "newer.pem"
    key_path.write_bytes(_public_pem(X25519PrivateKey.generate()))
    out = io.StringIO()

    call_command(
        "manage_sync_node", "set-exam-key", str(node_id), "--public-key-file", str(key_path), stdout=out
    )

    assert f"replaced: {public_key_fingerprint(node_key.public_key())}" in out.getvalue()


@pytest.mark.django_db
def test_the_command_refuses_what_is_not_a_key_or_not_a_file(node_id, tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_bytes(b"not a key")

    with pytest.raises(CommandError, match="X25519 public key"):
        call_command("manage_sync_node", "set-exam-key", str(node_id), "--public-key-file", str(bad))
    with pytest.raises(CommandError, match="cannot read"):
        call_command(
            "manage_sync_node",
            "set-exam-key",
            str(node_id),
            "--public-key-file",
            str(tmp_path / "missing.pem"),
        )
    assert not NodeEncryptionKey.objects.exists()


# --- Node: the private key file ---------------------------------------------------------------


def test_the_node_reads_its_private_key_from_the_fixed_path(key_file, node_key):
    loaded = load_node_encryption_private_key()

    assert isinstance(loaded, X25519PrivateKey)
    assert _raw(loaded.public_key()) == _raw(node_key.public_key())


def test_the_fixed_path_is_under_the_linuxlab_key_directory():
    from linuxlab.sync import exam_keys

    assert str(exam_keys._PRIVATE_KEY_PATH) == "/etc/linuxlab/keys/exam-encryption.key"


def test_the_node_shows_its_public_key_and_fingerprint_for_central(key_file, node_key):
    assert node_encryption_public_key_pem() == _public_pem(node_key)
    assert node_encryption_key_fingerprint() == public_key_fingerprint(node_key.public_key())


@pytest.mark.django_db
def test_what_the_node_shows_is_what_central_registers(key_file, node_key, node_id):
    registered = register_node_encryption_key(node_id, node_encryption_public_key_pem())

    assert registered.fingerprint == node_encryption_key_fingerprint()


def test_a_missing_key_file_is_a_configuration_error(tmp_path, monkeypatch):
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", tmp_path / "none.key")

    with pytest.raises(NodeKeyConfigurationError, match="cannot read"):
        load_node_encryption_private_key()


def test_a_directory_is_not_a_key_file(tmp_path, monkeypatch):
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", tmp_path)

    with pytest.raises(NodeKeyConfigurationError):
        load_node_encryption_private_key()


def test_a_symlink_to_a_key_is_refused(tmp_path, monkeypatch, node_key):
    real = tmp_path / "real.key"
    real.write_bytes(_private_pem(node_key))
    link = tmp_path / "exam-encryption.key"
    os.symlink(real, link)
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", link)

    with pytest.raises(NodeKeyConfigurationError, match="cannot read"):
        load_node_encryption_private_key()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"-----BEGIN PRIVATE KEY-----\nnot valid\n-----END PRIVATE KEY-----\n",
        _private_pem(Ed25519PrivateKey.generate()),
        _public_pem(X25519PrivateKey.generate()),
    ],
)
def test_only_an_unencrypted_x25519_private_key_is_accepted(tmp_path, monkeypatch, content):
    path = tmp_path / "exam-encryption.key"
    path.write_bytes(content)
    monkeypatch.setattr("linuxlab.sync.exam_keys._PRIVATE_KEY_PATH", path)

    with pytest.raises(NodeKeyConfigurationError) as refused:
        load_node_encryption_private_key()

    # Nothing of the file's content is repeated in the message.
    assert "BEGIN" not in str(refused.value)


# --- Node: opening a package with the Node's own key ----------------------------------------


@pytest.fixture
def signed_by_central(tmp_path, monkeypatch):
    """Central's signing key, with its public half as this Node's trust
    anchor."""
    signing_key = Ed25519PrivateKey.generate()
    anchor = tmp_path / "package-signing-public.key"
    anchor.write_bytes(_public_pem(signing_key))
    monkeypatch.setattr("linuxlab.sync.trust._TRUST_ANCHOR_PATH", anchor)
    return signing_key


def _package(signing_key, node_key, payload=None):
    return build_exam_package(
        payload or {"format_version": 1, "paper": "đề thi"},
        exam_session_public_id=uuid.uuid4(),
        target_node_id=uuid.uuid4(),
        unlock_not_before=datetime(2027, 3, 12, 0, 30, tzinfo=UTC),
        node_public_key=node_key.public_key(),
        signing_private_key=signing_key,
    )


def test_the_node_opens_a_package_with_its_own_key_and_the_code(
    key_file, node_key, signed_by_central
):
    built = _package(signed_by_central, node_key)

    opened = open_exam_package_on_this_node(built.package_bytes, built.unlock_code)

    assert opened.manifest == built.manifest
    assert opened.payload_bytes == '{"format_version":1,"paper":"đề thi"}'.encode()


def test_the_package_is_verified_again_before_it_is_opened(key_file, node_key, signed_by_central):
    """What is stored on the Node between import and unlock is checked
    against Central's key once more: a package changed in the meantime
    does not open."""
    forged = _package(Ed25519PrivateKey.generate(), node_key)

    with pytest.raises(PackageVerificationError, match="signature"):
        open_exam_package_on_this_node(forged.package_bytes, forged.unlock_code)


def test_a_wrong_code_opens_nothing_on_the_node(key_file, node_key, signed_by_central):
    built = _package(signed_by_central, node_key)
    wrong = ("B" if built.unlock_code[0] == "A" else "A") + built.unlock_code[1:]

    with pytest.raises(ExamPackageUnlockError) as refused:
        open_exam_package_on_this_node(built.package_bytes, wrong)

    assert refused.value.reason == "wrong_code"


def test_a_package_for_another_node_key_opens_nothing(key_file, signed_by_central):
    built = _package(signed_by_central, X25519PrivateKey.generate())

    with pytest.raises(ExamPackageUnlockError) as refused:
        open_exam_package_on_this_node(built.package_bytes, built.unlock_code)

    assert refused.value.reason == "wrong_node_key"
