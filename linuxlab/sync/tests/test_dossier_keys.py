"""Phase 2 backlog E13 (ADR-019 point 3; ADR-017 point 9; requirement
R43): the Ed25519 key a Node signs its session dossiers with. The Node
keeps the private half in a file at a fixed path; Central keeps the
public half against the Node's registration -- and keeps the keys the
Node had before, because a dossier signed last year must still verify.
"""

import base64
import io
import os
import uuid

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

from linuxlab.sync.authentication import issue_node_registration, revoke_node_registration
from linuxlab.sync.dossier_keys import (
    DossierSignatureError,
    NodeSigningKeyConfigurationError,
    NodeSigningKeyError,
    known_node_signing_key,
    node_signing_key_fingerprint,
    node_signing_public_key_pem,
    register_node_signing_key,
    sign_dossier_manifest,
    signing_key_fingerprint,
    verify_dossier_signature,
)
from linuxlab.sync.models import NodeSigningKey

MANIFEST = b'{"format_version":1,"type":"exam-session-dossier"}'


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
    return Ed25519PrivateKey.generate()


@pytest.fixture
def key_file(tmp_path, monkeypatch, node_key):
    """This Node's private signing key file, at the path the loader reads."""
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(_private_pem(node_key))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)
    return path


# --- Central: the signing keys of a Node -----------------------------------------------------


@pytest.mark.django_db
def test_a_registered_key_is_known_for_its_node_by_its_fingerprint(node_id, node_key):
    registered = register_node_signing_key(node_id, _public_pem(node_key))

    fingerprint = signing_key_fingerprint(_raw(node_key.public_key()))
    assert registered.node_id == node_id
    assert registered.fingerprint == fingerprint
    assert registered.replaced_fingerprint is None
    assert registered.unchanged is False
    known = known_node_signing_key(node_id, fingerprint)
    assert known.public_key == _raw(node_key.public_key())
    assert known.state == "active"
    row = NodeSigningKey.objects.get(node_id=node_id)
    assert (row.state, row.fingerprint, row.retired_at) == ("active", fingerprint, None)


@pytest.mark.django_db
def test_a_replaced_key_is_retired_and_still_known(node_id, node_key):
    register_node_signing_key(node_id, _public_pem(node_key))
    newer = Ed25519PrivateKey.generate()

    registered = register_node_signing_key(node_id, _public_pem(newer))

    old_fingerprint = signing_key_fingerprint(_raw(node_key.public_key()))
    assert registered.replaced_fingerprint == old_fingerprint
    rows = list(NodeSigningKey.objects.filter(node_id=node_id).order_by("pk"))
    assert [row.state for row in rows] == ["retired", "active"]
    assert rows[0].retired_at is not None
    # A dossier signed before the rotation still verifies on Central.
    old = known_node_signing_key(node_id, old_fingerprint)
    assert (old.state, old.public_key) == ("retired", _raw(node_key.public_key()))
    assert known_node_signing_key(node_id, registered.fingerprint).state == "active"


@pytest.mark.django_db
def test_registering_the_same_key_again_changes_nothing(node_id, node_key):
    register_node_signing_key(node_id, _public_pem(node_key))

    again = register_node_signing_key(node_id, _public_pem(node_key))

    assert again.unchanged is True
    assert again.replaced_fingerprint is None
    assert NodeSigningKey.objects.filter(node_id=node_id).count() == 1


@pytest.mark.django_db
def test_a_retired_key_is_not_registered_again(node_id, node_key):
    register_node_signing_key(node_id, _public_pem(node_key))
    register_node_signing_key(node_id, _public_pem(Ed25519PrivateKey.generate()))

    with pytest.raises(NodeSigningKeyError, match="retired"):
        register_node_signing_key(node_id, _public_pem(node_key))

    assert NodeSigningKey.objects.filter(node_id=node_id).count() == 2


@pytest.mark.django_db
def test_a_key_of_one_node_is_not_known_for_another(node_id, node_key):
    other_node = issue_node_registration("Phòng máy B").node_id
    register_node_signing_key(node_id, _public_pem(node_key))
    fingerprint = signing_key_fingerprint(_raw(node_key.public_key()))

    assert known_node_signing_key(other_node, fingerprint) is None
    assert known_node_signing_key(node_id, "0" * 64) is None
    assert known_node_signing_key("phong-may-a", fingerprint) is None


@pytest.mark.django_db
def test_a_revoked_node_keeps_the_keys_its_old_dossiers_were_signed_with(node_id, node_key):
    registered = register_node_signing_key(node_id, _public_pem(node_key))
    revoke_node_registration(node_id)

    assert known_node_signing_key(node_id, registered.fingerprint) is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "pem",
    [
        b"",
        b"not a key",
        b"-----BEGIN PUBLIC KEY-----\nnot valid\n-----END PUBLIC KEY-----\n",
        _public_pem(X25519PrivateKey.generate()),
        # The private half must never be handed to Central.
        _private_pem(Ed25519PrivateKey.generate()),
        "text, not bytes",
    ],
)
def test_only_an_ed25519_public_key_in_pem_is_registered(node_id, pem):
    with pytest.raises(NodeSigningKeyError, match="Ed25519 public key"):
        register_node_signing_key(node_id, pem)

    assert not NodeSigningKey.objects.exists()


@pytest.mark.django_db
def test_a_key_is_registered_only_for_a_node_with_an_active_registration(central, node_key):
    with pytest.raises(NodeSigningKeyError, match="no active registration"):
        register_node_signing_key(uuid.uuid4(), _public_pem(node_key))
    with pytest.raises(NodeSigningKeyError, match="UUID"):
        register_node_signing_key("phong-may-a", _public_pem(node_key))


@pytest.mark.django_db
def test_keys_are_registered_on_central_only(node_id, node_key, settings):
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = False

    with pytest.raises(NodeSigningKeyError, match="deployment profile"):
        register_node_signing_key(node_id, _public_pem(node_key))


@pytest.mark.django_db
def test_key_rows_are_written_only_by_the_registration_function(node_id, node_key):
    register_node_signing_key(node_id, _public_pem(node_key))
    row = NodeSigningKey.objects.get(node_id=node_id)

    with pytest.raises(ValueError, match="cannot be created"):
        NodeSigningKey.objects.create(node_id=node_id, public_key="x", fingerprint="y")
    with pytest.raises(ValueError, match="immutable"):
        NodeSigningKey.objects.filter(pk=row.pk).update(fingerprint="0" * 64)
    with pytest.raises(ValueError, match="cannot be created or modified"):
        row.save()
    with pytest.raises(ValueError, match="immutable"):
        row.delete()


# --- Central: the operator command ------------------------------------------------------------


@pytest.mark.django_db
def test_the_operator_registers_a_key_from_a_file_and_sees_its_fingerprint(
    node_id, node_key, tmp_path
):
    key_path = tmp_path / "node-a-dossier.pem"
    key_path.write_bytes(_public_pem(node_key))
    out = io.StringIO()

    call_command(
        "manage_sync_node",
        "set-dossier-key",
        str(node_id),
        "--public-key-file",
        str(key_path),
        stdout=out,
    )

    fingerprint = signing_key_fingerprint(_raw(node_key.public_key()))
    assert f"node_id: {node_id}" in out.getvalue()
    assert f"fingerprint: {fingerprint}" in out.getvalue()
    assert known_node_signing_key(node_id, fingerprint) is not None


@pytest.mark.django_db
def test_the_command_says_which_key_was_replaced(node_id, node_key, tmp_path):
    register_node_signing_key(node_id, _public_pem(node_key))
    key_path = tmp_path / "newer.pem"
    key_path.write_bytes(_public_pem(Ed25519PrivateKey.generate()))
    out = io.StringIO()

    call_command(
        "manage_sync_node",
        "set-dossier-key",
        str(node_id),
        "--public-key-file",
        str(key_path),
        stdout=out,
    )

    replaced = signing_key_fingerprint(_raw(node_key.public_key()))
    assert f"replaced: {replaced}" in out.getvalue()


@pytest.mark.django_db
def test_the_command_refuses_what_is_not_a_key_or_not_a_file(node_id, tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_bytes(b"not a key")

    with pytest.raises(CommandError, match="Ed25519 public key"):
        call_command(
            "manage_sync_node", "set-dossier-key", str(node_id), "--public-key-file", str(bad)
        )
    with pytest.raises(CommandError, match="cannot read"):
        call_command(
            "manage_sync_node",
            "set-dossier-key",
            str(node_id),
            "--public-key-file",
            str(tmp_path / "missing.pem"),
        )
    assert not NodeSigningKey.objects.exists()


# --- Node: the private key file ---------------------------------------------------------------


def test_the_fixed_path_is_under_the_linuxlab_key_directory():
    from linuxlab.sync import dossier_keys

    assert str(dossier_keys._PRIVATE_KEY_PATH) == "/etc/linuxlab/keys/dossier-signing.key"


def test_the_node_shows_its_public_key_and_fingerprint_for_central(key_file, node_key):
    assert node_signing_public_key_pem() == _public_pem(node_key)
    assert node_signing_key_fingerprint() == signing_key_fingerprint(_raw(node_key.public_key()))


@pytest.mark.django_db
def test_what_the_node_shows_is_what_central_registers(key_file, node_id):
    registered = register_node_signing_key(node_id, node_signing_public_key_pem())

    assert registered.fingerprint == node_signing_key_fingerprint()


def test_a_missing_key_file_is_a_configuration_error(tmp_path, monkeypatch):
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", tmp_path / "none.key")

    with pytest.raises(NodeSigningKeyConfigurationError, match="cannot read"):
        sign_dossier_manifest(MANIFEST)


def test_a_directory_is_not_a_key_file(tmp_path, monkeypatch):
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", tmp_path)

    with pytest.raises(NodeSigningKeyConfigurationError):
        sign_dossier_manifest(MANIFEST)


def test_a_symlink_to_a_key_is_refused(tmp_path, monkeypatch, node_key):
    real = tmp_path / "real.key"
    real.write_bytes(_private_pem(node_key))
    link = tmp_path / "dossier-signing.key"
    os.symlink(real, link)
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", link)

    with pytest.raises(NodeSigningKeyConfigurationError, match="cannot read"):
        sign_dossier_manifest(MANIFEST)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"-----BEGIN PRIVATE KEY-----\nnot valid\n-----END PRIVATE KEY-----\n",
        _private_pem(X25519PrivateKey.generate()),
        _public_pem(Ed25519PrivateKey.generate()),
    ],
)
def test_only_an_unencrypted_ed25519_private_key_is_accepted(tmp_path, monkeypatch, content):
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(content)
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)

    with pytest.raises(NodeSigningKeyConfigurationError) as refused:
        sign_dossier_manifest(MANIFEST)

    # Nothing of the file's content is repeated in the message.
    assert "BEGIN" not in str(refused.value)


# --- Signing and verifying -------------------------------------------------------------------


def test_the_node_signs_and_anyone_verifies_with_the_public_half(key_file, node_key):
    signed = sign_dossier_manifest(MANIFEST)

    assert signed.algorithm == "ed25519"
    assert signed.public_key == _raw(node_key.public_key())
    assert signed.key_fingerprint == signing_key_fingerprint(signed.public_key)
    assert len(signed.signature) == 64
    verify_dossier_signature(MANIFEST, signed.signature, signed.public_key)


def test_the_signature_holds_nothing_of_the_private_key(key_file, node_key):
    signed = sign_dossier_manifest(MANIFEST)

    private_raw = node_key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    for part in (signed.signature, signed.public_key):
        assert private_raw not in part
    assert base64.b64encode(private_raw).decode() not in repr(signed)


def test_a_changed_manifest_does_not_verify(key_file):
    signed = sign_dossier_manifest(MANIFEST)

    with pytest.raises(DossierSignatureError):
        verify_dossier_signature(MANIFEST + b" ", signed.signature, signed.public_key)


def test_another_key_does_not_verify(key_file):
    signed = sign_dossier_manifest(MANIFEST)
    other = _raw(Ed25519PrivateKey.generate().public_key())

    with pytest.raises(DossierSignatureError):
        verify_dossier_signature(MANIFEST, signed.signature, other)


@pytest.mark.parametrize(
    ("signature", "public_key"),
    [
        (b"", b"\x00" * 32),
        (b"\x00" * 64, b""),
        (b"\x00" * 64, b"\x00" * 31),
        ("text", b"\x00" * 32),
        (b"\x00" * 64, "text"),
    ],
)
def test_a_malformed_signature_or_key_is_refused_not_crashed_on(signature, public_key):
    with pytest.raises(DossierSignatureError):
        verify_dossier_signature(MANIFEST, signature, public_key)


def test_only_bytes_are_signed(key_file):
    with pytest.raises(TypeError):
        sign_dossier_manifest("text")
