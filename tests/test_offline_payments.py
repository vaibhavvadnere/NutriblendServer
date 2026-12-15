"""
Offline payments: an admin records a cash / UPI / bank / cheque payment and the
plan is activated at once; a mistake is reversed (days taken back), never deleted.

Reuses the payments fixture (in-memory Mongo, mock Razorpay, three users:
USER_MOBILE, 9000000001 and the admin).
"""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from bson import ObjectId

from test_payments import ADMIN_MOBILE, USER_MOBILE, pay  # noqa: F401  (pay is a fixture)

BASE = "/api/v1/admin"


def today() -> date:
    """The server dates payments in UTC (the dashboard always sends its own date)."""
    return datetime.now(timezone.utc).date()


@pytest.fixture()
def off(pay, monkeypatch):  # noqa: F811
    from app.repositories import offline_payment_repo

    coll = pay.database["offline_payments"]
    monkeypatch.setattr(offline_payment_repo, "offline_payments_collection", coll)

    async def ids():
        users = {u["mobile_number"]: str(u["_id"]) async for u in pay.database["users"].find({})}
        return users
    pay.ids = asyncio.run(ids())
    pay.uid = pay.ids[USER_MOBILE]
    pay.other_uid = pay.ids["9000000001"]

    def activate(plan_id, uid=None, expect=201, **body):
        body = {"plan_id": plan_id, "mode": "cash", **body}
        r = pay.client.post(f"{BASE}/users/{uid or pay.uid}/subscription/activate-plan", headers=pay.admin, json=body)
        assert r.status_code == expect, r.text
        return r.json()["data"] if expect == 201 else r.json()

    def reverse(payment_id, expect=200, note=None):
        r = pay.client.post(f"{BASE}/offline-payments/{payment_id}/reverse", headers=pay.admin, json={"note": note})
        assert r.status_code == expect, r.text
        return r.json()["data"] if expect == 200 else r.json()

    def listing(**params):
        r = pay.client.get(f"{BASE}/offline-payments", headers=pay.admin, params=params)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    pay.activate, pay.reverse, pay.listing = activate, reverse, listing
    return pay


# ── Activate ─────────────────────────────────────────────────────────────────

def test_activating_a_plan_records_the_payment_and_gives_access(off):
    plan = off.plan(amount=19900, days=30)
    data = off.activate(plan["id"], mode="upi", reference="UTR 1234 5678", note="paid at shop")
    p = data["payment"]
    assert p["status"] == "recorded" and p["mode"] == "upi" and p["reference"] == "UTR 1234 5678"
    assert p["amount"] == 19900 and p["plan_name"] == "Monthly" and p["duration_days"] == 30
    assert p["paid_on"] == today().isoformat() and p["recorded_by"] and p["user_id"] == off.uid
    access = data["access"]
    assert access["subscription"]["is_active"] is True and access["subscription"]["days_left"] == 30
    assert access["source"] == "offline"
    h = access["history"][0]
    assert h["source"] == "offline" and h["order_id"] == f"offline:{p['id']}" and h["days"] == 30
    assert "upi" in h["note"] and "UTR 1234 5678" in h["note"] and "paid at shop" in h["note"]
    # The app sees it like any purchase.
    sub = off.sub()
    assert sub["is_active"] is True and sub["plan_name"] == "Monthly"


def test_lifetime_plan_gives_lifetime_access(off):
    plan = off.lifetime_plan()
    data = off.activate(plan["id"])
    assert data["payment"]["is_lifetime"] is True and data["payment"]["duration_days"] is None
    assert data["access"]["subscription"]["is_lifetime"] is True
    assert off.sub()["is_lifetime"] is True


def test_a_second_plan_adds_to_the_current_access(off):
    plan = off.plan(days=30)
    off.activate(plan["id"])
    data = off.activate(plan["id"], mode="cash")
    assert data["access"]["subscription"]["days_left"] == 60


def test_offline_adds_to_an_in_app_purchase(off):
    plan = off.plan(days=30)
    o = off.order(plan["id"])
    off.verify(o["order_id"], *off.provider.pay(o["order_id"]))
    assert off.activate(plan["id"])["access"]["subscription"]["days_left"] == 60


def test_amount_defaults_to_the_plan_price_but_can_differ(off):
    plan = off.plan(amount=99900, days=365)
    assert off.activate(plan["id"])["payment"]["amount"] == 99900
    assert off.activate(plan["id"], amount=80000)["payment"]["amount"] == 80000
    assert off.activate(plan["id"], amount=0, note="complimentary")["payment"]["amount"] == 0
    off.activate(plan["id"], amount=-1, expect=422)


def test_paid_on_can_be_a_past_day_but_not_the_future(off):
    plan = off.plan()
    past = (today() - timedelta(days=10)).isoformat()
    assert off.activate(plan["id"], paid_on=past)["payment"]["paid_on"] == past
    off.activate(plan["id"], paid_on=(today() + timedelta(days=5)).isoformat(), expect=422)


def test_reference_is_required_for_traceable_modes(off):
    plan = off.plan()
    for mode in ("upi", "bank_transfer", "cheque"):
        off.activate(plan["id"], mode=mode, expect=422)
        off.activate(plan["id"], mode=mode, reference="   ", expect=422)
    off.activate(plan["id"], mode="cash")
    off.activate(plan["id"], mode="other")
    off.activate(plan["id"], mode="card", expect=422)


def test_the_same_reference_cannot_be_recorded_twice(off):
    plan = off.plan(days=30)
    first = off.activate(plan["id"], mode="upi", reference="utr123456")
    for same in ("UTR123456", " utr 123 456 "):
        err = off.activate(plan["id"], mode="upi", reference=same, expect=409)
        assert err["error"]["code"] == "DUPLICATE_PAYMENT_REFERENCE"
    # Not even for another user — it is one payment.
    off.activate(plan["id"], uid=off.other_uid, mode="upi", reference="UTR123456", expect=409)
    assert off.sub()["days_left"] == 30  # the duplicate gave nothing
    # Recorded for the wrong user? Reverse it, then record it for the right one.
    off.reverse(first["payment"]["id"])
    off.activate(plan["id"], uid=off.other_uid, mode="upi", reference="UTR123456")


def test_inactive_plans_can_be_activated_unknown_ones_cannot(off):
    hidden = off.plan(name="Dealer only", active=False)
    assert off.activate(hidden["id"])["payment"]["plan_name"] == "Dealer only"
    assert off.activate(str(ObjectId()), expect=404)["error"]["code"] == "PLAN_NOT_FOUND"
    assert off.activate("not-an-id", expect=404)["error"]["code"] == "PLAN_NOT_FOUND"


def test_only_active_accounts_can_get_a_plan(off):
    plan = off.plan()
    for status in ("pending", "blocked", "deleted"):
        asyncio.run(off.database["users"].update_one({"_id": ObjectId(off.other_uid)}, {"$set": {"status": status}}))
        err = off.activate(plan["id"], uid=off.other_uid, expect=409)
        assert err["error"]["code"] == "ACCOUNT_NOT_ACTIVE"
    assert asyncio.run(off.database["offline_payments"].count_documents({})) == 0
    off.activate(plan["id"], uid=str(ObjectId()), expect=404)
    off.activate(plan["id"], uid="nope", expect=400)


def test_nothing_is_recorded_when_access_cannot_be_given(off, monkeypatch):
    from app.services import subscription_service

    async def boom(**kwargs):
        raise RuntimeError("database hiccup")

    plan = off.plan()
    monkeypatch.setattr(subscription_service, "extend", boom)
    with pytest.raises(RuntimeError):
        off.client.post(f"{BASE}/users/{off.uid}/subscription/activate-plan", headers=off.admin,
                        json={"plan_id": plan["id"], "mode": "upi", "reference": "R1"})
    assert asyncio.run(off.database["offline_payments"].count_documents({})) == 0


def test_offline_payment_endpoints_need_an_admin(off):
    plan = off.plan()
    url = f"{BASE}/users/{off.uid}/subscription/activate-plan"
    body = {"plan_id": plan["id"], "mode": "cash"}
    assert off.client.post(url, json=body).status_code == 401
    assert off.client.post(url, json=body, headers=off.user).status_code == 403
    assert off.client.get(f"{BASE}/offline-payments", headers=off.user).status_code == 403
    assert off.client.post(f"{BASE}/offline-payments/{ObjectId()}/reverse", json={}, headers=off.user).status_code == 403


# ── Reverse ──────────────────────────────────────────────────────────────────

def test_reversing_takes_the_days_back(off):
    plan = off.plan(days=30)
    keep = off.activate(plan["id"])
    wrong = off.activate(plan["id"])
    assert off.sub()["days_left"] == 60
    data = off.reverse(wrong["payment"]["id"], note="entered twice")
    assert data["payment"]["status"] == "reversed" and data["payment"]["reverse_note"] == "entered twice"
    assert data["payment"]["reversed_by"] and data["payment"]["reversed_at"]
    assert data["access"]["subscription"]["days_left"] == 30
    h = data["access"]["history"][0]
    assert h["action"] == "refund" and h["days"] == -30 and h["source"] == "offline" and h["note"] == "entered twice"
    assert keep["payment"]["status"] == "recorded"


def test_reversing_the_only_plan_ends_access(off):
    plan = off.plan(days=30)
    p = off.activate(plan["id"])["payment"]
    data = off.reverse(p["id"])
    assert data["access"]["subscription"]["is_active"] is False
    assert data["access"]["ended_reason"] == "offline_reversed"
    assert off.sub()["is_active"] is False


def test_reversing_a_lifetime_plan_ends_access(off):
    p = off.activate(off.lifetime_plan()["id"])["payment"]
    data = off.reverse(p["id"])
    assert data["access"]["subscription"]["is_active"] is False
    assert data["access"]["subscription"]["is_lifetime"] is False


def test_a_payment_is_reversed_only_once(off):
    plan = off.plan(days=30)
    off.activate(plan["id"])
    p = off.activate(plan["id"])["payment"]
    off.reverse(p["id"])
    assert off.reverse(p["id"], expect=409)["error"]["code"] == "PAYMENT_ALREADY_REVERSED"
    assert off.sub()["days_left"] == 30  # not taken back twice
    assert off.reverse(str(ObjectId()), expect=404)["error"]["code"] == "OFFLINE_PAYMENT_NOT_FOUND"
    assert off.reverse("nope", expect=404)["error"]["code"] == "OFFLINE_PAYMENT_NOT_FOUND"


def test_editing_the_plan_later_does_not_change_what_reversing_takes_back(off):
    plan = off.plan(days=30)
    off.activate(plan["id"])
    p = off.activate(plan["id"])["payment"]
    off.client.patch(f"{BASE}/plans/{plan['id']}", headers=off.admin, json={"duration_days": 365})
    assert off.reverse(p["id"])["access"]["subscription"]["days_left"] == 30


# ── List ─────────────────────────────────────────────────────────────────────

def test_list_filters_and_total_received(off):
    plan = off.plan(amount=10000, days=30)
    a = off.activate(plan["id"], mode="cash")["payment"]
    off.activate(plan["id"], mode="upi", reference="U1", amount=20000)
    off.activate(plan["id"], uid=off.other_uid, mode="cheque", reference="CHQ9", amount=30000,
                 paid_on=(today() - timedelta(days=40)).isoformat())
    off.reverse(a["id"])

    every = off.listing()
    assert every["total"] == 3 and every["total_amount"] == 50000  # the reversed 10000 is not counted
    assert [i["mode"] for i in every["items"]] == ["cheque", "upi", "cash"]  # newest first
    assert off.listing(status="reversed")["total"] == 1 and off.listing(status="reversed")["total_amount"] == 0
    assert off.listing(status="recorded")["total_amount"] == 50000
    assert off.listing(user_id=off.uid)["total"] == 2
    assert off.listing(mode="upi")["items"][0]["reference"] == "U1"
    recent = off.listing(paid_from=(today() - timedelta(days=7)).isoformat())
    assert recent["total"] == 2 and recent["total_amount"] == 20000
    old = off.listing(paid_to=(today() - timedelta(days=30)).isoformat())
    assert old["total"] == 1 and old["items"][0]["mobile_number"] == "9000000001"
    page = off.listing(page=2, page_size=2)
    assert page["pages"] == 2 and len(page["items"]) == 1
    r = off.client.get(f"{BASE}/offline-payments", headers=off.admin, params={"user_id": "nope"})
    assert r.status_code == 400


def test_the_database_refuses_a_second_recorded_payment_with_the_same_reference(off):
    """Two clicks at the same instant both pass the friendly check; the partial
    unique index (as created in production) must stop the second one."""
    from app.repositories import offline_payment_repo as repo
    from app.repositories.offline_payment_repo import DuplicateReference

    async def run():
        coll = off.database["offline_payments"]
        await coll.create_index(
            "reference_key", unique=True,
            partialFilterExpression={"status": "recorded", "reference_key": {"$type": "string"}},
        )
        await repo.insert({"reference_key": "UTR1", "status": "recorded"})
        with pytest.raises(DuplicateReference):
            await repo.insert({"reference_key": "UTR1", "status": "recorded"})
        await repo.insert({"reference_key": "UTR1", "status": "reversed"})   # history may repeat it
        await repo.insert({"reference_key": None, "status": "recorded"})     # cash without a reference
        await repo.insert({"reference_key": None, "status": "recorded"})
    asyncio.run(run())


def test_an_offline_plan_unlocks_paid_videos(off, monkeypatch):
    from test_payments import _listed, _video

    paid = _video(off, "Paid")
    monkeypatch.setattr(off.settings_, "PAYMENTS_LOCK_VIDEOS", True)
    assert off.client.get(f"/api/v1/videos/{paid}", headers=off.user).status_code == 403
    p = off.activate(off.plan()["id"], mode="upi", reference="UTR-UNLOCK")["payment"]
    assert off.client.get(f"/api/v1/videos/{paid}", headers=off.user).json()["data"]["playback_url"]
    assert _listed(off)["Paid"]["playback_url"]
    off.reverse(p["id"])
    assert off.client.get(f"/api/v1/videos/{paid}", headers=off.user).status_code == 403


# ── Users list: plan at a glance + plan filter ───────────────────────────────

def _users(off, **params):
    r = off.client.get("/api/v1/users", headers=off.admin, params=params)
    assert r.status_code == 200, r.text
    return {u["mobile_number"]: u for u in r.json()["data"]["items"]}


def test_users_list_shows_each_users_plan(off):
    rows = _users(off)
    assert set(rows) == {USER_MOBILE, "9000000001"}  # admins are never listed
    assert all(u["plan_status"] == "none" and u["plan_name"] is None for u in rows.values())

    off.activate(off.plan(name="Monthly", days=30)["id"])
    off.activate(off.lifetime_plan()["id"], uid=off.other_uid)
    rows = _users(off)
    me, other = rows[USER_MOBILE], rows["9000000001"]
    assert me["plan_status"] == "active" and me["plan_name"] == "Monthly" and me["plan_days_left"] == 30
    assert me["plan_expires_at"]
    assert other["plan_status"] == "lifetime" and other["plan_expires_at"] is None

    asyncio.run(off.database["subscriptions"].update_one(
        {"user_id": ObjectId(off.uid)}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(days=1)}}))
    me = _users(off)[USER_MOBILE]
    assert me["plan_status"] == "expired" and me["plan_days_left"] == 0 and me["plan_name"] == "Monthly"


def test_users_list_plan_filter(off):
    off.activate(off.plan(days=30)["id"])                          # active, 30 days left
    assert set(_users(off, plan="active")) == {USER_MOBILE}
    assert set(_users(off, plan="none")) == {"9000000001"}
    assert _users(off, plan="expiring") == {}

    off.activate(off.plan(name="Week", days=5)["id"], uid=off.other_uid)  # ends within 7 days
    assert set(_users(off, plan="expiring")) == {"9000000001"}
    assert set(_users(off, plan="active")) == {USER_MOBILE, "9000000001"}
    assert _users(off, plan="none") == {}

    # Filters combine with search and status.
    assert set(_users(off, plan="active", q="9000")) == {"9000000001"}
    assert _users(off, plan="active", status="blocked") == {}
    assert off.client.get("/api/v1/users", headers=off.admin, params={"plan": "gold"}).status_code == 422


def test_lifetime_access_is_never_expiring(off):
    off.activate(off.lifetime_plan()["id"])
    assert _users(off, plan="expiring") == {}
    assert set(_users(off, plan="active")) == {USER_MOBILE}


def test_subscription_status_works_with_in_app_payments_off(off, monkeypatch):
    """PAYMENTS_ENABLED only switches selling in the app (Razorpay). The app must
    still see a plan that came from an offline payment."""
    monkeypatch.setattr(off.settings_, "PAYMENTS_ENABLED", False)
    r = off.client.get("/api/v1/users/me/subscription", headers=off.user)
    assert r.status_code == 200 and r.json()["data"]["is_active"] is False
    off.activate(off.plan()["id"], mode="cash")
    r = off.client.get("/api/v1/users/me/subscription", headers=off.user)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["is_active"] is True and r.json()["data"]["days_left"] == 30
    # Selling in the app stays off.
    assert off.client.get("/api/v1/payments/plans", headers=off.user).json()["error"]["code"] == "PAYMENTS_DISABLED"
    assert off.client.get("/api/v1/users/me/subscription").status_code == 401
