"""
Social Media Manager - API
FastAPI backend for managing social media accounts, videos, films, comments, and publishing.
"""

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

import ai_client
import database as db
import publisher
import scheduler as sched

# ── Load .env ────────────────────────────────────────────────────────

def _load_dotenv() -> None:
    """Load .env file if present (for local dev; systemd uses EnvironmentFile)."""
    env_path = Path(__file__).parent / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


_load_dotenv()

# ── Logging ──────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.log"),
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("api")

# Suppress httpx request logging (prevents leaking tokens in URLs)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# ── Config ───────────────────────────────────────────────────────────

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
FILMS_DIR = os.path.join(UPLOAD_DIR, "films")

API_TOKEN = os.environ.get("SMM_API_TOKEN", "").strip()
DASHBOARD_PASSWORD = os.environ.get("SMM_PASSWORD", "").strip()
if not API_TOKEN or not DASHBOARD_PASSWORD:
    raise RuntimeError(
        "SMM_API_TOKEN and SMM_PASSWORD environment variables must be set and non-empty "
        "(copy .env.example to .env and fill in strong secrets)."
    )

MAX_UPLOAD_SIZE = 500 * 1024 * 1024  # 500 MB
MAX_FILM_UPLOAD_SIZE = 5 * 1024 * 1024 * 1024  # 5 GB
MAX_THUMBNAIL_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_SUBTITLE_SIZE = 5 * 1024 * 1024  # 5 MB

CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("SMM_CORS_ORIGINS", "http://localhost:3000").split(",")
    if origin.strip()
]
TIMEZONE = os.environ.get("SMM_TIMEZONE", "Europe/Warsaw")
if sched.TIMEZONE != TIMEZONE:
    sched.TIMEZONE = TIMEZONE
    sched.scheduler.configure(timezone=TIMEZONE)

YT_REDIRECT_URI = os.environ.get("SMM_YT_REDIRECT_URI", "http://localhost:8902/api/youtube/oauth/callback")
_api_callback_base = (
    YT_REDIRECT_URI.rsplit("/youtube/oauth/callback", 1)[0]
    if "/youtube/oauth/callback" in YT_REDIRECT_URI
    else "http://localhost:8902/api"
)
TT_REDIRECT_URI = os.environ.get("SMM_TT_REDIRECT_URI", f"{_api_callback_base}/tiktok/oauth/callback")
LI_REDIRECT_URI = os.environ.get("SMM_LI_REDIRECT_URI", f"{_api_callback_base}/linkedin/oauth/callback")
X_REDIRECT_URI = os.environ.get("SMM_X_REDIRECT_URI", f"{_api_callback_base}/x/oauth/callback")
_default_dashboard = "/social-admin-v2/" if "/social-admin-v2/" in YT_REDIRECT_URI else "/"
DASHBOARD_URL = os.environ.get("SMM_DASHBOARD_URL", _default_dashboard)

VALID_VIDEO_EXTS = (".mp4", ".mov", ".avi", ".mkv", ".webm")
VALID_THUMB_EXTS = (".jpg", ".jpeg", ".png", ".webp")
VALID_SUBTITLE_EXTS = (".srt", ".vtt")
VALID_VIDEO_TYPES = ("reel", "story", "short", "video")

MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".srt": "application/x-subrip",
    ".vtt": "text/vtt",
}

HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# Track background jobs in-memory (bounded + thread-safe)
_jobs_lock = threading.Lock()
publish_jobs: dict = {}
background_jobs: dict = {}

# Brute-force protection for /api/login
_login_lock = threading.Lock()
_login_failures: dict[str, list[float]] = {}
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_TRACKED_IPS = 1000


def _prune_jobs(store: dict, max_size: int = 50, keep: int = 20) -> None:
    if len(store) > max_size:
        for old_key in list(store.keys())[:-keep]:
            store.pop(old_key, None)


_SECRET_ACCOUNT_FIELDS = (
    "fb_access_token",
    "yt_client_secret", "yt_refresh_token",
    "tt_client_secret", "tt_access_token", "tt_refresh_token",
    "li_client_secret", "li_access_token", "li_refresh_token",
    "x_client_secret", "x_access_token", "x_refresh_token",
)


def _mask_account_secrets(account: dict | None) -> dict | None:
    if not account:
        return account
    masked = dict(account)
    for key in _SECRET_ACCOUNT_FIELDS:
        if masked.get(key):
            masked[key] = "***configured***"
    return masked


def _generate_pkce() -> tuple[str, str]:
    """Generate (code_verifier, code_challenge) for OAuth 2.0 PKCE (S256)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _oauth_success_redirect(provider: str = "") -> RedirectResponse:
    suffix = f"#oauth-success-{provider}" if provider else "#oauth-success"
    base = DASHBOARD_URL.rstrip("/") + "/" if DASHBOARD_URL != "/" else "/"
    return RedirectResponse(f"{base}{suffix}", status_code=302)


def _safe_join_within(base_dir: str, *parts: str) -> str:
    """Join path segments under base_dir and reject any path traversal or sibling-prefix escape."""
    real_base = os.path.realpath(base_dir)
    candidate = os.path.join(real_base, *parts)
    real_target = os.path.realpath(candidate)
    try:
        common = os.path.commonpath([real_base, real_target])
    except ValueError as exc:
        raise HTTPException(400, "Invalid path") from exc
    if common != real_base or real_target == real_base:
        raise HTTPException(400, "Invalid path")
    return real_target


def _sanitize_filename(raw_name: Optional[str], default_ext: str = ".mp4") -> str:
    leaf = os.path.basename(raw_name or "")
    cleaned = "".join(c for c in leaf if c.isalnum() or c in "._-").strip(" .")
    if not cleaned or cleaned in (".", ".."):
        return f"video_{uuid.uuid4().hex[:8]}{default_ext}"
    if "." not in cleaned:
        return f"{cleaned}{default_ext}"
    return cleaned


async def _save_upload_stream(upload: UploadFile, dest_path: str, max_bytes: int, label: str = "File") -> int:
    """Stream an UploadFile to disk in 1 MB chunks, enforcing max_bytes without loading into RAM."""
    total_size = 0
    oversize = False
    try:
        with open(dest_path, "wb") as f:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_bytes:
                    oversize = True
                    break
                f.write(chunk)
    except Exception:
        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        raise

    if oversize:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        limit_mb = max_bytes // (1024 * 1024)
        raise HTTPException(413, f"{label} too large. Max: {limit_mb}MB")

    if total_size == 0:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        raise HTTPException(400, f"{label} is empty")

    return total_size


def _safe_json_resp(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {"error": {"message": f"HTTP {resp.status_code} non-JSON response: {(resp.text or '')[:200]}"}}


# ── Lifespan ─────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app):
    db.init_db()
    seed_accounts()
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(FILMS_DIR, exist_ok=True)
    recovered = db.recover_stuck_publishing()
    if any(recovered.values()):
        logger.warning(f"Recovered stuck records after restart: {recovered}")
    sched.start()
    logger.info("Social Media Manager API started")
    yield
    sched.stop()
    logger.info("Social Media Manager API stopped")


def seed_accounts():
    """Create example accounts if database is empty. Tokens must be configured via dashboard."""
    existing = db.get_accounts()
    if existing:
        return

    logger.info("Seeding default accounts...")

    for acc_data in [
        {"name": "Account 1", "type": "instagram_facebook"},
        {"name": "Account 2", "type": "instagram_facebook"},
        {"name": "YouTube Channel", "type": "youtube"},
    ]:
        acc = db.create_account(acc_data)
        acc_dir = os.path.join(UPLOAD_DIR, str(acc["id"]))
        os.makedirs(os.path.join(acc_dir, "queue"), exist_ok=True)
        os.makedirs(os.path.join(acc_dir, "archive"), exist_ok=True)

    logger.info("Seeded default accounts. Configure tokens via dashboard settings.")
    sched.reload()


# ── App ──────────────────────────────────────────────────────────────

app = FastAPI(title="Social Media Manager", version="2.2", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Auth ─────────────────────────────────────────────────────────────

async def verify_token(request: Request):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or not secrets.compare_digest(auth[7:], API_TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _verify_media_token(request: Request) -> None:
    token = request.query_params.get("token", "")
    auth = request.headers.get("Authorization", "")
    auth_token = auth[7:] if auth.startswith("Bearer ") else ""
    valid_query = bool(token) and secrets.compare_digest(token, API_TOKEN)
    valid_header = bool(auth_token) and secrets.compare_digest(auth_token, API_TOKEN)
    if not (valid_query or valid_header):
        raise HTTPException(401, "Unauthorized")


def _client_ip(request: Request) -> str:
    real_ip = request.headers.get("X-Real-IP", "").strip()
    if real_ip:
        return real_ip
    xff = request.headers.get("X-Forwarded-For", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# ── Health & Login ───────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "version": "2.2",
        "platforms": ["instagram", "facebook", "youtube", "tiktok", "linkedin", "x"],
        "time": datetime.now(ZoneInfo(TIMEZONE)).isoformat(),
    }


class LoginRequest(BaseModel):
    password: str


@app.post("/api/login")
async def login(data: LoginRequest, request: Request):
    """Authenticate with dashboard password, receive API token (rate-limited per IP)."""
    ip = _client_ip(request)
    now = time.monotonic()

    with _login_lock:
        if len(_login_failures) > LOGIN_MAX_TRACKED_IPS:
            cutoff = now - LOGIN_WINDOW_SECONDS
            stale = [k for k, ts in _login_failures.items() if not ts or ts[-1] < cutoff]
            for k in stale:
                del _login_failures[k]

        attempts = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SECONDS]
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            retry_after = max(1, int(LOGIN_WINDOW_SECONDS - (now - attempts[0])))
            raise HTTPException(
                status_code=429,
                detail="Zbyt wiele nieudanych prób logowania. Spróbuj ponownie za kilka minut.",
                headers={"Retry-After": str(retry_after)},
            )

    if not secrets.compare_digest(data.password, DASHBOARD_PASSWORD):
        with _login_lock:
            attempts = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SECONDS]
            attempts.append(now)
            _login_failures[ip] = attempts
        raise HTTPException(401, "Nieprawidłowe hasło")

    with _login_lock:
        _login_failures.pop(ip, None)

    return {"token": API_TOKEN}


# ── Pydantic Models ─────────────────────────────────────────────────

def _validate_hhmm_value(value: str) -> str:
    if not HHMM_RE.match(value or ""):
        raise ValueError(f"Invalid HH:MM time format: {value!r}")
    return value


AccountType = Literal["instagram_facebook", "youtube", "tiktok", "linkedin", "x"]
TikTokPrivacy = Literal["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"]
LinkedInVisibility = Literal["PUBLIC", "CONNECTIONS"]


class AccountCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    type: AccountType = "instagram_facebook"
    fb_access_token: Optional[str] = None
    yt_client_id: Optional[str] = None
    yt_client_secret: Optional[str] = None
    yt_refresh_token: Optional[str] = None
    tt_client_key: Optional[str] = None
    tt_client_secret: Optional[str] = None
    tt_access_token: Optional[str] = None
    tt_refresh_token: Optional[str] = None
    tt_privacy_level: Optional[TikTokPrivacy] = "PUBLIC_TO_EVERYONE"
    li_client_id: Optional[str] = None
    li_client_secret: Optional[str] = None
    li_access_token: Optional[str] = None
    li_refresh_token: Optional[str] = None
    li_organization_urn: Optional[str] = None
    li_visibility: Optional[LinkedInVisibility] = "PUBLIC"
    x_client_id: Optional[str] = None
    x_client_secret: Optional[str] = None
    x_access_token: Optional[str] = None
    x_refresh_token: Optional[str] = None
    x_long_posts: Optional[bool] = False


class AccountUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    fb_access_token: Optional[str] = None
    fb_page_id: Optional[str] = None
    ig_user_id: Optional[str] = None
    publish_to_ig: Optional[bool] = None
    publish_to_fb: Optional[bool] = None
    publish_to_stories: Optional[bool] = None
    ig_trial_reels: Optional[bool] = None
    yt_client_id: Optional[str] = None
    yt_client_secret: Optional[str] = None
    yt_refresh_token: Optional[str] = None
    tt_client_key: Optional[str] = None
    tt_client_secret: Optional[str] = None
    tt_access_token: Optional[str] = None
    tt_refresh_token: Optional[str] = None
    tt_privacy_level: Optional[TikTokPrivacy] = None
    tt_disable_duet: Optional[bool] = None
    tt_disable_stitch: Optional[bool] = None
    tt_disable_comment: Optional[bool] = None
    li_client_id: Optional[str] = None
    li_client_secret: Optional[str] = None
    li_access_token: Optional[str] = None
    li_refresh_token: Optional[str] = None
    li_person_urn: Optional[str] = None
    li_organization_urn: Optional[str] = None
    li_visibility: Optional[LinkedInVisibility] = None
    x_client_id: Optional[str] = None
    x_client_secret: Optional[str] = None
    x_access_token: Optional[str] = None
    x_refresh_token: Optional[str] = None
    x_long_posts: Optional[bool] = None
    active: Optional[bool] = None


class ScheduleUpdate(BaseModel):
    day_of_week: str = "*"
    publish_times: list[str] = ["09:00", "18:00"]
    max_per_day: int = Field(2, ge=0, le=50)
    enabled: bool = True
    story_enabled: bool = False
    story_times: list[str] = ["09:00"]
    story_source: Literal["archive", "queue_skip"] = "archive"
    story_queue_skip: int = Field(5, ge=0, le=500)

    @field_validator("publish_times", "story_times")
    @classmethod
    def validate_times(cls, times: list[str]) -> list[str]:
        return [_validate_hhmm_value(t) for t in times]


class VideoUpdate(BaseModel):
    title: Optional[str] = None
    caption: Optional[str] = None
    video_type: Optional[Literal["reel", "story", "short", "video"]] = None
    yt_title: Optional[str] = None
    yt_description: Optional[str] = None
    yt_tags: Optional[list[str]] = None
    yt_category: Optional[str] = None
    yt_privacy: Optional[Literal["public", "unlisted", "private"]] = None
    target_ig: Optional[bool] = None
    target_fb: Optional[bool] = None
    fb_title: Optional[str] = None
    is_trial: Optional[bool] = None
    tt_privacy_level: Optional[TikTokPrivacy] = None
    source_film_id: Optional[int] = None
    fb_comment_text: Optional[str] = None
    yt_comment_text: Optional[str] = None


class ReorderRequest(BaseModel):
    video_ids: list[int]


class VideoCopyRequest(BaseModel):
    target_account_id: int


class AISettingsUpdate(BaseModel):
    provider: Literal["anthropic", "openai", "google"]
    api_key: Optional[str] = None
    model_name: str = Field(..., min_length=1)


class CommentToneUpdate(BaseModel):
    tone_preset: str = "friendly"
    custom_tone: str = ""


class CommentReplyUpdate(BaseModel):
    reply_text: str


class AIGenerateRequest(BaseModel):
    comment_ids: list[int] = []


class BulkSendRequest(BaseModel):
    comment_ids: list[int] = []


class FilmUpdate(BaseModel):
    title: Optional[str] = None
    fb_description: Optional[str] = None
    yt_description: Optional[str] = None
    yt_tags: Optional[list[str]] = None
    yt_category: Optional[str] = None
    yt_privacy: Optional[Literal["public", "unlisted", "private"]] = None
    fb_account_id: Optional[int] = None
    fb_publish_date: Optional[str] = None
    fb_status: Optional[Literal["draft", "scheduled", "publishing", "published", "failed"]] = None
    yt_account_id: Optional[int] = None
    yt_publish_date: Optional[str] = None
    yt_status: Optional[Literal["draft", "scheduled", "publishing", "published", "failed"]] = None
    topic_prefixes: Optional[str] = None
    fb_comment_template: Optional[str] = None


class FilmScheduleUpdate(BaseModel):
    fb_account_id: Optional[int] = None
    fb_publish_time: str = "12:00"
    fb_day_of_week: str = "*"
    fb_enabled: bool = False
    fb_start_date: Optional[str] = None
    yt_account_id: Optional[int] = None
    yt_publish_time: str = "18:00"
    yt_day_of_week: str = "*"
    yt_enabled: bool = False
    yt_start_date: Optional[str] = None

    @field_validator("fb_publish_time", "yt_publish_time")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return _validate_hhmm_value(value)


class FilmScheduleFBUpdate(BaseModel):
    publish_time: str = "12:00"
    day_of_week: str = "*"
    enabled: bool = False
    start_date: Optional[str] = None

    @field_validator("publish_time")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return _validate_hhmm_value(value)


# ── Account Endpoints ───────────────────────────────────────────────

@app.get("/api/accounts", dependencies=[Depends(verify_token)])
async def list_accounts(type: Optional[str] = None):
    accounts = db.get_accounts(account_type=type)
    masked = []
    for acc in accounts:
        acc["stats"] = db.get_account_stats(acc["id"], TIMEZONE)
        acc["schedule"] = db.get_schedule(acc["id"])
        masked.append(_mask_account_secrets(acc))
    return masked


@app.post("/api/accounts", dependencies=[Depends(verify_token)])
def create_account(data: AccountCreate):
    account_data = data.model_dump()

    # Auto-fetch info from API (runs in FastAPI threadpool since this handler is sync `def`)
    if data.type == "instagram_facebook" and data.fb_access_token:
        info = publisher.fetch_ig_account_info(data.fb_access_token)
        account_data.update({k: v for k, v in info.items() if k != "error"})
        if "error" in info:
            logger.warning(f"Partial fetch for account '{data.name}': {info['error']}")

    elif data.type == "youtube" and data.yt_client_id and data.yt_client_secret and data.yt_refresh_token:
        info = publisher.fetch_yt_channel_info(data.yt_client_id, data.yt_client_secret, data.yt_refresh_token)
        account_data.update({k: v for k, v in info.items() if k != "error"})
        if "error" in info:
            logger.warning(f"Partial fetch for YT account '{data.name}': {info['error']}")

    elif data.type == "tiktok" and (data.tt_access_token or (data.tt_client_key and data.tt_client_secret and data.tt_refresh_token)):
        info = publisher.fetch_tt_account_info(
            data.tt_access_token, data.tt_client_key, data.tt_client_secret, data.tt_refresh_token
        )
        account_data.update({k: v for k, v in info.items() if k != "error"})
        if "error" in info:
            logger.warning(f"Partial fetch for TikTok account '{data.name}': {info['error']}")

    elif data.type == "linkedin" and (data.li_access_token or (data.li_client_id and data.li_client_secret and data.li_refresh_token)):
        info = publisher.fetch_li_account_info(
            data.li_access_token, data.li_client_id, data.li_client_secret, data.li_refresh_token
        )
        account_data.update({k: v for k, v in info.items() if k != "error"})
        if "error" in info:
            logger.warning(f"Partial fetch for LinkedIn account '{data.name}': {info['error']}")

    elif data.type == "x" and (data.x_access_token or (data.x_client_id and data.x_refresh_token)):
        info = publisher.fetch_x_account_info(
            data.x_access_token, data.x_client_id, data.x_client_secret, data.x_refresh_token
        )
        account_data.update({k: v for k, v in info.items() if k != "error"})
        if "error" in info:
            logger.warning(f"Partial fetch for X account '{data.name}': {info['error']}")

    account = db.create_account(account_data)

    acc_dir = os.path.join(UPLOAD_DIR, str(account["id"]))
    os.makedirs(os.path.join(acc_dir, "queue"), exist_ok=True)
    os.makedirs(os.path.join(acc_dir, "archive"), exist_ok=True)

    sched.reload()
    return _mask_account_secrets(account)


@app.get("/api/accounts/{account_id}", dependencies=[Depends(verify_token)])
async def get_account(account_id: int):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    account["stats"] = db.get_account_stats(account_id, TIMEZONE)
    account["schedule"] = db.get_schedule(account_id)
    return _mask_account_secrets(account)


@app.put("/api/accounts/{account_id}", dependencies=[Depends(verify_token)])
async def update_account(account_id: int, data: AccountUpdate):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    update_data = {k: v for k, v in data.model_dump().items() if v is not None}
    result = db.update_account(account_id, update_data)
    sched.reload()
    return _mask_account_secrets(result)


@app.delete("/api/accounts/{account_id}", dependencies=[Depends(verify_token)])
async def delete_account(account_id: int):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    db.delete_account(account_id)
    acc_dir = os.path.join(UPLOAD_DIR, str(account_id))
    if os.path.exists(acc_dir):
        shutil.rmtree(acc_dir)
    sched.reload()
    return {"ok": True}


@app.get("/api/accounts/{account_id}/tokens", dependencies=[Depends(verify_token)])
async def get_account_tokens(account_id: int):
    """Return actual API tokens for this account (for settings page)."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    tokens = {}
    if account["type"] == "instagram_facebook":
        tokens["fb_access_token"] = account.get("fb_access_token") or ""
        tokens["fb_page_id"] = account.get("fb_page_id") or ""
        tokens["ig_user_id"] = account.get("ig_user_id") or ""
    elif account["type"] == "youtube":
        tokens["yt_client_id"] = account.get("yt_client_id") or ""
        tokens["yt_client_secret"] = account.get("yt_client_secret") or ""
        tokens["yt_refresh_token"] = account.get("yt_refresh_token") or ""
    elif account["type"] == "tiktok":
        tokens["tt_client_key"] = account.get("tt_client_key") or ""
        tokens["tt_client_secret"] = account.get("tt_client_secret") or ""
        tokens["tt_access_token"] = account.get("tt_access_token") or ""
        tokens["tt_refresh_token"] = account.get("tt_refresh_token") or ""
        tokens["tt_privacy_level"] = account.get("tt_privacy_level") or "PUBLIC_TO_EVERYONE"
    elif account["type"] == "linkedin":
        tokens["li_client_id"] = account.get("li_client_id") or ""
        tokens["li_client_secret"] = account.get("li_client_secret") or ""
        tokens["li_access_token"] = account.get("li_access_token") or ""
        tokens["li_refresh_token"] = account.get("li_refresh_token") or ""
        tokens["li_person_urn"] = account.get("li_person_urn") or ""
        tokens["li_organization_urn"] = account.get("li_organization_urn") or ""
        tokens["li_visibility"] = account.get("li_visibility") or "PUBLIC"
    elif account["type"] == "x":
        tokens["x_client_id"] = account.get("x_client_id") or ""
        tokens["x_client_secret"] = account.get("x_client_secret") or ""
        tokens["x_access_token"] = account.get("x_access_token") or ""
        tokens["x_refresh_token"] = account.get("x_refresh_token") or ""
        tokens["x_long_posts"] = bool(account.get("x_long_posts"))
    return tokens


@app.post("/api/accounts/{account_id}/refresh", dependencies=[Depends(verify_token)])
def refresh_account_info(account_id: int):
    """Re-fetch account info from platform APIs."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    info = {}
    if account["type"] == "instagram_facebook" and account.get("fb_access_token"):
        info = publisher.fetch_ig_account_info(account["fb_access_token"], account.get("ig_user_id"))
        fb_info = publisher.fetch_fb_page_info(account["fb_access_token"])
        info.update(fb_info)
    elif account["type"] == "youtube" and account.get("yt_client_id"):
        info = publisher.fetch_yt_channel_info(
            account["yt_client_id"], account["yt_client_secret"], account["yt_refresh_token"]
        )
    elif account["type"] == "tiktok":
        info = publisher.fetch_tt_account_info(
            account.get("tt_access_token"), account.get("tt_client_key"),
            account.get("tt_client_secret"), account.get("tt_refresh_token"),
        )
    elif account["type"] == "linkedin":
        info = publisher.fetch_li_account_info(
            account.get("li_access_token"), account.get("li_client_id"),
            account.get("li_client_secret"), account.get("li_refresh_token"),
        )
    elif account["type"] == "x":
        info = publisher.fetch_x_account_info(
            account.get("x_access_token"), account.get("x_client_id"),
            account.get("x_client_secret"), account.get("x_refresh_token"),
        )

    if "error" in info:
        raise HTTPException(400, info["error"])

    update_data = {k: v for k, v in info.items() if k != "error"}
    result = db.update_account(account_id, update_data)
    return _mask_account_secrets(result)


# ── Schedule Endpoints ───────────────────────────────────────────────

@app.get("/api/accounts/{account_id}/schedule", dependencies=[Depends(verify_token)])
async def get_schedule(account_id: int):
    schedule = db.get_schedule(account_id)
    if not schedule:
        raise HTTPException(404, "Schedule not found")
    return schedule


@app.put("/api/accounts/{account_id}/schedule", dependencies=[Depends(verify_token)])
async def update_schedule(account_id: int, data: ScheduleUpdate):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    result = db.update_schedule(account_id, data.model_dump())
    sched.reload()
    return result


# ── Video Endpoints ──────────────────────────────────────────────────

def compute_estimated_dates(account_id: int) -> dict:
    """Calculate estimated publish dates for queued videos based on schedule."""
    schedule = db.get_schedule(account_id)
    videos = db.get_videos(account_id, status="queued")
    if not schedule or not schedule.get("enabled") or not videos:
        return {}

    max_per_day = schedule.get("max_per_day", 2)
    if max_per_day <= 0:
        return {}

    publish_times = schedule.get("publish_times", [])
    if isinstance(publish_times, str):
        publish_times = db._parse_json_list(publish_times, [])
    parsed_times = []
    for t in sorted(publish_times):
        if HHMM_RE.match(str(t)):
            h, m = map(int, str(t).split(":"))
            parsed_times.append((h, m))
    if not parsed_times:
        return {}

    dow = schedule.get("day_of_week", "*")
    all_days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    allowed = set(all_days) if dow == "*" else {d.strip().lower()[:3] for d in dow.split(",") if d.strip()}
    if not allowed:
        return {}

    tz = ZoneInfo(TIMEZONE)
    now = datetime.now(tz)

    slots = []
    current_date = now.date()
    already_today = db.count_published_today(account_id, TIMEZONE)

    for _ in range(365):
        day_name = current_date.strftime("%a").lower()[:3]
        if day_name in allowed:
            used = already_today if current_date == now.date() else 0
            for h, m in parsed_times:
                if used >= max_per_day:
                    break
                slot = datetime(current_date.year, current_date.month, current_date.day, h, m, tzinfo=tz)
                if slot <= now:
                    continue
                slots.append(slot.isoformat())
                used += 1
                if len(slots) >= len(videos):
                    break
        if len(slots) >= len(videos):
            break
        current_date += timedelta(days=1)

    return {videos[i]["id"]: slots[i] for i in range(min(len(videos), len(slots)))}


@app.get("/api/accounts/{account_id}/videos", dependencies=[Depends(verify_token)])
async def list_videos(account_id: int, status: Optional[str] = None, video_type: Optional[str] = None):
    videos = db.get_videos(account_id, status=status, video_type=video_type)
    if status == "queued" or (not status and not video_type):
        est_dates = compute_estimated_dates(account_id)
        for v in videos:
            if v["id"] in est_dates:
                v["estimated_publish_at"] = est_dates[v["id"]]
    return videos


@app.get("/api/videos/{video_id}", dependencies=[Depends(verify_token)])
async def get_video(video_id: int):
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    return video


@app.put("/api/videos/{video_id}", dependencies=[Depends(verify_token)])
async def update_video(video_id: int, data: VideoUpdate):
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    # exclude_unset preserves explicit nulls (e.g., clearing source_film_id or resetting is_trial)
    update_data = data.model_dump(exclude_unset=True)
    return db.update_video(video_id, update_data)


@app.delete("/api/videos/{video_id}", dependencies=[Depends(verify_token)])
async def delete_video(video_id: int):
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    for subdir in ("queue", "archive"):
        subdir_path = os.path.join(UPLOAD_DIR, str(video["account_id"]), subdir)
        if not os.path.isdir(subdir_path):
            continue
        try:
            video_path = _safe_join_within(subdir_path, os.path.basename(video["filename"]))
        except HTTPException:
            continue
        if os.path.isfile(video_path):
            os.remove(video_path)
        stem = os.path.splitext(video_path)[0]
        for ext in (".txt", ".srt"):
            extra = stem + ext
            if os.path.isfile(extra):
                os.remove(extra)
    db.delete_video(video_id)
    return {"ok": True}


@app.post("/api/accounts/{account_id}/videos/reorder", dependencies=[Depends(verify_token)])
async def reorder_videos(account_id: int, data: ReorderRequest):
    db.reorder_videos(account_id, data.video_ids)
    return {"ok": True}


@app.post("/api/accounts/{account_id}/videos/upload", dependencies=[Depends(verify_token)])
async def upload_video(
    account_id: int,
    file: UploadFile = File(...),
    subtitle: Optional[UploadFile] = File(None),
    title: str = Form(""),
    caption: str = Form(""),
    video_type: str = Form("reel"),
    yt_title: str = Form(""),
    yt_description: str = Form(""),
    yt_tags: str = Form("[]"),
    yt_category: str = Form("22"),
    yt_privacy: str = Form("public"),
):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    if video_type not in VALID_VIDEO_TYPES:
        raise HTTPException(400, f"Invalid video_type. Supported: {', '.join(VALID_VIDEO_TYPES)}")

    orig_name = file.filename or ""
    if not orig_name.lower().endswith(VALID_VIDEO_EXTS):
        raise HTTPException(400, "Invalid video format. Supported: mp4, mov, avi, mkv, webm")

    # Duplicate check: same original_filename already queued for this account
    existing = db.find_queued_by_original_filename(account_id, orig_name)
    if existing:
        raise HTTPException(409, f"Duplicate: '{orig_name}' is already in the queue (id={existing['id']})")

    safe_name = _sanitize_filename(orig_name)

    queue_dir = os.path.join(UPLOAD_DIR, str(account_id), "queue")
    os.makedirs(queue_dir, exist_ok=True)
    dest_path = _safe_join_within(queue_dir, safe_name)
    counter = 1
    base, ext = os.path.splitext(safe_name)
    while os.path.exists(dest_path):
        safe_name = f"{base}_{counter}{ext}"
        dest_path = _safe_join_within(queue_dir, safe_name)
        counter += 1

    file_size = await _save_upload_stream(file, dest_path, MAX_UPLOAD_SIZE, label="Video")

    # Save caption to .txt file
    if caption:
        caption_path = os.path.splitext(dest_path)[0] + ".txt"
        with open(caption_path, "w", encoding="utf-8") as f:
            f.write(caption)

    # Save subtitle .srt file
    subtitle_filename = None
    if subtitle and subtitle.filename:
        if not subtitle.filename.lower().endswith(".srt"):
            raise HTTPException(400, "Invalid subtitle format. Supported: srt")
        srt_name = os.path.splitext(safe_name)[0] + ".srt"
        srt_path = _safe_join_within(queue_dir, srt_name)
        await _save_upload_stream(subtitle, srt_path, MAX_SUBTITLE_SIZE, label="Subtitle")
        subtitle_filename = srt_name

    # Parse yt_tags
    try:
        tags = json.loads(yt_tags) if yt_tags else []
        if not isinstance(tags, list):
            tags = []
    except json.JSONDecodeError:
        tags = []

    video = db.add_video({
        "account_id": account_id,
        "filename": safe_name,
        "original_filename": orig_name,
        "title": title,
        "caption": caption,
        "video_type": video_type,
        "file_size": file_size,
        "yt_title": yt_title,
        "yt_description": yt_description,
        "yt_tags": tags,
        "yt_category": yt_category,
        "yt_privacy": yt_privacy,
        "subtitle_file": subtitle_filename,
    })

    return video


@app.post("/api/accounts/{account_id}/videos/bulk-upload", dependencies=[Depends(verify_token)])
async def bulk_upload(
    account_id: int,
    files: list[UploadFile] = File(...),
    video_type: str = Form("reel"),
):
    """Upload multiple videos at once. Captions can be provided as .txt files with matching names."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    if video_type not in VALID_VIDEO_TYPES:
        raise HTTPException(400, f"Invalid video_type. Supported: {', '.join(VALID_VIDEO_TYPES)}")

    queue_dir = os.path.join(UPLOAD_DIR, str(account_id), "queue")
    os.makedirs(queue_dir, exist_ok=True)

    results = []
    video_files = []
    caption_files = {}
    subtitle_files = {}

    # Separate videos, captions, and subtitles
    for f in files:
        fname = f.filename or ""
        lower = fname.lower()
        if lower.endswith(".txt"):
            base = os.path.splitext(fname)[0]
            content = (await f.read()).decode("utf-8", errors="replace")
            caption_files[base] = content
        elif lower.endswith(".srt"):
            base = os.path.splitext(fname)[0]
            subtitle_files[base] = await f.read()
        else:
            video_files.append(f)

    for file in video_files:
        orig_name = file.filename or ""
        if not orig_name.lower().endswith(VALID_VIDEO_EXTS):
            results.append({"filename": orig_name, "ok": False, "error": "Invalid format"})
            continue

        existing = db.find_queued_by_original_filename(account_id, orig_name)
        if existing:
            results.append({"filename": orig_name, "ok": False, "error": f"Duplikat: już w kolejce (id={existing['id']})"})
            continue

        safe_name = _sanitize_filename(orig_name)

        try:
            dest_path = _safe_join_within(queue_dir, safe_name)
        except HTTPException:
            results.append({"filename": orig_name, "ok": False, "error": "Invalid filename"})
            continue

        counter = 1
        base, ext = os.path.splitext(safe_name)
        while os.path.exists(dest_path):
            safe_name = f"{base}_{counter}{ext}"
            dest_path = _safe_join_within(queue_dir, safe_name)
            counter += 1

        await file.seek(0)
        try:
            file_size = await _save_upload_stream(file, dest_path, MAX_UPLOAD_SIZE, label="Video")
        except HTTPException as exc:
            results.append({"filename": orig_name, "ok": False, "error": exc.detail})
            continue

        file_base = os.path.splitext(orig_name)[0]
        caption = caption_files.get(file_base, "")

        if caption:
            caption_path = os.path.splitext(dest_path)[0] + ".txt"
            with open(caption_path, "w", encoding="utf-8") as cf:
                cf.write(caption)

        subtitle_filename = None
        srt_data = subtitle_files.get(file_base)
        if srt_data:
            srt_name = os.path.splitext(safe_name)[0] + ".srt"
            srt_path = _safe_join_within(queue_dir, srt_name)
            with open(srt_path, "wb") as sf:
                sf.write(srt_data)
            subtitle_filename = srt_name

        video = db.add_video({
            "account_id": account_id,
            "filename": safe_name,
            "original_filename": orig_name,
            "title": file_base.replace("_", " ").replace("-", " "),
            "caption": caption,
            "video_type": video_type,
            "file_size": file_size,
            "subtitle_file": subtitle_filename,
        })
        results.append({"filename": safe_name, "id": video["id"], "ok": True})

    return {"uploaded": len([r for r in results if r.get("ok")]), "results": results}


# ── Publish Endpoints ────────────────────────────────────────────────

@app.post("/api/videos/{video_id}/publish", dependencies=[Depends(verify_token)])
async def publish_now(video_id: int):
    """Trigger immediate publishing of a specific video (atomic claim prevents double-publish)."""
    existing = db.get_video(video_id)
    if not existing:
        raise HTTPException(404, "Video not found")
    if existing["status"] != "queued":
        raise HTTPException(400, f"Video is {existing['status']}, not queued")

    account = db.get_account(existing["account_id"])
    if not account:
        raise HTTPException(404, "Account not found")

    # Atomically claim the video so concurrent clicks or scheduler ticks cannot double-publish
    video = db.claim_video_for_publish(video_id)
    if not video:
        raise HTTPException(409, "Video is already being published")

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _prune_jobs(publish_jobs)
        publish_jobs[job_id] = {"status": "started", "video_id": video_id, "messages": []}

    def run_publish():
        try:
            with _jobs_lock:
                publish_jobs[job_id]["status"] = "publishing"
                publish_jobs[job_id]["messages"].append("Starting publish...")
            sched.do_publish(account, video)
            updated = db.get_video(video_id)
            final_status = "done" if updated and updated["status"] == "published" else "failed"
            msg = (
                f"Done: {updated['status']}"
                + (f" - {updated.get('error_message', '')}" if updated["status"] == "failed" else "")
                if updated else "Done: video removed"
            )
            with _jobs_lock:
                publish_jobs[job_id]["status"] = final_status
                publish_jobs[job_id]["messages"].append(msg)
        except Exception as e:
            with _jobs_lock:
                publish_jobs[job_id]["status"] = "failed"
                publish_jobs[job_id]["messages"].append(f"Error: {e}")

    threading.Thread(target=run_publish, daemon=True).start()
    return {"job_id": job_id, "status": "started"}


@app.get("/api/publish/status/{job_id}", dependencies=[Depends(verify_token)])
async def publish_status(job_id: str):
    with _jobs_lock:
        job = publish_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        return {**job, "messages": list(job["messages"])}


@app.post("/api/videos/{video_id}/archive", dependencies=[Depends(verify_token)])
async def archive_video(video_id: int):
    """Move a video to archive without publishing."""
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")

    queue_dir = os.path.join(UPLOAD_DIR, str(video["account_id"]), "queue")
    archive_dir = os.path.join(UPLOAD_DIR, str(video["account_id"]), "archive")
    os.makedirs(archive_dir, exist_ok=True)

    video_path = _safe_join_within(queue_dir, os.path.basename(video["filename"]))
    if os.path.isfile(video_path):
        dest_path = _safe_join_within(archive_dir, os.path.basename(video["filename"]))
        shutil.move(video_path, dest_path)
        src_stem = os.path.splitext(video_path)[0]
        dst_stem = os.path.splitext(dest_path)[0]
        for ext in (".txt", ".srt"):
            if os.path.isfile(src_stem + ext):
                shutil.move(src_stem + ext, dst_stem + ext)

    db.update_video(video_id, {"status": "archived"})
    return {"ok": True}


@app.post("/api/videos/{video_id}/copy", dependencies=[Depends(verify_token)])
async def copy_video(video_id: int, req: VideoCopyRequest):
    """Copy a queued video to another account's queue."""
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    if video["status"] != "queued":
        raise HTTPException(400, "Only queued videos can be copied")

    src_account = db.get_account(video["account_id"])
    dst_account = db.get_account(req.target_account_id)
    if not src_account or not dst_account:
        raise HTTPException(404, "Target account not found")
    if video["account_id"] == req.target_account_id:
        raise HTTPException(400, "Cannot copy to the same account")

    vtype = video["video_type"]
    if src_account["type"] != dst_account["type"]:
        if dst_account["type"] == "youtube":
            vtype = "short" if vtype in ("reel", "story") else vtype
        elif dst_account["type"] == "instagram_facebook":
            vtype = "reel" if vtype in ("short", "video") else vtype
        elif dst_account["type"] in ("tiktok", "linkedin", "x"):
            vtype = "video"

    src_dir = os.path.join(UPLOAD_DIR, str(video["account_id"]), "queue")
    dst_dir = os.path.join(UPLOAD_DIR, str(req.target_account_id), "queue")
    os.makedirs(dst_dir, exist_ok=True)

    src_filename = os.path.basename(video["filename"])
    base_name, ext = os.path.splitext(src_filename)
    dst_filename = src_filename
    counter = 1
    while os.path.exists(os.path.join(dst_dir, dst_filename)):
        dst_filename = f"{base_name}_{counter}{ext}"
        counter += 1

    src_path = _safe_join_within(src_dir, src_filename)
    dst_path = _safe_join_within(dst_dir, dst_filename)
    if not os.path.isfile(src_path):
        raise HTTPException(400, "Source video file not found on disk")
    try:
        os.link(src_path, dst_path)
    except OSError:
        shutil.copy2(src_path, dst_path)

    dst_base = os.path.splitext(dst_path)[0]
    src_base = os.path.splitext(src_path)[0]
    subtitle_file = None
    for file_ext in (".txt", ".srt"):
        if os.path.isfile(src_base + file_ext):
            shutil.copy2(src_base + file_ext, dst_base + file_ext)
            if file_ext == ".srt":
                subtitle_file = os.path.splitext(dst_filename)[0] + ".srt"

    new_video = db.add_video({
        "account_id": req.target_account_id,
        "filename": dst_filename,
        "original_filename": video.get("original_filename", src_filename),
        "title": video.get("title", ""),
        "caption": video.get("caption", ""),
        "video_type": vtype,
        "file_size": video.get("file_size"),
        "yt_title": video.get("yt_title"),
        "yt_description": video.get("yt_description"),
        "yt_tags": db._parse_json_list(video.get("yt_tags"), []),
        "yt_category": video.get("yt_category", "22"),
        "yt_privacy": video.get("yt_privacy", "public"),
        "subtitle_file": subtitle_file,
        "target_ig": video.get("target_ig", 1),
        "target_fb": video.get("target_fb", 1),
        "fb_title": video.get("fb_title"),
    })
    return {"ok": True, "video": new_video}


@app.post("/api/videos/{video_id}/retry", dependencies=[Depends(verify_token)])
async def retry_video(video_id: int):
    """Retry a failed video - move it back to queue."""
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    if video["status"] != "failed":
        raise HTTPException(400, "Video is not in failed status")

    db.update_video(video_id, {"status": "queued", "error_message": None, "published_at": None})
    return {"ok": True}


# ── Scheduler Endpoints ─────────────────────────────────────────────

@app.get("/api/scheduler/jobs", dependencies=[Depends(verify_token)])
async def scheduler_jobs():
    return sched.get_active_jobs()


@app.post("/api/scheduler/reload", dependencies=[Depends(verify_token)])
async def scheduler_reload():
    sched.reload()
    return {"ok": True, "jobs": sched.get_active_jobs()}


# ── YouTube OAuth Flow ──────────────────────────────────────────────

YT_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.readonly",
]

# In-memory state for OAuth CSRF + PKCE protection
# state -> {"account_id": int, "provider": str, "created_at": float, "code_verifier": str | None}
_oauth_states: dict = {}
_OAUTH_STATE_TTL = 600  # 10 minutes


def _cleanup_oauth_states():
    """Remove expired OAuth states."""
    now = time.time()
    expired = [
        k for k, v in _oauth_states.items()
        if now - (v["created_at"] if isinstance(v, dict) else v[1]) > _OAUTH_STATE_TTL
    ]
    for k in expired:
        del _oauth_states[k]


def _pop_oauth_state(state: str, provider: str) -> dict | None:
    _cleanup_oauth_states()
    entry = _oauth_states.get(state)
    if not entry:
        return None
    if isinstance(entry, dict):
        if entry.get("provider") != provider:
            return None
        return _oauth_states.pop(state)
    # Legacy tuple compatibility
    if provider != "youtube":
        return None
    acc_id, created = _oauth_states.pop(state)
    return {"account_id": acc_id, "provider": "youtube", "created_at": created, "code_verifier": None}


@app.get("/api/youtube/oauth/start", dependencies=[Depends(verify_token)])
async def youtube_oauth_start(account_id: int):
    """Generate Google OAuth consent URL for YouTube account."""
    account = db.get_account(account_id)
    if not account or account["type"] != "youtube":
        raise HTTPException(400, "Not a YouTube account")
    if not account.get("yt_client_id") or not account.get("yt_client_secret"):
        raise HTTPException(400, "Set Client ID and Client Secret first in account settings")

    _cleanup_oauth_states()
    state = secrets.token_urlsafe(32)
    _oauth_states[state] = {
        "account_id": account_id, "provider": "youtube", "created_at": time.time(), "code_verifier": None,
    }

    params = urlencode({
        "client_id": account["yt_client_id"],
        "redirect_uri": YT_REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(YT_OAUTH_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    })
    return {"url": f"https://accounts.google.com/o/oauth2/v2/auth?{params}"}


@app.get("/api/youtube/oauth/callback")
async def youtube_oauth_callback(code: str = "", state: str = "", error: str = ""):
    """Receive OAuth callback from Google, exchange code for tokens."""
    if error:
        return JSONResponse({"error": error}, status_code=400)
    entry = _pop_oauth_state(state, "youtube")
    if not entry:
        return JSONResponse({"error": "Invalid or expired state parameter. Please start OAuth again."}, status_code=400)

    account_id = entry["account_id"]
    account = db.get_account(account_id)
    if not account:
        return JSONResponse({"error": "Account not found"}, status_code=404)

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token_resp = await client.post("https://oauth2.googleapis.com/token", data={
                "client_id": account["yt_client_id"],
                "client_secret": account["yt_client_secret"],
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": YT_REDIRECT_URI,
            })
        token_data = _safe_json_resp(token_resp)

        if "error" in token_data:
            err = token_data["error"]
            detail = token_data.get("error_description") or (err.get("message") if isinstance(err, dict) else err)
            return JSONResponse({"error": f"Token exchange failed: {detail}"}, status_code=400)

        refresh_token = token_data.get("refresh_token")
        if not refresh_token:
            return JSONResponse({
                "error": "No refresh token received. Make sure 'access_type=offline' and 'prompt=consent' are set."
            }, status_code=400)

        db.update_account(account_id, {"yt_refresh_token": refresh_token})

        access_token = token_data.get("access_token")
        if access_token:
            info = publisher.fetch_yt_channel_info(
                account["yt_client_id"], account["yt_client_secret"], refresh_token
            )
            update_data = {k: v for k, v in info.items() if k != "error"}
            if update_data:
                db.update_account(account_id, update_data)

        sched.reload()
        logger.info(f"YouTube OAuth completed for account {account_id}")
        return _oauth_success_redirect("youtube")

    except Exception as e:
        logger.error(f"YouTube OAuth error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


# ── TikTok OAuth 2.0 PKCE Flow ──────────────────────────────────────

TT_OAUTH_SCOPES = [
    "user.info.basic",
    "user.info.profile",
    "user.info.stats",
    "video.list",
    "video.publish",
    "video.upload",
]


@app.get("/api/tiktok/oauth/start", dependencies=[Depends(verify_token)])
async def tiktok_oauth_start(account_id: int):
    """Generate TikTok OAuth 2.0 PKCE authorization URL."""
    account = db.get_account(account_id)
    if not account or account["type"] != "tiktok":
        raise HTTPException(400, "Not a TikTok account")
    if not account.get("tt_client_key") or not account.get("tt_client_secret"):
        raise HTTPException(400, "Set Client Key and Client Secret first in account settings")

    _cleanup_oauth_states()
    state = secrets.token_urlsafe(32)
    verifier, challenge = _generate_pkce()
    _oauth_states[state] = {
        "account_id": account_id, "provider": "tiktok", "created_at": time.time(), "code_verifier": verifier,
    }
    params = urlencode({
        "client_key": account["tt_client_key"],
        "response_type": "code",
        "scope": ",".join(TT_OAUTH_SCOPES),
        "redirect_uri": TT_REDIRECT_URI,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return {"url": f"https://www.tiktok.com/v2/auth/authorize/?{params}"}


@app.get("/api/tiktok/oauth/callback")
async def tiktok_oauth_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    """Receive OAuth callback from TikTok and exchange authorization code for tokens."""
    if error:
        return JSONResponse({"error": error_description or error}, status_code=400)
    entry = _pop_oauth_state(state, "tiktok")
    if not entry:
        return JSONResponse({"error": "Invalid or expired state parameter. Please start OAuth again."}, status_code=400)

    account_id = entry["account_id"]
    account = db.get_account(account_id)
    if not account:
        return JSONResponse({"error": "Account not found"}, status_code=404)

    try:
        form_data = {
            "client_key": account["tt_client_key"],
            "client_secret": account["tt_client_secret"],
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": TT_REDIRECT_URI,
        }
        if entry.get("code_verifier"):
            form_data["code_verifier"] = entry["code_verifier"]

        async with httpx.AsyncClient(timeout=30) as client:
            token_resp = await client.post(
                f"{publisher.TIKTOK_API_BASE}/oauth/token/",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data=form_data,
            )
        token_data = _safe_json_resp(token_resp)
        access_token = token_data.get("access_token")
        if not access_token:
            detail = token_data.get("error_description") or token_data.get("error") or json.dumps(token_data)
            return JSONResponse({"error": f"TikTok token exchange failed: {detail}"}, status_code=400)

        updates = {"tt_access_token": access_token}
        if token_data.get("refresh_token"):
            updates["tt_refresh_token"] = token_data["refresh_token"]
        if token_data.get("open_id"):
            updates["tt_open_id"] = token_data["open_id"]
        db.update_account(account_id, updates)

        info = publisher.fetch_tt_account_info(access_token)
        profile_updates = {k: v for k, v in info.items() if k != "error"}
        if profile_updates:
            db.update_account(account_id, profile_updates)

        sched.reload()
        logger.info(f"TikTok OAuth completed for account {account_id}")
        return _oauth_success_redirect("tiktok")
    except Exception as e:
        logger.error(f"TikTok OAuth error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


# ── LinkedIn OAuth 2.0 Flow ─────────────────────────────────────────

LI_OAUTH_SCOPES_PERSONAL = ["openid", "profile", "w_member_social"]
LI_OAUTH_SCOPES_ORG = ["openid", "profile", "w_member_social", "r_organization_social", "w_organization_social"]


@app.get("/api/linkedin/oauth/start", dependencies=[Depends(verify_token)])
async def linkedin_oauth_start(account_id: int, include_org: bool = False):
    """Generate LinkedIn OAuth 2.0 authorization URL."""
    account = db.get_account(account_id)
    if not account or account["type"] != "linkedin":
        raise HTTPException(400, "Not a LinkedIn account")
    if not account.get("li_client_id") or not account.get("li_client_secret"):
        raise HTTPException(400, "Set Client ID and Client Secret first in account settings")

    _cleanup_oauth_states()
    state = secrets.token_urlsafe(32)
    _oauth_states[state] = {
        "account_id": account_id, "provider": "linkedin", "created_at": time.time(), "code_verifier": None,
    }
    scopes = LI_OAUTH_SCOPES_ORG if (include_org or account.get("li_organization_urn")) else LI_OAUTH_SCOPES_PERSONAL
    params = urlencode({
        "response_type": "code",
        "client_id": account["li_client_id"],
        "redirect_uri": LI_REDIRECT_URI,
        "state": state,
        "scope": " ".join(scopes),
    })
    return {"url": f"https://www.linkedin.com/oauth/v2/authorization?{params}"}


@app.get("/api/linkedin/oauth/callback")
async def linkedin_oauth_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    """Receive OAuth callback from LinkedIn and exchange code for tokens."""
    if error:
        return JSONResponse({"error": error_description or error}, status_code=400)
    entry = _pop_oauth_state(state, "linkedin")
    if not entry:
        return JSONResponse({"error": "Invalid or expired state parameter. Please start OAuth again."}, status_code=400)

    account_id = entry["account_id"]
    account = db.get_account(account_id)
    if not account:
        return JSONResponse({"error": "Account not found"}, status_code=404)

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token_resp = await client.post("https://www.linkedin.com/oauth/v2/accessToken", data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": LI_REDIRECT_URI,
                "client_id": account["li_client_id"],
                "client_secret": account["li_client_secret"],
            })
        token_data = _safe_json_resp(token_resp)
        access_token = token_data.get("access_token")
        if not access_token:
            detail = token_data.get("error_description") or token_data.get("error") or json.dumps(token_data)
            return JSONResponse({"error": f"LinkedIn token exchange failed: {detail}"}, status_code=400)

        updates = {"li_access_token": access_token}
        if token_data.get("refresh_token"):
            updates["li_refresh_token"] = token_data["refresh_token"]
        db.update_account(account_id, updates)

        info = publisher.fetch_li_account_info(access_token)
        profile_updates = {k: v for k, v in info.items() if k != "error"}
        if profile_updates:
            db.update_account(account_id, profile_updates)

        sched.reload()
        logger.info(f"LinkedIn OAuth completed for account {account_id}")
        return _oauth_success_redirect("linkedin")
    except Exception as e:
        logger.error(f"LinkedIn OAuth error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


# ── X (Twitter) OAuth 2.0 PKCE Flow ─────────────────────────────────

X_OAUTH_SCOPES = ["tweet.read", "tweet.write", "users.read", "media.write", "offline.access"]


@app.get("/api/x/oauth/start", dependencies=[Depends(verify_token)])
async def x_oauth_start(account_id: int):
    """Generate X OAuth 2.0 PKCE authorization URL."""
    account = db.get_account(account_id)
    if not account or account["type"] != "x":
        raise HTTPException(400, "Not an X account")
    if not account.get("x_client_id"):
        raise HTTPException(400, "Set Client ID first in account settings")

    _cleanup_oauth_states()
    state = secrets.token_urlsafe(32)
    verifier, challenge = _generate_pkce()
    _oauth_states[state] = {
        "account_id": account_id, "provider": "x", "created_at": time.time(), "code_verifier": verifier,
    }
    params = urlencode({
        "response_type": "code",
        "client_id": account["x_client_id"],
        "redirect_uri": X_REDIRECT_URI,
        "scope": " ".join(X_OAUTH_SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return {"url": f"https://x.com/i/oauth2/authorize?{params}"}


@app.get("/api/x/oauth/callback")
async def x_oauth_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    """Receive OAuth callback from X and exchange PKCE code for tokens."""
    if error:
        return JSONResponse({"error": error_description or error}, status_code=400)
    entry = _pop_oauth_state(state, "x")
    if not entry:
        return JSONResponse({"error": "Invalid or expired state parameter. Please start OAuth again."}, status_code=400)

    account_id = entry["account_id"]
    account = db.get_account(account_id)
    if not account:
        return JSONResponse({"error": "Account not found"}, status_code=404)

    try:
        auth = (account["x_client_id"], account["x_client_secret"]) if account.get("x_client_secret") else None
        async with httpx.AsyncClient(timeout=30) as client:
            token_resp = await client.post(
                f"{publisher.X_API_BASE}/oauth2/token",
                auth=auth,
                data={
                    "code": code,
                    "grant_type": "authorization_code",
                    "client_id": account["x_client_id"],
                    "redirect_uri": X_REDIRECT_URI,
                    "code_verifier": entry.get("code_verifier") or "",
                },
            )
        token_data = _safe_json_resp(token_resp)
        access_token = token_data.get("access_token")
        if not access_token:
            detail = token_data.get("error_description") or token_data.get("error") or json.dumps(token_data)
            return JSONResponse({"error": f"X token exchange failed: {detail}"}, status_code=400)

        updates = {"x_access_token": access_token}
        if token_data.get("refresh_token"):
            updates["x_refresh_token"] = token_data["refresh_token"]
        db.update_account(account_id, updates)

        info = publisher.fetch_x_account_info(access_token)
        profile_updates = {k: v for k, v in info.items() if k != "error"}
        if profile_updates:
            db.update_account(account_id, profile_updates)

        sched.reload()
        logger.info(f"X OAuth completed for account {account_id}")
        return _oauth_success_redirect("x")
    except Exception as e:
        logger.error(f"X OAuth error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


# ── Sync Published Videos from APIs ────────────────────────────────

@app.post("/api/accounts/{account_id}/sync-published", dependencies=[Depends(verify_token)])
async def sync_published_videos(account_id: int):
    """Fetch published videos from platform API and store them in the database."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    if account["type"] == "youtube":
        return await _sync_youtube_published(account)
    if account["type"] == "instagram_facebook":
        return await _sync_ig_published(account)
    if account["type"] == "tiktok":
        return await _sync_tiktok_published(account)
    if account["type"] == "linkedin":
        return await _sync_linkedin_published(account)
    if account["type"] == "x":
        return await _sync_x_published(account)
    raise HTTPException(400, "Unsupported account type")


async def _sync_tiktok_published(account: dict) -> dict:
    """Fetch published videos from TikTok Display API v2."""
    token, new_acc, new_ref = publisher._resolve_tt_token(
        account.get("tt_access_token"), account.get("tt_client_key"),
        account.get("tt_client_secret"), account.get("tt_refresh_token"),
    )
    if not token:
        raise HTTPException(400, "TikTok access token unavailable. Re-authorize via OAuth.")
    if new_acc or new_ref:
        db.update_account(account["id"], {
            **({"tt_access_token": new_acc} if new_acc else {}),
            **({"tt_refresh_token": new_ref} if new_ref else {}),
        })

    synced = 0
    all_videos = []
    errors = []
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            cursor = None
            for _ in range(5):
                payload = {"max_count": 20}
                if cursor is not None:
                    payload["cursor"] = cursor
                resp = await client.post(
                    f"{publisher.TIKTOK_API_BASE}/video/list/",
                    params={"fields": "id,title,video_description,create_time,share_url,duration"},
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json=payload,
                )
                data = _safe_json_resp(resp)
                err = data.get("error") or {}
                if isinstance(err, dict) and err.get("code") not in (None, "", "ok"):
                    errors.append(f"TikTok: {err.get('message') or json.dumps(err)}")
                    break
                body = data.get("data") or {}
                all_videos.extend(body.get("videos", []))
                if not body.get("has_more"):
                    break
                cursor = body.get("cursor")

        existing = db.get_videos(account["id"])
        existing_tt_ids = {v.get("tt_video_id") for v in existing if v.get("tt_video_id")}
        for vid in all_videos:
            vid_id = str(vid.get("id") or "")
            if not vid_id or vid_id in existing_tt_ids:
                continue
            caption = vid.get("video_description") or vid.get("title") or ""
            created_ts = vid.get("create_time")
            pub_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(created_ts))) if created_ts else ""
            db.add_video({
                "account_id": account["id"],
                "filename": f"tt_{vid_id}.mp4",
                "original_filename": (vid.get("title") or caption)[:60] or vid_id,
                "title": (vid.get("title") or caption)[:100],
                "caption": caption,
                "video_type": "video",
                "duration": vid.get("duration"),
                "status": "published",
                "tt_video_id": vid_id,
                "tt_url": vid.get("share_url") or "",
                "published_at": pub_at,
            })
            synced += 1
    except Exception as e:
        logger.error(f"TikTok sync error: {e}")
        errors.append(str(e))
    return {"synced": synced, "total_on_platform": len(all_videos), "errors": errors}


async def _sync_linkedin_published(account: dict) -> dict:
    """Fetch published posts from LinkedIn REST Posts API."""
    token, new_acc, new_ref = publisher._resolve_li_token(
        account.get("li_access_token"), account.get("li_client_id"),
        account.get("li_client_secret"), account.get("li_refresh_token"),
    )
    author_urn = account.get("li_organization_urn") or account.get("li_person_urn")
    if not token or not author_urn:
        raise HTTPException(400, "LinkedIn access token or author URN missing. Re-authorize via OAuth.")
    if new_acc or new_ref:
        db.update_account(account["id"], {
            **({"li_access_token": new_acc} if new_acc else {}),
            **({"li_refresh_token": new_ref} if new_ref else {}),
        })

    synced = 0
    elements = []
    errors = []
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                f"{publisher.LINKEDIN_API_BASE}/rest/posts",
                params={"author": author_urn, "q": "author", "count": 50},
                headers=publisher._li_headers(token),
            )
            data = _safe_json_resp(resp)
            if resp.status_code >= 400:
                errors.append(f"LinkedIn: {data.get('message') or json.dumps(data)}")
            else:
                elements = data.get("elements", [])

        existing = db.get_videos(account["id"])
        existing_urns = {v.get("li_post_urn") for v in existing if v.get("li_post_urn")}
        for post in elements:
            post_urn = post.get("id") or ""
            if not post_urn or post_urn in existing_urns:
                continue
            commentary = post.get("commentary") or ""
            media_id = ((post.get("content") or {}).get("media") or {}).get("id") or ""
            created_ms = post.get("publishedAt") or post.get("createdAt")
            pub_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(created_ms) / 1000)) if created_ms else ""
            safe_id = quote(post_urn, safe="")
            db.add_video({
                "account_id": account["id"],
                "filename": f"li_{safe_id[:40]}.mp4",
                "original_filename": commentary[:60] or post_urn,
                "title": commentary[:100] or post_urn,
                "caption": commentary,
                "video_type": "video",
                "status": "published",
                "li_video_urn": media_id or None,
                "li_post_urn": post_urn,
                "li_url": f"https://www.linkedin.com/feed/update/{post_urn}/",
                "published_at": pub_at,
            })
            synced += 1
    except Exception as e:
        logger.error(f"LinkedIn sync error: {e}")
        errors.append(str(e))
    return {"synced": synced, "total_on_platform": len(elements), "errors": errors}


async def _sync_x_published(account: dict) -> dict:
    """Fetch published posts from X API v2."""
    token, new_acc, new_ref = publisher._resolve_x_token(
        account.get("x_access_token"), account.get("x_client_id"),
        account.get("x_client_secret"), account.get("x_refresh_token"),
    )
    x_user_id = account.get("x_user_id")
    if not token or not x_user_id:
        raise HTTPException(400, "X access token or User ID missing. Re-authorize via OAuth.")
    if new_acc or new_ref:
        db.update_account(account["id"], {
            **({"x_access_token": new_acc} if new_acc else {}),
            **({"x_refresh_token": new_ref} if new_ref else {}),
        })

    synced = 0
    tweets = []
    errors = []
    username = account.get("x_username") or ""
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                f"{publisher.X_API_BASE}/users/{x_user_id}/tweets",
                params={"max_results": 50, "tweet.fields": "created_at,attachments"},
                headers={"Authorization": f"Bearer {token}"},
            )
            data = _safe_json_resp(resp)
            if resp.status_code >= 400:
                errors.append(f"X: {data.get('detail') or json.dumps(data)}")
            else:
                tweets = data.get("data", [])

        existing = db.get_videos(account["id"])
        existing_ids = {v.get("x_tweet_id") for v in existing if v.get("x_tweet_id")}
        for tw in tweets:
            tw_id = str(tw.get("id") or "")
            if not tw_id or tw_id in existing_ids:
                continue
            text = tw.get("text") or ""
            url = f"https://x.com/{username}/status/{tw_id}" if username else f"https://x.com/i/web/status/{tw_id}"
            db.add_video({
                "account_id": account["id"],
                "filename": f"x_{tw_id}.mp4",
                "original_filename": text[:60] or tw_id,
                "title": text[:100] or tw_id,
                "caption": text,
                "video_type": "video",
                "status": "published",
                "x_tweet_id": tw_id,
                "x_url": url,
                "published_at": tw.get("created_at") or "",
            })
            synced += 1
    except Exception as e:
        logger.error(f"X sync error: {e}")
        errors.append(str(e))
    return {"synced": synced, "total_on_platform": len(tweets), "errors": errors}


async def _sync_youtube_published(account: dict) -> dict:
    """Fetch published videos from YouTube API."""
    synced = 0
    all_videos = []
    errors = []

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token_resp = await client.post("https://oauth2.googleapis.com/token", data={
                "client_id": account.get("yt_client_id") or "",
                "client_secret": account.get("yt_client_secret") or "",
                "refresh_token": account.get("yt_refresh_token") or "",
                "grant_type": "refresh_token",
            })
            token_data = _safe_json_resp(token_resp)
            access_token = token_data.get("access_token")
            if not access_token:
                raise HTTPException(400, "YouTube token refresh failed. Re-authorize via OAuth.")

            headers = {"Authorization": f"Bearer {access_token}"}

            ch_resp = await client.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"part": "contentDetails,statistics,snippet", "mine": "true"},
                headers=headers,
            )
            ch_data = _safe_json_resp(ch_resp)
            if not ch_data.get("items"):
                raise HTTPException(400, "Could not fetch channel info")

            channel = ch_data["items"][0]
            uploads_id = channel["contentDetails"]["relatedPlaylists"]["uploads"]

            snippet = channel.get("snippet", {})
            stats = channel.get("statistics", {})
            db.update_account(account["id"], {
                "yt_channel_id": channel["id"],
                "yt_channel_name": snippet.get("title", ""),
                "yt_channel_pic": snippet.get("thumbnails", {}).get("default", {}).get("url", ""),
                "yt_subscribers": int(stats.get("subscriberCount", 0)),
                "yt_video_count": int(stats.get("videoCount", 0)),
            })

            page_token = None
            for _ in range(4):  # max 4 pages = 200 videos
                params = {
                    "part": "snippet,contentDetails",
                    "playlistId": uploads_id,
                    "maxResults": 50,
                }
                if page_token:
                    params["pageToken"] = page_token

                pl_resp = await client.get(
                    "https://www.googleapis.com/youtube/v3/playlistItems",
                    params=params, headers=headers,
                )
                pl_data = _safe_json_resp(pl_resp)
                if "error" in pl_data:
                    errors.append(f"YT: {pl_data['error']}")
                    break
                all_videos.extend(pl_data.get("items", []))
                page_token = pl_data.get("nextPageToken")
                if not page_token:
                    break

            video_ids = [v["snippet"]["resourceId"]["videoId"] for v in all_videos]
            video_stats = {}
            for i in range(0, len(video_ids), 50):
                batch = video_ids[i:i + 50]
                vs_resp = await client.get(
                    "https://www.googleapis.com/youtube/v3/videos",
                    params={"part": "statistics,status", "id": ",".join(batch)},
                    headers=headers,
                )
                for item in _safe_json_resp(vs_resp).get("items", []):
                    video_stats[item["id"]] = item

            existing = db.get_videos(account["id"])
            existing_yt_ids = {v.get("yt_video_id") for v in existing if v.get("yt_video_id")}

            for item in all_videos:
                snippet = item["snippet"]
                vid_id = snippet["resourceId"]["videoId"]

                if vid_id in existing_yt_ids:
                    continue

                stats_item = video_stats.get(vid_id, {})
                video_status = stats_item.get("status", {})

                video_data = {
                    "account_id": account["id"],
                    "filename": f"yt_{vid_id}.mp4",
                    "original_filename": snippet.get("title", vid_id),
                    "title": snippet.get("title", ""),
                    "caption": "",
                    "video_type": "video",
                    "yt_title": snippet.get("title", ""),
                    "yt_description": snippet.get("description", ""),
                    "yt_tags": [],
                    "yt_category": "22",
                    "yt_privacy": video_status.get("privacyStatus", "public"),
                    "status": "published",
                    "yt_video_id": vid_id,
                    "yt_url": f"https://www.youtube.com/watch?v={vid_id}",
                }

                pub_date = snippet.get("publishedAt", "")
                if pub_date:
                    video_data["published_at"] = pub_date

                db.add_video(video_data)
                synced += 1

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"YouTube sync error: {e}")
        errors.append(str(e))

    return {"synced": synced, "total_on_platform": len(all_videos), "errors": errors}


async def _sync_ig_published(account: dict) -> dict:
    """Fetch published posts from Instagram and Facebook APIs."""
    token = account.get("fb_access_token")
    if not token:
        raise HTTPException(400, "Account missing API token")

    ig_user_id = account.get("ig_user_id")
    fb_page_id = account.get("fb_page_id")

    synced = 0
    total = 0
    errors = []

    async with httpx.AsyncClient(timeout=30) as client:
        # ── Sync Instagram posts ────────────────────────────────
        if ig_user_id:
            try:
                all_media = []
                url = f"{publisher.GRAPH_API_BASE}/{ig_user_id}/media"
                params = {
                    "access_token": token,
                    "fields": "id,caption,media_type,media_url,permalink,timestamp,thumbnail_url",
                    "limit": 50,
                }

                for _ in range(4):  # max 200 posts
                    resp = await client.get(url, params=params)
                    data = _safe_json_resp(resp)
                    if "error" in data:
                        err = data["error"]
                        errors.append(f"IG: {err.get('message', '') if isinstance(err, dict) else err}")
                        break
                    all_media.extend(data.get("data", []))
                    after = data.get("paging", {}).get("cursors", {}).get("after")
                    if not after:
                        break
                    params["after"] = after

                total += len(all_media)

                existing = db.get_videos(account["id"])
                existing_ig_ids = {v.get("ig_media_id") for v in existing if v.get("ig_media_id")}

                for media in all_media:
                    if media["id"] in existing_ig_ids:
                        continue
                    if media.get("media_type") not in ("VIDEO", "REELS"):
                        continue
                    db.add_video({
                        "account_id": account["id"],
                        "filename": f"ig_{media['id']}.mp4",
                        "original_filename": (media.get("caption") or "")[:60],
                        "title": (media.get("caption") or "")[:100],
                        "caption": media.get("caption") or "",
                        "video_type": "reel",
                        "status": "published",
                        "ig_media_id": media["id"],
                        "ig_permalink": media.get("permalink", ""),
                        "published_at": media.get("timestamp", ""),
                    })
                    synced += 1
            except Exception as e:
                logger.error(f"IG sync error: {e}")
                errors.append(f"IG: {e}")

        # ── Sync Facebook Page videos ───────────────────────────
        if fb_page_id:
            try:
                pt_resp = await client.get(
                    f"{publisher.GRAPH_API_BASE}/{fb_page_id}",
                    params={"access_token": token, "fields": "access_token"},
                )
                page_token = _safe_json_resp(pt_resp).get("access_token") or token

                all_fb = []
                url = f"{publisher.GRAPH_API_BASE}/{fb_page_id}/videos"
                params = {
                    "access_token": page_token,
                    "fields": "id,title,description,permalink_url,created_time,length,views,source",
                    "limit": 50,
                }

                for _ in range(4):
                    resp = await client.get(url, params=params)
                    data = _safe_json_resp(resp)
                    if "error" in data:
                        err = data["error"]
                        errors.append(f"FB: {err.get('message', '') if isinstance(err, dict) else err}")
                        break
                    all_fb.extend(data.get("data", []))
                    after = data.get("paging", {}).get("cursors", {}).get("after")
                    if not after:
                        break
                    params["after"] = after

                total += len(all_fb)

                existing = db.get_videos(account["id"])
                existing_fb_ids = {v.get("fb_video_id") for v in existing if v.get("fb_video_id")}

                for vid in all_fb:
                    if vid["id"] in existing_fb_ids:
                        continue
                    db.add_video({
                        "account_id": account["id"],
                        "filename": f"fb_{vid['id']}.mp4",
                        "original_filename": (vid.get("title") or vid.get("description") or "")[:60],
                        "title": vid.get("title") or "",
                        "caption": vid.get("description") or "",
                        "video_type": "reel",
                        "status": "published",
                        "fb_video_id": vid["id"],
                        "fb_permalink": vid.get("permalink_url", ""),
                        "published_at": vid.get("created_time", ""),
                    })
                    synced += 1
            except Exception as e:
                logger.error(f"FB sync error: {e}")
                errors.append(f"FB: {e}")

    return {"synced": synced, "total_on_platform": total, "errors": errors}


# ── Dashboard Stats ─────────────────────────────────────────────────

@app.get("/api/stats", dependencies=[Depends(verify_token)])
async def global_stats():
    stats = db.get_global_stats()
    stats["scheduler_jobs"] = len(sched.get_active_jobs())
    return stats


@app.get("/api/logs", dependencies=[Depends(verify_token)])
async def get_logs(account_id: Optional[int] = None, limit: int = 50):
    return db.get_publish_logs(account_id=account_id, limit=min(max(1, limit), 500))


# ── Films ─────────────────────────────────────────────────────────────

@app.get("/api/films/schedule", dependencies=[Depends(verify_token)])
async def get_film_schedule():
    schedule = db.get_film_schedule()
    if not schedule:
        return {
            "fb_account_id": None, "fb_publish_time": "12:00",
            "fb_day_of_week": "*", "fb_enabled": False, "fb_start_date": None,
            "yt_account_id": None, "yt_publish_time": "18:00",
            "yt_day_of_week": "*", "yt_enabled": False, "yt_start_date": None,
        }
    return schedule


@app.put("/api/films/schedule", dependencies=[Depends(verify_token)])
async def update_film_schedule(data: FilmScheduleUpdate):
    return db.update_film_schedule(data.model_dump())


@app.get("/api/films/schedule/fb", dependencies=[Depends(verify_token)])
async def get_film_schedules_fb():
    schedules = db.get_film_schedules_fb()
    accs = {a["id"]: a["name"] for a in db.get_accounts() if a["type"] == "instagram_facebook"}
    return [{"account_name": accs.get(s["account_id"], ""), **s} for s in schedules]


@app.put("/api/films/schedule/fb/{account_id}", dependencies=[Depends(verify_token)])
async def update_film_schedule_fb(account_id: int, data: FilmScheduleFBUpdate):
    acc = db.get_account(account_id)
    if not acc or acc["type"] != "instagram_facebook":
        raise HTTPException(404, "FB account not found")
    return db.update_film_schedule_fb(account_id, data.model_dump())


@app.get("/api/films/stats", dependencies=[Depends(verify_token)])
async def film_stats():
    return db.get_film_stats()


@app.get("/api/films/for-select", dependencies=[Depends(verify_token)])
async def films_for_select():
    """Lightweight list of films for use in dropdowns."""
    films = db.get_films()
    return [{
        "id": f["id"],
        "title": f.get("title") or f.get("video_filename") or f"Film {f['id']}",
        "fb_permalink": f.get("fb_permalink") or "",
        "fb_status": f.get("fb_status"),
        "topic_prefixes": f.get("topic_prefixes") or "",
    } for f in films]


@app.get("/api/films", dependencies=[Depends(verify_token)])
async def list_films(status: Optional[str] = None, fb_account_id: Optional[int] = None):
    films = db.get_films(status=status, fb_account_id=fb_account_id)
    accs = {a["id"]: a["name"] for a in db.get_accounts()}
    for f in films:
        f["fb_account_name"] = accs.get(f.get("fb_account_id"), "")
        f["yt_account_name"] = accs.get(f.get("yt_account_id"), "")
        f["ready_fb"] = db.film_is_ready_fb(f)
        f["ready_yt"] = db.film_is_ready_yt(f)
    return films


@app.post("/api/films/upload", dependencies=[Depends(verify_token)])
async def upload_film(
    video: UploadFile = File(...),
    thumbnail: Optional[UploadFile] = File(None),
    subtitle: Optional[UploadFile] = File(None),
    title: str = Form(""),
    fb_description: str = Form(""),
    yt_description: str = Form(""),
    yt_tags: str = Form(""),
    yt_category: str = Form("22"),
    yt_privacy: str = Form("public"),
    fb_account_id: Optional[int] = Form(None),
    fb_publish_date: Optional[str] = Form(None),
    yt_account_id: Optional[int] = Form(None),
    yt_publish_date: Optional[str] = Form(None),
):
    """Upload a film with optional thumbnail and SRT subtitles (streamed to disk to avoid OOM)."""
    video_orig = video.filename or ""
    ext = os.path.splitext(video_orig)[1].lower()
    if ext not in VALID_VIDEO_EXTS:
        raise HTTPException(400, "Invalid video format")

    if yt_privacy not in ("public", "unlisted", "private"):
        raise HTTPException(400, "Invalid yt_privacy. Supported: public, unlisted, private")

    thumb_ext = ""
    if thumbnail and thumbnail.filename:
        thumb_ext = os.path.splitext(thumbnail.filename)[1].lower()
        if thumb_ext not in VALID_THUMB_EXTS:
            raise HTTPException(400, "Invalid thumbnail format. Supported: jpg, jpeg, png, webp")

    sub_ext = ""
    if subtitle and subtitle.filename:
        sub_ext = os.path.splitext(subtitle.filename)[1].lower()
        if sub_ext not in VALID_SUBTITLE_EXTS:
            raise HTTPException(400, "Invalid subtitle format. Supported: srt, vtt")

    tags_list = [t.strip() for t in yt_tags.split(",") if t.strip()] if yt_tags else []
    film_data = {
        "video_filename": "",
        "original_filename": video_orig,
        "title": title or os.path.splitext(os.path.basename(video_orig))[0],
        "fb_description": fb_description,
        "yt_description": yt_description,
        "yt_tags": tags_list,
        "yt_category": yt_category,
        "yt_privacy": yt_privacy,
        "fb_account_id": fb_account_id if fb_account_id and fb_account_id > 0 else None,
        "fb_publish_date": fb_publish_date if fb_publish_date else None,
        "yt_account_id": yt_account_id if yt_account_id and yt_account_id > 0 else None,
        "yt_publish_date": yt_publish_date if yt_publish_date else None,
    }
    film = db.add_film(film_data)
    film_id = film["id"]
    film_dir = os.path.join(FILMS_DIR, str(film_id))
    os.makedirs(film_dir, exist_ok=True)

    try:
        video_filename = f"video{ext}"
        video_path = _safe_join_within(film_dir, video_filename)
        file_size = await _save_upload_stream(video, video_path, MAX_FILM_UPLOAD_SIZE, label="Film video")

        update = {
            "video_filename": video_filename,
            "file_size": file_size,
        }

        # Detect duration via ffprobe
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", video_path],
                capture_output=True, text=True, timeout=30
            )
            if probe.returncode == 0 and probe.stdout.strip():
                update["duration"] = float(probe.stdout.strip())
        except Exception:
            pass

        if thumbnail and thumbnail.filename:
            thumb_filename = f"thumbnail{thumb_ext}"
            thumb_path = _safe_join_within(film_dir, thumb_filename)
            await _save_upload_stream(thumbnail, thumb_path, MAX_THUMBNAIL_SIZE, label="Thumbnail")
            update["thumbnail_filename"] = thumb_filename

        if subtitle and subtitle.filename:
            sub_filename = f"subtitles{sub_ext}"
            sub_path = _safe_join_within(film_dir, sub_filename)
            await _save_upload_stream(subtitle, sub_path, MAX_SUBTITLE_SIZE, label="Subtitle")
            update["subtitle_filename"] = sub_filename

        if not update.get("yt_account_id") and not film_data.get("yt_account_id") and not film_data.get("yt_publish_date"):
            _, yt_acct = db.get_next_film_slot("yt")
            if yt_acct:
                update["yt_account_id"] = yt_acct

        db.update_film(film_id, update)
        return db.auto_assign_film_slots(film_id)
    except Exception:
        # Roll back partial directory and DB row if upload/validation fails
        db.delete_film(film_id)
        if os.path.exists(film_dir):
            shutil.rmtree(film_dir, ignore_errors=True)
        raise


@app.get("/api/films/{film_id}", dependencies=[Depends(verify_token)])
async def get_film(film_id: int):
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    accs = {a["id"]: a["name"] for a in db.get_accounts()}
    film["fb_account_name"] = accs.get(film.get("fb_account_id"), "")
    film["yt_account_name"] = accs.get(film.get("yt_account_id"), "")
    return film


@app.put("/api/films/{film_id}", dependencies=[Depends(verify_token)])
async def update_film(film_id: int, data: FilmUpdate):
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    update_data = data.model_dump(exclude_unset=True)
    if update_data.get("fb_publish_date"):
        fb_acc = update_data.get("fb_account_id", film.get("fb_account_id"))
        if fb_acc and film.get("fb_status") in ("draft", "failed"):
            update_data.setdefault("fb_status", "scheduled")
    if update_data.get("yt_publish_date"):
        yt_acc = update_data.get("yt_account_id", film.get("yt_account_id"))
        if yt_acc and film.get("yt_status") in ("draft", "failed"):
            update_data.setdefault("yt_status", "scheduled")
    db.update_film(film_id, update_data)
    return db.auto_assign_film_slots(film_id)


@app.delete("/api/films/{film_id}", dependencies=[Depends(verify_token)])
async def delete_film(film_id: int):
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    film_dir = os.path.join(FILMS_DIR, str(film_id))
    if os.path.exists(film_dir):
        shutil.rmtree(film_dir)
    db.delete_film(film_id)
    return {"ok": True}


@app.post("/api/films/{film_id}/publish/{platform}", dependencies=[Depends(verify_token)])
async def publish_film_now(film_id: int, platform: str):
    """Trigger immediate publish of a film to a platform."""
    if platform not in ("fb", "yt"):
        raise HTTPException(400, "Platform must be 'fb' or 'yt'")
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    account_id = film.get(f"{platform}_account_id")
    if not account_id:
        raise HTTPException(400, f"No {platform} account assigned")
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(400, "Account not found")

    now_tz = datetime.now(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %H:%M")
    db.update_film(film_id, {
        f"{platform}_status": "scheduled",
        f"{platform}_publish_date": now_tz,
    })
    return {"ok": True, "message": f"Film queued for immediate {platform} publish"}


# ── Reel <-> Film linking + AI comment generation ──────────────────

@app.get("/api/films/{film_id}/linked-reels", dependencies=[Depends(verify_token)])
async def list_linked_reels(film_id: int):
    return db.get_videos_linked_to_film(film_id)


@app.post("/api/films/{film_id}/auto-link-reels", dependencies=[Depends(verify_token)])
async def auto_link_reels(film_id: int):
    """Link all queued reels matching the film's topic_prefixes (only unlinked ones)."""
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    if not (film.get("topic_prefixes") or "").strip():
        raise HTTPException(400, "Film has no topic_prefixes set")
    count = db.link_queued_reels_to_film(film_id, only_unlinked=True)
    return {"ok": True, "linked": count}


@app.post("/api/films/{film_id}/generate-comments", dependencies=[Depends(verify_token)])
def generate_film_comments_bulk(film_id: int, regenerate: bool = False):
    """For all queued reels linked to this film, generate AI FB comments (runs in threadpool)."""
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    if not (film.get("fb_permalink") or "").strip():
        raise HTTPException(400, "Film has no fb_permalink yet — publish to FB first or set it manually")

    ai = db.get_ai_settings()
    if not ai:
        raise HTTPException(400, "AI provider not configured")

    reels = [v for v in db.get_videos_linked_to_film(film_id) if v.get("status") == "queued"]
    generated, skipped, failed = 0, 0, []
    for v in reels:
        if not regenerate and (v.get("fb_comment_text") or "").strip():
            skipped += 1
            continue
        try:
            text = ai_client.generate_film_comment(
                provider=ai["provider"], api_key=ai["api_key"], model=ai["model_name"],
                reel_title=v.get("title") or "",
                reel_caption=v.get("caption") or "",
                film_title=film.get("title") or "",
                film_description=film.get("fb_description") or "",
                film_url=film.get("fb_permalink") or "",
                custom_template=film.get("fb_comment_template") or "",
            )
            db.update_video(v["id"], {"fb_comment_text": text})
            generated += 1
        except Exception as e:
            failed.append({"video_id": v["id"], "error": str(e)})
    return {"ok": True, "generated": generated, "skipped": skipped, "failed": failed,
            "total_linked": len(reels)}


@app.post("/api/videos/{video_id}/generate-film-comment", dependencies=[Depends(verify_token)])
def generate_film_comment_one(video_id: int):
    """Generate an AI FB comment for a single reel (must have source_film_id set)."""
    video = db.get_video(video_id)
    if not video:
        raise HTTPException(404, "Video not found")
    if not video.get("source_film_id"):
        raise HTTPException(400, "Video has no source_film_id set")
    film = db.get_film(video["source_film_id"])
    if not film:
        raise HTTPException(400, "Source film not found")
    if not (film.get("fb_permalink") or "").strip():
        raise HTTPException(400, "Source film has no fb_permalink yet")

    ai = db.get_ai_settings()
    if not ai:
        raise HTTPException(400, "AI provider not configured")

    text = ai_client.generate_film_comment(
        provider=ai["provider"], api_key=ai["api_key"], model=ai["model_name"],
        reel_title=video.get("title") or "",
        reel_caption=video.get("caption") or "",
        film_title=film.get("title") or "",
        film_description=film.get("fb_description") or "",
        film_url=film.get("fb_permalink") or "",
        custom_template=film.get("fb_comment_template") or "",
    )
    db.update_video(video_id, {"fb_comment_text": text})
    return {"ok": True, "fb_comment_text": text}


@app.post("/api/films/{film_id}/upload-file", dependencies=[Depends(verify_token)])
async def upload_film_file(
    film_id: int,
    thumbnail: Optional[UploadFile] = File(None),
    subtitle: Optional[UploadFile] = File(None),
):
    """Upload or replace thumbnail/subtitle for an existing film and auto-assign slots if ready."""
    film = db.get_film(film_id)
    if not film:
        raise HTTPException(404, "Film not found")
    film_dir = os.path.join(FILMS_DIR, str(film_id))
    os.makedirs(film_dir, exist_ok=True)
    update = {}

    if thumbnail and thumbnail.filename:
        thumb_ext = os.path.splitext(thumbnail.filename)[1].lower()
        if thumb_ext not in VALID_THUMB_EXTS:
            raise HTTPException(400, "Invalid thumbnail format. Supported: jpg, jpeg, png, webp")
        thumb_filename = f"thumbnail{thumb_ext}"
        thumb_path = _safe_join_within(film_dir, thumb_filename)
        await _save_upload_stream(thumbnail, thumb_path, MAX_THUMBNAIL_SIZE, label="Thumbnail")
        update["thumbnail_filename"] = thumb_filename

    if subtitle and subtitle.filename:
        sub_ext = os.path.splitext(subtitle.filename)[1].lower()
        if sub_ext not in VALID_SUBTITLE_EXTS:
            raise HTTPException(400, "Invalid subtitle format. Supported: srt, vtt")
        sub_filename = f"subtitles{sub_ext}"
        sub_path = _safe_join_within(film_dir, sub_filename)
        await _save_upload_stream(subtitle, sub_path, MAX_SUBTITLE_SIZE, label="Subtitle")
        update["subtitle_filename"] = sub_filename

    if update:
        db.update_film(film_id, update)
        return db.auto_assign_film_slots(film_id)
    return film


@app.get("/api/film-file/{film_id}/{filename}")
async def serve_film_file(film_id: int, filename: str, request: Request):
    """Serve film files (video, thumbnail, srt)."""
    _verify_media_token(request)

    safe_filename = os.path.basename(filename)
    if not safe_filename or safe_filename in (".", ".."):
        raise HTTPException(400, "Invalid path")

    film_dir = _safe_join_within(FILMS_DIR, str(film_id))
    real_path = _safe_join_within(film_dir, safe_filename)
    if not os.path.isfile(real_path):
        raise HTTPException(404, "File not found")

    ext = os.path.splitext(safe_filename)[1].lower()
    return FileResponse(real_path, media_type=MEDIA_TYPES.get(ext, "application/octet-stream"))


# ── Video Streaming ──────────────────────────────────────────────────

@app.get("/api/video-file/{account_id}/{subdir}/{filename}")
async def serve_video(account_id: int, subdir: str, filename: str, request: Request):
    """Serve video files. Accepts token in query param or Authorization header."""
    _verify_media_token(request)

    if subdir not in ("queue", "archive"):
        raise HTTPException(400, "Invalid directory")

    safe_filename = os.path.basename(filename)
    if not safe_filename or safe_filename in (".", ".."):
        raise HTTPException(400, "Invalid path")

    subdir_path = _safe_join_within(UPLOAD_DIR, str(account_id), subdir)
    real_path = _safe_join_within(subdir_path, safe_filename)
    if not os.path.isfile(real_path):
        raise HTTPException(404, "File not found")

    ext = os.path.splitext(safe_filename)[1].lower()
    return FileResponse(real_path, media_type=MEDIA_TYPES.get(ext, "video/mp4"))


# ── Comments Endpoints ──────────────────────────────────────────────

@app.get("/api/accounts/{account_id}/comments", dependencies=[Depends(verify_token)])
async def list_comments(account_id: int, filter: str = "all", platform: str = None,
                        video_id: str = None, sort: str = "newest",
                        limit: int = 200, offset: int = 0):
    since = None
    reply_status = None
    if filter == "unsent":
        reply_status = "unsent"
    elif filter == "no_reply":
        reply_status = "no_reply"
    elif filter == "week_no_reply":
        reply_status = "no_reply"
        since = (datetime.now(ZoneInfo(TIMEZONE)) - timedelta(days=7)).isoformat()
    elif filter == "oldest_no_reply":
        reply_status = "no_reply"
        sort = "oldest"
    elif filter == "draft":
        reply_status = "draft"
    elif filter == "sent":
        reply_status = "sent"
    elif filter == "failed":
        reply_status = "failed"
    return db.get_comments(account_id, reply_status=reply_status, platform=platform,
                           video_id=video_id, since_date=since, sort=sort,
                           limit=min(max(1, limit), 1000), offset=max(0, offset))


@app.get("/api/accounts/{account_id}/comments/stats", dependencies=[Depends(verify_token)])
async def comment_stats(account_id: int):
    return db.get_comment_stats(account_id)


@app.get("/api/comments/{comment_id}", dependencies=[Depends(verify_token)])
async def get_comment(comment_id: int):
    c = db.get_comment(comment_id)
    if not c:
        raise HTTPException(404, "Comment not found")
    return c


@app.put("/api/comments/{comment_id}", dependencies=[Depends(verify_token)])
async def update_comment_reply(comment_id: int, req: CommentReplyUpdate):
    c = db.get_comment(comment_id)
    if not c:
        raise HTTPException(404, "Comment not found")
    status = "edited" if c["reply_status"] in ("draft", "edited", "failed") else "draft"
    return db.update_comment(comment_id, {"reply_text": req.reply_text, "reply_status": status})


@app.post("/api/accounts/{account_id}/comments/fetch", dependencies=[Depends(verify_token)])
async def fetch_comments(account_id: int):
    """Fetch comments from platform API (runs in background)."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _prune_jobs(background_jobs)
        background_jobs[job_id] = {"type": "fetch", "status": "started", "progress": "", "result": None}

    def run_fetch():
        try:
            with _jobs_lock:
                background_jobs[job_id]["status"] = "running"
            comments = []
            if account["type"] == "youtube":
                if not account.get("yt_refresh_token") or not account.get("yt_channel_id"):
                    with _jobs_lock:
                        background_jobs[job_id] = {
                            "type": "fetch", "status": "failed",
                            "progress": "YouTube not configured", "result": None,
                        }
                    return
                with _jobs_lock:
                    background_jobs[job_id]["progress"] = "Pobieranie komentarzy z YouTube..."
                comments = publisher.fetch_yt_comments(
                    account["yt_client_id"], account["yt_client_secret"],
                    account["yt_refresh_token"], account["yt_channel_id"])
            elif account["type"] == "instagram_facebook":
                if account.get("ig_user_id") and account.get("fb_access_token"):
                    with _jobs_lock:
                        background_jobs[job_id]["progress"] = "Pobieranie komentarzy z Instagram..."
                    comments.extend(publisher.fetch_ig_comments(
                        account["fb_access_token"], account["ig_user_id"],
                        owner_username=account.get("ig_username") or ""))
                if account.get("fb_page_id") and account.get("fb_access_token"):
                    with _jobs_lock:
                        background_jobs[job_id]["progress"] = "Pobieranie komentarzy z Facebook..."
                    comments.extend(publisher.fetch_fb_comments(
                        account["fb_access_token"], account["fb_page_id"]))
            elif account["type"] == "linkedin":
                author_urn = account.get("li_organization_urn") or account.get("li_person_urn")
                if not author_urn or not (account.get("li_access_token") or account.get("li_refresh_token")):
                    with _jobs_lock:
                        background_jobs[job_id] = {
                            "type": "fetch", "status": "failed",
                            "progress": "LinkedIn not configured", "result": None,
                        }
                    return
                with _jobs_lock:
                    background_jobs[job_id]["progress"] = "Pobieranie komentarzy z LinkedIn..."
                comments = publisher.fetch_li_comments(
                    account.get("li_access_token"), author_urn,
                    account.get("li_client_id"), account.get("li_client_secret"),
                    account.get("li_refresh_token"),
                )
            elif account["type"] == "x":
                if not account.get("x_user_id") or not (account.get("x_access_token") or account.get("x_refresh_token")):
                    with _jobs_lock:
                        background_jobs[job_id] = {
                            "type": "fetch", "status": "failed",
                            "progress": "X not configured", "result": None,
                        }
                    return
                with _jobs_lock:
                    background_jobs[job_id]["progress"] = "Pobieranie wzmianek/odpowiedzi z X..."
                comments = publisher.fetch_x_comments(
                    account.get("x_access_token"), account["x_user_id"],
                    username=account.get("x_username") or "",
                    client_id=account.get("x_client_id"), client_secret=account.get("x_client_secret"),
                    refresh_token=account.get("x_refresh_token"),
                )
            elif account["type"] == "tiktok":
                with _jobs_lock:
                    background_jobs[job_id] = {
                        "type": "fetch", "status": "done",
                        "progress": "TikTok API nie udostępnia komentarzy dla standardowych aplikacji",
                        "result": {"total": 0, "new": 0},
                    }
                return

            new_count = 0
            for c in comments:
                c["account_id"] = account_id
                _, created = db.upsert_comment_ex(c)
                if created:
                    new_count += 1

            with _jobs_lock:
                background_jobs[job_id] = {
                    "type": "fetch", "status": "done",
                    "progress": f"Gotowe: {len(comments)} komentarzy ({new_count} nowych)",
                    "result": {"total": len(comments), "new": new_count},
                }
        except Exception as e:
            logger.error(f"Comment fetch error: {e}")
            with _jobs_lock:
                background_jobs[job_id] = {
                    "type": "fetch", "status": "failed",
                    "progress": f"Błąd: {e}", "result": None,
                }

    threading.Thread(target=run_fetch, daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_token)])
async def job_status(job_id: str):
    with _jobs_lock:
        job = background_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        return dict(job)


# ── Comment Reply Sending ──────────────────────────────────────────

def _dispatch_comment_reply(account: dict, c: dict) -> dict:
    if c["platform"] == "youtube":
        return publisher.send_yt_reply(
            account["yt_client_id"], account["yt_client_secret"],
            account["yt_refresh_token"], c["platform_comment_id"], c["reply_text"]
        )
    if c["platform"] == "instagram":
        return publisher.send_ig_reply(
            account["fb_access_token"], c["platform_video_id"],
            c["platform_comment_id"], c["reply_text"]
        )
    if c["platform"] == "facebook":
        return publisher.send_fb_reply(
            account["fb_access_token"], account["fb_page_id"],
            c["platform_comment_id"], c["reply_text"]
        )
    if c["platform"] == "linkedin":
        author_urn = account.get("li_organization_urn") or account.get("li_person_urn") or ""
        return publisher.send_li_reply(
            account.get("li_access_token"), author_urn,
            c["platform_video_id"] or c["platform_parent_id"] or "",
            c["reply_text"],
            account.get("li_client_id"), account.get("li_client_secret"),
            account.get("li_refresh_token"),
        )
    if c["platform"] == "x":
        return publisher.send_x_reply(
            account.get("x_access_token"), c["platform_comment_id"], c["reply_text"],
            account.get("x_client_id"), account.get("x_client_secret"),
            account.get("x_refresh_token"),
        )
    return {"success": False, "error": f"Unsupported comment platform: {c['platform']}"}


@app.post("/api/comments/{comment_id}/send", dependencies=[Depends(verify_token)])
def send_comment_reply(comment_id: int):
    c = db.get_comment(comment_id)
    if not c:
        raise HTTPException(404, "Comment not found")
    if not c.get("reply_text"):
        raise HTTPException(400, "No reply text")
    if c["reply_status"] in ("sent", "sending"):
        raise HTTPException(400, f"Reply already {c['reply_status']}")

    account = db.get_account(c["account_id"])
    if not account:
        raise HTTPException(404, "Account not found")

    db.update_comment(comment_id, {"reply_status": "sending"})

    try:
        result = _dispatch_comment_reply(account, c)

        if result.get("success"):
            db.update_comment(comment_id, {
                "reply_status": "sent",
                "reply_sent_at": datetime.now(ZoneInfo(TIMEZONE)).isoformat(),
                "reply_platform_id": result.get("reply_id"),
                "reply_error": None,
                "has_owner_reply": 1,
            })
            return {"ok": True, "reply_id": result.get("reply_id")}

        db.update_comment(comment_id, {
            "reply_status": "failed",
            "reply_error": result.get("error", "Unknown error"),
        })
        raise HTTPException(500, result.get("error", "Send failed"))
    except HTTPException:
        raise
    except Exception as e:
        db.update_comment(comment_id, {"reply_status": "failed", "reply_error": str(e)})
        raise HTTPException(500, str(e)) from e


@app.post("/api/accounts/{account_id}/comments/send-all", dependencies=[Depends(verify_token)])
async def send_all_replies(account_id: int, req: BulkSendRequest):
    """Send all pending replies (draft/edited) in background, scoped strictly to account_id."""
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(404, "Account not found")

    if req.comment_ids:
        pending = [db.get_comment(cid) for cid in req.comment_ids]
        pending = [
            c for c in pending
            if c
            and c["account_id"] == account_id
            and c.get("reply_text")
            and c["reply_status"] not in ("sent", "sending")
        ]
    else:
        pending = db.get_comments(account_id, reply_status="draft")

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _prune_jobs(background_jobs)
        background_jobs[job_id] = {
            "type": "send", "status": "running", "progress": f"0/{len(pending)}", "result": None,
        }

    def run_send():
        sent = 0
        failed = 0
        for i, c in enumerate(pending):
            with _jobs_lock:
                background_jobs[job_id]["progress"] = f"{i + 1}/{len(pending)}"
            try:
                db.update_comment(c["id"], {"reply_status": "sending"})
                result = _dispatch_comment_reply(account, c)

                if result.get("success"):
                    db.update_comment(c["id"], {
                        "reply_status": "sent",
                        "reply_sent_at": datetime.now(ZoneInfo(TIMEZONE)).isoformat(),
                        "reply_platform_id": result.get("reply_id"),
                        "reply_error": None,
                        "has_owner_reply": 1,
                    })
                    sent += 1
                else:
                    db.update_comment(c["id"], {"reply_status": "failed", "reply_error": result.get("error")})
                    failed += 1
            except Exception as e:
                db.update_comment(c["id"], {"reply_status": "failed", "reply_error": str(e)})
                failed += 1
            time.sleep(1)  # Rate limit protection

        with _jobs_lock:
            background_jobs[job_id] = {
                "type": "send", "status": "done",
                "progress": f"Wysłano {sent}, błędów {failed}",
                "result": {"sent": sent, "failed": failed},
            }

    threading.Thread(target=run_send, daemon=True).start()
    return {"job_id": job_id, "pending": len(pending)}


# ── AI Settings & Generation ──────────────────────────────────────

@app.get("/api/ai-settings", dependencies=[Depends(verify_token)])
async def get_ai_settings():
    settings = db.get_ai_settings()
    if settings:
        settings["api_key"] = "***configured***"
    return settings or {}


@app.put("/api/ai-settings", dependencies=[Depends(verify_token)])
async def update_ai_settings(req: AISettingsUpdate):
    try:
        result = db.upsert_ai_settings({
            "provider": req.provider,
            "api_key": req.api_key or "",
            "model_name": req.model_name,
        })
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result["api_key"] = "***configured***"
    return result


@app.get("/api/ai-models", dependencies=[Depends(verify_token)])
async def list_ai_models():
    return ai_client.MODELS


@app.get("/api/ai-tones", dependencies=[Depends(verify_token)])
async def list_ai_tones():
    return dict(ai_client.TONE_PRESETS)


@app.get("/api/accounts/{account_id}/comment-tone", dependencies=[Depends(verify_token)])
async def get_tone(account_id: int):
    return db.get_comment_tone(account_id)


@app.put("/api/accounts/{account_id}/comment-tone", dependencies=[Depends(verify_token)])
async def update_tone(account_id: int, req: CommentToneUpdate):
    return db.upsert_comment_tone(account_id, {"tone_preset": req.tone_preset, "custom_tone": req.custom_tone})


@app.post("/api/accounts/{account_id}/comments/generate-replies", dependencies=[Depends(verify_token)])
async def generate_replies(account_id: int, req: AIGenerateRequest):
    """Generate AI replies for comments (runs in background)."""
    settings = db.get_ai_settings()
    if not settings:
        raise HTTPException(400, "AI not configured - set API key first")

    tone_data = db.get_comment_tone(account_id)
    tone = ai_client.get_tone_instructions(tone_data["tone_preset"], tone_data.get("custom_tone", ""))

    if req.comment_ids:
        targets = [db.get_comment(cid) for cid in req.comment_ids]
        targets = [c for c in targets if c and c["account_id"] == account_id]
    else:
        targets = db.get_comments(account_id, reply_status="no_reply", limit=50)

    if not targets:
        raise HTTPException(400, "No comments to process")

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _prune_jobs(background_jobs)
        background_jobs[job_id] = {
            "type": "generate", "status": "running",
            "progress": f"0/{len(targets)}", "result": None,
        }

    def run_generate():
        generated = 0
        errors = 0
        for i, c in enumerate(targets):
            with _jobs_lock:
                background_jobs[job_id]["progress"] = f"{i + 1}/{len(targets)}"
            try:
                reply = ai_client.generate_reply(
                    settings["provider"], settings["api_key"], settings["model_name"],
                    c.get("video_title", ""), c.get("video_description", ""),
                    c["comment_text"], c.get("commenter_name", ""), tone)
                db.update_comment(c["id"], {
                    "reply_text": reply, "reply_status": "draft", "ai_generated": 1,
                })
                generated += 1
            except Exception as e:
                logger.error(f"AI generation error for comment {c['id']}: {e}")
                errors += 1
            time.sleep(0.5)  # Rate limit

        with _jobs_lock:
            background_jobs[job_id] = {
                "type": "generate", "status": "done",
                "progress": f"Wygenerowano {generated}, błędów {errors}",
                "result": {"generated": generated, "errors": errors},
            }

    threading.Thread(target=run_generate, daemon=True).start()
    return {"job_id": job_id, "target_count": len(targets)}


# ── Comment Export/Import ──────────────────────────────────────────

@app.get("/api/accounts/{account_id}/comments/export", dependencies=[Depends(verify_token)])
async def export_comments(account_id: int, filter: str = "all"):
    now = datetime.now(ZoneInfo(TIMEZONE))
    reply_status = filter if filter in ("unsent", "no_reply", "draft", "sent", "failed") else None
    comments = db.get_comments(account_id, reply_status=reply_status, limit=10000)
    export = {
        "account_id": account_id,
        "exported_at": now.isoformat(),
        "count": len(comments),
        "comments": [{
            "platform_comment_id": c["platform_comment_id"],
            "platform": c["platform"],
            "video_title": c["video_title"],
            "video_url": c["video_url"],
            "commenter_name": c["commenter_name"],
            "comment_text": c["comment_text"],
            "comment_date": c["comment_date"],
            "reply_text": c.get("reply_text") or "",
        } for c in comments],
    }
    return JSONResponse(content=export, headers={
        "Content-Disposition": f"attachment; filename=comments_{account_id}_{now.strftime('%Y%m%d')}.json"
    })


@app.post("/api/accounts/{account_id}/comments/import", dependencies=[Depends(verify_token)])
async def import_comments(account_id: int, request: Request):
    """Import replies from JSON file."""
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Invalid JSON payload") from exc
    if not isinstance(body, dict) or not isinstance(body.get("comments", []), list):
        raise HTTPException(400, "Expected JSON object with 'comments' list")

    items = body.get("comments", [])
    updated = 0
    skipped = 0
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        reply = (item.get("reply_text") or "").strip()
        cid = item.get("platform_comment_id")
        if not reply or not cid:
            skipped += 1
            continue
        existing = db.find_comment_by_platform_id(account_id, str(cid))
        if existing:
            db.update_comment(existing["id"], {"reply_text": reply, "reply_status": "edited"})
            updated += 1
        else:
            skipped += 1
    return {"ok": True, "updated": updated, "skipped": skipped}


# ── Static Files (Dashboard) ────────────────────────────────────────

@app.get("/")
async def dashboard():
    return FileResponse(os.path.join(BASE_DIR, "static", "index.html"))


app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


# ── Main ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8902, log_level="info")
