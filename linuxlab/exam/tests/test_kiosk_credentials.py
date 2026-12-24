"""Phase 2 backlog E19 (ADR-020 points 4 and 6; requirement R31): the
kiosk credential -- issuing, replacing and revoking it, and what the Node
makes of one that is presented."""

import datetime
import io
import os

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.utils import timezone

from linuxlab.exam import kiosk
from linuxlab.exam.kiosk import (
    KioskConfigurationError,
    KioskCredentialError,
    Presented,
    credential_problem,
    issue_credential,
    presented_credential,
    revoke_credential,
    verification_problem,
)
from linuxlab.exam.models import ExamKioskCredential
from linuxlab.exam.tests._kiosk_world import (
    PROXY_TOKEN,
    install_key_files,
    make_ca,
    make_request,
    pem,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True


@pytest.fixture
def keys(tmp_path, monkeypatch):
    directory = tmp_path / "keys"
    directory.mkdir()
    return install_key_files(directory, monkeypatch)


def _fingerprint(certificate_pem):
    return x509.load_pem_x509_certificate(certificate_pem).fingerprint(hashes.SHA256()).hex()


# --- issuing --------------------------------------------------------------------------------


def test_a_request_becomes_a_client_certificate_of_this_workstation_only(keys):
    csr = make_request("M12")

    credential, certificate_pem = issue_credential(csr, days=200)

    certificate = x509.load_pem_x509_certificate(certificate_pem)
    ca = x509.load_pem_x509_certificate((keys / "kiosk-ca.crt").read_bytes())
    certificate.verify_directly_issued_by(ca)
    assert certificate.subject.rfc4514_string() == "CN=M12"
    assert certificate.public_key() == x509.load_pem_x509_csr(csr).public_key()
    usage = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(usage) == [ExtendedKeyUsageOID.CLIENT_AUTH]
    assert not certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert credential.workstation_label == "M12"
    assert credential.fingerprint == _fingerprint(certificate_pem)
    assert credential.not_after == certificate.not_valid_after_utc
    left = credential.not_after - timezone.now()
    assert datetime.timedelta(days=199) < left <= datetime.timedelta(days=200)


def test_every_workstation_has_a_credential_of_its_own(keys):
    first, _ = issue_credential(make_request("M01"))
    second, _ = issue_credential(make_request("M02"))

    assert first.fingerprint != second.fingerprint
    assert first.public_id != second.public_id


def test_a_second_credential_for_a_workstation_takes_a_reason_and_ends_the_first(keys):
    first, _ = issue_credential(make_request("M12"))

    with pytest.raises(KioskCredentialError, match="M12"):
        issue_credential(make_request("M12"))
    assert ExamKioskCredential.objects.count() == 1

    second, _ = issue_credential(make_request("M12"), replace_reason="thay ổ cứng")
    first.refresh_from_db()
    assert first.revoked_at is not None
    assert first.revoke_reason == "thay ổ cứng"
    assert second.revoked_at is None


def test_the_database_holds_one_credential_in_force_per_workstation(keys):
    credential, _ = issue_credential(make_request("M12"))

    with pytest.raises(IntegrityError), transaction.atomic():
        ExamKioskCredential.objects.create(
            workstation_label="M12",
            fingerprint="0" * 64,
            not_before=credential.not_before,
            not_after=credential.not_after,
            issued_at=credential.issued_at,
        )


def _rsa_request(bits):
    return make_request("M12", key=rsa.generate_private_key(65537, bits))


def _broken_signature():
    # The request of one key, signed by another: somebody else's public key.
    good = x509.load_pem_x509_csr(make_request("M12"))
    der = bytearray(good.public_bytes(Encoding.DER))
    der[-1] ^= 1
    return x509.load_der_x509_csr(bytes(der)).public_bytes(Encoding.PEM)


@pytest.mark.parametrize(
    "csr",
    [
        lambda: b"",
        lambda: b"not a request",
        lambda: "text",
        lambda: make_request("máy 12"),
        lambda: make_request("M" * 21),
        lambda: _rsa_request(1024),
        _broken_signature,
    ],
)
def test_a_request_that_is_not_one_is_refused_and_stores_nothing(keys, csr):
    with pytest.raises(KioskCredentialError):
        issue_credential(csr())

    assert not ExamKioskCredential.objects.exists()


@pytest.mark.parametrize("days", [0, -1, 826, True, "10"])
def test_a_credential_lasts_a_limited_time(keys, days):
    with pytest.raises(KioskCredentialError, match="days"):
        issue_credential(make_request("M12"), days=days)


def test_a_credential_does_not_outlive_the_authority(tmp_path, monkeypatch, keys):
    key, certificate = make_ca(days=30)
    (keys / "kiosk-ca.key").write_bytes(pem(key))
    (keys / "kiosk-ca.crt").write_bytes(certificate.public_bytes(Encoding.PEM))

    with pytest.raises(KioskCredentialError, match="authority"):
        issue_credential(make_request("M12"), days=31)


@pytest.mark.parametrize("missing", ["kiosk-ca.key", "kiosk-ca.crt"])
def test_nothing_is_issued_without_the_authority(keys, missing):
    (keys / missing).unlink()

    with pytest.raises(KioskConfigurationError, match=missing):
        issue_credential(make_request("M12"))


def test_a_certificate_that_is_not_the_authority_of_the_key_is_refused(keys):
    _, other = make_ca()
    (keys / "kiosk-ca.crt").write_bytes(other.public_bytes(Encoding.PEM))
    with pytest.raises(KioskConfigurationError, match="does not belong"):
        issue_credential(make_request("M12"))

    key, leaf = make_ca(ca=False)
    (keys / "kiosk-ca.key").write_bytes(pem(key))
    (keys / "kiosk-ca.crt").write_bytes(leaf.public_bytes(Encoding.PEM))
    with pytest.raises(KioskConfigurationError, match="authority"):
        issue_credential(make_request("M12"))


def test_a_key_file_behind_a_symlink_is_refused(keys):
    (keys / "kiosk-ca.key").rename(keys / "elsewhere.key")
    os.symlink(keys / "elsewhere.key", keys / "kiosk-ca.key")

    with pytest.raises(KioskConfigurationError):
        issue_credential(make_request("M12"))


def test_credentials_are_issued_only_where_exams_are_conducted(keys, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    with pytest.raises(KioskConfigurationError, match="profile"):
        issue_credential(make_request("M12"))


# --- revoking -------------------------------------------------------------------------------


def test_revoking_takes_a_reason_and_happens_once(keys):
    credential, _ = issue_credential(make_request("M12"))
    with pytest.raises(KioskCredentialError, match="reason"):
        revoke_credential("M12", reason="  ")

    revoked = revoke_credential("m12", reason="máy bị mất")

    assert revoked.pk == credential.pk
    assert revoked.revoked_at is not None
    with pytest.raises(KioskCredentialError, match="M12"):
        revoke_credential("M12", reason="lần nữa")


def test_a_credential_is_never_deleted(keys):
    credential, _ = issue_credential(make_request("M12"))

    with pytest.raises(ValueError, match="never deleted"):
        credential.delete()
    with pytest.raises(ValueError, match="never deleted"):
        ExamKioskCredential.objects.all().delete()


# --- what the Node makes of a credential ----------------------------------------------------


@pytest.fixture
def credential(keys):
    return issue_credential(make_request("M12"))[0]


def test_the_credential_of_this_workstation_is_accepted(credential):
    assert credential_problem("M12", Presented(credential.fingerprint)) == ""


def test_what_is_wrong_with_a_credential_is_told_apart(credential):
    presented = Presented(credential.fingerprint)

    assert credential_problem("", presented) == "not_registered"
    assert credential_problem("M12", None) == "credential_missing"
    assert credential_problem("M12", Presented("")) == "credential_missing"
    assert credential_problem("M12", Presented("f" * 64)) == "credential_unknown"
    assert credential_problem("M13", presented) == "credential_other_workstation"
    assert (
        credential_problem("M12", presented, now=credential.not_after) == "credential_expired"
    )
    before = credential.not_before - datetime.timedelta(seconds=1)
    assert credential_problem("M12", presented, now=before) == "credential_expired"
    revoke_credential("M12", reason="mất máy")
    assert credential_problem("M12", presented) == "credential_revoked"


def test_a_configuration_problem_outranks_everything(credential):
    presented = Presented(credential.fingerprint, problem="proxy_not_trusted")

    assert credential_problem("M12", presented) == "proxy_not_trusted"


# --- the trust boundary: what a request says ------------------------------------------------


def _request(**headers):
    return RequestFactory().get("/exam/", **headers)


def test_the_fingerprint_counts_only_with_the_token_of_the_proxy(keys):
    fingerprint = "ab" * 32

    assert presented_credential(
        _request(
            HTTP_X_LINUXLAB_KIOSK_FINGERPRINT=fingerprint, HTTP_X_LINUXLAB_KIOSK_PROXY=PROXY_TOKEN
        )
    ) == Presented(fingerprint)
    for forged in ({}, {"HTTP_X_LINUXLAB_KIOSK_PROXY": ""}, {"HTTP_X_LINUXLAB_KIOSK_PROXY": "é"}):
        assert presented_credential(
            _request(HTTP_X_LINUXLAB_KIOSK_FINGERPRINT=fingerprint, **forged)
        ) == Presented("", problem="proxy_not_trusted")


@pytest.mark.parametrize(
    "value", ["", "{http.request.tls.client.fingerprint}", "ab" * 32 + "," + "ab" * 32, "ab" * 31]
)
def test_anything_but_one_fingerprint_is_no_credential(keys, value):
    # Caddy 2.6 leaves its placeholder as it is when the browser
    # presented no certificate.
    request = _request(
        HTTP_X_LINUXLAB_KIOSK_FINGERPRINT=value, HTTP_X_LINUXLAB_KIOSK_PROXY=PROXY_TOKEN
    )

    assert presented_credential(request) == Presented("")


@pytest.mark.parametrize("content", [None, "", "short", "x" * 31, "có dấu " * 10])
def test_without_a_usable_proxy_token_no_credential_can_be_verified(keys, content):
    path = keys / "kiosk-proxy.token"
    path.unlink()
    if content is not None:
        path.write_text(content)

    assert verification_problem() != ""
    # Not even a request that repeats whatever is in the file.
    request = _request(
        HTTP_X_LINUXLAB_KIOSK_FINGERPRINT="ab" * 32,
        HTTP_X_LINUXLAB_KIOSK_PROXY=content if content and content.isascii() else "",
    )
    assert presented_credential(request) == Presented("", problem="verification_not_configured")


def test_a_configured_node_can_verify(keys):
    assert verification_problem() == ""


# --- the operator's command -----------------------------------------------------------------


def _run(*args):
    out = io.StringIO()
    call_command("manage_node_kiosk_credential", *args, stdout=out)
    return out.getvalue()


def test_the_command_issues_lists_and_revokes(keys, tmp_path):
    for label in ("M01", "M02"):
        (tmp_path / f"{label}.csr").write_bytes(make_request(label))

    issued = _run("issue", "--csr", str(tmp_path / "M01.csr"), str(tmp_path / "M02.csr"))

    assert "M01" in issued
    assert "M02" in issued
    for label in ("M01", "M02"):
        certificate = (tmp_path / f"{label}.crt").read_bytes()
        assert credential_problem(label, Presented(_fingerprint(certificate))) == ""
    assert _run("list").count("in force") == 2
    _run("revoke", "--workstation", "M02", "--reason", "mất máy")
    listed = _run("list")
    assert listed.count("in force") == 1
    assert "revoked" in listed
    assert "mất máy" in listed
    assert "PRIVATE" not in issued + listed


def test_the_command_does_not_overwrite_a_certificate_or_issue_half_a_batch(keys, tmp_path):
    (tmp_path / "M01.csr").write_bytes(make_request("M01"))
    (tmp_path / "M02.csr").write_bytes(b"broken")
    files = (str(tmp_path / "M01.csr"), str(tmp_path / "M02.csr"))

    with pytest.raises(CommandError, match=r"M02\.csr"):
        _run("issue", "--csr", *files)
    assert not ExamKioskCredential.objects.exists()
    assert not (tmp_path / "M01.crt").exists()

    (tmp_path / "M01.crt").write_text("kept")
    with pytest.raises(CommandError, match="exists"):
        _run("issue", "--csr", files[0])
    assert (tmp_path / "M01.crt").read_text() == "kept"
    assert not ExamKioskCredential.objects.exists()


def test_the_command_checks_the_configuration_without_showing_a_secret(keys):
    checked = _run("check")
    assert "OK" in checked
    assert PROXY_TOKEN not in checked

    (keys / "kiosk-proxy.token").unlink()
    with pytest.raises(CommandError, match=r"kiosk-proxy\.token"):
        _run("check")


def test_the_command_is_a_nodes(keys, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False
    with pytest.raises(CommandError):
        _run("list")


def test_the_key_directory_is_the_nodes_fixed_one():
    assert str(kiosk._KEY_DIRECTORY) == "/etc/linuxlab/keys"


def test_the_authority_accepts_an_elliptic_curve_key_of_the_documented_kind():
    key, _ = make_ca()
    assert isinstance(key, ec.EllipticCurvePrivateKey)
