"""
repositories/offline_payment_repo.py — Data access for the `offline_payments` collection.

One document per payment taken outside the app and recorded by an admin:
    {
      user_id:         ObjectId of the customer
      mobile_number, user_name:  the customer at the time (for the dashboard)
      plan_id, plan_name, duration_days, is_lifetime
                       copied from the plan: a later plan edit never changes an old payment
      amount, currency:  what was actually received (paise) — may differ from the plan price
      mode:            "cash" | "upi" | "bank_transfer" | "cheque" | "other"
      reference:       UTR / cheque / receipt number as typed (optional for cash/other)
      reference_key:   the same, upper-cased without spaces — the duplicate guard
      paid_on:         the day the money was received (UTC midnight of that date)
      note:            optional free text
      recorded_by:     the admin's masked mobile number
      status:          "recorded" | "reversed"
      reversed_at, reversed_by, reverse_note
      created_at, updated_at
    }

Never deleted: a mistake is reversed (its days are taken back), so the money
trail stays complete. A partial unique index on reference_key (recorded only)
is the real guard against one UTR being entered twice.
"""

from datetime import datetime
from typing import Any, Optional

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.database import offline_payments_collection

STATUS_RECORDED = "recorded"
STATUS_REVERSED = "reversed"


class DuplicateReference(Exception):
    """Another recorded payment already carries this reference."""


def is_valid_id(payment_id: str) -> bool:
    return ObjectId.is_valid(payment_id)


async def find_recorded_by_reference(reference_key: str) -> Optional[dict]:
    return await offline_payments_collection.find_one({"reference_key": reference_key, "status": STATUS_RECORDED})


async def insert(doc: dict) -> dict:
    """DuplicateReference if the reference is already recorded (unique index)."""
    try:
        result = await offline_payments_collection.insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateReference() from exc
    doc["_id"] = result.inserted_id
    return doc


async def delete(payment_id: ObjectId) -> None:
    """Only used to undo an insert whose access change then failed."""
    await offline_payments_collection.delete_one({"_id": payment_id})


async def find_by_id(payment_id: str) -> Optional[dict]:
    if not is_valid_id(payment_id):
        return None
    return await offline_payments_collection.find_one({"_id": ObjectId(payment_id)})


async def mark_reversed_if_recorded(
    payment_id: ObjectId, by: str, note: Optional[str], when: datetime
) -> Optional[dict]:
    """recorded -> reversed as one conditional update, so two clicks can never
    take the days back twice. None if it was already reversed (or is unknown)."""
    return await offline_payments_collection.find_one_and_update(
        {"_id": payment_id, "status": STATUS_RECORDED},
        {"$set": {
            "status": STATUS_REVERSED,
            "reversed_at": when,
            "reversed_by": by,
            "reverse_note": note,
            "updated_at": when,
        }},
        return_document=ReturnDocument.AFTER,
    )


def _query(
    user_id: Optional[ObjectId], status: Optional[str], mode: Optional[str],
    paid_from: Optional[datetime], paid_to: Optional[datetime],
) -> dict[str, Any]:
    query: dict[str, Any] = {}
    if user_id is not None:
        query["user_id"] = user_id
    if status:
        query["status"] = status
    if mode:
        query["mode"] = mode
    if paid_from or paid_to:
        query["paid_on"] = {
            **({"$gte": paid_from} if paid_from else {}),
            **({"$lte": paid_to} if paid_to else {}),
        }
    return query


async def list_payments(
    user_id: Optional[ObjectId], status: Optional[str], mode: Optional[str],
    paid_from: Optional[datetime], paid_to: Optional[datetime], page: int, page_size: int,
) -> tuple[list[dict], int, int]:
    """Newest first. Returns (items, total count, total amount received) — the
    amount only counts *recorded* payments; a reversed one is not money kept."""
    query = _query(user_id, status, mode, paid_from, paid_to)
    total = await offline_payments_collection.count_documents(query)
    cursor = (
        offline_payments_collection.find(query)
        .sort("created_at", -1)
        .skip((page - 1) * page_size)
        .limit(page_size)
    )
    items = await cursor.to_list(length=page_size)
    amount = 0
    if status in (None, STATUS_RECORDED):
        rows = await offline_payments_collection.aggregate([
            {"$match": {**query, "status": STATUS_RECORDED}},
            {"$group": {"_id": None, "amount": {"$sum": "$amount"}}},
        ]).to_list(length=1)
        amount = rows[0]["amount"] if rows else 0
    return items, total, amount
