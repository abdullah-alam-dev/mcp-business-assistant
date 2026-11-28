"""Ed25519 helpers (``cryptography``). Private keys are 32-byte seeds derived from the master
secret, so no key files are needed; only PUBLIC keys are ever handed to other processes."""

from __future__ import annotations

import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _seed(key: str) -> bytes:
    try:
        raw = bytes.fromhex(key)
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    return hashlib.sha256(key.encode()).digest()  # arbitrary strings (tests) map to a valid seed


def private_key(key: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_seed(key))


def public_hex(key: str) -> str:
    return private_key(key).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def sign(key: str, data: bytes) -> bytes:
    return private_key(key).sign(data)


def verify(public_key_hex: str, signature: bytes, data: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False
