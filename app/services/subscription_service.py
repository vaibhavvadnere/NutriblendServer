"""
services/subscription_service.py — Who has access, and until when.

Rules
-----
* One subscription document per user; every purchase EXTENDS it. Buying while
  still active adds the new days after the current expiry (nothing is lost);
  buying after expiry starts from now.
* Refund: the refunded order's days are taken back off the expiry (never below
  "now"), so stacked purchases keep the rest.
* Account deletion / admin revoke end access immediately.
* Expiry needs no background job: access is simply `expires_at > now`.
* Lifetime: a lifetime plan/grant sets `expires_at` to a far-future sentinel
  (year 9999) instead of a real duration, so every existing `expires_at > now`
  comparison (active check, days-left, the admin "active subscriptions" count)
  keeps working unchanged. `is_lifetime` is stored alongside purely so the API
  and dashboard can say "Lifetime" instead of a 9999 date or a huge day count —
  it is never itself used to decide access, which still comes only from
  `expires_at`, so ending access early (refund/revoke) via `expires_at` is
  always enough on its own.

Every change appends to `history` (who / when / why) for the audit trail.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId

from app.repositories import subscription_repo
from app.repositories.subscription_repo import ConcurrentUpdate
from app.schemas.payment import SubscriptionOut

logger = logging.getLogger("nutriblend.subscriptions")

SOURCE_PAYMENT = "payment"
SOURCE_ADMIN = "admin"
SOURCE_OFFLINE = "offline"   # an offline (cash / UPI / bank) payment recorded by an admin

_MAX_RETRIES = 5

# Sentinel "never expires" expiry. Python's own datetime.max is this same
# instant (9999-12-31 23:59:59.999999), so it is also the largest value every
# `expires_at`-based comparison and arithmetic in this module can safely use.
LIFETIME_EXPIRES_AT = datetime(9999, 12, 31, tzinfo=timezone.utc)


def _is_lifetime_expiry(expires_at: Optional[datetime]) -> bool:
    return bool(expires_at) and expires_at.year >= 9999


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """Mongo hands back naive datetimes (stored as UTC)."""
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def to_subscription_out(doc: Optional[dict], now: Optional[datetime] = None) -> SubscriptionOut:
    now = now or datetime.now(timezone.utc)
    if not doc:
        return SubscriptionOut(is_active=False)
    expires_at = _utc(doc.get("expires_at"))
    active = bool(expires_at and expires_at > now)
    # Access itself is always decided by expires_at > now above, never by this
    # flag — "lifetime" only changes what the API reports, not whether access
    # is granted, so a refund/revoke that moves expires_at to now still ends
    # access correctly even if is_lifetime was never cleared on the document.
    lifetime = active and _is_lifetime_expiry(expires_at)
    if lifetime:
        days_left = 0
        out_expires_at = None  # the year-9999 sentinel is an implementation detail
    else:
        days_left = max(0, (expires_at - now).days + (1 if (expires_at - now).seconds else 0)) if active else 0
        out_expires_at = expires_at
    return SubscriptionOut(
        is_active=active,
        plan_id=doc.get("plan_id"),
        plan_name=doc.get("plan_name"),
        started_at=_utc(doc.get("started_at")),
        expires_at=out_expires_at,
        days_left=days_left,
        is_lifetime=lifetime,
    )


async def get_for_user(user_id: ObjectId) -> SubscriptionOut:
    return to_subscription_out(await subscription_repo.find_by_user(user_id))


async def has_active(user_id: ObjectId) -> bool:
    return (await get_for_user(user_id)).is_active


async def _write(user_id: ObjectId, compute, history_entry: dict) -> dict:
    """Read → compute new fields → compare-and-set, retrying on a concurrent write.
    `compute(current_doc_or_None, now)` returns the fields to set."""
    for _ in range(_MAX_RETRIES):
        now = datetime.now(timezone.utc)
        current = await subscription_repo.find_by_user(user_id)
        fields = compute(current, now)
        entry = {**history_entry, "at": now}
        try:
            if current is None:
                return await subscription_repo.insert_new(
                    {"user_id": user_id, **fields, "history": [entry], "created_at": now, "updated_at": now}
                )
            return await subscription_repo.update_if_version(
                user_id, current.get("version", 1), {**fields, "updated_at": now}, entry
            )
        except ConcurrentUpdate:
            continue
    raise RuntimeError(f"Subscription for {user_id} kept changing underneath us; giving up.")


async def extend(
    user_id: ObjectId,
    days: Optional[int],
    plan_id: Optional[str],
    plan_name: Optional[str],
    source: str,
    order_id: Optional[str] = None,
    by: Optional[str] = None,
    note: Optional[str] = None,
    is_lifetime: bool = False,
) -> SubscriptionOut:
    """Add `days` of access (purchase or admin grant), or grant lifetime access
    when `is_lifetime` is true (`days` is then ignored and should be None).
    Once lifetime, a later non-lifetime purchase/grant leaves it lifetime —
    there is no shorter duration to fall back to."""
    def compute(current: Optional[dict], now: datetime) -> dict:
        expires = _utc(current.get("expires_at")) if current else None
        still_active = bool(expires and expires > now)
        already_lifetime = still_active and _is_lifetime_expiry(expires)
        base = expires if still_active else now
        grant_lifetime = is_lifetime or already_lifetime
        return {
            "plan_id": plan_id or (current or {}).get("plan_id"),
            "plan_name": plan_name or (current or {}).get("plan_name"),
            "started_at": _utc(current.get("started_at")) if (still_active and current) else now,
            "expires_at": LIFETIME_EXPIRES_AT if grant_lifetime else base + timedelta(days=days or 0),
            "is_lifetime": grant_lifetime,
            "source": source,
            "last_order_id": order_id or (current or {}).get("last_order_id"),
            "ended_reason": None,
        }

    doc = await _write(
        user_id, compute,
        {
            "action": "extend",
            "days": None if is_lifetime else days,
            "is_lifetime": is_lifetime or None,
            "source": source, "order_id": order_id, "by": by, "note": note,
        },
    )
    logger.info(
        "Subscription extended: user=%s days=%s lifetime=%s source=%s order=%s",
        user_id, days, is_lifetime, source, order_id,
    )
    return to_subscription_out(doc)


async def take_back_days(
    user_id: ObjectId, days: Optional[int], order_id: str, is_lifetime: bool = False,
    reason: str = "refund", source: Optional[str] = None,
    by: Optional[str] = None, note: Optional[str] = None,
) -> Optional[SubscriptionOut]:
    """A refunded purchase (or a reversed offline payment): remove its days
    (expiry never moves into the past). A lifetime one has no day count to
    subtract, so it ends access immediately instead (same as an admin revoke).
    `reason` becomes `ended_reason` when access ends because of it."""
    if await subscription_repo.find_by_user(user_id) is None:
        return None

    def compute(current: Optional[dict], now: datetime) -> dict:
        if is_lifetime:
            return {"expires_at": now, "is_lifetime": False, "ended_reason": reason}
        expires = _utc((current or {}).get("expires_at")) or now
        new_expires = max(now, expires - timedelta(days=days or 0))
        return {"expires_at": new_expires, **({"ended_reason": reason} if new_expires <= now else {})}

    entry = {"action": "refund", "days": None if is_lifetime else -days, "is_lifetime": is_lifetime or None, "order_id": order_id}
    # Extra audit fields only when given, so refund history entries stay as they were.
    entry.update({k: v for k, v in {"source": source, "by": by, "note": note}.items() if v is not None})
    doc = await _write(user_id, compute, entry)
    logger.warning(
        "Subscription reduced by refund: user=%s days=%s lifetime=%s order=%s", user_id, days, is_lifetime, order_id,
    )
    return to_subscription_out(doc)


async def end_now(user_id: ObjectId, reason: str, by: Optional[str] = None, note: Optional[str] = None) -> None:
    """Account deleted / admin revoke: access ends immediately. No-op without a subscription."""
    if await subscription_repo.find_by_user(user_id) is None:
        return

    def compute(current: Optional[dict], now: datetime) -> dict:
        expires = _utc((current or {}).get("expires_at"))
        return {"expires_at": min(expires, now) if expires else now, "is_lifetime": False, "ended_reason": reason}

    await _write(user_id, compute, {"action": "end", "reason": reason, "by": by, "note": note})
    logger.warning("Subscription ended: user=%s reason=%s", user_id, reason)
