"""Stdlib-only password hashing (scrypt), constant-time verification, and credential rules (S43)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

from nsched_api.errors import ApiError

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 32 * 1024 * 1024

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{3,64}$")
_LETTER_RE = re.compile(r"[A-Za-z]")
_DIGIT_RE = re.compile(r"[0-9]")

# Dummy digest computed once for timing equalization when a login targets an unknown/unset user.
_DUMMY_SALT = b"0123456789abcdef"


def validate_username(raw: str, *, field_path: str = "username") -> str:
    clean = raw.strip()
    if not _USERNAME_RE.match(clean):
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "登录账号格式不符合要求",
            "账号须为 3–64 位，仅支持字母、数字及 . _ @ - 字符",
            errors=[
                {
                    "path": field_path,
                    "message": "账号须为 3–64 位，仅支持字母、数字及 . _ @ - 字符",
                }
            ],
        )
    return clean


def validate_password_strength(password: str, *, field_path: str = "password") -> None:
    if (
        len(password) < 8
        or len(password) > 128
        or not _LETTER_RE.search(password)
        or not _DIGIT_RE.search(password)
    ):
        raise ApiError(
            422,
            "WEAK_PASSWORD",
            "密码强度不足",
            "密码长度至少 8 位且须同时包含字母和数字",
            errors=[{"path": field_path, "message": "密码长度至少 8 位且须同时包含字母和数字"}],
        )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${dk_b64}"


def dummy_verify(password: str) -> None:
    """Equalize timing when username does not exist or has no password set."""
    hashlib.scrypt(
        password.encode("utf-8"),
        salt=_DUMMY_SALT,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        dummy_verify(password)
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        dummy_verify(password)
        return False
    try:
        n_val = int(parts[1])
        r_val = int(parts[2])
        p_val = int(parts[3])
        salt = base64.b64decode(parts[4].encode("ascii"))
        expected = base64.b64decode(parts[5].encode("ascii"))
    except (ValueError, TypeError):
        dummy_verify(password)
        return False
    if n_val <= 1 or r_val < 1 or p_val < 1 or not salt or not expected:
        dummy_verify(password)
        return False
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n_val,
        r=r_val,
        p=p_val,
        maxmem=max(SCRYPT_MAXMEM, 128 * n_val * r_val * 2),
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)
