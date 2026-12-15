"""Plans, Payments and the User details subscription section (AppTest + fake server)."""
import json
import httpx
import pytest
from dashboard.auth import session
from tests.test_pages import run_page

PLANS, CALLS, SUB, OFFLINE, QUERIES = [], [], {}, [], []
USER = {"id": "u7", "mobile_number": "9123400007", "name": "Farmer Ram", "status": "active", "is_verified": True,
        "created_at": "2026-09-25T10:00:00Z", "role": "user", "active_sessions": 1, "is_admin": False}
ORDER = {"id": "o1", "user_id": "u7", "mobile_number": "9123400007", "plan_id": "p1", "plan_name": "Monthly",
         "duration_days": 30, "amount": 19900, "currency": "INR", "razorpay_order_id": "order_1",
         "razorpay_payment_id": "pay_1", "status": "paid", "paid_via": "webhook", "created_at": "2026-10-20T10:00:00Z",
         "paid_at": "2026-10-20T10:01:00Z"}


STARTED = {**ORDER, "id": "o2", "razorpay_order_id": "order_2", "razorpay_payment_id": None, "status": "created",
           "paid_via": None, "paid_at": None}


def ok(data, code=200):
    return httpx.Response(code, json={"success": True, "message": "ok", "data": data})


OFF1 = {"id": "f1", "user_id": "u7", "mobile_number": "9123400007", "user_name": "Farmer Ram", "plan_id": "p1",
        "plan_name": "Monthly", "duration_days": 30, "is_lifetime": False, "amount": 19900, "currency": "INR",
        "mode": "upi", "reference": "UTR555", "paid_on": "2026-12-10", "note": "paid at shop",
        "recorded_by": "84XXXXXX53", "status": "recorded", "created_at": "2026-12-10T08:00:00Z"}
OFF2 = {**OFF1, "id": "f2", "mode": "cash", "reference": None, "amount": 10000, "status": "reversed",
        "reverse_note": "wrong user", "reversed_at": "2026-12-11T08:00:00Z", "paid_on": "2026-12-09"}
LISTED = [
    {**USER, "plan_status": "active", "plan_name": "Monthly", "plan_days_left": 23, "plan_expires_at": "2027-01-07T10:00:00Z"},
    {**USER, "id": "u8", "name": "Shyam", "mobile_number": "9123400008", "plan_status": "lifetime", "plan_name": "Forever"},
    {**USER, "id": "u9", "name": "Mohan", "mobile_number": "9123400009", "plan_status": "expired", "plan_name": "Monthly",
     "plan_expires_at": "2026-12-01T10:00:00Z"},
    {**USER, "id": "u10", "name": "Sita", "mobile_number": "9123400010"},
]


def server(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    body = json.loads(req.content) if req.content else None
    CALLS.append((req.method, path, body))
    QUERIES.append((path, dict(req.url.params)))
    if path == "/api/v1/users":
        return ok({"items": LISTED, "total": len(LISTED), "page": 1, "page_size": 20, "pages": 1})
    if path == "/api/v1/admin/offline-payments":
        items = [o for o in OFFLINE if o["user_id"] == req.url.params["user_id"]] if "user_id" in req.url.params else OFFLINE
        return ok({"items": items, "total": len(items), "page": 1, "page_size": 20, "pages": 1,
                   "total_amount": sum(o["amount"] for o in items if o["status"] == "recorded")})
    if path == "/api/v1/admin/users/u7/subscription/activate-plan":
        pay = {**OFF1, "id": "f9", "mode": body["mode"], "reference": body["reference"],
               "amount": body["amount"] or 19900, "paid_on": body["paid_on"]}
        OFFLINE.insert(0, pay)
        return ok({"payment": pay, "access": SUB}, 201)
    if path.startswith("/api/v1/admin/offline-payments/") and path.endswith("/reverse"):
        pay = next(o for o in OFFLINE if o["id"] == path.split("/")[-2]); pay.update(status="reversed")
        return ok({"payment": pay, "access": SUB})
    if path == "/api/v1/admin/plans" and req.method == "GET":
        return ok(PLANS)
    if path == "/api/v1/admin/plans" and req.method == "POST":
        PLANS.append({**body, "id": f"p{len(PLANS) + 1}", "currency": "INR", "created_at": "2026-10-20T10:00:00Z"})
        return ok(PLANS[-1], 201)
    if path.startswith("/api/v1/admin/plans/") and req.method == "PATCH":
        plan = next(p for p in PLANS if p["id"] == path.rsplit("/", 1)[1]); plan.update(body)
        return ok(plan)
    if path == "/api/v1/admin/payments":
        return ok({"items": [ORDER, STARTED], "total": 2, "page": 1, "page_size": 20, "pages": 1})
    if path == "/api/v1/admin/payments/order_2/check":
        return ok({"result": "granted", "order": {**STARTED, "status": "paid", "paid_via": "admin_check"}})
    if path == "/api/v1/admin/users/u7/subscription":
        return ok(SUB)
    if path.startswith("/api/v1/admin/users/u7/subscription/"):
        if path.endswith("grant"):
            SUB["subscription"].update(is_active=True, days_left=SUB["subscription"]["days_left"] + body["days"])
        else:
            SUB["subscription"].update(is_active=False, days_left=0); SUB["ended_reason"] = "admin_revoke"
        return ok(SUB)
    if path == "/api/v1/admin/users/u7":
        return ok(USER)
    return httpx.Response(404, json={"success": False, "message": "no", "error": {"code": "NOT_FOUND"}})


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    PLANS.clear(); CALLS.clear(); QUERIES.clear()
    OFFLINE.clear(); OFFLINE.extend([dict(OFF1), dict(OFF2)])
    SUB.clear(); SUB.update({"subscription": {"is_active": True, "plan_name": "Monthly", "days_left": 30,
                             "started_at": "2026-10-20T10:01:00Z", "expires_at": "2026-11-19T10:01:00Z"},
                             "source": "payment", "history": [{"at": "2026-10-20T10:01:00Z", "action": "extend", "days": 30,
                                                               "source": "payment", "order_id": "order_1"}]})
    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(server))
    monkeypatch.setattr(session, "_shared_http", lambda: client)


def test_add_and_edit_plan():
    at = run_page("plans")
    assert not at.exception, at.exception
    assert any("No plans yet" in i.value for i in at.info)
    at.text_input(key="plans.new.name").input("Monthly")
    at.number_input(key="plans.new.price").set_value(199.0)
    at.number_input(key="plans.new.days").set_value(30)
    next(b for b in at.button if b.label == "Add plan").click().run()
    assert ("POST", "/api/v1/admin/plans", {"name": "Monthly", "amount": 19900, "duration_days": 30,
                                             "is_lifetime": False, "sort_order": 0,
                                             "description": None, "active": True}) in CALLS
    assert any("added" in s.value for s in at.success)
    assert at.dataframe[0].value.iloc[0]["Price"] == "₹199"
    at.toggle(key="plans.edit.p1.active").set_value(False)
    next(b for b in at.button if b.label == "Save changes").click().run()
    assert PLANS[0]["active"] is False and at.dataframe[0].value.iloc[0]["Status"] == "Off"


def test_plan_needs_a_name():
    at = run_page("plans")
    next(b for b in at.button if b.label == "Add plan").click().run()
    assert any("Enter a name" in e.value for e in at.error) and not any(c[0] == "POST" for c in CALLS)


def test_payments_list():
    at = run_page("payments")
    assert not at.exception, at.exception
    row = at.dataframe[0].value.iloc[0]
    assert row["Amount"] == "₹199" and row["Status"] == "Paid" and row["Confirmed by"] == "Razorpay"
    assert row["Mobile"] == "91XXXXXX07"


def test_user_subscription_grant_and_revoke():
    at = run_page("user_detail", {"id": "u7"})
    assert not at.exception, at.exception
    assert any(s.value == "Subscription" for s in at.subheader)
    assert any("30 days left" in c.value for c in at.caption)
    next(b for b in at.button if b.label == "Give access").click().run()
    assert any(c[0] == "POST" and c[1].endswith("/grant") and c[2]["days"] == 30 for c in CALLS)
    assert any("Added 30 days" in s.value for s in at.success)
    # Ending access asks first (the confirm dialog), and nothing is sent until confirmed.
    next(b for b in at.button if b.label == "End access now").click().run()
    assert any(b.label == "End access" for b in at.button)
    assert not any(c[1].endswith("/revoke") for c in CALLS)


def test_check_an_order_with_razorpay():
    at = run_page("payments")
    assert not at.exception, at.exception
    assert len(at.dataframe[0].value) == 2
    next(b for b in at.button if b.label == "Check with Razorpay").click().run()
    assert ("POST", "/api/v1/admin/payments/order_2/check", None) in CALLS
    assert any("access has been given" in s.value for s in at.success)



# ── Offline payments ─────────────────────────────────────────────────────────

def _plans():
    PLANS.extend([
        {"id": "p1", "name": "Monthly", "amount": 19900, "duration_days": 30, "active": True, "sort_order": 0},
        {"id": "p2", "name": "Dealer", "amount": 0 + 50000, "duration_days": 365, "active": False, "sort_order": 1},
    ])


def _activate_posts():
    return [c for c in CALLS if c[0] == "POST" and c[1].endswith("/activate-plan")]


def test_activate_a_plan_for_an_offline_payment():
    _plans()
    at = run_page("user_detail", {"id": "u7"})
    assert not at.exception, at.exception
    assert at.selectbox(key="user_detail.activate.plan").options[0].startswith("Monthly · ₹199 · 30 days")
    assert "not on sale" in at.selectbox(key="user_detail.activate.plan").options[1]
    at.selectbox(key="user_detail.activate.mode").set_value("UPI")
    at.text_input(key="user_detail.activate.reference").input(" UTR 999 ")
    at.text_input(key="user_detail.activate.note").input("paid at office")
    next(b for b in at.button if b.label == "Activate plan").click().run()
    assert not at.exception, at.exception
    (_, _, body), = _activate_posts()
    assert body["plan_id"] == "p1" and body["mode"] == "upi" and body["reference"] == "UTR 999"
    assert body["amount"] is None and body["note"] == "paid at office" and body["paid_on"]
    assert any("Monthly activated" in s.value and "₹199 by UPI" in s.value for s in at.success)


def test_activate_with_a_different_amount_in_cash():
    _plans()
    at = run_page("user_detail", {"id": "u7"})
    at.number_input(key="user_detail.activate.amount").set_value(150.0)
    next(b for b in at.button if b.label == "Activate plan").click().run()
    (_, _, body), = _activate_posts()
    assert body["mode"] == "cash" and body["amount"] == 15000 and body["reference"] is None


def test_upi_needs_a_reference_before_anything_is_sent():
    _plans()
    at = run_page("user_detail", {"id": "u7"})
    at.selectbox(key="user_detail.activate.mode").set_value("Bank transfer")
    next(b for b in at.button if b.label == "Activate plan").click().run()
    assert any("UTR / cheque / receipt number" in e.value for e in at.error)
    assert not _activate_posts()


def test_no_plans_means_no_activate_form():
    at = run_page("user_detail", {"id": "u7"})
    assert not at.exception, at.exception
    assert not any(b.label == "Activate plan" for b in at.button)
    assert any("No plans yet" in c.value for c in at.caption)


def test_user_offline_payments_and_reverse_asks_first():
    _plans()
    at = run_page("user_detail", {"id": "u7"})
    tables = [d.value for d in at.dataframe]
    offline = next(t for t in tables if "Paid by" in t.columns)
    assert list(offline["Status"]) == ["Recorded", "Reversed"] and offline.iloc[0]["Reference"] == "UTR555"
    # Only recorded payments can be reversed, and only after confirming.
    assert len(at.selectbox(key="user_detail.reverse.pick").options) == 1
    next(b for b in at.button if b.label == "Reverse payment…").click().run()
    assert any(b.label == "Reverse payment" for b in at.button)
    assert not any(c[1].endswith("/reverse") for c in CALLS)


def test_offline_payments_page():
    at = run_page("offline_payments")
    assert not at.exception, at.exception
    row = at.dataframe[0].value.iloc[0]
    assert row["Amount"] == "₹199" and row["Paid by"] == "UPI" and row["Status"] == "Recorded"
    assert row["Mobile"] == "91XXXXXX07" and row["Name"] == "Farmer Ram"
    assert at.dataframe[0].value.iloc[1]["Note"] == "wrong user"
    assert any(m.value == "₹199" for m in at.metric)  # the reversed ₹100 is not counted
    at.selectbox(key="offline.mode").set_value("Cash").run()
    assert QUERIES[-1][1].get("mode") == "cash"


def test_users_list_shows_plans_and_filters_by_plan():
    at = run_page("users")
    assert not at.exception, at.exception
    plans = list(at.dataframe[0].value["Plan"])
    assert plans[0] == "Monthly · 23 days left" and plans[1] == "Forever · Lifetime"
    assert plans[2].startswith("Expired") and plans[3] == "—"
    at.selectbox(key="users.plan").set_value("No plan").run()
    assert QUERIES[-1] == ("/api/v1/users", {**QUERIES[-1][1], "plan": "none"})


def test_clicking_any_cell_of_a_row_opens_it():
    from types import SimpleNamespace as NS

    from dashboard.components.layout import clicked_row

    assert clicked_row(None) is None
    assert clicked_row(NS(selection=NS(rows=[], columns=[], cells=[]))) is None
    assert clicked_row(NS(selection=NS(rows=[], columns=[], cells=[(2, "Plan")]))) == 2
    assert clicked_row(NS(selection=NS(rows=[1], columns=[]))) == 1   # older row selection still understood


def test_tables_have_no_checkbox_column():
    """single-cell selection: a click anywhere on a row opens it, no checkbox column."""
    from streamlit.elements.arrow import DataframeProto

    for page in ("users", "payments", "offline_payments"):
        at = run_page(page)
        assert not at.exception, at.exception
        assert list(at.dataframe[0].proto.selection_mode) == [DataframeProto.SelectionMode.SINGLE_CELL], page
