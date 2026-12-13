"""
services/auth_service.py — Sign up, sign in, OTP verification and sessions.

    start_signup   { name, mobile_number, email?, state? } -> OTP sent
    start_signin   { mobile_number }               -> OTP sent  (also "resend")
    start_admin_signin { mobile_number }           -> OTP sent  (admin accounts only)
    verify_otp     { mobile_number, otp }          -> access + refresh tokens
    refresh        { refresh_token }               -> new token pair (rotated)
    logout         { refresh_token }               -> ends one session
    logout_all     mobile_number                   -> ends every session

Signup, signin and admin signin all end at the same verify_otp. Each OTP
records its `purpose`; verify_otp reads it from the stored OTP (never from the
request) and issues a session of that scope:

    /auth/signup, /auth/signin   -> purpose "app"    -> app session
    /admin/auth/signin           -> purpose "admin"  -> admin session (dashboard)
    /auth/delete-account         -> purpose "delete" -> NO session; only
                                    completes the deletion of that account

The last one is why purpose is checked in both directions: a delete OTP can
never be exchanged for a token, and a sign-in OTP can never delete an account.
Otherwise anyone who talked a user through "just read me the code you got"
for one purpose would get the other.

Everything here takes plain values: the router has already validated the
input and worked out the caller's IP.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.core.config import settings
from app.core.exceptions import (
    AccountGone,
    AccountNotFound,
    CannotDeleteAdmin,
    InvalidCredentials,
    NotAnAdmin,
    OtpAttemptsExceeded,
    OtpExpired,
    OtpIncorrect,
    OtpNotRequested,
    OtpSendFailed,
)
from app.core.security import (
    PURPOSE_DELETE,
    PURPOSE_RESET,
    hash_password,
    verify_password,
    SCOPE_ADMIN,
    SCOPE_APP,
    SESSION_SCOPES,
    access_token_expires_in_seconds,
    create_access_token,
    generate_otp,
    hash_otp,
    verify_otp_hash,
)
from app.providers import email as email_provider
from app.providers.sms import SMSDeliveryError, send_otp_sms
from app.repositories import otp_repo
from app.schemas.auth import (
    AccessTokenResponse,
    DeleteAccountResponse,
    ForgotPasswordResponse,
    OTPSentResponse,
    TokenResponse,
)
from app.services import favourite_service, rate_limiter, subscription_service, token_service, user_service, watch_service
from app.providers.email import mask_email
from app.utils.phone import mask

logger = logging.getLogger("nutriblend.auth")


# ── Sending OTPs ─────────────────────────────────────────────────────────────

async def _throttle_otp(mobile_number: str, ip: str) -> None:
    """
    Consume OTP quota. Called at the very top of every OTP-sending flow —
    **before** the account is even looked up — so a request that is going to
    fail anyway still costs quota. That is precisely what makes probing for
    registered numbers slow and expensive; charging only for successes would
    leave enumeration free.
    """
    await rate_limiter.enforce(*rate_limiter.otp_send_rules(mobile_number, ip))


_COOLDOWN_SCOPE = "otp_cooldown"


@asynccontextmanager
async def _cooldown_held_only_if_sent(mobile_number: str):
    """
    The 60-second resend cooldown must only outlive a request that actually
    delivered an OTP (user decision, 2026-11-15).

    _throttle_otp still consumes it up front, and that has to stay: the counter
    is what makes the check atomic — two requests arriving together both
    increment it and only the first gets through. Peeking first and recording
    after the send would let a double-submitting client (the dashboard still
    does this) fire two OTPs for one number.

    So the cooldown is taken first and handed back here if anything goes wrong
    before the message is out: EMAIL_IN_USE, ACCOUNT_EXISTS, unknown number,
    blocked account, "admins cannot be deleted", or a failed SMS/email send.
    Someone who mistypes their email can then fix it and retry immediately
    instead of waiting out a cooldown for an OTP they never received.

    RateLimited can never be raised inside this block — _throttle_otp has
    already returned by then — so an active cooldown cannot refund itself.

    The hourly caps (otp_mobile_hour, otp_ip_hour) are deliberately NOT handed
    back. They are what keeps bulk number-probing expensive, and they are not
    what a real user runs into.
    """
    try:
        yield
    except Exception:
        await rate_limiter.reset_for(_COOLDOWN_SCOPE, mobile_number)
        raise


async def _issue_otp(
    mobile_number: str,
    is_new_account: bool,
    purpose: str = SCOPE_APP,
    role: str = "user",
    email: Optional[str] = None,
) -> OTPSentResponse:
    """
    Shared tail of signup / signin / resend: generate, store, send.
    Throttling has already happened in _throttle_otp.

    The SAME code goes to the mobile number and, when the account has one, to
    its email address. Both are attempted concurrently so a slow mail server
    does not add its latency to the SMS.

    Whether a partly-failed send counts as a failure is governed by
    OTP_REQUIRE_ALL_CHANNELS — see the note on that setting in core/config.py.
    """
    otp = generate_otp()
    now = datetime.now(timezone.utc)
    await otp_repo.save(
        mobile_number,
        otp_hash=hash_otp(otp),
        expires_at=now + timedelta(minutes=settings.OTP_EXPIRE_MINUTES),
        created_at=now,
        purpose=purpose,
    )

    use_email = bool(email) and email_provider.is_enabled()

    async def _sms() -> None:
        await send_otp_sms(mobile_number, otp)

    async def _email() -> None:
        await email_provider.send_otp_email(email, otp, purpose)

    results = await asyncio.gather(
        _sms(),
        *( [_email()] if use_email else [] ),
        return_exceptions=True,
    )

    sms_error = results[0] if isinstance(results[0], BaseException) else None
    email_error = (
        results[1] if use_email and isinstance(results[1], BaseException) else None
    )

    delivered = []
    if sms_error is None:
        delivered.append("sms")
    else:
        logger.error("SMS OTP failed for %s: %s", mask(mobile_number), sms_error)
    if use_email:
        if email_error is None:
            delivered.append("email")
        else:
            logger.error(
                "Email OTP failed for %s: %s", email_provider.mask_email(email), email_error
            )

    attempted = 1 + (1 if use_email else 0)
    failed = (
        len(delivered) < attempted
        if settings.OTP_REQUIRE_ALL_CHANNELS
        else not delivered
    )
    if failed:
        # Never leave a live OTP behind for a message the user did not get.
        await otp_repo.delete_by_mobile(mobile_number)
        raise OtpSendFailed()

    return OTPSentResponse(
        mobile_number=mask(mobile_number),
        email=email_provider.mask_email(email) if use_email else None,
        sent_to=delivered,
        expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
        resend_available_in_seconds=settings.OTP_COOLDOWN_SECONDS,
        is_new_account=is_new_account,
        role=role,
        dev_otp=None if settings.is_production else otp,
    )


async def start_signup(
    mobile_number: str,
    name: str,
    email: Optional[str],
    state: Optional[str],
    ip: str,
    password: Optional[str] = None,
) -> OTPSentResponse:
    """Create (or refresh) a pending account and send it an OTP."""
    await _throttle_otp(mobile_number, ip)
    async with _cooldown_held_only_if_sent(mobile_number):
        doc = await user_service.create_or_refresh_pending(
            mobile_number, name, email, state, password
        )
        return await _issue_otp(
            mobile_number,
            is_new_account=True,
            role=user_service.role_of(doc),
            email=doc.get("email"),
        )


async def start_signin(mobile_number: str, ip: str) -> OTPSentResponse:
    """Send an OTP to an existing (pending or active) account. Also serves
    "resend OTP", which gets no special treatment on the cooldown."""
    await _throttle_otp(mobile_number, ip)
    async with _cooldown_held_only_if_sent(mobile_number):
        user = await user_service.get_for_signin(mobile_number)
        is_new = user.get("status") != user_service.STATUS_ACTIVE
        return await _issue_otp(
            mobile_number,
            is_new_account=is_new,
            role=user_service.role_of(user),
            email=user.get("email"),
        )


async def start_admin_signin(mobile_number: str, ip: str) -> OTPSentResponse:
    """
    Dashboard sign-in: send an OTP for an ADMIN session. Also serves "resend".

    Only admin accounts get an OTP; anyone else is refused here, before any SMS
    is sent.

    2026-11-15 (user decision): unlike every other OTP send, this one is NOT
    throttled by rate_limiter — admins (a short, known list via
    ADMIN_MOBILE_NUMBERS / is_admin()) kept getting locked out of their own
    dashboard by the per-mobile OTP cap while testing. This trades away the
    SMS-cost/enumeration protection _throttle_otp normally gives, but only for
    numbers that are already admin accounts; a non-admin number still gets a
    plain 403 here with no OTP ever sent, so this doesn't open OTP spam to
    arbitrary numbers. verify-otp brute-force protection (OTP_MAX_ATTEMPTS,
    verify_ip_hour) is untouched.
    """
    user = await user_service.get_for_signin(mobile_number)  # 404 unknown, 403 blocked
    if not user_service.is_admin_account(user):
        raise NotAnAdmin()
    is_new = user.get("status") != user_service.STATUS_ACTIVE
    return await _issue_otp(
        mobile_number,
        is_new_account=is_new,
        purpose=SCOPE_ADMIN,
        role=user_service.role_of(user),
        email=user.get("email"),
    )


# ── Verifying OTPs ───────────────────────────────────────────────────────────

async def verify_otp(mobile_number: str, otp: str, ip: str) -> TokenResponse:
    """
    Check the OTP and log the user in. On success the account is activated,
    the used OTP is destroyed, and an access + refresh token pair is issued.
    """
    await rate_limiter.enforce(*rate_limiter.otp_verify_rules(ip))

    user = await user_service.get_by_mobile(mobile_number)
    if not user:
        raise AccountNotFound()
    user_service.ensure_usable(user)

    record = await otp_repo.find_by_mobile(mobile_number)
    if not record:
        raise OtpNotRequested()

    expires_at = record["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        raise OtpExpired()

    if record["attempts"] >= settings.OTP_MAX_ATTEMPTS:
        raise OtpAttemptsExceeded()

    # The session type comes from the stored OTP, not from this request.
    scope = record.get("purpose", SCOPE_APP)
    if scope not in SESSION_SCOPES:
        # e.g. an OTP issued to confirm account deletion. It is not a login and
        # must not become one, so it is left in place for its own flow to use.
        raise OtpNotRequested(
            "No sign-in request found for this number. Please request a new OTP."
        )
    if scope == SCOPE_ADMIN and not user_service.is_admin_account(user):
        # Role removed between sending the OTP and verifying it.
        await otp_repo.delete(record["_id"])
        raise NotAnAdmin()

    if not verify_otp_hash(otp, record["otp_hash"]):
        updated = await otp_repo.increment_attempts(record["_id"])
        attempts_left = max(0, settings.OTP_MAX_ATTEMPTS - updated["attempts"])
        if attempts_left == 0:
            await otp_repo.delete(record["_id"])
            raise OtpAttemptsExceeded()
        raise OtpIncorrect(attempts_remaining=attempts_left)

    user = await user_service.activate(mobile_number)
    await otp_repo.delete(record["_id"])
    # A successful login clears the resend cooldown for this number.
    await rate_limiter.reset_for(_COOLDOWN_SCOPE, mobile_number)

    access_token = create_access_token(subject=user["mobile_number"], scope=scope)
    refresh = await token_service.issue_refresh_token(user["mobile_number"], scope=scope)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh.token,
        expires_in=access_token_expires_in_seconds(scope),
        scope=scope,
        user=user_service.to_user_out(user),
    )


# ── Signing in with a password ───────────────────────────────────────────────

#: A real bcrypt hash of a throwaway value. When no account matches the email we
#: still verify against this, so a miss costs the same ~0.2s as a hit. Without
#: it, response time alone tells an attacker which addresses are registered.
_DUMMY_HASH = hash_password("no-such-account-timing-equaliser")


async def signin_with_password(email: str, password: str, ip: str) -> TokenResponse:
    """
    Email + password sign-in. No OTP.

    Every failure raises the SAME InvalidCredentials, whatever went wrong:
    unknown email, no password set on the account, wrong password, account not
    yet verified. Telling them apart would reveal which addresses have accounts.

    **Only `active` accounts may sign in this way.** A `pending` account — one
    that signed up with a password but never verified its OTP — must not get a
    session, or the password would be a way around phone verification: anyone
    could sign up against a number they do not own and log in regardless.
    """
    await rate_limiter.enforce(
        rate_limiter.Rule(
            scope="pwd_login_email_hour",
            identifier=email.lower(),
            limit=settings.PASSWORD_LOGIN_MAX_PER_EMAIL_PER_HOUR,
            window_seconds=3600,
            message="Too many sign-in attempts for this account. Please try again later.",
        ),
        rate_limiter.Rule(
            scope="pwd_login_ip_hour",
            identifier=ip,
            limit=settings.PASSWORD_LOGIN_MAX_PER_IP_PER_HOUR,
            window_seconds=3600,
            message="Too many sign-in attempts. Please try again later.",
        ),
    )

    user = await user_service.get_by_email(email)
    stored = (user or {}).get("password_hash")

    # Always run the comparison, even with nothing to compare against.
    if not verify_password(password, stored or _DUMMY_HASH) or user is None:
        logger.info("Password sign-in failed for %s from %s", mask_email(email), ip)
        raise InvalidCredentials()

    # Status is checked only AFTER the password matched, so a wrong password
    # cannot be used to discover whether an account is blocked or pending.
    if user.get("status") != user_service.STATUS_ACTIVE:
        logger.info(
            "Password sign-in refused for %s (status=%s)", mask_email(email), user.get("status")
        )
        raise InvalidCredentials()

    user = await user_service.record_login(user["mobile_number"])
    scope = SCOPE_APP
    refresh = await token_service.issue_refresh_token(user["mobile_number"], scope=scope)
    logger.info("Password sign-in for %s from %s", mask(user["mobile_number"]), ip)
    return TokenResponse(
        access_token=create_access_token(subject=user["mobile_number"], scope=scope),
        refresh_token=refresh.token,
        expires_in=access_token_expires_in_seconds(scope),
        scope=scope,
        user=user_service.to_user_out(user),
    )


# ── Deleting an account ──────────────────────────────────────────────────────

async def delete_account(mobile_number: str, otp: Optional[str], ip: str) -> DeleteAccountResponse:
    """
    Two-phase account deletion, behind one endpoint.

        no otp   -> send a deletion OTP to the number   (nothing is changed yet)
        with otp -> verify it and delete the account

    No login is required: holding the number's OTP *is* the proof of ownership,
    the same standard as signing in. Every refusal that applies to sign-in
    applies here too (unknown number, blocked, admin), and it applies in phase
    one — before any SMS goes out — so a request that cannot succeed never
    costs a message.
    """
    if otp is None:
        return await _start_account_deletion(mobile_number, ip)
    return await _confirm_account_deletion(mobile_number, otp, ip)


async def _start_account_deletion(mobile_number: str, ip: str) -> DeleteAccountResponse:
    await _throttle_otp(mobile_number, ip)
    async with _cooldown_held_only_if_sent(mobile_number):
        # Raises for unknown / blocked accounts, and refuses admins, before sending.
        user = await user_service.get_for_signin(mobile_number)
        if user_service.is_admin_account(user):
            raise CannotDeleteAdmin()

        sent = await _issue_otp(
            mobile_number,
            is_new_account=False,
            purpose=PURPOSE_DELETE,
            role=user_service.role_of(user),
            email=user.get("email"),
        )
    logger.info("Account deletion requested for %s from %s", mask(mobile_number), ip)
    return DeleteAccountResponse(
        otp_sent=True,
        deleted=False,
        mobile_number=sent.mobile_number,
        expires_in_minutes=sent.expires_in_minutes,
        resend_available_in_seconds=sent.resend_available_in_seconds,
        dev_otp=sent.dev_otp,
    )


async def _confirm_account_deletion(mobile_number: str, otp: str, ip: str) -> DeleteAccountResponse:
    await rate_limiter.enforce(*rate_limiter.otp_verify_rules(ip))

    record = await otp_repo.find_by_mobile(mobile_number)
    # Only an OTP issued *for deletion* counts. A sign-in code sitting in the
    # user's inbox must not be able to delete their account.
    if not record or record.get("purpose") != PURPOSE_DELETE:
        raise OtpNotRequested(
            "No account deletion request found. Please start again."
        )

    expires_at = record["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        raise OtpExpired()

    if record["attempts"] >= settings.OTP_MAX_ATTEMPTS:
        raise OtpAttemptsExceeded()

    if not verify_otp_hash(otp, record["otp_hash"]):
        updated = await otp_repo.increment_attempts(record["_id"])
        attempts_left = max(0, settings.OTP_MAX_ATTEMPTS - updated["attempts"])
        if attempts_left == 0:
            await otp_repo.delete(record["_id"])
            raise OtpAttemptsExceeded()
        raise OtpIncorrect(attempts_remaining=attempts_left)

    # Re-check the rules at the moment of the write: the account could have
    # been blocked or promoted to admin while the OTP was in flight.
    deleted = await user_service.soft_delete(mobile_number)

    # Everything that could still act as this user has to go.
    await otp_repo.delete(record["_id"])
    await token_service.revoke_all_for_user(mobile_number, reason="account_deleted")
    # Paid access ends with the account. Payment records stay (accounting,
    # refund disputes); only the subscription is closed.
    await subscription_service.end_now(deleted["_id"], "account_deleted")
    # Personal data that has no reason to outlive the account.
    await favourite_service.forget_user(deleted["_id"])
    # Watch history is personal data too — it goes with the account.
    await watch_service.forget_user(deleted["_id"])

    logger.warning("Account deleted for %s from %s", mask(mobile_number), ip)
    return DeleteAccountResponse(
        otp_sent=False,
        deleted=True,
        mobile_number=mask(mobile_number),
        deleted_at=deleted.get("deleted_at"),
    )


# ── Forgot / reset password ──────────────────────────────────────────────────

async def start_password_reset(email: str, ip: str) -> ForgotPasswordResponse:
    """
    Phase one: send a reset code to the account that owns this email.

    The response is **identical** whether or not an account exists, is active,
    or has a password — so this endpoint cannot be used to learn which
    addresses are registered. Limits are keyed on the email (see
    rate_limiter.password_reset_request_rules), so a real and a fake address
    behave the same, cooldown included.
    """
    await rate_limiter.enforce(*rate_limiter.password_reset_request_rules(email, ip))

    generic = ForgotPasswordResponse(
        sent=True,
        expires_in_minutes=settings.OTP_EXPIRE_MINUTES,
        resend_available_in_seconds=settings.OTP_COOLDOWN_SECONDS,
        dev_otp=None,
    )

    user = await user_service.get_by_email(email)
    # Only an active account is sent a code. Unknown / pending / blocked /
    # deleted all fall through to the same generic reply, having sent nothing.
    # Pending is excluded on purpose: a reset must never activate an account
    # whose mobile number was never verified.
    if not user or user.get("status") != user_service.STATUS_ACTIVE:
        logger.info("Password reset requested for %s (no code sent)", mask_email(email))
        return generic

    try:
        sent = await _issue_otp(
            user["mobile_number"],
            is_new_account=False,
            purpose=PURPOSE_RESET,
            role=user_service.role_of(user),
            email=user.get("email"),
        )
    except OtpSendFailed:
        # Surfacing a send failure would reveal the account exists. Swallow it,
        # log for ops, and let the user retry once the cooldown lapses.
        logger.error("Password reset OTP send failed for %s", mask_email(email))
        return generic

    logger.info("Password reset OTP sent for %s", mask(user["mobile_number"]))
    generic.dev_otp = sent.dev_otp
    return generic


async def confirm_password_reset(email: str, otp: str, new_password: str, ip: str) -> None:
    """
    Phase two: verify the reset code and set the new password.

    The reset OTP carries purpose "reset", so it can never be swapped for a
    session at verify-otp, and this endpoint accepts nothing but a "reset" code
    (a sign-in code in the user's inbox cannot change their password). On
    success every existing session is revoked — a reset assumes the old
    password may be compromised. No session is issued; the user signs in afresh.
    """
    await rate_limiter.enforce(*rate_limiter.otp_verify_rules(ip))

    user = await user_service.get_by_email(email)
    # "Email unknown" and "no reset code in flight" are deliberately the same
    # error: without the code an attacker cannot tell them apart anyway.
    if not user:
        raise OtpNotRequested("No password reset request found. Please start again.")

    record = await otp_repo.find_by_mobile(user["mobile_number"])
    if not record or record.get("purpose") != PURPOSE_RESET:
        raise OtpNotRequested("No password reset request found. Please start again.")

    expires_at = record["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        raise OtpExpired()

    if record["attempts"] >= settings.OTP_MAX_ATTEMPTS:
        raise OtpAttemptsExceeded()

    if not verify_otp_hash(otp, record["otp_hash"]):
        updated = await otp_repo.increment_attempts(record["_id"])
        attempts_left = max(0, settings.OTP_MAX_ATTEMPTS - updated["attempts"])
        if attempts_left == 0:
            await otp_repo.delete(record["_id"])
            raise OtpAttemptsExceeded()
        raise OtpIncorrect(attempts_remaining=attempts_left)

    # Re-check at the moment of the write: the account may have been blocked or
    # deleted while the code was in flight. ensure_usable raises for those.
    user_service.ensure_usable(user)
    if user.get("status") != user_service.STATUS_ACTIVE:
        # Defence in depth — a reset code is only ever sent to active accounts.
        await otp_repo.delete(record["_id"])
        raise OtpNotRequested("No password reset request found. Please start again.")

    await user_service.set_password(user["mobile_number"], new_password)
    await otp_repo.delete(record["_id"])
    # The password changed, so every existing session must go.
    await token_service.revoke_all_for_user(user["mobile_number"], reason="password_reset")
    await rate_limiter.reset_for("reset_cooldown", email.lower())
    logger.warning("Password reset completed for %s from %s", mask(user["mobile_number"]), ip)


# ── Sessions ─────────────────────────────────────────────────────────────────

async def refresh(refresh_token: str) -> AccessTokenResponse:
    """Rotate a refresh token and issue a new access token."""
    mobile_number, new_refresh = await token_service.rotate_refresh_token(refresh_token)

    user = await user_service.get_by_mobile(mobile_number)
    if not user:
        raise AccountGone()
    user_service.ensure_usable(user)

    scope = new_refresh.scope  # a session keeps its scope across refreshes
    if scope == SCOPE_ADMIN and not user_service.is_admin_account(user):
        await token_service.revoke_family(new_refresh.family_id, reason="admin_role_removed")
        raise NotAnAdmin()

    return AccessTokenResponse(
        access_token=create_access_token(subject=mobile_number, scope=scope),
        refresh_token=new_refresh.token,
        expires_in=access_token_expires_in_seconds(scope),
        scope=scope,
    )


async def logout(refresh_token: str) -> None:
    """End one session. Unknown tokens are ignored (logout is idempotent)."""
    await token_service.revoke_refresh_token(refresh_token, reason="logout")


async def logout_all(mobile_number: str) -> int:
    """End every session for this user. Returns how many were revoked."""
    return await token_service.revoke_all_for_user(mobile_number)
