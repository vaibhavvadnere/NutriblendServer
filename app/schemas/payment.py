"""
schemas/payment.py — Request/response models for plans, payments and subscriptions.

Amounts are always integers in paise (₹999 = 99900), exactly as Razorpay uses them.
"""

from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

OrderStatus = Literal["created", "paid", "failed", "refunded"]


# ── App ──────────────────────────────────────────────────────────────────────

class PlanOut(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    amount: int = Field(description="Price in paise (₹999 = 99900).")
    currency: str
    duration_days: Optional[int] = Field(default=None, description="None for a lifetime plan.")
    is_lifetime: bool = False


class CreateOrderRequest(BaseModel):
    # Only the plan — the price is always taken from the database.
    plan_id: str = Field(min_length=1, max_length=64)


class OrderOut(BaseModel):
    """Everything the app needs to open Razorpay Checkout."""
    order_id: str
    amount: int
    currency: str
    key_id: str = Field(description="Razorpay Key ID (public).")
    plan_id: str
    plan_name: str


class VerifyPaymentRequest(BaseModel):
    """Exactly what Razorpay Checkout hands the app on success."""
    razorpay_order_id: str = Field(min_length=1, max_length=64)
    razorpay_payment_id: str = Field(min_length=1, max_length=64)
    razorpay_signature: str = Field(min_length=1, max_length=256)


class SubscriptionOut(BaseModel):
    is_active: bool
    plan_id: Optional[str] = None
    plan_name: Optional[str] = None
    started_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    days_left: int = 0
    is_lifetime: bool = False


# ── Admin ────────────────────────────────────────────────────────────────────

class PlanAdminOut(PlanOut):
    active: bool
    sort_order: int
    created_at: datetime
    updated_at: Optional[datetime] = None


class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: Optional[str] = Field(default=None, max_length=500)
    # Razorpay's minimum is ₹1 (100 paise). Upper bound guards against typos.
    amount: int = Field(ge=100, le=10_000_000)
    # Exactly one of these: a lifetime plan never expires, so it has no duration.
    duration_days: Optional[int] = Field(default=None, ge=1, le=3660)
    is_lifetime: bool = False
    sort_order: int = 0
    active: bool = True

    @model_validator(mode="after")
    def _duration_matches_lifetime(self) -> "PlanCreate":
        if self.is_lifetime:
            if self.duration_days is not None:
                raise ValueError("duration_days must be omitted for a lifetime plan")
        elif self.duration_days is None:
            raise ValueError("duration_days is required unless is_lifetime is true")
        return self


class PlanUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    description: Optional[str] = Field(default=None, max_length=500)
    # Changing the price only affects new orders; existing ones keep theirs.
    amount: Optional[int] = Field(default=None, ge=100, le=10_000_000)
    duration_days: Optional[int] = Field(default=None, ge=1, le=3660)
    is_lifetime: Optional[bool] = None
    sort_order: Optional[int] = None
    active: Optional[bool] = None

    @model_validator(mode="after")
    def _duration_matches_lifetime(self) -> "PlanUpdate":
        # Switching to lifetime clears any duration; switching away requires one.
        if self.is_lifetime is True:
            self.duration_days = None
        elif self.is_lifetime is False and self.duration_days is None:
            raise ValueError("duration_days is required when turning off is_lifetime")
        return self


class PaymentOrderOut(BaseModel):
    id: str
    user_id: str
    mobile_number: Optional[str] = None
    plan_id: str
    plan_name: str
    duration_days: Optional[int] = None
    is_lifetime: bool = False
    amount: int
    currency: str
    razorpay_order_id: str
    razorpay_payment_id: Optional[str] = None
    status: OrderStatus
    paid_via: Optional[str] = None
    failure_reason: Optional[str] = None
    created_at: datetime
    paid_at: Optional[datetime] = None
    refunded_at: Optional[datetime] = None


class PaymentOrderPage(BaseModel):
    items: list[PaymentOrderOut]
    total: int
    page: int
    page_size: int
    pages: int


class GrantSubscriptionRequest(BaseModel):
    """Admin: give access without a payment (dealer bundles, support goodwill)."""
    days: Optional[int] = Field(default=None, ge=1, le=3660)
    is_lifetime: bool = False
    note: Optional[str] = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _days_matches_lifetime(self) -> "GrantSubscriptionRequest":
        if self.is_lifetime:
            if self.days is not None:
                raise ValueError("days must be omitted when is_lifetime is true")
        elif self.days is None:
            raise ValueError("days is required unless is_lifetime is true")
        return self


class SubscriptionHistoryItem(BaseModel):
    at: datetime
    action: str                      # "extend" | "refund" | "end"
    days: Optional[int] = None
    is_lifetime: Optional[bool] = None
    source: Optional[str] = None     # "payment" | "admin" | "offline"
    order_id: Optional[str] = None
    reason: Optional[str] = None
    by: Optional[str] = None         # admin's masked mobile for manual changes
    note: Optional[str] = None


class UserSubscriptionAdminOut(BaseModel):
    """Admin view of one user's access: current state + full change history."""
    subscription: SubscriptionOut
    source: Optional[str] = None
    ended_reason: Optional[str] = None
    history: list[SubscriptionHistoryItem] = []


class RevokeSubscriptionRequest(BaseModel):
    note: Optional[str] = Field(default=None, max_length=200)


class ReconcileResult(BaseModel):
    """Admin "Check with Razorpay": what was found, and the order afterwards.
    result: granted | already_done | not_paid | pending_capture | mismatch"""
    result: str
    order: PaymentOrderOut


# ── Offline payments (admin) ─────────────────────────────────────────────────
# Money taken outside the app (cash, UPI, bank transfer, cheque). An admin
# records it and the chosen plan is activated for the user at once.

PaymentMode = Literal["cash", "upi", "bank_transfer", "cheque", "other"]
OfflinePaymentStatus = Literal["recorded", "reversed"]

# A UTR / cheque / receipt number is what proves these happened, and what stops
# the same payment being entered twice.
MODES_NEEDING_REFERENCE = ("upi", "bank_transfer", "cheque")


class ActivatePlanRequest(BaseModel):
    """Admin: record an offline payment and activate `plan_id` for the user.
    The plan's days are added to any access the user already has (lifetime
    plans make it lifetime). `amount` defaults to the plan's price."""
    plan_id: str = Field(min_length=1, max_length=64)
    mode: PaymentMode
    # Paise (₹999 = 99900). Optional: the plan price is used when left out. May
    # differ from the plan (a discount); 0 is allowed for a complimentary plan.
    amount: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    reference: Optional[str] = Field(default=None, max_length=100,
                                     description="UTR / cheque / receipt number. Required for upi, bank_transfer, cheque.")
    paid_on: Optional[date] = Field(default=None, description="Day the money was received. Defaults to today.")
    note: Optional[str] = Field(default=None, max_length=200)

    @field_validator("reference", "note")
    @classmethod
    def _blank_is_none(cls, value: Optional[str]) -> Optional[str]:
        return (value or "").strip() or None

    @field_validator("paid_on")
    @classmethod
    def _not_in_the_future(cls, value: Optional[date]) -> Optional[date]:
        # One day of slack: the admin's local date (IST) can be "tomorrow" in UTC.
        if value is not None and value > datetime.now(timezone.utc).date() + timedelta(days=1):
            raise ValueError("paid_on cannot be in the future")
        return value

    @model_validator(mode="after")
    def _reference_for_traceable_modes(self) -> "ActivatePlanRequest":
        if self.mode in MODES_NEEDING_REFERENCE and not self.reference:
            raise ValueError(f"reference (UTR / cheque / receipt number) is required for {self.mode}")
        return self


class ReverseOfflinePaymentRequest(BaseModel):
    note: Optional[str] = Field(default=None, max_length=200)


class OfflinePaymentOut(BaseModel):
    id: str
    user_id: str
    mobile_number: Optional[str] = None
    user_name: Optional[str] = None
    plan_id: str
    plan_name: str
    duration_days: Optional[int] = None
    is_lifetime: bool = False
    amount: int
    currency: str
    mode: PaymentMode
    reference: Optional[str] = None
    paid_on: date
    note: Optional[str] = None
    recorded_by: Optional[str] = None
    status: OfflinePaymentStatus
    created_at: datetime
    reversed_at: Optional[datetime] = None
    reversed_by: Optional[str] = None
    reverse_note: Optional[str] = None


class OfflinePaymentPage(BaseModel):
    items: list[OfflinePaymentOut]
    total: int
    page: int
    page_size: int
    pages: int
    # Sum of the *recorded* payments matching the filter (paise). Reversed ones
    # are listed but never counted as money received.
    total_amount: int = 0


class OfflinePaymentResult(BaseModel):
    """The payment that was recorded / reversed, and the user's access afterwards."""
    payment: OfflinePaymentOut
    access: UserSubscriptionAdminOut
