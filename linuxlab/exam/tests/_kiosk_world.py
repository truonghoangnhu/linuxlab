"""Kiosk credentials for the tests of Phase 2 backlog E19: a certificate
authority of the room, certificate requests as a workstation makes them,
and requests as the Node's reverse proxy hands them on. Every key here is
drawn for one test run."""

import datetime

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

from linuxlab.exam import kiosk

PROXY_TOKEN = "proxy-token-of-the-tests-0123456789abcdef"


def name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def pem(private_key):
    return private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def make_ca(common_name="LinuxLab kiosk CA", *, days=3650, ca=True, key=None):
    key = key or ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name(common_name))
        .issuer_name(name(common_name))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, certificate


def make_request(label="M01", key=None):
    """A workstation's certificate request, in PEM."""
    key = key or ec.generate_private_key(ec.SECP256R1())
    request = x509.CertificateSigningRequestBuilder().subject_name(name(label)).sign(
        key, hashes.SHA256()
    )
    return request.public_bytes(Encoding.PEM)


def install_key_files(directory, monkeypatch):
    """The Node's three kiosk files, in a directory of the test."""
    key, certificate = make_ca()
    (directory / "kiosk-ca.key").write_bytes(pem(key))
    (directory / "kiosk-ca.crt").write_bytes(certificate.public_bytes(Encoding.PEM))
    (directory / "kiosk-proxy.token").write_text(PROXY_TOKEN + "\n")
    monkeypatch.setattr(kiosk, "_KEY_DIRECTORY", directory)
    return directory


def through_proxy(client, fingerprint="", token=PROXY_TOKEN):
    """Make every request of this test client look the way the Node's
    reverse proxy hands it on from a browser that presented the
    certificate with this fingerprint (none, when empty)."""
    client.defaults["HTTP_X_LINUXLAB_KIOSK_PROXY"] = token
    client.defaults["HTTP_X_LINUXLAB_KIOSK_FINGERPRINT"] = fingerprint
    return client
