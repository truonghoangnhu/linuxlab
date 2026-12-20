"""The cryptography of an exam package, in one place (ADR-019 points 2
and 4; requirements R07, R17, R41).

Nothing here is a primitive written by hand: X25519, HKDF-SHA256 and
ChaCha20-Poly1305 all come from the `cryptography` package. This module
only fixes how they are put together, and
linuxlab/publication/tests/test_exam_crypto.py pins that with a vector
computed outside it.

The payload is encrypted under a random 256-bit CONTENT KEY with
ChaCha20-Poly1305; the manifest bytes are the associated data, so a
payload opens under its own manifest and no other.

The content key is WRAPPED for one Node and one session unlock code:

    shared secret = X25519(ephemeral private key, Node public key)
    wrapping key  = HKDF-SHA256(salt = CONTEXT,
                                ikm  = shared secret || unlock code,
                                info = "content key wrap"
                                       || ephemeral public key
                                       || Node public key)
    wrapped key   = ChaCha20-Poly1305(wrapping key, nonce,
                                      content key, aad = CONTEXT)

So unwrapping takes the Node's private key AND the code. Whoever holds
only the file has neither; the Node's administrator has the key but not
the code, and the code is 100 random bits, far beyond guessing against
the file. Both inputs have a fixed length (32 bytes, 20 characters), so
their concatenation cannot be read two ways.

A fresh ephemeral key is made for every package, so no wrapping key is
ever used twice; the nonces are random all the same and travel in the
manifest.
"""

import hashlib
import secrets
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

# RFC 4648 base32: no 0, 1, 8 or 9 to mistake for O, I or B.
UNLOCK_CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
# 20 characters of 5 bits each: 100 bits (ADR-019 point 4).
UNLOCK_CODE_LENGTH = 20
_UNLOCK_CODE_GROUP = 5

CONTENT_KEY_BYTES = 32
PUBLIC_KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
WRAPPED_KEY_BYTES = CONTENT_KEY_BYTES + TAG_BYTES

_CONTEXT = b"LinuxLab exam package v1"
_WRAP_INFO = b"content key wrap"


class UnlockError(Exception):
    """The wrapped key or the payload did not open: another key, another
    code, or bytes that were changed. Which of these, the cipher does not
    say."""


@dataclass(frozen=True)
class WrappedKey:
    ephemeral_public_key: bytes
    nonce: bytes
    ciphertext: bytes


# --- the session unlock code ------------------------------------------------------------


def new_unlock_code():
    """A fresh session unlock code, in the form it is stored and compared
    in: 20 base32 characters, no separators."""
    return "".join(secrets.choice(UNLOCK_CODE_ALPHABET) for _ in range(UNLOCK_CODE_LENGTH))


def format_unlock_code(code):
    """The code as it is shown to a person: groups of five."""
    code = normalize_unlock_code(code)
    return "-".join(
        code[start : start + _UNLOCK_CODE_GROUP]
        for start in range(0, UNLOCK_CODE_LENGTH, _UNLOCK_CODE_GROUP)
    )


def normalize_unlock_code(typed):
    """The code as typed by a person -- hyphens, spaces and small letters
    allowed -- in its stored form. ValueError when it cannot be a code."""
    if not isinstance(typed, str):
        raise ValueError("the unlock code must be text")  # noqa: TRY004
    code = "".join(typed.split()).replace("-", "").upper()
    if len(code) != UNLOCK_CODE_LENGTH or not set(code) <= set(UNLOCK_CODE_ALPHABET):
        raise ValueError(
            f"the unlock code is {UNLOCK_CODE_LENGTH} characters, letters A-Z and digits 2-7"
        )
    return code


# --- keys ---------------------------------------------------------------------------------


def new_content_key():
    return secrets.token_bytes(CONTENT_KEY_BYTES)


def _raw(public_key):
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def public_key_fingerprint(public_key):
    """How a Node's encryption key is named in a manifest and to a person:
    the SHA-256 of its 32 public bytes, in hex."""
    return hashlib.sha256(_raw(public_key)).hexdigest()


def _wrapping_key(shared_secret, unlock_code, ephemeral_public, recipient_public):
    return HKDF(
        algorithm=hashes.SHA256(),
        length=CONTENT_KEY_BYTES,
        salt=_CONTEXT,
        info=_WRAP_INFO + ephemeral_public + recipient_public,
    ).derive(shared_secret + unlock_code.encode("ascii"))


def _check_content_key(content_key):
    if not isinstance(content_key, bytes) or len(content_key) != CONTENT_KEY_BYTES:
        raise ValueError(f"the content key must be {CONTENT_KEY_BYTES} bytes")


def _wrap_content_key(
    content_key, *, recipient_public_key, unlock_code, ephemeral_private_key, nonce
):
    # The deterministic core, for the fixed vector. Outside the tests the
    # ephemeral key and the nonce always come from wrap_content_key().
    _check_content_key(content_key)
    unlock_code = normalize_unlock_code(unlock_code)
    ephemeral_public = _raw(ephemeral_private_key.public_key())
    wrapping_key = _wrapping_key(
        ephemeral_private_key.exchange(recipient_public_key),
        unlock_code,
        ephemeral_public,
        _raw(recipient_public_key),
    )
    return WrappedKey(
        ephemeral_public_key=ephemeral_public,
        nonce=nonce,
        ciphertext=ChaCha20Poly1305(wrapping_key).encrypt(nonce, content_key, _CONTEXT),
    )


def wrap_content_key(content_key, *, recipient_public_key, unlock_code):
    """Wrap `content_key` so that only the holder of the private half of
    `recipient_public_key` who also knows `unlock_code` gets it back."""
    return _wrap_content_key(
        content_key,
        recipient_public_key=recipient_public_key,
        unlock_code=unlock_code,
        ephemeral_private_key=X25519PrivateKey.generate(),
        nonce=new_nonce(),
    )


def unwrap_content_key(wrapped, *, recipient_private_key, unlock_code):
    """The content key, or UnlockError. A code that cannot be a code at
    all is a ValueError, raised before any key is derived."""
    unlock_code = normalize_unlock_code(unlock_code)
    if (
        len(wrapped.ephemeral_public_key) != PUBLIC_KEY_BYTES
        or len(wrapped.nonce) != NONCE_BYTES
        or len(wrapped.ciphertext) != WRAPPED_KEY_BYTES
    ):
        raise UnlockError("the wrapped content key is malformed")
    try:
        shared_secret = recipient_private_key.exchange(
            X25519PublicKey.from_public_bytes(wrapped.ephemeral_public_key)
        )
    except ValueError as exc:
        # A point of low order gives an all-zero secret; the library
        # refuses it.
        raise UnlockError("the wrapped content key is malformed") from exc
    wrapping_key = _wrapping_key(
        shared_secret,
        unlock_code,
        wrapped.ephemeral_public_key,
        _raw(recipient_private_key.public_key()),
    )
    try:
        return ChaCha20Poly1305(wrapping_key).decrypt(wrapped.nonce, wrapped.ciphertext, _CONTEXT)
    except InvalidTag as exc:
        raise UnlockError("the content key does not open with this key and code") from exc


# --- the payload --------------------------------------------------------------------------


def new_nonce():
    return secrets.token_bytes(NONCE_BYTES)


def encrypt_payload(plaintext, *, content_key, nonce, associated_data):
    """The ciphertext of `plaintext` under `content_key`, bound to
    `associated_data`. The nonce is chosen first (new_nonce()) because it
    travels in the manifest, and the manifest is the associated data. A
    content key encrypts one payload and no more."""
    _check_content_key(content_key)
    if not isinstance(nonce, bytes) or len(nonce) != NONCE_BYTES:
        raise ValueError(f"the payload nonce must be {NONCE_BYTES} bytes")
    return ChaCha20Poly1305(content_key).encrypt(nonce, plaintext, associated_data)


def decrypt_payload(ciphertext, *, content_key, nonce, associated_data):
    _check_content_key(content_key)
    if len(nonce) != NONCE_BYTES:
        raise UnlockError("the payload nonce is malformed")
    try:
        return ChaCha20Poly1305(content_key).decrypt(nonce, ciphertext, associated_data)
    except InvalidTag as exc:
        raise UnlockError("the payload does not open with this key and manifest") from exc
