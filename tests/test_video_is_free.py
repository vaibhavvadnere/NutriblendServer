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
