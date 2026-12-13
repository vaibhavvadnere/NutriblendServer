"""
Forgot / reset password.

A user who forgot their email+password can set a new one by proving ownership
with a reset OTP. The password is never revealed (bcrypt) — only replaced.

MongoDB is mongomock, so nothing here touches the network. SMS is the mock
provider (always succeeds, exposes dev_otp); email is left off, which still
stores the OTP and returns dev_otp.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

PW_MOBILE = "9876543210"      # active, has a password
PW_EMAIL = "haspw@example.com"
OLD_PASSWORD = "oldpassword123"

NOPW_MOBILE = "9000000001"    # active, no password yet
NOPW_EMAIL = "nopw@example.com"

ADMIN_MOBILE = "8484844053"   # active admin, has a password
ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "adminpass123"

PENDING_MOBILE = "9000000002"
PENDING_EMAIL = "pending@example.com"

BLOCKED_MOBILE = "9000000003"
BLOCKED_EMAIL = "blocked@example.com"


@pytest.fixture()
def fp(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient

    from app.core import deps
    from app.core.config import settings
    from app.core.security import hash_password
    from app.repositories import (
        favourite_repo, otp_repo, rate_limit_repo, refresh_token_repo,
        subscription_repo, user_repo, video_repo, watch_repo,
    )

    db = AsyncMongoMockClient()["forgot_test"]
    for module, attr, name in [
        (favourite_repo, "favourites_collection", "favourites"),
        (watch_repo, "watch_history_collection", "watch_history"),
        (video_repo, "videos_collection", "videos"),
        (user_repo, "users_collection", "users"),
        (otp_repo, "otps_collection", "otps"),
        (refresh_token_repo, "refresh_tokens_collection", "refresh_tokens"),
        (subscription_repo, "subscriptions_collection", "subscriptions"),
        (rate_limit_repo, "rate_limits_collection", "rate_limits"),
    ]:
        monkeypatch.setattr(module, attr, db[name])

    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    monkeypatch.setattr(settings, "ADMIN_MOBILE_NUMBERS", "")
    monkeypatch.setattr(settings, "OTP_MAX_ATTEMPTS", 5)
    deps.admin_mobile_numbers.cache_clear()

    now = datetime.now(timezone.utc)

    async def setup():
        rows = [
            (PW_MOBILE, PW_EMAIL, "active", "user", OLD_PASSWORD),
            (NOPW_MOBILE, NOPW_EMAIL, "active", "user", None),
            (ADMIN_MOBILE, ADMIN_EMAIL, "active", "admin", ADMIN_PASSWORD),
            (PENDING_MOBILE, PENDING_EMAIL, "pending", "user", None),
            (BLOCKED_MOBILE, BLOCKED_EMAIL, "blocked", "user", None),
        ]
        for mobile, email, statusv, role, pw in rows:
            doc = {
                "_id": ObjectId(), "mobile_number": mobile, "name": mobile,
                "email": email, "status": statusv, "role": role,
                "is_verified": statusv == "active", "created_at": now,
            }
            if pw:
                doc["password_hash"] = hash_password(pw)
            await db["users"].insert_one(doc)
    asyncio.run(setup())

    from app.main import app

    class H:
        client = TestClient(app)
        database = db

        def forgot(self, email):
            return self.client.post("/api/v1/auth/forgot-password", json={"email": email})

        def reset(self, email, otp, new_password):
            return self.client.post("/api/v1/auth/reset-password",
                                    json={"email": email, "otp": otp, "new_password": new_password})

        def signin_pw(self, email, password):
            return self.client.post("/api/v1/auth/signin",
                                    json={"email": email, "password": password})

        def signin_mobile(self, mobile):
            return self.client.post("/api/v1/auth/signin", json={"mobile_number": mobile})

        def verify_otp(self, mobile, otp):
            return self.client.post("/api/v1/auth/verify-otp",
                                    json={"mobile_number": mobile, "otp": otp})

        def refresh(self, token):
            return self.client.post("/api/v1/auth/refresh", json={"refresh_token": token})

        def otp_count(self):
            return asyncio.run(db["otps"].count_documents({}))

        def row(self, mobile):
            return asyncio.run(db["users"].find_one({"mobile_number": mobile}))

    return H()


def _code(r):
    return r.json().get("error", {}).get("code")


def _dev_otp(r):
    return r.json()["data"]["dev_otp"]


# ── Happy path ───────────────────────────────────────────────────────────────

def test_reset_then_sign_in_with_the_new_password(fp):
    r = fp.forgot(PW_EMAIL)
    assert r.status_code == 200, r.text
    otp = _dev_otp(r)
    assert otp

    assert fp.reset(PW_EMAIL, otp, "brandnew123").status_code == 200

    # Old password no longer works; the new one does.
    assert fp.signin_pw(PW_EMAIL, OLD_PASSWORD).status_code == 401
    good = fp.signin_pw(PW_EMAIL, "brandnew123")
    assert good.status_code == 200, good.text
    assert good.json()["data"]["access_token"]


def test_an_otp_only_account_can_set_its_first_password(fp):
    # Before: no password, so email+password sign-in is impossible.
    assert fp.signin_pw(NOPW_EMAIL, "whatever123").status_code == 401
    assert "password_hash" not in fp.row(NOPW_MOBILE)

    otp = _dev_otp(fp.forgot(NOPW_EMAIL))
    assert fp.reset(NOPW_EMAIL, otp, "firstpass123").status_code == 200

    assert fp.row(NOPW_MOBILE)["password_hash"].startswith("$2b$")
    assert fp.signin_pw(NOPW_EMAIL, "firstpass123").status_code == 200


def test_an_admin_account_can_reset_too(fp):
    otp = _dev_otp(fp.forgot(ADMIN_EMAIL))
    assert fp.reset(ADMIN_EMAIL, otp, "newadminpass1").status_code == 200
    assert fp.signin_pw(ADMIN_EMAIL, "newadminpass1").status_code == 200


# ── No account enumeration ───────────────────────────────────────────────────

def test_unknown_email_gets_the_same_reply_and_sends_nothing(fp):
    r = fp.forgot("ghost@example.com")
    assert r.status_code == 200
    assert r.json()["data"]["sent"] is True
    assert r.json()["data"]["dev_otp"] is None
    assert fp.otp_count() == 0


def test_pending_account_is_not_sent_a_code(fp):
    r = fp.forgot(PENDING_EMAIL)
    assert r.status_code == 200 and r.json()["data"]["dev_otp"] is None
    assert fp.otp_count() == 0


def test_blocked_account_is_not_sent_a_code(fp):
    r = fp.forgot(BLOCKED_EMAIL)
    assert r.status_code == 200 and r.json()["data"]["dev_otp"] is None
    assert fp.otp_count() == 0


def test_confirm_with_an_unknown_email_is_a_generic_otp_error(fp):
    r = fp.reset("ghost@example.com", "123456", "whatever123")
    assert r.status_code == 400 and _code(r) == "OTP_NOT_REQUESTED", r.text


# ── OTP purpose isolation ────────────────────────────────────────────────────

def test_a_reset_code_cannot_be_used_to_sign_in(fp):
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    r = fp.verify_otp(PW_MOBILE, otp)
    assert r.status_code != 200
    assert _code(r) == "OTP_NOT_REQUESTED", r.text


def test_a_sign_in_code_cannot_be_used_to_reset(fp):
    # A normal sign-in OTP (purpose "app") sitting in the inbox.
    otp = _dev_otp(fp.signin_mobile(PW_MOBILE))
    r = fp.reset(PW_EMAIL, otp, "brandnew123")
    assert r.status_code == 400 and _code(r) == "OTP_NOT_REQUESTED", r.text
    # And the password is unchanged.
    assert fp.signin_pw(PW_EMAIL, OLD_PASSWORD).status_code == 200


# ── OTP checks ───────────────────────────────────────────────────────────────

def test_wrong_code_counts_down_then_locks_out(fp):
    fp.forgot(PW_EMAIL)
    for expected in (4, 3, 2, 1):
        r = fp.reset(PW_EMAIL, "000000", "brandnew123")
        assert r.status_code == 400 and _code(r) == "OTP_INCORRECT"
        assert r.json()["error"]["details"]["attempts_remaining"] == expected
    r = fp.reset(PW_EMAIL, "000000", "brandnew123")
    assert _code(r) == "OTP_ATTEMPTS_EXCEEDED"


def test_an_expired_code_is_rejected(fp):
    fp.forgot(PW_EMAIL)
    asyncio.run(fp.database["otps"].update_one(
        {"mobile_number": PW_MOBILE},
        {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(minutes=1)}},
    ))
    r = fp.reset(PW_EMAIL, "123456", "brandnew123")
    assert r.status_code == 400 and _code(r) == "OTP_EXPIRED", r.text


# ── Side effects ─────────────────────────────────────────────────────────────

def test_reset_revokes_every_existing_session(fp):
    # Log in first to get a live refresh token.
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    fp.reset(PW_EMAIL, otp, "firstnew123")
    sess = fp.signin_pw(PW_EMAIL, "firstnew123").json()["data"]
    old_refresh = sess["refresh_token"]
    assert fp.refresh(old_refresh).status_code == 200  # works before the next reset

    # A second reset must kill that session.
    otp2 = _dev_otp(fp.forgot(PW_EMAIL))
    fp.reset(PW_EMAIL, otp2, "secondnew123")
    assert fp.refresh(old_refresh).status_code != 200


def test_the_used_code_is_consumed(fp):
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    assert fp.reset(PW_EMAIL, otp, "brandnew123").status_code == 200
    assert fp.otp_count() == 0
    # The same code cannot be replayed.
    assert fp.reset(PW_EMAIL, otp, "another123").status_code == 400


# ── Validation / leakage ─────────────────────────────────────────────────────

def test_a_too_short_new_password_is_rejected(fp):
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    assert fp.reset(PW_EMAIL, otp, "short").status_code == 422
    # The code survives a validation error, so the user can retry.
    assert fp.reset(PW_EMAIL, otp, "longenough123").status_code == 200


def test_no_response_ever_contains_the_hash(fp):
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    body = fp.forgot(PW_EMAIL).text + fp.reset(PW_EMAIL, otp, "brandnew123").text
    assert "$2b$" not in body and "password_hash" not in body


# ── Rate limiting ────────────────────────────────────────────────────────────

def test_forgot_is_rate_limited_per_email(fp, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    assert fp.forgot(PW_EMAIL).status_code == 200
    r = fp.forgot(PW_EMAIL)
    assert r.status_code == 429 and _code(r) == "RATE_LIMITED", r.text


def test_rate_limit_is_identical_for_an_unknown_email(fp, monkeypatch):
    """Enumeration guard: a fake address trips the same cooldown as a real one."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    assert fp.forgot("ghost2@example.com").status_code == 200
    assert fp.forgot("ghost2@example.com").status_code == 429


# ── Access-token invalidation (the 30-minute gap) ────────────────────────────

def test_reset_stamps_a_tokens_valid_from_cutoff(fp):
    assert fp.row(PW_MOBILE).get("tokens_valid_from") is None
    otp = _dev_otp(fp.forgot(PW_EMAIL))
    fp.reset(PW_EMAIL, otp, "brandnew123")
    assert isinstance(fp.row(PW_MOBILE).get("tokens_valid_from"), int)


def test_an_access_token_minted_before_a_reset_is_rejected(fp):
    """The core of the fix: a stolen, still-unexpired access token must stop
    working the moment the password is reset — not 30 minutes later."""
    from jose import jwt
    from app.core.config import settings

    tok = fp.signin_pw(PW_EMAIL, OLD_PASSWORD).json()["data"]["access_token"]
    auth = {"Authorization": f"Bearer {tok}"}
    # Valid before the reset.
    assert fp.client.post("/api/v1/auth/logout-all", headers=auth).status_code == 200

    otp = _dev_otp(fp.forgot(PW_EMAIL))
    assert fp.reset(PW_EMAIL, otp, "brandnew123").status_code == 200

    # Sign-in and reset can land in the same wall-clock second under test, and
    # iat has one-second resolution — pin the cutoff strictly after this token's
    # iat so the assertion exercises the real _authenticate check deterministically.
    iat = jwt.decode(tok, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])["iat"]
    assert fp.row(PW_MOBILE).get("tokens_valid_from") is not None  # reset stamped it
    asyncio.run(fp.database["users"].update_one(
        {"mobile_number": PW_MOBILE}, {"$set": {"tokens_valid_from": iat + 1}}))

    # The pre-reset access token is now dead, not valid for another 30 minutes.
    r = fp.client.post("/api/v1/auth/logout-all", headers=auth)
    assert r.status_code == 401 and _code(r) == "INVALID_TOKEN", r.text


def test_a_normal_session_without_any_reset_is_unaffected(fp):
    """No tokens_valid_from stamped → access tokens behave exactly as before."""
    tok = fp.signin_pw(PW_EMAIL, OLD_PASSWORD).json()["data"]["access_token"]
    auth = {"Authorization": f"Bearer {tok}"}
    assert fp.row(PW_MOBILE).get("tokens_valid_from") is None
    assert fp.client.post("/api/v1/auth/logout-all", headers=auth).status_code == 200
