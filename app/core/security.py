"""
utils/security.py — Token handling (access + refresh) and OTP generation/hashing.

Token model
-----------
* **Access token** — a short-lived JWT (ACCESS_TOKEN_EXPIRE_MINUTES, default 30 min)
  sent as `Authorization: Bearer <token>` on every protected request. It is
  stateless: the server does not store it and cannot revoke an individual one
  before it expires — that's what the short lifetime is for.

* **Refresh token** — a long-lived opaque random string (not a JWT). Only its
  SHA-256 hash is stored in MongoDB, so a database leak does not hand out
  sessions. It is exchanged at POST /api/auth/refresh for a fresh access token,
  and is *rotated* on every use: the old one is immediately revoked. If a
  revoked refresh token is presented again (a sign it was stolen and replayed),
  the whole token family is revoked and the user must log in again.
"""

import hashlib
import hmac
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt

from jose import JWTError, jwt

from app.core.config import settings

ACCESS_TOKEN_TYPE = "access"
UPLOAD_TICKET_TYPE = "upload"

# Session scopes. Every access token, refresh token and OTP carries one.
#   app   — issued via /auth/signin or /auth/signup (the mobile app)
#   admin — issued via /admin/auth/signin (the dashboard); admin accounts only
# Tokens minted before scopes existed have no claim and count as "app".
SCOPE_APP = "app"
SCOPE_ADMIN = "admin"

#: OTP purposes that are NOT sessions. An OTP sent for one of these can never
#: be exchanged for a token at /auth/verify-otp, and a sign-in OTP can never be
#: used to perform one of these actions. The purpose is stored with the OTP and
#: read from storage, never from the request.
PURPOSE_DELETE = "delete"
#: Issued by forgot-password. Like "delete", it is NOT a session scope, so it
#: can never be exchanged at verify-otp for a login; only reset-password accepts it.
PURPOSE_RESET = "reset"
SESSION_SCOPES = (SCOPE_APP, SCOPE_ADMIN)
SCOPES = (SCOPE_APP, SCOPE_ADMIN)


# ── Access tokens (JWT) ──────────────────────────────────────────────────────

def _access_minutes(scope: str) -> int:
    return settings.ADMIN_ACCESS_TOKEN_EXPIRE_MINUTES if scope == SCOPE_ADMIN else settings.ACCESS_TOKEN_EXPIRE_MINUTES


def create_access_token(subject: str, scope: str = SCOPE_APP) -> str:
    """subject = the user's mobile_number ('sub' claim); scope = 'app' | 'admin'."""
    if scope not in SCOPES:
        raise ValueError(f"unknown token scope: {scope!r}")
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "type": ACCESS_TOKEN_TYPE,
        "scope": scope,
        "iat": now,
        "exp": now + timedelta(minutes=_access_minutes(scope)),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_access_claims(token: str) -> tuple[str, str, Optional[int]] | None:
    """(mobile_number, scope, issued_at) for a valid, unexpired access token, else None.

    `issued_at` is the token's `iat` as epoch seconds (or None on an old token
    that predates the claim). The caller compares it against the account's
    `tokens_valid_from` cutoff so a password reset can invalidate tokens that
    were minted before it — a stateless JWT is otherwise valid until it expires."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        return None
    # Reject anything that isn't an access token (e.g. a token minted elsewhere).
    if payload.get("type") != ACCESS_TOKEN_TYPE or not payload.get("sub"):
        return None
    scope = payload.get("scope", SCOPE_APP)
    if scope not in SCOPES:
        return None
    return payload["sub"], scope, payload.get("iat")


def decode_access_token(token: str) -> str | None:
    """Return the 'sub' claim (mobile_number) of a valid access token of any scope."""
    claims = decode_access_claims(token)
    return claims[0] if claims else None


def access_token_expires_in_seconds(scope: str = SCOPE_APP) -> int:
    return _access_minutes(scope) * 60


# ── Upload tickets ───────────────────────────────────────────────────────────
# A ticket lets the admin's browser keep uploading ONE video (send pieces, get
# piece links, finish) for UPLOAD_TICKET_TTL_HOURS — longer than the dashboard
# session lasts. It can't be used as an access token (different "type").

UPLOAD_FOR_VIDEO = "video"         # the video file of one video
UPLOAD_FOR_DOCUMENT = "document"   # the document attached to one video


def create_upload_ticket(video_id: str, admin_id: str, purpose: str = UPLOAD_FOR_VIDEO) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(hours=settings.UPLOAD_TICKET_TTL_HOURS)
    payload = {"type": UPLOAD_TICKET_TYPE, "vid": video_id, "for": purpose, "sub": admin_id, "iat": now, "exp": exp}
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM), exp


def decode_upload_ticket(token: str, purpose: str = UPLOAD_FOR_VIDEO) -> str | None:
    """The video id a valid, unexpired upload ticket for `purpose` is for, else None."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        return None
    if payload.get("type") != UPLOAD_TICKET_TYPE or not payload.get("vid"):
        return None
    if payload.get("for", UPLOAD_FOR_VIDEO) != purpose:
        return None
    return str(payload["vid"])


# ── Refresh tokens (opaque, stored hashed) ───────────────────────────────────

def generate_refresh_token() -> str:
    """A 64-char URL-safe random string — plenty of entropy, never stored raw."""
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    """Refresh tokens are high-entropy random values, so a plain SHA-256 is the
    right tool here — key-stretching (bcrypt/argon2) buys nothing and would make
    every API call slower."""
    return hashlib.sha256(token.encode()).hexdigest()


def refresh_token_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)


def new_token_family_id() -> str:
    return secrets.token_hex(16)


# ── OTP ──────────────────────────────────────────────────────────────────────

def generate_otp() -> str:
    # secrets, not random — OTPs are a security control.
    return "".join(secrets.choice(string.digits) for _ in range(settings.OTP_LENGTH))


def hash_otp(otp: str) -> str:
    # OTPs are short-lived and low-entropy, but we still avoid storing them in
    # plaintext in the DB. SHA-256 is sufficient here (not a password-hash case).
    return hashlib.sha256(otp.encode()).hexdigest()


def verify_otp_hash(otp: str, otp_hash: str) -> bool:
    # Constant-time compare so a timing side channel can't leak the digest.
    return hmac.compare_digest(hash_otp(otp), otp_hash)


# ── Passwords ────────────────────────────────────────────────────────────────
#
# Optional: an account may have no password at all (OTP is the primary way in).
# When one is set it is stored ONLY as a bcrypt hash — never as typed, never
# reversibly encrypted, and never returned by any endpoint.
#
# bcrypt rather than SHA-256: a password is low-entropy and human-chosen, so the
# hash must be deliberately slow. The OTP hashing above is the opposite case —
# high-entropy and short-lived, where a fast digest is correct.


def hash_password(password: str) -> str:
    """Return the bcrypt hash of `password`, ready to store."""
    rounds = settings.PASSWORD_BCRYPT_ROUNDS
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds)).decode("utf-8")


def verify_password(password: str, password_hash: Optional[str]) -> bool:
    """
    True when `password` matches the stored hash.

    False — never an exception — when the account has no password set, so a
    caller can treat "no password" and "wrong password" identically and avoid
    telling an attacker which accounts have one.
    """
    if not password_hash or not password:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        # A corrupt or non-bcrypt value in the field must not crash a login.
        return False
