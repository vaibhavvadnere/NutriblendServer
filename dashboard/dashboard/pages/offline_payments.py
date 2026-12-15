"""
pages/offline_payments.py — Payments taken outside the app (cash, UPI, bank
transfer, cheque), newest first, with the total received.

Data: GET /admin/offline-payments. New payments are recorded from a user's page
(Users → the user → "Activate a plan — offline payment"); a mistake is reversed
there too. Select a row to open that user.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard import navigation
from dashboard.api import payments as payments_api
from dashboard.auth import session
from dashboard.components.layout import api_errors, page_header, clicked_row
from dashboard.utils.formatting import fmt_rupees, local_today, mask_mobile

_STATUS_OPTIONS = {"All": None, "Recorded": "recorded", "Reversed": "reversed"}
_MODE_OPTIONS = {"Any way": None, "Cash": "cash", "UPI": "upi", "Bank transfer": "bank_transfer",
                 "Cheque": "cheque", "Other": "other"}
_MODE_LABEL = {v: k for k, v in _MODE_OPTIONS.items() if v}
_PAGE = "offline.page"
_FILTER_SIG = "offline.filters"
_PAGE_SIZE = 20


def render() -> None:
    page_header(
        "Offline payments",
        "Cash, UPI, bank and cheque payments. To record one: Users → open the user → Activate a plan.",
    )

    c1, c2, c3, c4 = st.columns([1, 1.2, 1, 1])
    status = _STATUS_OPTIONS[c1.selectbox("Status", list(_STATUS_OPTIONS), key="offline.status")]
    mode = _MODE_OPTIONS[c2.selectbox("Paid by", list(_MODE_OPTIONS), key="offline.mode")]
    today = local_today()
    paid_from = c3.date_input("Paid from", value=None, max_value=today, key="offline.from")
    paid_to = c4.date_input("Paid till", value=None, max_value=today, key="offline.to")
    if paid_from and paid_to and paid_from > paid_to:
        st.warning("“Paid from” is after “Paid till”.", icon=":material/date_range:")
        return

    signature = (status, mode, paid_from, paid_to)
    if st.session_state.get(_FILTER_SIG) != signature:
        st.session_state[_FILTER_SIG] = signature
        st.session_state[_PAGE] = 1
    page = st.session_state.get(_PAGE, 1)

    with api_errors("load offline payments"):
        result = payments_api.list_offline_payments(
            session.get_client(), None, status, mode, paid_from, paid_to, page, _PAGE_SIZE,
        )

    filtered = any(signature)
    if result.total == 0:
        st.info("No offline payments match these filters." if filtered else "No offline payments yet.",
                icon=":material/payments:")
        return

    m1, m2 = st.columns(2)
    m1.metric("Received" + (" (these filters)" if filtered else ""), fmt_rupees(result.total_amount),
              help="Recorded payments only — reversed ones are not counted.")
    m2.metric("Payments", f"{result.total:,}")

    df = pd.DataFrame([
        {
            "user_id": p.user_id,
            "Paid on": f"{p.paid_on:%d %b %Y}",
            "Name": p.user_name or "—",
            "Mobile": mask_mobile(p.mobile_number or ""),
            "Plan": p.plan_name,
            "Amount": fmt_rupees(p.amount),
            "Paid by": _MODE_LABEL.get(p.mode, p.mode),
            "Reference": p.reference or "—",
            "Status": "Reversed" if p.status == "reversed" else "Recorded",
            "Recorded by": p.recorded_by or "—",
            "Note": p.reverse_note or p.note or "",
        }
        for p in result.items
    ])
    event = st.dataframe(
        df, hide_index=True, width="stretch",
        column_order=["Paid on", "Name", "Mobile", "Plan", "Amount", "Paid by", "Reference", "Status",
                      "Recorded by", "Note"],
        on_select="rerun", selection_mode="single-cell", key=f"offline.table.{page}.{hash(signature)}",
    )
    st.caption("Click a payment to open the user (to see their plan, or reverse a payment).")
    row = clicked_row(event)
    if row is not None:
        st.switch_page(navigation.pages().user_detail, query_params={"id": df.iloc[row]["user_id"]})

    first = (result.page - 1) * result.page_size + 1
    last = first + len(result.items) - 1
    info, prev_col, next_col = st.columns([4, 1, 1], vertical_alignment="center")
    info.caption(f"Showing {first:,}–{last:,} of {result.total:,} · page {result.page} of {result.pages}")
    if prev_col.button("Previous", icon=":material/chevron_left:", disabled=result.page <= 1, width="stretch"):
        st.session_state[_PAGE] = result.page - 1
        st.rerun()
    if next_col.button("Next", icon=":material/chevron_right:", disabled=result.page >= result.pages, width="stretch"):
        st.session_state[_PAGE] = result.page + 1
        st.rerun()
