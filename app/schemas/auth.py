"""
schemas/auth.py — Request/response models for signup, signin and tokens.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.schemas.user import (
    Role,
    UserOut,
    validate_mobile_field,
    validate_name_field,
    validate_password_field,
    validate_state_field,
)


class SignupRequest(BaseModel):
    """POST /auth/signup — creates a pending account and sends an OTP."""
    mobile_number: str
    name: str = Field(min_length=1, max_length=60)
    email: Optional[EmailStr] = None
    state: Optional[str] = None
    #: Optional. Leave it out and the account simply has no password — OTP
    #: stays the way in. When given it is stored as a bcrypt hash and is never
    #: returned by any endpoint.
    password: Optional[str] = Field(default=None, min_length=1)

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: str) -> str:
        return validate_mobile_field(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return validate_name_field(v)

    @field_validator("state")
    @classmethod
    def _state(cls, v: Optional[str]) -> Optional[str]:
        return validate_state_field(v)

    @field_validator("password")
    @classmethod
    def _password(cls, v: Optional[str]) -> Optional[str]:
        return validate_password_field(v)


class OtpResendRequest(BaseModel):
    """POST /auth/resend-otp — sends another OTP to an existing account."""
    mobile_number: str

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: str) -> str:
        return validate_mobile_field(v)


class SigninRequest(BaseModel):
    """
    POST /auth/signin — two ways in, one endpoint.

        {"mobile_number": "9876543210"}                 -> OTP is sent
        {"email": "a@b.com", "password": "..."}         -> signed in straight away

    Send one or the other. `password` is meaningless without `email`, and an
    `email` with no `password` cannot sign anyone in, so both are rejected.
    """
    mobile_number: Optional[str] = None
    email: Optional[EmailStr] = None
    password: Optional[str] = Field(default=None, min_length=1)

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: Optional[str]) -> Optional[str]:
        return validate_mobile_field(v) if v is not None else None

    @model_validator(mode="after")
    def _one_way_in(self):
        has_password_pair = bool(self.email and self.password)
        if has_password_pair:
            return self
        if self.email or self.password:
            raise ValueError("Send email and password together, or send mobile_number instead")
        if not self.mobile_number:
            raise ValueError("Send mobile_number, or email and password")
        return self

    @property
    def uses_password(self) -> bool:
        return bool(self.email and self.password)


class OTPVerify(BaseModel):
    mobile_number: str
    otp: str = Field(min_length=4, max_length=10)

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: str) -> str:
        return validate_mobile_field(v)

    @field_validator("otp")
    @classmethod
    def _otp(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit():
            raise ValueError("OTP must contain digits only")
        return v


class OTPSentResponse(BaseModel):
    #: Masked, so the app can show "OTP sent to 98XXXXXX10" without echoing
    #: the full number back onto a shared screen.
    mobile_number: str
    #: Masked email ("b•••@gmail.com"), present only when the code was also
    #: emailed. Null when the account has no email or email is switched off.
    email: Optional[str] = None
    #: Which channels actually delivered, e.g. ["sms"] or ["sms","email"].
    #: Lets the app say exactly where to look for the code.
    sent_to: list[str] = []
    expires_in_minutes: int
    #: Seconds until another OTP may be requested — drives the "Resend in 47s" timer.
    resend_available_in_seconds: int
    #: Tells the app whether to go to the "create profile" or "welcome back" screen.
    is_new_account: bool
    #: "user" or "admin", so the client can route before the OTP screen.
    #: NOTE: this endpoint is unauthenticated, so anyone who can call it can
    #: discover which mobile numbers are admin accounts. Returned here by
    #: explicit product decision; the rate limiter is the only thing slowing
    #: enumeration down.
    role: Role = "user"
    #: Populated only when ENV != production, so you can test without real SMS.
    dev_otp: Optional[str] = None


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    #: "app" (mobile app session) or "admin" (dashboard session). Decided by the
    #: sign-in endpoint that sent the OTP, never by the verify-otp request.
    scope: Literal["app", "admin"] = "app"
    user: UserOut


class AccessTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    scope: Literal["app", "admin"] = "app"


class LogoutAllResponse(BaseModel):
    revoked_sessions: int


# Kept so any existing caller of the old endpoint keeps working.
OTPRequest = SigninRequest


class DeleteAccountRequest(BaseModel):
    """
    POST /auth/delete-account — one body, two phases.

    Send just the number to start (an OTP goes out). Send the number *and* the
    OTP to actually delete. Deliberately one endpoint so the app has one call
    to wire up.
    """
    mobile_number: str
    #: Omit to request the OTP; include it to confirm the deletion.
    otp: Optional[str] = Field(default=None, min_length=4, max_length=10)

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: str) -> str:
        return validate_mobile_field(v)

    @field_validator("otp")
    @classmethod
    def _otp(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v.isdigit():
            raise ValueError("OTP must contain digits only")
        return v


class DeleteAccountResponse(BaseModel):
    """Covers both phases; `deleted` tells the app which one just happened."""
    #: True when this call sent an OTP and changed nothing.
    otp_sent: bool
    #: True when the account is now gone.
    deleted: bool
    #: Masked, e.g. "98XXXXXX10".
    mobile_number: str
    expires_in_minutes: Optional[int] = None
    resend_available_in_seconds: Optional[int] = None
    #: Only while ENV != production.
    dev_otp: Optional[str] = None
    deleted_at: Optional[datetime] = None


class ForgotPasswordRequest(BaseModel):
    """
    POST /auth/forgot-password — phase one of a password reset.

    Keyed on **email**, because email + password is how a password user signs
    in. The endpoint answers the same way whether or not an account exists, so
    nothing here reveals which addresses are registered.
    """
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """POST /auth/reset-password — phase two: the emailed code plus the new password."""
    email: EmailStr
    otp: str = Field(min_length=4, max_length=10)
    new_password: str

    @field_validator("otp")
    @classmethod
    def _otp(cls, v: str) -> str:
        v = v.strip()
        if not v.isdigit():
            raise ValueError("OTP must contain digits only")
        return v

    @field_validator("new_password")
    @classmethod
    def _password(cls, v: str) -> str:
        return validate_password_field(v)


class ForgotPasswordResponse(BaseModel):
    """
    Deliberately generic. It carries no masked number, email, role or
    account-exists flag — a reset request for an unknown address returns an
    identical body, so the endpoint cannot be used to enumerate accounts.
    """
    #: Always true. "If an account exists for this email, a code has been sent."
    sent: bool = True
    expires_in_minutes: int
    resend_available_in_seconds: int
    #: Only while ENV != production, and only when a code was actually issued.
    dev_otp: Optional[str] = None
