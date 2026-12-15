"""
routers/admin_payments.py — Dashboard endpoints for plans, payments and user
subscriptions (admin session required; rules in services/plan_service.py and
services/admin_payment_service.py).

These work even while PAYMENTS_ENABLED is off.
"""

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, status

from app.core.config import settings
from app.core.deps import require_admin
from app.schemas.common import ERROR_RESPONSES, ApiResponse, ok
from app.schemas.payment import (
    ActivatePlanRequest,
    GrantSubscriptionRequest,
    OfflinePaymentPage,
    OfflinePaymentResult,
    PaymentMode,
    ReverseOfflinePaymentRequest,
    PaymentOrderPage,
    PlanAdminOut,
    PlanCreate,
    PlanUpdate,
    ReconcileResult,
    RevokeSubscriptionRequest,
    UserSubscriptionAdminOut,
)
from app.services import admin_payment_service, offline_payment_service, payment_reconcile_service, plan_service

router = APIRouter(
    prefix=f"{settings.API_PREFIX}/admin",
    tags=["admin-payments"],
    responses=ERROR_RESPONSES,
    dependencies=[Depends(require_admin)],
)


# ── Plans ────────────────────────────────────────────────────────────────────

@router.get("/plans", response_model=ApiResponse[list[PlanAdminOut]])
async def list_plans():
    """Every plan, including inactive ones, in display order."""
    return ok(await plan_service.list_all(), "Plans fetched")


@router.post("/plans", response_model=ApiResponse[PlanAdminOut], status_code=status.HTTP_201_CREATED)
async def create_plan(payload: PlanCreate):
    """New plan. `amount` in paise (₹199 = 19900), `duration_days` 1–3660 —
    or set `is_lifetime` instead and omit `duration_days` for a plan that never expires."""
    return ok(await plan_service.create(payload), "Plan created")


@router.patch("/plans/{plan_id}", response_model=ApiResponse[PlanAdminOut])
async def update_plan(plan_id: str, payload: PlanUpdate):
    """Edit a plan. Price/duration changes apply to NEW orders only. Plans are
    never deleted (old orders refer to them) — set `active: false` to stop selling."""
    return ok(await plan_service.update(plan_id, payload), "Plan updated")


# ── Payments ─────────────────────────────────────────────────────────────────

@router.get("/payments", response_model=ApiResponse[PaymentOrderPage])
async def list_payments(
    status: Optional[Literal["created", "paid", "failed", "refunded"]] = Query(default=None),
    user_id: Optional[str] = Query(default=None, max_length=24),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=admin_payment_service.MAX_PAGE_SIZE),
):
    """Orders newest first. `created` = checkout opened but not paid (yet)."""
    return ok(await admin_payment_service.list_orders(status, user_id, page, page_size), "Payments fetched")


@router.post("/payments/{razorpay_order_id}/check", response_model=ApiResponse[ReconcileResult])
async def check_payment(razorpay_order_id: str):
    """
    Ask Razorpay about one order now and complete it if it was paid (for a user
    who says "I paid but got nothing"). Safe to repeat — never grants twice.

    `result`: `granted` (was paid, access given now) · `already_done` ·
    `not_paid` · `pending_capture` (bank approved, not captured yet) ·
    `mismatch` (paid amount differs — investigate in Razorpay).
    """
    return ok(await payment_reconcile_service.check_order(razorpay_order_id), "Checked with Razorpay")


# ── One user's access ────────────────────────────────────────────────────────

@router.get("/users/{user_id}/subscription", response_model=ApiResponse[UserSubscriptionAdminOut])
async def user_subscription(user_id: str):
    """Current access and the full history of changes (purchases, refunds, grants)."""
    return ok(await admin_payment_service.user_subscription(user_id), "Subscription fetched")


@router.post("/users/{user_id}/subscription/grant", response_model=ApiResponse[UserSubscriptionAdminOut])
async def grant_subscription(user_id: str, payload: GrantSubscriptionRequest, admin: dict = Depends(require_admin)):
    """Give `days` of access without a payment (dealer bundles, support). Adds to any current access."""
    return ok(
        await admin_payment_service.grant(user_id, payload.days, payload.note, admin, payload.is_lifetime),
        "Access granted",
    )


@router.post("/users/{user_id}/subscription/revoke", response_model=ApiResponse[UserSubscriptionAdminOut])
async def revoke_subscription(user_id: str, payload: RevokeSubscriptionRequest, admin: dict = Depends(require_admin)):
    """End access now. Does not refund — refunds are made in the Razorpay dashboard."""
    return ok(await admin_payment_service.revoke(user_id, payload.note, admin), "Access revoked")


# ── Offline payments (cash / UPI / bank / cheque) ────────────────────────────

@router.post(
    "/users/{user_id}/subscription/activate-plan",
    response_model=ApiResponse[OfflinePaymentResult],
    status_code=status.HTTP_201_CREATED,
)
async def activate_plan(user_id: str, payload: ActivatePlanRequest, admin: dict = Depends(require_admin)):
    """
    Record a payment taken **outside the app** and activate the plan at once.

    The plan's days are added to any access the user already has (a lifetime
    plan makes it lifetime) — the same subscription in-app purchases extend.
    `amount` (paise) defaults to the plan's price. `reference` (UTR / cheque /
    receipt number) is required for `upi`, `bank_transfer` and `cheque`.

    - `409 ACCOUNT_NOT_ACTIVE` — pending, blocked or deleted account.
    - `409 DUPLICATE_PAYMENT_REFERENCE` — that reference is already recorded.
    - `404 PLAN_NOT_FOUND` · `404 ACCOUNT_NOT_FOUND` · `400` bad user id.
    """
    return ok(await offline_payment_service.activate_plan(user_id, payload, admin), "Plan activated")


@router.get("/offline-payments", response_model=ApiResponse[OfflinePaymentPage])
async def list_offline_payments(
    user_id: Optional[str] = Query(default=None, max_length=24),
    status: Optional[Literal["recorded", "reversed"]] = Query(default=None),
    mode: Optional[PaymentMode] = Query(default=None),
    paid_from: Optional[date] = Query(default=None, description="Paid on or after this day"),
    paid_to: Optional[date] = Query(default=None, description="Paid on or before this day"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=offline_payment_service.MAX_PAGE_SIZE),
):
    """Offline payments, newest first. `total_amount` = money received (recorded only) for the filter."""
    return ok(
        await offline_payment_service.list_payments(user_id, status, mode, paid_from, paid_to, page, page_size),
        "Offline payments fetched",
    )


@router.post("/offline-payments/{payment_id}/reverse", response_model=ApiResponse[OfflinePaymentResult])
async def reverse_offline_payment(
    payment_id: str, payload: ReverseOfflinePaymentRequest, admin: dict = Depends(require_admin),
):
    """
    Undo a recorded offline payment (wrong user / plan, money returned): its
    days are taken back (a lifetime one ends access now) and it is marked
    `reversed` — never deleted. Returning the money itself happens outside the app.

    - `409 PAYMENT_ALREADY_REVERSED` · `404 OFFLINE_PAYMENT_NOT_FOUND`
    """
    return ok(await offline_payment_service.reverse(payment_id, payload.note, admin), "Payment reversed")
