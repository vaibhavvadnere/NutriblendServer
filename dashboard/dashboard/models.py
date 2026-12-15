"""
models.py — Typed views of the API's `data` payloads.

These mirror the server's schemas (app/schemas/*.py) but are owned by the
dashboard. Unknown fields are ignored, so the server can add fields without
breaking the dashboard.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

UserStatus = Literal["pending", "active", "blocked"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class User(_Model):
    id: str
    mobile_number: str
    name: str
    email: Optional[str] = None
    state: Optional[str] = None
    status: UserStatus = "pending"
    is_verified: bool = False
    created_at: datetime
    verified_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None
    # Users list only (older servers don't send them): the plan at a glance.
    plan_status: Literal["active", "lifetime", "expired", "none"] = "none"
    plan_name: Optional[str] = None
    plan_expires_at: Optional[datetime] = None
    plan_days_left: int = 0


class OtpSent(_Model):
    mobile_number: str  # masked by the server, e.g. 98XXXXXX10
    email: Optional[str] = None  # masked ("b***@gmail.com"), present only when also emailed
    sent_to: list[str] = []  # which channels actually delivered, e.g. ["sms"] or ["sms", "email"]
    expires_in_minutes: int
    resend_available_in_seconds: int
    is_new_account: bool = False
    dev_otp: Optional[str] = None  # only present when the server is not in production


class TokenPair(_Model):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds
    scope: str = "app"  # "admin" for dashboard sessions


class LoginResult(TokenPair):
    user: User


class Health(_Model):
    status: str
    app: str
    env: str
    database: str
    sms_provider: str


# ── Admin endpoints (/api/v1/admin/...) ──────────────────────────────────────

class UsersByStatus(_Model):
    active: int = 0
    pending: int = 0
    blocked: int = 0


class DailyCount(_Model):
    date: date
    count: int


class AdminStats(_Model):
    total_users: int
    users_by_status: UsersByStatus
    signups_today: int
    signups_last_7_days: int
    active_last_7_days: int
    signups_by_day: list[DailyCount]
    timezone: str
    videos: dict[str, int] = {}


class UserPage(_Model):
    items: list[User]
    total: int
    page: int
    page_size: int
    pages: int


class UserDetail(User):
    role: str = "user"
    active_sessions: int = 0
    is_admin: bool = False


# ── Videos (/api/v1/admin/videos) ────────────────────────────────────────────

class UploadProgress(_Model):
    chunk_size: int
    total_chunks: int
    received_chunks: int
    missing_chunks: list[int] = []
    complete: bool = False
    expires_at: Optional[datetime] = None

    @property
    def fraction(self) -> float:
        return self.received_chunks / self.total_chunks if self.total_chunks else 0.0


class VideoDocument(_Model):
    name: str
    file_type: str            # pdf | docx | pptx
    size: int
    page_count: Optional[int] = None
    status: str = "processing"  # processing | ready | failed
    error: Optional[str] = None
    uploaded_at: Optional[datetime] = None


class DocumentPages(_Model):
    name: str
    page_count: int
    pages: list[str]
    links_expire_at: Optional[datetime] = None


class Optimization(_Model):
    """How the server turns the uploaded file into a smaller one. The original never reaches cloud storage."""
    state: str                       # queued | running | done | failed
    progress: float = 0.0
    source_size: Optional[int] = None
    output_size: Optional[int] = None
    saved_percent: Optional[int] = None
    mode: Optional[str] = None       # compressed | converted | kept
    reason: Optional[str] = None
    error: Optional[str] = None


class Replacement(_Model):
    """A new file being uploaded to replace a video's file (the old file keeps playing meanwhile)."""
    video_id: str            # the unfinished upload (an `uploading` video record)
    file_name: Optional[str] = None
    file_size: int
    started_at: Optional[datetime] = None
    #: Once uploaded the new file is optimized before it is swapped in: queued | running | failed.
    optimization: Optional[str] = None


class Video(_Model):
    id: str
    title: str
    description: Optional[str] = None
    category: Optional[str] = None
    sort_order: int = 0
    #: Watchable without a subscription. False (paid) unless set.
    is_free: bool = False
    duration_seconds: Optional[float] = None
    file_size: int
    content_type: str = "video/mp4"
    playback_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    published_at: Optional[datetime] = None
    status: str = "draft"  # uploading | draft | published
    original_file_name: Optional[str] = None
    video_codec: Optional[str] = None
    has_thumbnail: bool = False
    created_at: datetime
    updated_at: Optional[datetime] = None
    uploaded_at: Optional[datetime] = None
    upload: Optional[UploadProgress] = None
    admin_document: Optional[VideoDocument] = None
    #: Files missing from storage ("video", "thumbnail", "document"); only
    #: filled when one video is fetched.
    missing_files: list[str] = []
    #: SHA-256 of the whole file (set when the dashboard sent it) and whether
    #: the server confirmed every byte it stored matches what was sent.
    sha256: Optional[str] = None
    integrity_verified: bool = False
    #: Shown in the app right now. A published video whose document isn't ready is hidden until it is
    #: (None = an older server that doesn't say: treated as visible when published).
    visible_in_app: Optional[bool] = None
    #: A draft that publishes itself as soon as its document is ready.
    publish_when_ready: bool = False
    #: Set while a new file is uploading to replace this video's file.
    replacement: Optional[Replacement] = None
    #: On the unfinished upload of a replacement: the id of the video it replaces.
    replaces: Optional[str] = None
    #: Present for videos that go through optimization (queued / running / done / failed).
    optimization: Optional[Optimization] = None

    @property
    def optimizing(self) -> bool:
        return self.optimization is not None and self.optimization.state in ("queued", "running")

    @property
    def optimization_failed(self) -> bool:
        return self.optimization is not None and self.optimization.state == "failed"

    @property
    def hidden_in_app(self) -> bool:
        return self.status == "published" and self.visible_in_app is False


class BrokenVideo(_Model):
    id: str
    title: str
    status: str
    created_at: datetime
    missing_files: list[str]


class StorageCheck(_Model):
    storage: str
    checked: int
    broken: list[BrokenVideo] = []
    errors: int = 0


class VideoPage(_Model):
    items: list[Video]
    total: int
    page: int
    page_size: int
    pages: int


# ── Payments ─────────────────────────────────────────────────────────────────

class Plan(_Model):
    id: str
    name: str
    description: Optional[str] = None
    amount: int  # paise
    currency: str = "INR"
    duration_days: Optional[int] = None
    is_lifetime: bool = False
    active: bool = True
    sort_order: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class PaymentOrder(_Model):
    id: str
    user_id: str
    mobile_number: Optional[str] = None
    plan_id: str
    plan_name: str
    duration_days: Optional[int] = None
    is_lifetime: bool = False
    amount: int
    currency: str = "INR"
    razorpay_order_id: str
    razorpay_payment_id: Optional[str] = None
    status: Literal["created", "paid", "failed", "refunded"]
    paid_via: Optional[str] = None
    failure_reason: Optional[str] = None
    created_at: datetime
    paid_at: Optional[datetime] = None
    refunded_at: Optional[datetime] = None


class PaymentOrderPage(_Model):
    items: list[PaymentOrder]
    total: int
    page: int
    page_size: int
    pages: int


class Subscription(_Model):
    is_active: bool = False
    plan_id: Optional[str] = None
    plan_name: Optional[str] = None
    started_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    days_left: int = 0
    is_lifetime: bool = False


class SubscriptionHistoryItem(_Model):
    at: datetime
    action: str
    days: Optional[int] = None
    is_lifetime: Optional[bool] = None
    source: Optional[str] = None
    order_id: Optional[str] = None
    reason: Optional[str] = None
    by: Optional[str] = None
    note: Optional[str] = None


class UserSubscription(_Model):
    subscription: Subscription
    source: Optional[str] = None
    ended_reason: Optional[str] = None
    history: list[SubscriptionHistoryItem] = []


# ── Offline payments (/api/v1/admin/offline-payments) ────────────────────────

PaymentMode = Literal["cash", "upi", "bank_transfer", "cheque", "other"]


class OfflinePayment(_Model):
    id: str
    user_id: str
    mobile_number: Optional[str] = None
    user_name: Optional[str] = None
    plan_id: str
    plan_name: str
    duration_days: Optional[int] = None
    is_lifetime: bool = False
    amount: int  # paise
    currency: str = "INR"
    mode: PaymentMode
    reference: Optional[str] = None
    paid_on: date
    note: Optional[str] = None
    recorded_by: Optional[str] = None
    status: Literal["recorded", "reversed"]
    created_at: datetime
    reversed_at: Optional[datetime] = None
    reversed_by: Optional[str] = None
    reverse_note: Optional[str] = None


class OfflinePaymentPage(_Model):
    items: list[OfflinePayment]
    total: int
    page: int
    page_size: int
    pages: int
    total_amount: int = 0  # paise, recorded payments only


class OfflinePaymentResult(_Model):
    payment: OfflinePayment
    access: UserSubscription
