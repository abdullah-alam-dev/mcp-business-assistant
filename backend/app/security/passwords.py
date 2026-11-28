"""PBKDF2-HMAC-SHA256 password hashing (stdlib only). Format:
``pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>``"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

DEFAULT_ITERATIONS = int(os.environ.get("PASSWORD_HASH_ITERATIONS", "310000"))


def hash_password(password: str, iterations: int = DEFAULT_ITERATIONS) -> str:
    if not password or len(password) > 1024:
        raise ValueError("invalid password length")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = encoded.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode()[:1024], salt, int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


# Used to equalize timing when the username does not exist.
DUMMY_HASH = hash_password("dummy-password-for-timing", iterations=DEFAULT_ITERATIONS)
