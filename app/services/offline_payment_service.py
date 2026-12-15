"""
services/offline_payment_service.py — Payments taken outside the app.

The customer pays by cash / UPI / bank transfer / cheque; an admin records the
payment in the dashboard and picks the plan, and the plan is activated at once:

* activate_plan(): record the payment, then add the plan's days to the user's
  subscription (lifetime plans make it lifetime) — the same subscription the
  in-app Razorpay purchases extend, so GET /users/me/subscription and the video
  lock see no difference between the two.
* reverse(): a mistake (wrong user, wrong plan, money returned). The payment's
  days are taken back and it is marked reversed — never deleted.
* list_payments(): the dashboard list, with the total received.

Works whether or not PAYMENTS_ENABLED (Razorpay) is on.

Rules
-----
* Only an *active* account can get a plan: pending signups are unverified and
  auto-deleted, blocked / deleted accounts must not regain access this way.
* The plan may be active or not (an offline-only plan need not be on sale in the app).
* The plan's name / days / lifetime are copied onto the payment, so editing the
  plan later never changes what an old payment bought or what reversing it takes back.
* One UTR / cheque / receipt number can be recorded only once (while recorded):
  a double click or a repeat entry gets 409 DUPLICATE_PAYMENT_REFERENCE.
"""

import logging
import math
import re
from datetime import date, datetime, time, timezone
from typing import Optional

from bson import ObjectId

from app.core.config import settings
from app.core.exceptions import (
    AccountNotActive,
    DuplicatePaymentReference,
    InvalidUserId,
    OfflinePaymentNotFound,
    PaymentAlreadyReversed,
    PlanNotFound,
)
from app.repositories import offline_payment_repo, plan_repo
from app.repositories.offline_payment_repo import DuplicateReference
from app.schemas.payment import (
    ActivatePlanRequest,
    OfflinePaymentOut,
    OfflinePaymentPage,
    OfflinePaymentResult,
)
from app.services import admin_payment_service, subscription_service, user_service
from app.utils.phone import mask

logger = logging.getLogger("nutriblend.payments.offline")

MAX_PAGE_SIZE = 100
_SPACES = re.compile(r"\s+")


def reference_key(reference: Optional[str]) -> Optional[str]:
    """'utr 1234 5678' and 'UTR12345678' are the same payment."""
    if not reference:
        return None
    return _SPACES.sub("", reference).upper() or None


def order_ref(payment_id: ObjectId) -> str:
    """How an offline payment is named in the subscription history (`order_id`)."""
    return f"offline:{payment_id}"


def _day(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=timezone.utc)


def _as_date(value) -> date:
    return value.date() if isinstance(value, datetime) else value


def to_out(doc: dict) -> OfflinePaymentOut:
    return OfflinePaymentOut(
        id=str(doc["_id"]),
        user_id=str(doc["user_id"]),
        mobile_number=doc.get("mobile_number"),
        user_name=doc.get("user_name"),
        plan_id=doc["plan_id"],
        plan_name=doc["plan_name"],
        duration_days=doc.get("duration_days"),
        is_lifetime=bool(doc.get("is_lifetime")),
        amount=doc["amount"],
        currency=doc["currency"],
        mode=doc["mode"],
        reference=doc.get("reference"),
        paid_on=_as_date(doc["paid_on"]),
        note=doc.get("note"),
        recorded_by=doc.get("recorded_by"),
        status=doc["status"],
        created_at=subscription_service._utc(doc["created_at"]),
        reversed_at=subscription_service._utc(doc.get("reversed_at")),
        reversed_by=doc.get("reversed_by"),
        reverse_note=doc.get("reverse_note"),
    )


def _history_note(doc: dict) -> str:
    """Short line for the subscription history: how it was paid (+ the admin's note)."""
    parts = [f"{doc['mode']} ₹{doc['amount'] / 100:g}"]
    if doc.get("reference"):
        parts.append(f"ref {doc['reference']}")
    if doc.get("note"):
        parts.append(doc["note"])
    return " · ".join(parts)[:200]


async def activate_plan(user_id: str, payload: ActivatePlanRequest, admin: dict) -> OfflinePaymentResult:
    user = await user_service.get_by_id(user_id)  # InvalidUserId / AccountNotFound
    if user.get("status") != user_service.STATUS_ACTIVE:
        raise AccountNotActive()

    plan = await plan_repo.find_by_id(payload.plan_id)
    if not plan:
        raise PlanNotFound()

    now = datetime.now(timezone.utc)
    paid_on = payload.paid_on or now.date()

    key = reference_key(payload.reference)
    # Friendly early answer; the partial unique index is the real guard
    # (two clicks at the same instant both pass this check).
    if key and await offline_payment_repo.find_recorded_by_reference(key):
        raise DuplicatePaymentReference()

    is_lifetime = bool(plan.get("is_lifetime"))
    by = mask(admin.get("mobile_number") or "")
    doc = {
        "user_id": user["_id"],
        "mobile_number": user.get("mobile_number"),
        "user_name": user.get("name"),
        "plan_id": str(plan["_id"]),
        "plan_name": plan["name"],
        "duration_days": None if is_lifetime else plan.get("duration_days"),
        "is_lifetime": is_lifetime,
        "amount": plan["amount"] if payload.amount is None else payload.amount,
        "currency": plan.get("currency") or settings.PAYMENTS_CURRENCY,
        "mode": payload.mode,
        "reference": payload.reference,
        "reference_key": key,
        "paid_on": _day(paid_on),
        "note": payload.note,
        "recorded_by": by,
        "status": offline_payment_repo.STATUS_RECORDED,
        "created_at": now,
        "updated_at": now,
    }
    try:
        doc = await offline_payment_repo.insert(doc)
    except DuplicateReference:
        raise DuplicatePaymentReference() from None

    try:
        await subscription_service.extend(
            user_id=user["_id"],
            days=None if is_lifetime else doc["duration_days"],
            plan_id=doc["plan_id"],
            plan_name=doc["plan_name"],
            source=subscription_service.SOURCE_OFFLINE,
            order_id=order_ref(doc["_id"]),
            by=by,
            note=_history_note(doc),
            is_lifetime=is_lifetime,
        )
    except Exception:
        # Never leave a recorded payment that gave no access: undo, let the admin retry.
        await offline_payment_repo.delete(doc["_id"])
        raise

    logger.warning(
        "Admin %s recorded offline payment %s: user=%s plan=%s amount=%s mode=%s",
        by, doc["_id"], user_id, doc["plan_name"], doc["amount"], doc["mode"],
    )
    return OfflinePaymentResult(payment=to_out(doc), access=await admin_payment_service.user_subscription(user_id))


async def reverse(payment_id: str, note: Optional[str], admin: dict) -> OfflinePaymentResult:
    current = await offline_payment_repo.find_by_id(payment_id)
    if not current:
        raise OfflinePaymentNotFound()
    by = mask(admin.get("mobile_number") or "")
    note = (note or "").strip() or None
    doc = await offline_payment_repo.mark_reversed_if_recorded(current["_id"], by, note, datetime.now(timezone.utc))
    if doc is None:
        raise PaymentAlreadyReversed()

    await subscription_service.take_back_days(
        doc["user_id"],
        days=doc.get("duration_days"),
        order_id=order_ref(doc["_id"]),
        is_lifetime=bool(doc.get("is_lifetime")),
        reason="offline_reversed",
        source=subscription_service.SOURCE_OFFLINE,
        by=by,
        note=note,
    )
    logger.warning("Admin %s reversed offline payment %s of user %s (%s)", by, doc["_id"], doc["user_id"], note or "no note")
    return OfflinePaymentResult(payment=to_out(doc), access=await admin_payment_service.user_subscription(str(doc["user_id"])))


async def list_payments(
    user_id: Optional[str], status: Optional[str], mode: Optional[str],
    paid_from: Optional[date], paid_to: Optional[date], page: int, page_size: int,
) -> OfflinePaymentPage:
    uid = None
    if user_id:
        if not ObjectId.is_valid(user_id):
            raise InvalidUserId()
        uid = ObjectId(user_id)
    page_size = min(page_size, MAX_PAGE_SIZE)
    items, total, amount = await offline_payment_repo.list_payments(
        uid, status, mode,
        _day(paid_from) if paid_from else None,
        _day(paid_to) if paid_to else None,
        page, page_size,
    )
    return OfflinePaymentPage(
        items=[to_out(d) for d in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=max(1, math.ceil(total / page_size)),
        total_amount=amount,
    )
