"""is_free: paid by default; an admin can mark a video free; existing fields/behaviour
unaffected. Service-level, same pattern as test_video_facts.py."""

import hashlib
import os

import pytest
from bson import ObjectId

pytestmark = pytest.mark.asyncio
MB = 1024 * 1024


def _data(size=6 * MB) -> bytes:
    data = os.urandom(size)
    return data[:4] + b"ftyp" + data[8:]


async def _start(data: bytes, **fields):
    from app.services import video_service

    return await video_service.start_upload(
        {"_id": ObjectId()}, title="Clip", description=None, category=None, sort_order=0,
        file_name="clip.mp4", file_size=len(data), content_type="video/mp4", base_url="http://t",
        sha256=hashlib.sha256(data).hexdigest(), **fields,
    )


async def test_video_is_paid_by_default(storage, mongo):
    v = await _start(_data())
    assert v.is_free is False
    saved = await mongo["videos"].find_one({})
    assert saved["is_free"] is False


async def test_admin_can_mark_a_video_free_at_upload(storage, mongo):
    v = await _start(_data(), is_free=True)
    assert v.is_free is True


async def test_an_older_video_with_no_is_free_field_reads_as_paid(storage, mongo):
    """Simulates a video created before this field existed — no migration needed."""
    from app.services import video_service

    v = await _start(_data())
    await mongo["videos"].update_one({"_id": ObjectId(v.id)}, {"$unset": {"is_free": ""}})
    fetched = await video_service.get_admin_checked(v.id, "http://t")
    assert fetched.is_free is False


async def test_is_free_can_be_toggled_by_update_details(storage, mongo):
    from app.services import video_service

    v = await _start(_data())
    updated = await video_service.update_details(v.id, {"is_free": True}, "http://t")
    assert updated.is_free is True
    back = await video_service.update_details(v.id, {"is_free": False}, "http://t")
    assert back.is_free is False
    # Untouched fields prove this is a narrow, additive change.
    assert back.title == "Clip" and back.sort_order == 0


async def test_replacing_a_videos_file_keeps_its_is_free_value(storage, mongo):
    """Matches the existing guarantee for title/category/order/publish status
    (see test_replace_video_file.py): only the file changes, nothing else."""
    from app.services import video_service

    admin = {"_id": ObjectId()}
    data = _data()
    v = await _start(data, is_free=True)
    size = 5 * MB
    doc = await video_service.get_upload_doc(v.id)
    for i in range(0, len(data), size):
        await video_service.write_chunk(doc, i // size, data[i:i + size], None)
    finished = await video_service.complete_upload(v.id, "http://t")
    assert finished.is_free is True       # survives the normal upload->draft completion too

    new_data = _data()
    staging = await video_service.start_replacement(
        v.id, admin, file_name="clip2.mp4", file_size=len(new_data),
        content_type="video/mp4", base_url="http://t", sha256=hashlib.sha256(new_data).hexdigest(),
    )
    staging_doc = await video_service.get_upload_doc(staging.id)
    for i in range(0, len(new_data), size):
        await video_service.write_chunk(staging_doc, i // size, new_data[i:i + size], None)
    swapped = await video_service.complete_upload(staging.id, "http://t")
    assert swapped.is_free is True


# ── Free-first ordering in the app list (search_published) ───────────────────

async def _publish(mongo, title, sort_order, is_free=None):
    from datetime import datetime, timezone
    doc = {
        "_id": ObjectId(), "title": title, "status": "published",
        "sort_order": sort_order,
        "published_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    if is_free is not None:
        doc["is_free"] = is_free
    await mongo["videos"].insert_one(doc)
    return title


async def test_free_videos_come_first_then_current_order(storage, mongo):
    from app.repositories import video_repo
    await _publish(mongo, "freeB", 1, is_free=True)
    await _publish(mongo, "freeA", 2, is_free=True)
    await _publish(mongo, "paidC", 1, is_free=False)
    await _publish(mongo, "paidE", 2, is_free=False)
    await _publish(mongo, "paidD_missing", 3)            # no is_free field = paid

    docs, total = await video_repo.search_published(None, skip=0, limit=50)
    order = [d["title"] for d in docs]
    assert total == 5
    # Free group first (by sort_order), then the paid group (by sort_order),
    # with a video that has no is_free field sitting in the paid group.
    assert order == ["freeB", "freeA", "paidC", "paidE", "paidD_missing"]


async def test_free_first_order_is_stable_across_pages(storage, mongo):
    from app.repositories import video_repo
    await _publish(mongo, "freeB", 1, is_free=True)
    await _publish(mongo, "freeA", 2, is_free=True)
    await _publish(mongo, "paidC", 1, is_free=False)
    await _publish(mongo, "paidE", 2, is_free=False)
    await _publish(mongo, "paidD_missing", 3)

    page1, _ = await video_repo.search_published(None, skip=0, limit=2)
    page2, _ = await video_repo.search_published(None, skip=2, limit=2)
    page3, _ = await video_repo.search_published(None, skip=4, limit=2)
    assert [d["title"] for d in page1] == ["freeB", "freeA"]
    assert [d["title"] for d in page2] == ["paidC", "paidE"]
    assert [d["title"] for d in page3] == ["paidD_missing"]


# ── Favourites float up, below free videos (free > favourite > rest) ─────────

async def test_order_is_free_then_favourites_then_rest(storage, mongo):
    from app.repositories import video_repo

    free_fav = ObjectId(); fav_paid1 = ObjectId(); fav_paid2 = ObjectId()
    from datetime import datetime, timezone
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    async def pub(_id, title, sort_order, is_free=None):
        doc = {"_id": _id, "title": title, "status": "published",
               "sort_order": sort_order, "published_at": now}
        if is_free is not None:
            doc["is_free"] = is_free
        await mongo["videos"].insert_one(doc)

    await pub(ObjectId(), "freeX", 9, is_free=True)
    await pub(free_fav, "freeFav", 8, is_free=True)     # free AND favourite -> stays free
    await pub(fav_paid1, "favPaid1", 5, is_free=False)  # favourite, paid
    await pub(fav_paid2, "favPaid2", 2)                 # favourite, paid (no is_free field)
    await pub(ObjectId(), "plainPaid", 1, is_free=False)

    favourites = [free_fav, fav_paid1, fav_paid2]
    docs, total = await video_repo.search_published(None, 0, 50, favourites)
    order = [d["title"] for d in docs]
    assert total == 5
    # free group (by sort_order), then favourite-paid group, then the rest.
    assert order == ["freeFav", "freeX", "favPaid2", "favPaid1", "plainPaid"]


async def test_no_favourites_collapses_to_free_first_then_rest(storage, mongo):
    from app.repositories import video_repo
    from datetime import datetime, timezone
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await mongo["videos"].insert_many([
        {"_id": ObjectId(), "title": "free", "status": "published", "sort_order": 3,
         "is_free": True, "published_at": now},
        {"_id": ObjectId(), "title": "paidA", "status": "published", "sort_order": 1,
         "is_free": False, "published_at": now},
        {"_id": ObjectId(), "title": "paidB", "status": "published", "sort_order": 2,
         "is_free": False, "published_at": now},
    ])
    docs, _ = await video_repo.search_published(None, 0, 50, favourite_ids=None)
    assert [d["title"] for d in docs] == ["free", "paidA", "paidB"]


async def test_list_published_sets_is_favourite_from_the_same_set(storage, mongo):
    from app.services import video_service
    from datetime import datetime, timezone
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    fav = ObjectId()
    async def pub(_id, title, sort_order, is_free):
        await mongo["videos"].insert_one({
            "_id": _id, "title": title, "status": "published", "sort_order": sort_order,
            "is_free": is_free, "published_at": now,
            "file": {"key": f"videos/{title}.mp4", "size": 10, "content_type": "video/mp4"},
        })
    await pub(ObjectId(), "freeV", 2, True)
    await pub(fav, "favPaid", 1, False)
    await pub(ObjectId(), "plain", 3, False)

    page = await video_service.list_published(None, 1, 50, "http://t", True, favourite_ids=[fav])
    titles = [i.title for i in page.items]
    assert titles == ["freeV", "favPaid", "plain"]          # free, then favourite, then rest
    by_title = {i.title: i.is_favourite for i in page.items}
    assert by_title == {"freeV": False, "favPaid": True, "plain": False}
