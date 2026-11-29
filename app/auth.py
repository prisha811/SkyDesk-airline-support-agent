"""Signed login tokens (JWT). The secret lives ONLY in the JWT_SECRET environment variable."""

import os
import time

import jwt

ALGORITHM = "HS256"
TOKEN_TTL_SECONDS = 3600


def get_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32 or secret.startswith("change-me"):
        raise RuntimeError(
            "JWT_SECRET is missing or too weak. Generate one with: "
            'python -c "import secrets; print(secrets.token_urlsafe(48))" and put it in .env')
    return secret


def create_access_token(user_id: int) -> str:
    issued = int(time.time())
    payload = {"sub": str(user_id), "iat": issued, "exp": issued + TOKEN_TTL_SECONDS}
    return jwt.encode(payload, get_secret(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> int | None:
    """Return the user id, or None for ANY problem (bad signature, expired, wrong algorithm...)."""
    try:
        payload = jwt.decode(token, get_secret(), algorithms=[ALGORITHM])  # algorithm is pinned
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None