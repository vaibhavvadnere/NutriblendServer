"""
routers/legal.py — Public legal pages (no login).

    GET /privacy-policy                 HTML — the URL for Play Console and the in-app link
    GET /account-deletion               HTML — Play Console "Data deletion" web link
    GET /api/v1/legal/privacy-policy    JSON — text + Google Play checklist (dashboard / app)
"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.config import settings
from app.core.deps import public_base_url
from app.schemas.common import ok
from app.services import legal_service

router = APIRouter(tags=["legal"])


def _legal_base_url(request: Request) -> str:
    """Base URL for the two human-facing legal pages. LEGAL_PUBLIC_BASE_URL
    (e.g. https://nutriblend.co.in) takes priority over PUBLIC_BASE_URL/the
    request's own host, so these pages can live on the marketing domain while
    every other link (media, API) keeps using the api.* one unchanged."""
    return (settings.LEGAL_PUBLIC_BASE_URL or "").rstrip("/") or public_base_url(request)


def _require_canonical_host(request: Request) -> None:
    """2026-11-22 (user decision): the privacy policy is retired from every
    host except LEGAL_PUBLIC_BASE_URL's — the old api.* address now returns a
    plain 404 instead of serving a second copy of the same page. Only guards
    the public HTML page; the JSON endpoint (dashboard/app, called over the
    internal Docker network as "api:8000", not through Cloudflare at all) and
    account-deletion are untouched."""
    canonical = settings.LEGAL_PUBLIC_BASE_URL.strip()
    if not canonical:
        return  # no canonical domain configured — behave as before
    canonical_host = canonical.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
    if (request.url.hostname or "").lower() != canonical_host:
        raise HTTPException(status_code=404, detail="Not Found")


@router.get(legal_service.POLICY_PATH, response_class=HTMLResponse, summary="Privacy policy (public HTML)")
async def privacy_policy_page(request: Request):
    _require_canonical_host(request)
    # Privacy policy: new domain (LEGAL_PUBLIC_BASE_URL). Account deletion is
    # referenced *inside* this page's text too, but stays on its old address
    # — it hasn't moved, only this page has — so that link must NOT also
    # switch to the new domain or it would point at a path that isn't routed.
    policy_url = f"{_legal_base_url(request)}{legal_service.POLICY_PATH}"
    deletion_url = f"{public_base_url(request)}{legal_service.DELETION_PATH}"
    return HTMLResponse(legal_service.html_page("privacy_policy", policy_url, deletion_url),
                        headers={"Cache-Control": "public, max-age=300"})


@router.get(legal_service.DELETION_PATH, response_class=HTMLResponse, summary="Account deletion (public HTML)")
async def account_deletion_page(request: Request):
    # Unchanged on purpose: stays on PUBLIC_BASE_URL / the request's own host,
    # same as before LEGAL_PUBLIC_BASE_URL existed. Not moving this one yet.
    policy_url = f"{public_base_url(request)}{legal_service.POLICY_PATH}"
    deletion_url = f"{public_base_url(request)}{legal_service.DELETION_PATH}"
    return HTMLResponse(legal_service.html_page("account_deletion", policy_url, deletion_url),
                        headers={"Cache-Control": "public, max-age=300"})


@router.get(f"{settings.API_PREFIX}/legal/privacy-policy", summary="Privacy policy text + Play Store checklist")
async def privacy_policy_json(request: Request):
    # Reported to the dashboard checklist: each URL as it's actually served
    # today — policy on the new domain, deletion still on the old one.
    policy_url = f"{_legal_base_url(request)}{legal_service.POLICY_PATH}"
    deletion_url = f"{public_base_url(request)}{legal_service.DELETION_PATH}"
    text, missing = legal_service.render_markdown("privacy_policy", policy_url, deletion_url)
    return ok(
        {
            "markdown": text,
            "version": legal_service.version(text),
            "effective_date": settings.PRIVACY_POLICY_EFFECTIVE_DATE or None,
            "policy_url": policy_url,
            "deletion_url": deletion_url,
            "missing_fields": missing,
            "play_store_checklist": legal_service.checklist(policy_url, deletion_url),
        },
        "Privacy policy",
    )
