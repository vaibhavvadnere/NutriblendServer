"""
schemas/admin.py — Request/response models for the admin (dashboard) endpoints.
"""

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.user import Role, UserOut, validate_mobile_field, validate_name_field


class AdminCreateRequest(BaseModel):
    """POST /admin/admins. Unknown fields (e.g. "role", "status") are rejected,
    not silently ignored, so a caller can't believe they set something."""
    model_config = ConfigDict(extra="forbid")

    mobile_number: str
    name: str = Field(min_length=1, max_length=60)
    email: Optional[EmailStr] = None

    @field_validator("mobile_number")
    @classmethod
    def _mobile(cls, v: str) -> str:
        return validate_mobile_field(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return validate_name_field(v)


class AdminAccountOut(UserOut):
    """Kept as its own name for the admin endpoints. `role` now lives on
    UserOut itself, so this adds nothing beyond a clearer signature."""


class AdminMe(BaseModel):
    """GET /admin/me — lets the dashboard confirm the signed-in number is an admin."""
    user: UserOut
    is_admin: bool = True


class UsersByStatus(BaseModel):
    active: int = 0
    pending: int = 0
    blocked: int = 0


class DailyCount(BaseModel):
    date: date
    count: int


class AdminStats(BaseModel):
    total_users: int
    users_by_status: UsersByStatus
    signups_today: int
    signups_last_7_days: int
    #: Distinct users who signed in during the last 7 days.
    active_last_7_days: int
    #: One entry per day, oldest first, zero-filled, in ADMIN_TIMEZONE.
    signups_by_day: list[DailyCount]
    timezone: str
    #: Videos by status: {"uploading": n, "draft": n, "published": n}.
    videos: dict[str, int] = {}


PlanStatus = Literal["active", "lifetime", "expired", "none"]
#: Users-list filter: has access now / access ends within PLAN_EXPIRING_DAYS /
#: no access now (never had one, or it ended).
PlanFilter = Literal["active", "expiring", "none"]


class AdminUserListItem(UserOut):
    """A row of the admin users list: the profile plus the user's plan at a glance."""
    plan_status: PlanStatus = "none"
    plan_name: Optional[str] = None
    plan_expires_at: Optional[datetime] = None   # None for lifetime and for "none"
    plan_days_left: int = 0


class AdminUserList(BaseModel):
    items: list[AdminUserListItem]
    total: int
    page: int
    page_size: int
    pages: int


class AdminUserDetail(UserOut):
    role: Role = "user"
    #: Devices currently signed in (unrevoked, unexpired refresh tokens).
    active_sessions: int
    is_admin: bool


class StatusChangeRequest(BaseModel):
    """PATCH /admin/users/{id}/status. Only block / unblock — pending is set by signup."""
    status: Literal["active", "blocked"] = Field(
        description='"blocked" bars the account and signs it out everywhere; "active" unblocks it.'
    )
