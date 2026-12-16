"""
routers/videos.py — Videos for the mobile app (app session required).

Only *published* videos are visible. Each comes with signed `playback_url` and
`thumbnail_url` links that expire (MEDIA_URL_TTL_SECONDS); re-fetch the video
for fresh links.

Access (only enforced while PAYMENTS_LOCK_VIDEOS is on; off = everything open):
  * free videos (`is_free: true`) — everyone;
  * paid videos — users with an active plan (bought in the app, or activated by
    an admin after an offline payment) and admin accounts.
The list and categories are open to every user, so the app can show paid
videos with a lock: without access a paid video comes with no `playback_url`,
and its detail / document answer 403 SUBSCRIPTION_REQUIRED. Media links are
only ever handed out by these endpoints and expire, so this locks playback too.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from app.core.config import settings
from app.core.deps import ensure_can_play, get_current_user, has_paid_access, public_base_url
from app.schemas.common import ERROR_RESPONSES, ApiResponse, ok
from app.schemas.video import CategoryList, DocumentPages, VideoOut, VideoPage
from app.services import document_service, favourite_service, video_service

router = APIRouter(
    prefix=f"{settings.API_PREFIX}/videos",
    tags=["videos"],
    responses=ERROR_RESPONSES,
    dependencies=[Depends(get_current_user)],
)


@router.get("", response_model=ApiResponse[VideoPage])
async def list_videos(
    request: Request,
    category: Optional[str] = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=video_service.MAX_PAGE_SIZE),
    user: dict = Depends(get_current_user),
):
    """
    Published videos in display order: **free videos first, then this user's favourites, then the rest** (each group by `sort_order` low-first, then newest). `is_favourite` is set per user.
    Every video is listed; a paid one (`is_free: false`) has no `playback_url` for a user without a plan.
    """
    favourite_ids = await favourite_service.video_ids_for(user["_id"])
    result = await video_service.list_published(
        category, page, page_size, public_base_url(request), await has_paid_access(user),
        favourite_ids=favourite_ids,
    )
    return ok(result, "Videos fetched successfully")


@router.get("/categories", response_model=ApiResponse[CategoryList])
async def list_categories():
    """Categories that have at least one published video."""
    return ok(CategoryList(categories=await video_service.categories(published_only=True)), "Categories fetched")


@router.get("/{video_id}", response_model=ApiResponse[VideoOut])
async def get_video(video_id: str, request: Request, user: dict = Depends(get_current_user)):
    """
    One published video (404 for drafts or unknown ids). `is_favourite` is set per user.

    - `403 SUBSCRIPTION_REQUIRED` — a paid video and the user has no active plan.
    """
    doc = await video_service.published_doc(video_id)
    ensure_can_play(doc, await has_paid_access(user))
    video = video_service.to_app_out(doc, public_base_url(request))
    await favourite_service.mark(user["_id"], [video])
    return ok(video, "Video fetched successfully")


@router.get("/{video_id}/document", response_model=ApiResponse[DocumentPages])
async def get_document(video_id: str, request: Request, user: dict = Depends(get_current_user)):
    """
    The video's document as **page images** (view-only — the original file is
    never available). Show `pages` in order; links expire at `links_expire_at`.

    - `404 DOCUMENT_NOT_FOUND` — the video has no document.
    - `409 DOCUMENT_NOT_READY` — still being prepared.
    - `403 SUBSCRIPTION_REQUIRED` — a paid video and the user has no active plan.
    """
    video = await video_service.published_doc(video_id)
    ensure_can_play(video, await has_paid_access(user))
    return ok(document_service.pages_for(video, public_base_url(request)), "Document pages")
