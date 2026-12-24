"""The kiosk credential of a workstation (Phase 2 backlog E19; ADR-020
points 4 and 6; requirement R31).

At the `kiosk` protection level every workstation presents the credential
that the exam-mode profile (deploy/exam-mode/) holds: a TLS client
certificate of its own, issued by this Node's kiosk certificate authority
to one registered label. The workstation draws the private key and never
gives it away; the Node signs a certificate request and keeps, per
certificate, its SHA-256 fingerprint, its dates and whether it was
revoked. No Internet is involved.

Who checks what:

    Caddy     completes the TLS handshake: the browser holds the private
              key, and the certificate was signed by the kiosk authority
              and is in date. It hands the fingerprint on in one header,
              together with a token only Caddy and this Node know.
    LinuxLab  believes that header only with the token, and then asks its
              own records: is this fingerprint one it issued, in force,
              and issued to the machine that is asking.

What a credential shows: the exam-mode profile was installed on that
machine, and gave the certificate to a kiosk browser there. It is not
remote attestation. It does not prove that the machine is locked down at
this moment to anyone who does not trust its administrator, and nothing
here says that it does.

A session at any level but `supervised` is held to this rule. There is no
way down: a machine that fails is refused, whatever the cause.
"""

import datetime
import hmac
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.labels import clean_label
from linuxlab.exam.models import ExamKioskCredential, ExamSession

_KEY_DIRECTORY = Path("/etc/linuxlab/keys")
_CA_KEY = "kiosk-ca.key"
_CA_CERTIFICATE = "kiosk-ca.crt"
_PROXY_TOKEN = "kiosk-proxy.token"

# What Caddy sets on every request it hands on, over whatever the browser
# sent under these names (deploy/caddy/Caddyfile.node-kiosk.example).
_FINGERPRINT_HEADER = "X-LinuxLab-Kiosk-Fingerprint"
_PROXY_HEADER = "X-LinuxLab-Kiosk-Proxy"

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,200}")

DEFAULT_DAYS = 365
_MAX_DAYS = 825
_REASON_LIMIT = 1000
# A workstation's clock may be a little behind the Node's.
_BACKDATED = datetime.timedelta(minutes=5)

# Why a machine is refused at the kiosk level. The first two are about
# the Node's own setup and no fault of the machine; the rest are about
# the machine and what it presented.
NOT_CONFIGURED = "verification_not_configured"
PROXY_NOT_TRUSTED = "proxy_not_trusted"
NOT_REGISTERED = "not_registered"
MISSING = "credential_missing"
UNKNOWN = "credential_unknown"
REVOKED = "credential_revoked"
EXPIRED = "credential_expired"
OTHER_WORKSTATION = "credential_other_workstation"

_CONFIGURATION_REASONS = frozenset({NOT_CONFIGURED, PROXY_NOT_TRUSTED})


class KioskConfigurationError(Exception):
    """This Node's kiosk key files are missing or not what they must be."""


class KioskCredentialError(ValueError):
    """A credential could not be issued or revoked as asked."""


class KioskRefused(Exception):
    """The session is held at the kiosk level and the machine that asks
    does not meet it. `reason` is one of the values above."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)

    @property
    def is_configuration(self):
        """The Node itself is not set up to verify: the machine may be
        perfectly in order."""
        return self.reason in _CONFIGURATION_REASONS

    @property
    def category(self):
        return "configuration" if self.is_configuration else "credential"


@dataclass(frozen=True)
class Presented:
    """What the reverse proxy vouches for about one request: the
    fingerprint of the client certificate the browser proved to hold (""
    for none), or `problem`, a reason why nothing can be believed."""

    fingerprint: str = ""
    problem: str = ""


# --- the Node's key files -------------------------------------------------------------------


def _read(name):
    """O_NOFOLLOW, O_NONBLOCK and fstat() on the same descriptor: the
    reader of linuxlab.sync.exam_keys."""
    path = _KEY_DIRECTORY / name
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise KioskConfigurationError(f"{path} is not a regular file")
            return handle.read()
    except OSError as exc:
        raise KioskConfigurationError(f"cannot read {path}: {exc.strerror}") from exc


def _proxy_token():
    try:
        token = _read(_PROXY_TOKEN).decode("ascii").strip()
    except UnicodeDecodeError:
        token = ""
    if not _TOKEN.fullmatch(token):
        raise KioskConfigurationError(
            f"{_KEY_DIRECTORY / _PROXY_TOKEN} does not hold a token of 32 to 200 "
            "letters, digits, hyphens or underscores"
        )
    return token


def _load_ca():
    key_path, certificate_path = _KEY_DIRECTORY / _CA_KEY, _KEY_DIRECTORY / _CA_CERTIFICATE
    key_pem, certificate_pem = _read(_CA_KEY), _read(_CA_CERTIFICATE)
    try:
        key = load_pem_private_key(key_pem, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        key = None  # The library's own message is not repeated.
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise KioskConfigurationError(
            f"{key_path} is not an unencrypted elliptic-curve private key in PEM form"
        )
    try:
        certificate = x509.load_pem_x509_certificate(certificate_pem)
    except ValueError:
        raise KioskConfigurationError(f"{certificate_path} is not a certificate in PEM form") from None
    if certificate.public_key() != key.public_key():
        raise KioskConfigurationError(f"{certificate_path} does not belong to {key_path}")
    try:
        is_ca = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        is_ca = False
    if not is_ca:
        raise KioskConfigurationError(f"{certificate_path} is not that of a certificate authority")
    return key, certificate


def verification_problem():
    """Why this Node cannot verify a kiosk credential, as text for an
    operator; "" when it can."""
    try:
        _proxy_token()
    except KioskConfigurationError as exc:
        return str(exc)
    return ""


def certificate_authority():
    """The certificate of this Node's kiosk authority, after checking
    that it can issue. KioskConfigurationError otherwise."""
    return _load_ca()[1]


# --- issuing and revoking -------------------------------------------------------------------


def _require_node():
    if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
        raise KioskConfigurationError(
            "kiosk credentials are not handled on this deployment profile"
        )


def _clean_reason(reason):
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason:
        raise KioskCredentialError("a reason is required")
    if len(reason) > _REASON_LIMIT:
        raise KioskCredentialError(f"the reason is longer than {_REASON_LIMIT} characters")
    return reason


def _parse_request(csr_pem):
    """(label, public key) of a workstation's certificate request."""
    problem = "not a certificate request of a workstation in PEM form"
    if not isinstance(csr_pem, bytes):
        raise KioskCredentialError(problem)
    try:
        request = x509.load_pem_x509_csr(csr_pem)
        public_key = request.public_key()
        signed = request.is_signature_valid
        names = request.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    except (ValueError, UnsupportedAlgorithm, InvalidSignature):
        raise KioskCredentialError(problem) from None
    if not signed:
        raise KioskCredentialError("the request was not signed with the key it names")
    if not (
        (isinstance(public_key, ec.EllipticCurvePublicKey) and public_key.key_size >= 256)
        or (isinstance(public_key, rsa.RSAPublicKey) and public_key.key_size >= 2048)
    ):
        raise KioskCredentialError("the key of the request is too weak or of an unknown kind")
    if len(names) != 1:
        raise KioskCredentialError("the request does not name one workstation")
    try:
        return clean_label(names[0].value), public_key
    except ValueError as exc:
        raise KioskCredentialError(str(exc)) from exc


def _certificate(label, public_key, ca_key, ca_certificate, not_before, not_after):
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)]))
        .issuer_name(ca_certificate.subject)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_certificate.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )


def issue_credential(csr_pem, *, days=DEFAULT_DAYS, replace_reason=""):
    """Sign a workstation's certificate request and return
    (ExamKioskCredential, certificate in PEM). The label is the common
    name of the request; the private key never leaves the workstation.

    A workstation has one credential in force. Issuing another takes
    `replace_reason`, and revokes the one before it in the same step."""
    _require_node()
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= _MAX_DAYS:
        raise KioskCredentialError(f"days must be a whole number from 1 to {_MAX_DAYS}")
    label, public_key = _parse_request(csr_pem)
    ca_key, ca_certificate = _load_ca()
    now = timezone.now().replace(microsecond=0)
    not_after = now + datetime.timedelta(days=days)
    if not_after > ca_certificate.not_valid_after_utc:
        raise KioskCredentialError(
            "the credential would outlive the kiosk certificate authority, which ends on "
            f"{ca_certificate.not_valid_after_utc.date().isoformat()}"
        )
    certificate = _certificate(
        label, public_key, ca_key, ca_certificate, now - _BACKDATED, not_after
    )
    with transaction.atomic():
        current = (
            ExamKioskCredential.objects.select_for_update()
            .filter(workstation_label=label, revoked_at__isnull=True)
            .first()
        )
        if current is not None:
            if not replace_reason:
                raise KioskCredentialError(
                    f"workstation {label} already has a credential in force; "
                    "give a reason to replace it"
                )
            _revoke(current, _clean_reason(replace_reason))
        credential = ExamKioskCredential.objects.create(
            workstation_label=label,
            fingerprint=certificate.fingerprint(hashes.SHA256()).hex(),
            not_before=certificate.not_valid_before_utc,
            not_after=certificate.not_valid_after_utc,
            issued_at=now,
        )
    return credential, certificate.public_bytes(Encoding.PEM)


def _revoke(credential, reason):
    credential.revoked_at = timezone.now()
    credential.revoke_reason = reason
    credential.save(update_fields=["revoked_at", "revoke_reason"])


def revoke_credential(label, *, reason):
    """End the credential in force of one workstation, at once: the next
    request that presents it in a kiosk session is refused."""
    _require_node()
    reason = _clean_reason(reason)
    try:
        label = clean_label(label)
    except ValueError as exc:
        raise KioskCredentialError(str(exc)) from exc
    with transaction.atomic():
        credential = (
            ExamKioskCredential.objects.select_for_update()
            .filter(workstation_label=label, revoked_at__isnull=True)
            .first()
        )
        if credential is None:
            raise KioskCredentialError(f"workstation {label} has no credential in force")
        _revoke(credential, reason)
    return credential


# --- verifying ------------------------------------------------------------------------------


def presented_credential(request):
    """What this request proves about a client certificate. The header
    with the fingerprint is believed only beside the token of the reverse
    proxy: a browser can send any header, and a fingerprint is no
    secret."""
    try:
        token = _proxy_token()
    except KioskConfigurationError:
        return Presented(problem=NOT_CONFIGURED)
    given = request.headers.get(_PROXY_HEADER, "")
    if not hmac.compare_digest(given.encode("utf-8", "replace"), token.encode("ascii")):
        return Presented(problem=PROXY_NOT_TRUSTED)
    fingerprint = request.headers.get(_FINGERPRINT_HEADER, "")
    # Without a certificate Caddy hands on an empty value, or (2.6) the
    # name of its own placeholder.
    return Presented(fingerprint if _FINGERPRINT.fullmatch(fingerprint) else "")


def _find(fingerprint):
    return ExamKioskCredential.objects.filter(fingerprint=fingerprint).first()


def credential_problem(workstation, presented, *, now=None):
    """Why the machine registered as `workstation` does not meet the
    kiosk level with what it `presented`, as one of the reasons above;
    "" when it does."""
    if presented is not None and presented.problem:
        return presented.problem
    if presented is None or not presented.fingerprint:
        return MISSING
    credential = _find(presented.fingerprint)
    if credential is None:
        return UNKNOWN
    if credential.revoked_at is not None:
        return REVOKED
    now = now if now is not None else timezone.now()
    if not credential.not_before <= now < credential.not_after:
        return EXPIRED
    # Last what depends on the browser: a machine is told what is wrong
    # with its credential before anyone registers it.
    if not workstation:
        return NOT_REGISTERED
    if credential.workstation_label != workstation:
        return OTHER_WORKSTATION
    return ""


def needs_credential(session):
    """Whether the session's machines must present one. Any stored level
    but `supervised` does: an unknown value is no way around the rule."""
    return session.protection_level != ExamSession.ProtectionLevel.SUPERVISED


def session_problem(session, workstation, presented):
    """credential_problem() for a session that needs a credential; "" for
    one that does not."""
    if not needs_credential(session):
        return ""
    return credential_problem(workstation, presented)


def credential_evidence(session, presented):
    """What the event of a sign-in records about the credential: which
    one it was, never the credential itself. Empty at the supervised
    level."""
    if not needs_credential(session):
        return {}
    return {"kiosk_credential": str(_find(presented.fingerprint).public_id)}
