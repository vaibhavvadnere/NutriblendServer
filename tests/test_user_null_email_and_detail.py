"""
Two regressions found while testing offline payments on the Mac (2026-12-15):

1. Accounts without an email were stored with `email: null`. The unique email
   index is *sparse*, which skips a missing field but still indexes null, so a
   second email-less account (signup, admin, or a deleted account) crashed
   with a duplicate-key error (500). Now the field is left out instead.
2. GET /admin/users/{id} (dashboard User details) crashed with
   "multiple values for keyword argument 'role'".
"""

import asyncio

import pytest
from bson import ObjectId

from test_payments import ADMIN_MOBILE, pay  # noqa: F401  (pay is a fixture)


@pytest.fixture()
def db(pay, monkeypatch):  # noqa: F811
    from app.repositories import rate_limit_repo

    monkeypatch.setattr(rate_limit_repo, "rate_limits_collection", pay.database["rate_limits"])

    async def index():
        await pay.database["users"].create_index("email", unique=True, sparse=True, name="email_unique_sparse")
    asyncio.run(index())
    return pay


def _signup(db, mobile, email=None):
    body = {"mobile_number": mobile, "name": "Farmer"}
    if email:
        body["email"] = email
    r = db.client.post("/api/v1/auth/signup", json=body)
    assert r.status_code == 201, r.text
    return r.json()["data"]["dev_otp"]


def _doc(db, mobile):
    return asyncio.run(db.database["users"].find_one({"mobile_number": mobile}))


def test_many_accounts_can_have_no_email(db):
    for mobile in ("9111111101", "9111111102", "9111111103"):
        _signup(db, mobile)
        assert "email" not in _doc(db, mobile)


def test_an_admin_without_email_and_users_without_email_coexist(db):
    from app.services import user_service

    asyncio.run(user_service.create_admin("9111111199", "Admin Two", None, "test"))
    assert "email" not in _doc(db, "9111111199")
    _signup(db, "9111111104")


def test_retrying_a_signup_without_email_removes_the_earlier_email(db):
    _signup(db, "9111111105", email="first@example.com")
    assert _doc(db, "9111111105")["email"] == "first@example.com"
    _signup(db, "9111111105")
    assert "email" not in _doc(db, "9111111105")
    _signup(db, "9111111106")  # and nobody collides with it


def test_deleting_accounts_removes_the_email_field(db):
    for mobile in ("9111111107", "9111111108"):
        otp = _signup(db, mobile, email=f"{mobile}@example.com")
        assert db.client.post("/api/v1/auth/verify-otp", json={"mobile_number": mobile, "otp": otp}).status_code == 200
        step1 = db.client.post("/api/v1/auth/delete-account", json={"mobile_number": mobile})
        otp = step1.json()["data"]["dev_otp"]
        r = db.client.post("/api/v1/auth/delete-account", json={"mobile_number": mobile, "otp": otp})
        assert r.status_code == 200 and r.json()["data"]["deleted"] is True, r.text
        doc = _doc(db, mobile)
        assert doc["status"] == "deleted" and "email" not in doc


def test_admin_user_detail_opens(db):
    user = asyncio.run(db.database["users"].find_one({"role": "user"}))
    r = db.client.get(f"/api/v1/admin/users/{user['_id']}", headers=db.admin)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["role"] == "user" and data["is_admin"] is False and data["active_sessions"] == 0
    admin = asyncio.run(db.database["users"].find_one({"mobile_number": ADMIN_MOBILE}))
    r = db.client.get(f"/api/v1/admin/users/{admin['_id']}", headers=db.admin)
    assert r.status_code == 200 and r.json()["data"]["role"] == "admin" and r.json()["data"]["is_admin"] is True
    assert db.client.get(f"/api/v1/admin/users/{ObjectId()}", headers=db.admin).status_code == 404
