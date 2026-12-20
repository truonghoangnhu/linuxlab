"""Phase 2 backlog E11, part 1 (ADR-019 points 2 and 4; requirements R07,
R17, R41): the one small module that encrypts an exam package -- the
session unlock code, the content key wrapped for one Node, the payload
under an authenticated cipher -- checked against a fixed vector that was
computed without this module.
"""

import hashlib
import hmac

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from linuxlab.publication import exam_crypto
from linuxlab.publication.exam_crypto import (
    UNLOCK_CODE_ALPHABET,
    UNLOCK_CODE_LENGTH,
    UnlockError,
    WrappedKey,
    decrypt_payload,
    encrypt_payload,
    format_unlock_code,
    new_content_key,
    new_nonce,
    new_unlock_code,
    normalize_unlock_code,
    public_key_fingerprint,
    unwrap_content_key,
    wrap_content_key,
)

# RFC 7748 section 6.1: two key pairs and the secret they share. "Alice"
# is the ephemeral key of a package here, "Bob" the Node.
EPHEMERAL_PRIVATE = bytes.fromhex(
    "77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a"
)
EPHEMERAL_PUBLIC = bytes.fromhex("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")
NODE_PRIVATE = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
NODE_PUBLIC = bytes.fromhex("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f")
SHARED_SECRET = bytes.fromhex("4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")

CODE = "ABCDEFGHIJKLMNOPQRST"
CONTENT_KEY = bytes(range(32))
WRAP_NONCE = bytes(range(100, 112))
PAYLOAD_NONCE = bytes(range(200, 212))
CONTEXT = b"LinuxLab exam package v1"

# Computed once by hand-written HKDF (RFC 5869) over SHARED_SECRET above
# and the library's ChaCha20-Poly1305, outside this module.
VECTOR_WRAPPING_KEY = "46e04b8663091cbb6026648867887cb4d4952faf90d0cc6dacf0d1444e47a1ae"
VECTOR_WRAPPED_KEY = (
    "b18adf969d08d69a4aac3e1d806e2b78a71d1cc7629633947473973ef83b04c6"
    "a3f389ee90aac4fc5c6f05293c2c4b30"
)
VECTOR_PAYLOAD = "d1f77234e66a34156fe6e914375de80d68a3da33eb63a45d58"


def _node_key():
    return X25519PrivateKey.from_private_bytes(NODE_PRIVATE)


def _wrapped(**changes):
    wrapped = exam_crypto._wrap_content_key(
        CONTENT_KEY,
        recipient_public_key=_node_key().public_key(),
        unlock_code=CODE,
        ephemeral_private_key=X25519PrivateKey.from_private_bytes(EPHEMERAL_PRIVATE),
        nonce=WRAP_NONCE,
    )
    fields = {
        "ephemeral_public_key": wrapped.ephemeral_public_key,
        "nonce": wrapped.nonce,
        "ciphertext": wrapped.ciphertext,
    }
    return WrappedKey(**{**fields, **changes})


def _flip(data, index=0):
    changed = bytearray(data)
    changed[index] ^= 0x01
    return bytes(changed)


# --- the session unlock code (ADR-019 point 4) ----------------------------------------------


def test_an_unlock_code_is_twenty_base32_characters():
    codes = {new_unlock_code() for _ in range(200)}

    assert UNLOCK_CODE_LENGTH == 20
    assert UNLOCK_CODE_ALPHABET == "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    assert len(codes) == 200
    assert all(len(code) == 20 and set(code) <= set(UNLOCK_CODE_ALPHABET) for code in codes)


def test_an_unlock_code_is_shown_in_groups_of_five():
    assert format_unlock_code(CODE) == "ABCDE-FGHIJ-KLMNO-PQRST"


@pytest.mark.parametrize(
    "typed",
    ["ABCDE-FGHIJ-KLMNO-PQRST", "abcde fghij klmno pqrst", "  ABCDEFGHIJKLMNOPQRST\n"],
)
def test_an_unlock_code_may_be_typed_with_hyphens_spaces_and_small_letters(typed):
    assert normalize_unlock_code(typed) == CODE


@pytest.mark.parametrize(
    "typed",
    ["", "ABCDEFGHIJKLMNOPQRS", "ABCDEFGHIJKLMNOPQRSTU", "ABCDEFGHIJKLMNOPQRS0", "ABCDEFGHIJKLMNOPQRS1"],
)
def test_a_malformed_unlock_code_is_refused(typed):
    with pytest.raises(ValueError, match="unlock code"):
        normalize_unlock_code(typed)


@pytest.mark.parametrize("typed", [None, 12345, b"ABCDEFGHIJKLMNOPQRST"])
def test_an_unlock_code_must_be_text(typed):
    with pytest.raises(ValueError, match="unlock code"):
        normalize_unlock_code(typed)


# --- the content key, wrapped for one Node and one code (ADR-019 points 2 and 4) --------------


def test_the_fixed_vector_of_the_key_wrapping():
    """The construction, pinned: X25519 between the package's ephemeral
    key and the Node's key; HKDF-SHA256 over the shared secret followed by
    the unlock code; ChaCha20-Poly1305 around the content key."""
    info = b"content key wrap" + EPHEMERAL_PUBLIC + NODE_PUBLIC
    extracted = hmac.new(CONTEXT, SHARED_SECRET + CODE.encode("ascii"), hashlib.sha256).digest()
    wrapping_key = hmac.new(extracted, info + b"\x01", hashlib.sha256).digest()
    assert wrapping_key.hex() == VECTOR_WRAPPING_KEY

    wrapped = _wrapped()

    assert wrapped.ephemeral_public_key == EPHEMERAL_PUBLIC
    assert wrapped.nonce == WRAP_NONCE
    assert wrapped.ciphertext.hex() == VECTOR_WRAPPED_KEY
    assert ChaCha20Poly1305(wrapping_key).decrypt(WRAP_NONCE, wrapped.ciphertext, CONTEXT) == (
        CONTENT_KEY
    )


def test_the_node_with_the_code_unwraps_the_content_key():
    node_key = X25519PrivateKey.generate()
    content_key = new_content_key()

    wrapped = wrap_content_key(
        content_key, recipient_public_key=node_key.public_key(), unlock_code=CODE
    )

    assert len(content_key) == 32
    assert len(wrapped.ephemeral_public_key) == 32
    assert len(wrapped.nonce) == 12
    assert len(wrapped.ciphertext) == 48
    assert content_key not in wrapped.ciphertext
    assert (
        unwrap_content_key(wrapped, recipient_private_key=node_key, unlock_code=CODE)
        == content_key
    )


def test_each_wrapping_uses_a_fresh_ephemeral_key_and_nonce():
    node_key = _node_key().public_key()

    first = wrap_content_key(CONTENT_KEY, recipient_public_key=node_key, unlock_code=CODE)
    second = wrap_content_key(CONTENT_KEY, recipient_public_key=node_key, unlock_code=CODE)

    assert first.ephemeral_public_key != second.ephemeral_public_key
    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext


def test_another_node_cannot_unwrap_even_with_the_code():
    with pytest.raises(UnlockError):
        unwrap_content_key(
            _wrapped(), recipient_private_key=X25519PrivateKey.generate(), unlock_code=CODE
        )


@pytest.mark.parametrize("code", ["ABCDEFGHIJKLMNOPQRSU", "TSRQPONMLKJIHGFEDCBA", "A" * 20])
def test_the_node_cannot_unwrap_without_the_right_code(code):
    with pytest.raises(UnlockError):
        unwrap_content_key(_wrapped(), recipient_private_key=_node_key(), unlock_code=code)


def test_the_key_agreement_alone_does_not_give_the_wrapping_key():
    """What the Node's administrator holds -- the private key, so the
    shared secret -- is not enough: without the code in the derivation no
    key opens the wrapped content key."""
    info = b"content key wrap" + EPHEMERAL_PUBLIC + NODE_PUBLIC
    extracted = hmac.new(CONTEXT, SHARED_SECRET, hashlib.sha256).digest()
    without_code = hmac.new(extracted, info + b"\x01", hashlib.sha256).digest()

    with pytest.raises(InvalidTag):
        ChaCha20Poly1305(without_code).decrypt(WRAP_NONCE, _wrapped().ciphertext, CONTEXT)


@pytest.mark.parametrize(
    "changes",
    [
        {"ciphertext": _flip(bytes.fromhex(VECTOR_WRAPPED_KEY))},
        {"ciphertext": _flip(bytes.fromhex(VECTOR_WRAPPED_KEY), 47)},
        {"ciphertext": bytes.fromhex(VECTOR_WRAPPED_KEY)[:-1]},
        {"nonce": _flip(WRAP_NONCE)},
        {"ephemeral_public_key": _flip(EPHEMERAL_PUBLIC)},
        # A point of low order: the key agreement itself refuses it.
        {"ephemeral_public_key": bytes(32)},
        {"ephemeral_public_key": EPHEMERAL_PUBLIC[:-1]},
        {"nonce": WRAP_NONCE[:-1]},
    ],
)
def test_a_changed_wrapping_is_refused(changes):
    with pytest.raises(UnlockError):
        unwrap_content_key(_wrapped(**changes), recipient_private_key=_node_key(), unlock_code=CODE)


def test_a_malformed_code_is_refused_before_any_key_is_derived():
    with pytest.raises(ValueError, match="unlock code"):
        unwrap_content_key(_wrapped(), recipient_private_key=_node_key(), unlock_code="1234")
    with pytest.raises(ValueError, match="unlock code"):
        wrap_content_key(
            CONTENT_KEY, recipient_public_key=_node_key().public_key(), unlock_code="1234"
        )


@pytest.mark.parametrize("content_key", [b"", bytes(31), bytes(33), "k" * 32])
def test_a_content_key_is_exactly_32_bytes(content_key):
    with pytest.raises(ValueError, match="content key"):
        wrap_content_key(
            content_key, recipient_public_key=_node_key().public_key(), unlock_code=CODE
        )


def test_a_node_key_is_named_by_the_sha256_of_its_public_bytes():
    public_key = X25519PublicKey.from_public_bytes(NODE_PUBLIC)

    assert public_key_fingerprint(public_key) == hashlib.sha256(NODE_PUBLIC).hexdigest()


# --- the payload (ADR-019 point 2) --------------------------------------------------------


def test_the_fixed_vector_of_the_payload_cipher():
    ciphertext = encrypt_payload(
        "đề thi".encode(),
        content_key=CONTENT_KEY,
        nonce=PAYLOAD_NONCE,
        associated_data=b'{"manifest":1}',
    )

    assert ciphertext.hex() == VECTOR_PAYLOAD


def test_the_payload_is_decrypted_with_its_key_nonce_and_associated_data():
    plaintext = b'{"answer_key":{"correct_option_id":"a"}}'
    nonce = new_nonce()

    ciphertext = encrypt_payload(
        plaintext, content_key=CONTENT_KEY, nonce=nonce, associated_data=b"manifest"
    )

    assert len(nonce) == 12
    assert nonce != new_nonce()
    assert len(ciphertext) == len(plaintext) + 16
    assert b"answer_key" not in ciphertext
    assert (
        decrypt_payload(
            ciphertext, content_key=CONTENT_KEY, nonce=nonce, associated_data=b"manifest"
        )
        == plaintext
    )


def test_a_payload_does_not_open_under_another_manifest_key_or_nonce():
    ciphertext = encrypt_payload(
        b"paper", content_key=CONTENT_KEY, nonce=PAYLOAD_NONCE, associated_data=b"manifest"
    )

    with pytest.raises(UnlockError):
        decrypt_payload(
            ciphertext, content_key=CONTENT_KEY, nonce=PAYLOAD_NONCE, associated_data=b"manifesu"
        )
    with pytest.raises(UnlockError):
        decrypt_payload(
            ciphertext, content_key=bytes(32), nonce=PAYLOAD_NONCE, associated_data=b"manifest"
        )
    with pytest.raises(UnlockError):
        decrypt_payload(
            ciphertext,
            content_key=CONTENT_KEY,
            nonce=_flip(PAYLOAD_NONCE),
            associated_data=b"manifest",
        )
    with pytest.raises(UnlockError):
        decrypt_payload(
            ciphertext,
            content_key=CONTENT_KEY,
            nonce=PAYLOAD_NONCE[:-1],
            associated_data=b"manifest",
        )


@pytest.mark.parametrize("index", [0, 4, -1])
def test_a_changed_payload_is_refused(index):
    ciphertext = encrypt_payload(
        b"paper", content_key=CONTENT_KEY, nonce=PAYLOAD_NONCE, associated_data=b"manifest"
    )

    with pytest.raises(UnlockError):
        decrypt_payload(
            _flip(ciphertext, index),
            content_key=CONTENT_KEY,
            nonce=PAYLOAD_NONCE,
            associated_data=b"manifest",
        )


@pytest.mark.parametrize("nonce", [b"", bytes(11), bytes(13), "n" * 12])
def test_a_payload_nonce_is_exactly_12_bytes(nonce):
    with pytest.raises(ValueError, match="nonce"):
        encrypt_payload(b"paper", content_key=CONTENT_KEY, nonce=nonce, associated_data=b"")
