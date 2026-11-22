"""
config.py — Central app configuration, loaded from environment variables (.env).
"""

from typing import Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # ── App ──────────────────────────────────────────────────────────────────
    APP_NAME: str = "Nutriblend API"
    ENV: str = "development"  # "development" or "production"

    # ── MongoDB ──────────────────────────────────────────────────────────────
    MONGO_URI: str = "mongodb://localhost:27017"
    MONGO_DB_NAME: str = "nutriblend"
    # How long the driver waits to find a reachable server before erroring.
    # Keep this low so a misconfigured URI fails fast instead of hanging.
    MONGO_SERVER_SELECTION_TIMEOUT_MS: int = 8000

    # ── JWT ──────────────────────────────────────────────────────────────────
    JWT_SECRET: str = "change-this-secret-in-.env"
    JWT_ALGORITHM: str = "HS256"
    # Access tokens are now short-lived; clients use the refresh token to get
    # a new one. 30 minutes is a sane default for a mobile app.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    # Refresh tokens are opaque random strings stored (hashed) in MongoDB.
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # ── OTP ──────────────────────────────────────────────────────────────────
    OTP_LENGTH: int = 6
    OTP_EXPIRE_MINUTES: int = 5
    OTP_MAX_ATTEMPTS: int = 5

    # ── API surface ──────────────────────────────────────────────────────────
    # Every endpoint lives under this prefix. Bumping to /api/v2 later lets old
    # app versions keep working against v1 while new ones move over.
    API_PREFIX: str = "/api/v1"

    # ── Accounts ─────────────────────────────────────────────────────────────
    # An abandoned signup (created, never verified) is deleted after this long,
    # so no mobile number is locked up by someone who never finished.
    PENDING_USER_TTL_HOURS: int = 24
    # Enforce one account per email address when an email is supplied.
    ENFORCE_UNIQUE_EMAIL: bool = True

    # ── Admin (dashboard) ────────────────────────────────────────────────────
    # An account is an admin when its `role` is "admin". Admin accounts can only
    # be created by POST /admin/admins (never by signup or any other endpoint).
    #
    # Optional extra lock: comma-separated mobile numbers. When set, an account
    # needs role "admin" AND a listed number to use /admin endpoints. Empty =
    # the role alone decides.
    ADMIN_MOBILE_NUMBERS: str = ""
    # POST /admin/admins is OPEN (no key, no login) while this is true — meant
    # for creating admins from Swagger during development. Set it to false
    # before the server is reachable from the internet.
    ADMIN_CREATE_ENABLED: bool = True
    # Admin sessions (tokens from /admin/auth/signin -> verify-otp) are shorter-lived.
    ADMIN_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    # Timezone used to decide what "today" means in admin statistics.
    ADMIN_TIMEZONE: str = "Asia/Kolkata"

    # ── Media (videos & thumbnails) ──────────────────────────────────────────
    # Where file bytes live. "local" = a folder on this server (development).
    # "r2"    = Cloudflare R2 (production). Needs the R2_* settings below.
    STORAGE_PROVIDER: Literal["local", "r2"] = "local"
    # Folder for the local provider (created if missing). Keep it out of git.
    MEDIA_ROOT: str = "media"
    # Largest video accepted, in MB.
    MAX_VIDEO_SIZE_MB: int = 4096
    # Uploads are sent in chunks of this size (last one may be smaller). 8 MB
    # suits reverse proxies and matches S3/R2 multipart (min 5 MB per part).
    UPLOAD_CHUNK_SIZE_MB: int = 8
    # An upload that isn't finished within this time is discarded.
    UPLOAD_SESSION_TTL_HOURS: int = 24
    # Browser uploads: the dashboard sends pieces straight to the storage (R2)
    # with short-lived signed links, so video bytes never pass through this
    # server. Piece 0 always comes through the server (it checks the file is an
    # MP4). Has no effect with STORAGE_PROVIDER=local (always via the server).
    UPLOAD_DIRECT_TO_STORAGE: bool = True
    UPLOAD_PART_URL_TTL_SECONDS: int = 900
    # An upload ticket lets the admin's browser keep uploading ONE video for
    # this long, independent of the (short) dashboard session.
    UPLOAD_TICKET_TTL_HOURS: int = 12
    # Largest thumbnail image accepted, in MB.
    MAX_THUMBNAIL_SIZE_MB: int = 5
    # Documents attached to videos (PDF / Word / PowerPoint). 0 = no size limit.
    MAX_DOCUMENT_SIZE_MB: int = 0
    # Width in pixels of the page images the app is shown (documents are
    # view-only: the original file is never sent to anyone).
    DOCUMENT_PAGE_WIDTH: int = 1400
    # LibreOffice converts Word/PowerPoint to PDF. Empty = auto-detect
    # (`soffice` on PATH, or /Applications/LibreOffice.app on macOS).
    LIBREOFFICE_PATH: str = ""
    DOCUMENT_CONVERT_TIMEOUT_SECONDS: int = 300

    # ── Video optimization ───────────────────────────────────────────────────
    # Uploaded videos are first received on THIS server's disk (the staging
    # folder), re-encoded to a much smaller H.264 file with ffmpeg in the
    # background, and only that file is stored in the media storage (R2). The
    # original never reaches R2. Needs ffmpeg + ffprobe; without them (or with
    # this off) videos are uploaded straight to the storage as before.
    VIDEO_OPTIMIZE_ENABLED: bool = True
    # Where originals wait for optimization. Needs room for the largest video
    # plus the encoded copy; keep it on a disk with plenty of free space.
    VIDEO_STAGING_ROOT: str = "staging"
    # x264 quality (lower = better and bigger). 21 is visually the same as the
    # original for screen/explainer videos and typical camera footage.
    VIDEO_OPTIMIZE_CRF: int = 21
    # x264 speed/size trade-off (ultrafast … veryslow). "fast" suits a small server.
    VIDEO_OPTIMIZE_PRESET: str = "fast"
    VIDEO_OPTIMIZE_AUDIO_KBPS: int = 128
    # Encoder threads; keep low so the API stays responsive.
    VIDEO_OPTIMIZE_THREADS: int = 2
    # H.264 videos at or below this video bitrate are already efficient: they
    # are stored as they are (re-encoding would only lose quality).
    VIDEO_OPTIMIZE_SKIP_BELOW_KBPS: int = 4000
    # The encoded file must be at least this much smaller than the original,
    # otherwise the original is kept (only for files that were already H.264).
    VIDEO_OPTIMIZE_MIN_SAVING_PERCENT: int = 10
    # How many videos are encoded at the same time.
    VIDEO_OPTIMIZE_CONCURRENCY: int = 1
    # An encode may take at most (this × the video's length + 10 minutes).
    VIDEO_OPTIMIZE_TIMEOUT_FACTOR: int = 20
    # Seconds between looks at the queue when it is empty.
    VIDEO_OPTIMIZE_POLL_SECONDS: int = 5
    # Free space to keep on the staging disk on top of what is needed (MB).
    VIDEO_STAGING_MARGIN_MB: int = 500

    # ── Cloudflare R2 (STORAGE_PROVIDER=r2) ──────────────────────────────────
    # Account ID is in the R2 dashboard; the key pair comes from an R2 API token
    # with "Object Read & Write" on this bucket only. Keep the keys in .env.
    R2_ACCOUNT_ID: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_BUCKET: str = ""
    # Optional override (e.g. a jurisdiction endpoint, or a local test server).
    # Empty = https://<R2_ACCOUNT_ID>.r2.cloudflarestorage.com
    R2_ENDPOINT_URL: str = ""
    # Lifetime of the direct R2 link a /media request is redirected to. Players
    # reopen /media (whose own link lasts MEDIA_URL_TTL_SECONDS) when it expires.
    R2_PRESIGNED_TTL_SECONDS: int = 600
    # Local cache for PDFs downloaded from R2 to render document pages.
    MEDIA_CACHE_DIR: str = ""  # empty = <system temp>/nutriblend-cache
    MEDIA_CACHE_MAX_MB: int = 1024

    # Playback / thumbnail links handed to clients expire after this long.
    MEDIA_URL_TTL_SECONDS: int = 3600
    # Secret that signs media links. Empty = derived from JWT_SECRET.
    MEDIA_URL_SECRET: str = ""
    # Public base URL used to build media links (e.g. https://api.nutriblend.in).
    # Empty = taken from the incoming request.
    PUBLIC_BASE_URL: str = ""

    # ── Legal (privacy policy / account deletion pages) ──────────────────────
    # These two pages are meant to be read by people (Play Store reviewers,
    # app users), unlike PUBLIC_BASE_URL above which is for machine-to-machine
    # media/API links — so they get their own base URL rather than sharing
    # PUBLIC_BASE_URL's api.* subdomain. Set to the public marketing domain,
    # e.g. https://nutriblend.co.in (once the Cloudflare Tunnel also routes
    # that hostname to this same container). Empty = falls back to
    # PUBLIC_BASE_URL/request host, same as before this setting existed.
    LEGAL_PUBLIC_BASE_URL: str = ""
    # Shown in the public privacy policy (/privacy-policy) and the account
    # deletion page (/account-deletion). Empty values are flagged in the
    # dashboard's Privacy policy checklist and must be filled before publishing.
    LEGAL_APP_NAME: str = "Nutriblend"
    LEGAL_COMPANY_NAME: str = ""
    LEGAL_COMPANY_ADDRESS: str = ""
    LEGAL_CONTACT_EMAIL: str = ""
    LEGAL_GRIEVANCE_OFFICER: str = ""
    LEGAL_GRIEVANCE_EMAIL: str = ""
    LEGAL_HOSTING_PROVIDER: str = ""
    # e.g. "30 September 2026"
    PRIVACY_POLICY_EFFECTIVE_DATE: str = ""
    LEGAL_DELETION_DAYS: int = 30
    LEGAL_LOG_RETENTION_DAYS: int = 90

    # ── Rate limiting (OTP abuse protection) ─────────────────────────────────
    RATE_LIMIT_ENABLED: bool = True
    # Minimum gap between two OTPs for the same number. Drives "Resend in 47s".
    OTP_COOLDOWN_SECONDS: int = 60
    # 2026-11-15 (user decision): normal users get ONE per-mobile OTP-send
    # limit now, not a 5/hour + 10/day pair — 20 requests, rolling hourly
    # window. Admin sign-in (start_admin_signin) skips this limit entirely.
    OTP_MAX_PER_MOBILE_PER_HOUR: int = 20
    OTP_MAX_PER_IP_PER_HOUR: int = 20
    VERIFY_MAX_PER_IP_PER_HOUR: int = 100
    # Trust X-Forwarded-For for the client IP. Turn ON only when the app sits
    # behind a proxy you control — otherwise callers can spoof their own IP and
    # walk straight around the per-IP limits.
    TRUST_PROXY_HEADERS: bool = False

    # ── HTTP ─────────────────────────────────────────────────────────────────
    # Browser origins allowed to call the API (JSON list). The Android app is
    # not a browser. DASHBOARD_ORIGINS are always added: the dashboard's upload
    # box runs in the admin's browser and calls the upload endpoints directly.
    CORS_ORIGINS: list[str] = ["*"]
    # Where the dashboard is opened from, e.g. ["https://admin.nutriblend.co.in"].
    # Also used by scripts/r2_cors.py to allow browser uploads into the bucket.
    DASHBOARD_ORIGINS: list[str] = ["http://localhost:8501", "http://127.0.0.1:8501"]

    # ── Email delivery ───────────────────────────────────────────────────────
    # Sending the OTP to BOTH the mobile number and the account's email is a
    # temporary arrangement while DLT registration for SMS is pending.
    # EMAIL_ENABLED=false switches the whole channel off again in one place.
    EMAIL_ENABLED: bool = True
    # mock | smtp | brevo
    EMAIL_PROVIDER: str = "mock"
    EMAIL_FROM: str = "noreply@nutriblend.co.in"
    EMAIL_FROM_NAME: str = "Nutriblend"
    EMAIL_TIMEOUT_SECONDS: float = 15.0
    # Subject line for the OTP email. "{otp}" and "{app}" are substituted.
    # Put {otp} in it if you want users to read the code from the notification
    # banner without opening the message.
    EMAIL_OTP_SUBJECT: str = "Verification OTP from Nutriblend"
    # Short brand name used in the email subject and body.
    APP_NAME_SHORT: str = "Nutriblend"

    # When true, an OTP request fails unless EVERY channel the account has
    # delivered successfully. When false, one successful channel is enough and
    # the other is logged as a warning.
    #
    # Note the failure mode of `true`: the email on an account is never
    # verified, so a typo'd address ("gmial.com") fails forever and locks that
    # user out even though their SMS arrived. Flip this to false if that shows
    # up in support.
    OTP_REQUIRE_ALL_CHANNELS: bool = True

    # SMTP (works with Brevo's relay, Zoho, Google Workspace, your host's mail)
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_USE_TLS: bool = True      # STARTTLS, the usual choice on port 587
    SMTP_USE_SSL: bool = False     # implicit TLS, for port 465

    # Brevo transactional API
    BREVO_API_KEY: Optional[str] = None

    # ── SMS delivery ─────────────────────────────────────────────────────────
    # Which provider actually sends the OTP. "mock" just logs it (dev default).
    SMS_PROVIDER: Literal["mock", "msg91", "twilio", "fast2sms"] = "mock"
    # Country code prepended to the 10-digit number when a provider needs E.164.
    SMS_COUNTRY_CODE: str = "91"
    # Message body used by providers that send free-form text ({otp} is replaced).
    SMS_TEMPLATE: str = "{otp} is your Nutriblend verification code. It is valid for {minutes} minutes."
    # Seconds to wait on the provider's HTTP API before giving up.
    SMS_TIMEOUT_SECONDS: float = 10.0

    # MSG91 (https://msg91.com) — OTP API
    MSG91_AUTH_KEY: Optional[str] = None
    MSG91_TEMPLATE_ID: Optional[str] = None
    MSG91_SENDER_ID: Optional[str] = None

    # Twilio (https://twilio.com) — Programmable Messaging
    TWILIO_ACCOUNT_SID: Optional[str] = None
    TWILIO_AUTH_TOKEN: Optional[str] = None
    TWILIO_FROM_NUMBER: Optional[str] = None  # E.164, e.g. +15551234567

    # Fast2SMS (https://fast2sms.com)
    FAST2SMS_API_KEY: Optional[str] = None
    FAST2SMS_ROUTE: str = "otp"  # "otp" (DLT-free OTP route) or "dlt"
    FAST2SMS_SENDER_ID: Optional[str] = None
    FAST2SMS_MESSAGE_ID: Optional[str] = None  # required when FAST2SMS_ROUTE="dlt"

    # ── Payments (Razorpay) ──────────────────────────────────────────────────
    # Master switch. Off = every /payments endpoint answers 404 PAYMENTS_DISABLED
    # and subscriptions are never required. NOTE: selling in-app digital content
    # through Razorpay alone breaks Google Play's payments policy — keep this off
    # in production until the billing decision (Play Billing alongside / sell
    # outside the app) is made.
    PAYMENTS_ENABLED: bool = False
    # "razorpay" talks to Razorpay; "mock" fakes it (tests / local runs without keys).
    PAYMENT_PROVIDER: Literal["mock", "razorpay"] = "mock"
    PAYMENTS_CURRENCY: str = "INR"
    # When true, /videos needs an active subscription (403 SUBSCRIPTION_REQUIRED).
    # Separate from PAYMENTS_ENABLED so payments can be tested before anything is locked.
    PAYMENTS_LOCK_VIDEOS: bool = False

    # ── Favourites ───────────────────────────────────────────────────────────
    # Most videos one user can keep as favourites (stops a script filling the DB).
    # ── Passwords ────────────────────────────────────────────────────────────
    # Optional at signup. Stored only as a bcrypt hash, never as typed.
    PASSWORD_MIN_LENGTH: int = 8
    # bcrypt silently truncates at 72 BYTES, so anything longer gives a false
    # sense of strength and two different long passwords could both match.
    # Rejecting above the limit is honest; raising it needs a different algorithm.
    PASSWORD_MAX_LENGTH: int = 72
    # Work factor. 12 is the usual modern default: ~0.2-0.3s per hash, which is
    # slow enough to hurt offline cracking and fast enough for a login request.
    PASSWORD_BCRYPT_ROUNDS: int = 12

    # Password sign-in is guessable in a way an OTP is not, so it gets its own
    # limits, separate from the OTP ones.
    PASSWORD_LOGIN_MAX_PER_EMAIL_PER_HOUR: int = 10
    PASSWORD_LOGIN_MAX_PER_IP_PER_HOUR: int = 30

    # ── Watch history ────────────────────────────────────────────────────────
    # Two plays of the same video closer together than this count as one.
    # Guards the number against the app re-posting after a seek, a re-buffer,
    # a rotation or a quick back-and-forward — all of which are one viewing.
    WATCH_DEDUPE_SECONDS: int = 300
    # Ceiling on "play" posts per user per hour. Generous for real viewing,
    # tight enough that the counts cannot be inflated at scale.
    WATCH_MAX_PLAYS_PER_HOUR: int = 200

    FAVOURITES_MAX_PER_USER: int = 500
    # Add/remove taps per user per hour (generous: a person tapping hearts never gets near it).
    FAVOURITES_MAX_CHANGES_PER_HOUR: int = 300

    # Razorpay (https://dashboard.razorpay.com → Account & Settings → API Keys).
    # Test keys start with rzp_test_, live keys with rzp_live_. The KEY SECRET and
    # WEBHOOK SECRET never leave the server; only the KEY ID is sent to the app.
    RAZORPAY_KEY_ID: Optional[str] = None
    RAZORPAY_KEY_SECRET: Optional[str] = None
    # Set when creating the webhook (Razorpay → Webhooks); verifies X-Razorpay-Signature.
    RAZORPAY_WEBHOOK_SECRET: Optional[str] = None
    RAZORPAY_API_BASE: str = "https://api.razorpay.com/v1"
    RAZORPAY_TIMEOUT_SECONDS: float = 15.0
    # Safety net for payments that were taken but never confirmed (app closed
    # before /verify AND the webhook never arrived): every N minutes, ask Razorpay
    # about recent unconfirmed orders and complete the ones that were paid.
    PAYMENTS_RECONCILE_ENABLED: bool = True
    PAYMENTS_RECONCILE_INTERVAL_MINUTES: int = 15
    # Only orders created within this window are checked (older = abandoned).
    PAYMENTS_RECONCILE_LOOKBACK_HOURS: int = 48
    # Orders younger than this are left alone — the normal verify/webhook path
    # is still in progress.
    PAYMENTS_RECONCILE_MIN_AGE_MINUTES: int = 5
    # Razorpay calls per run, at most.
    PAYMENTS_RECONCILE_BATCH: int = 50

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.ENV.lower() == "production"


settings = Settings()
